"""Offline checks over evidence supplied for one service's proposed revision."""

import re

from app.services.rollout.records import valid_stage_tag
from app.services.rollout.provenance import COMMIT_PATTERN, RESULT_DIGEST_PATTERN, stage_provenance_problems


BUILD_CONDITIONS = ("main_ci", "tagged_health_ready", "build_provenance")
SERVICES = ("qcai-api", "qcai-frontend")
IMAGE_REGISTRY = "us-central1-docker.pkg.dev/naylinnaung/qcai-repo"


def valid_release_identity(service, revision, commit, digest):
    return (service in SERVICES and isinstance(revision, str) and len(revision) <= 63
            and re.fullmatch(rf"{service}-[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", revision) is not None
            and isinstance(commit, str) and COMMIT_PATTERN.fullmatch(commit) is not None
            and isinstance(digest, str) and RESULT_DIGEST_PATTERN.fullmatch(digest) is not None)


def _main_ci_matches(run, commit, repository):
    if not isinstance(run, dict) or not isinstance(run.get("repository"), dict):
        return False
    return (
        run["repository"].get("html_url") == repository and run.get("path") == ".github/workflows/ci.yml"
        and run.get("head_branch") == "main" and run.get("head_sha") == commit and run.get("event") == "push"
        and run.get("status") == "completed" and run.get("conclusion") == "success"
    )


def _candidate_origin(evidence, service, revision, commit):
    """Identify the observed tag by revision and both response URLs, including settings-only releases."""
    export = evidence.get("service_export")
    if not isinstance(export, dict):
        return None
    metadata, status = export.get("metadata"), export.get("status")
    if not isinstance(metadata, dict) or metadata.get("name") != service or not isinstance(status, dict):
        return None
    traffic = status.get("traffic")
    if not isinstance(traffic, list):
        return None
    tags, origins = set(), []
    for row in traffic:
        if not isinstance(row, dict):
            return None
        tag = row.get("tag")
        if tag is None:
            continue
        if not isinstance(tag, str) or tag in tags:
            return None
        tags.add(tag)
        if (row.get("revisionName") != revision or row.get("latestRevision", False) is not False
                or not valid_stage_tag(tag, commit)):
            continue
        origin = row.get("url")
        if isinstance(origin, str) and re.fullmatch(rf"https://{tag}---[a-z0-9-]+(?:\.[a-z0-9-]+)*\.run\.app", origin):
            origins.append(origin)
    if len(origins) == 1:
        # The caller checks both URLs and can give its existing endpoint-specific diagnostic.
        return origins[0]
    for origin in origins:
        if all(isinstance(evidence.get(path), dict) and evidence[path].get("url") == f"{origin}/{path}"
               for path in ("health", "ready")):
            return origin
    return None


def _endpoint_problem(proof, endpoint, *, origin, commit, revision, service):
    if (not isinstance(proof, dict) or proof.get("url") != f"{origin}/{endpoint}"
            or type(proof.get("http_status")) is not int or proof["http_status"] != 200):
        return f"refused: /{endpoint} response from the candidate tag not established"
    body = proof.get("body")
    if not isinstance(body, dict) or body.get("commit") != commit:
        return f"refused: /{endpoint} candidate commit not established"
    if body.get("status") != ("ok" if endpoint == "health" else "ready"):
        return f"refused: /{endpoint} status check failed"
    if endpoint == "ready":
        if "revision" in body and body["revision"] != revision:
            return "refused: /ready reports a different revision"
        if service == "qcai-api":
            served, approved = body.get("source_assets"), body.get("source_assets_approved")
            if (body.get("governance_enforced") is not True or type(served) is not int
                    or type(approved) is not int or served < 0 or served != approved):
                return "refused: /ready service checks failed"
        elif body.get("api_status") != "ready":
            return "refused: /ready service checks failed"
    return None


def _revision_matches(export, service, revision, digest):
    if not isinstance(export, dict):
        return False
    metadata, status = export.get("metadata"), export.get("status")
    return (isinstance(metadata, dict) and metadata.get("name") == revision and isinstance(status, dict)
            and status.get("imageDigest") == f"{IMAGE_REGISTRY}/{service}@{digest}")


def tagged_ready_body(evidence, service, identity):
    """Read only the readiness body bound to the named tag, image and commit."""
    revision, commit, digest = identity
    if not isinstance(evidence, dict) or not valid_release_identity(service, revision, commit, digest):
        return None
    origin = _candidate_origin(evidence, service, revision, commit)
    if origin is None or not _revision_matches(evidence.get("revision_export"), service, revision, digest):
        return None
    for endpoint in ("health", "ready"):
        if _endpoint_problem(evidence.get(endpoint), endpoint, origin=origin, commit=commit, revision=revision, service=service):
            return None
    return evidence["ready"]["body"]


def candidate_build_problems(evidence: object, *, service: str, revision: str, commit: str,
                             digest: str, repository: str) -> list[str]:
    """Check three PD-252 prerequisites. Candidate identity comes from the caller, independently of the evidence."""
    if (not valid_release_identity(service, revision, commit, digest)
            or not isinstance(repository, str) or not re.fullmatch(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository)):
        return ["refused: invalid candidate identity"]
    if not isinstance(evidence, dict):
        return ["refused: missing candidate evidence"]
    problems = []
    if not _main_ci_matches(evidence.get("run"), commit, repository):
        problems.append("refused: green main CI not established for the candidate")
    if not _revision_matches(evidence.get("revision_export"), service, revision, digest):
        problems.append("refused: revision export does not establish the candidate image digest")
    origin = _candidate_origin(evidence, service, revision, commit)
    if origin is None:
        problems.append("refused: candidate tag or revision unconfirmed")
    else:
        for endpoint in ("health", "ready"):
            reason = _endpoint_problem(evidence.get(endpoint), endpoint, origin=origin, commit=commit,
                                       revision=revision, service=service)
            if reason:
                problems.append(reason)
    problems.extend(stage_provenance_problems(evidence.get("provenance"), record_kind=evidence.get("record_kind"),
                                              commit=commit, digest=digest, repository=repository))
    return problems
