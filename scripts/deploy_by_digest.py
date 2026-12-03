"""Deploy one commit's image to Cloud Run by digest and pin traffic to that revision (plan task 1.9, AC-1-7).

Without --execute this only prints the plan; it may still resolve the digest, which is a read. With --execute
it makes Cloud Run writes, which need the Platform Owner's approval and a D-05 release approval.

1. resolve <registry>/<service>:<commit> to its digest (or take --digest), then read that digest's provenance and verify
   it before any deploy command is built (below); a refusal exits 3;
2. gcloud run deploy <service> --image <registry>/<service>@sha256:... --no-traffic --tag c-<commit[:12]>;
3. check that the new revision's tagged URL reports the commit on /health (--no-pin stops here, for checks on
   the tagged URL before any traffic moves);
4. gcloud run services update-traffic <service> --to-revisions <revision>=100: a named revision, so traffic
   no longer follows "latest";
5. then run scripts/deployment_record.py --commit <commit> --backup-id <backup id> --write deploy/records (the Cloud SQL
   backup taken immediately before, FREEZE.md; a record without one fails), with --provenance-result <this run's result>
   per serving digest, --sbom-digest <service>=sha256:<hex> per service and --sbom-ci-run <run id> (record version 3; a
   record without them fails), and commit that record by PR.

Rollback: gcloud run services update-traffic <service> --to-revisions <previous revision>=100
(infra/cloudrun/deployment.md).

Repoint after a restore (Phase 11 design E21; infra/cloudrun/disaster-recovery.md): --update-env
CLOUD_SQL_CONNECTION_NAME=<project>:<region>:<instance> redeploys the serving commit's digest with that one environment
variable changed (gcloud --update-env-vars), under its own tag c-<commit[:12]>-r<6 hex of the connection name>, so the
repointed revision never shares the serving revision's tag (whether gcloud would move an existing tag is INFERRED).
CLOUD_SQL_CONNECTION_NAME is the only key it accepts. As for every deploy, without --execute it only prints the plan.

Provenance (Phase 11 design E17f, E25), on every path: the plan, --execute, --digest and the --update-env repoint. The
script reads the digest's provenance (gcloud artifacts docker images describe --show-provenance, a read) and builds no
deploy command unless the builder is Cloud Build and the source is a git source naming this repository (the one the build
runbook, infra/cloudrun/deployment.md section 1, clones), branch main and commit equal to --commit. Missing provenance, an
unknown shape, a wrong builder, a wrong repository, a wrong branch or a wrong commit are always refused. An image built
from an uploaded archive (every manual `gcloud builds submit .`) cannot be bound to main@commit: it is refused too, unless
--allow-unbound-provenance --owner-exception <reference> is given, which is an owner-approved exception, never a pass, and
the result then says "commit binding unverified". Even then only an archive in --project's Cloud Build source bucket
(gs://<project>_cloudbuild/source/) is admitted, and only with a material digest, which the result's source names; an
archive elsewhere is refused (archive_source), and one without a digest is an unknown shape. A runbook that does not name
exactly one repository stops the run with a usage error (exit 2) before any read. The provenance shape and the builder id are INFERRED from Google's
documented format until an owner-run read. Signatures are not verified (OD-3). The result is one JSON object, printed on
every run that reaches the gate and written with --provenance-out <path>; a refusal is recorded with
deployment_record.py --provenance-result before any retry.

Run: python scripts/deploy_by_digest.py --service qcai-api --commit <40-char commit> [--execute]
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from deployment_record import COMMIT_PATTERN, DEFAULT_PROJECT, DEFAULT_REGION, fetch_health  # noqa: E402

REGISTRY = "us-central1-docker.pkg.dev/{project}/qcai-repo"
DIGEST_PATTERN = re.compile(r"sha256:[0-9a-f]{64}")
# NAME=secret:version: the secret's name and version, never its value (P1-D-07 onward: GUEST_TOKEN_SECRET).
SECRET_BINDING_PATTERN = re.compile(r"[A-Z][A-Z0-9_]*=[a-z][a-z0-9-]*:(latest|[0-9]+)")
# --update-env (the disaster-recovery repoint, design E21): an allow-list of exactly one key, a plain variable that names
# the Cloud SQL instance the API's connector reaches (app/core/db.py). A value is <project>:<region>:<instance>.
UPDATE_ENV_KEYS = ("CLOUD_SQL_CONNECTION_NAME",)
CONNECTION_NAME_PATTERN = re.compile(r"[a-z][a-z0-9-]{4,61}[a-z0-9]:[a-z]+-[a-z]+[0-9]:[a-z][a-z0-9-]{0,96}[a-z0-9]")

# Provenance (design E17f, E25). The document shape read below is Google's documented `--show-provenance` JSON for an
# image Cloud Build pushed (an in-toto statement with a SLSA v0.1 predicate): INFERRED, as is the builder id, until an
# owner-run read under D-05 (spec conflict SC-11E-21). Anything else is refused, never guessed.
CLOUD_BUILD_BUILDER_ID = "https://cloudbuild.googleapis.com/GoogleHostedWorker@v0.3"  # INFERRED
SOURCE_BRANCH = "main"
ARCHIVE_SOURCE_PREFIXES = ("gs://", "https://storage.googleapis.com/")  # an uploaded build archive (INFERRED)
# The only archive an owner exception may admit: this project's Cloud Build source bucket, where `gcloud builds submit`
# uploads its archive (INFERRED, as the shape is), with a material digest so the record names the exact archive.
PROJECT_ARCHIVE_PREFIXES = ("gs://{project}_cloudbuild/source/", "https://storage.googleapis.com/{project}_cloudbuild/source/")
MATERIAL_DIGEST_VALUE = re.compile(r"[0-9a-fA-F]{32,128}|[A-Za-z0-9+/]{22,}={0,2}")
REFUSAL_REASONS = (
    "missing_provenance", "unknown_shape", "wrong_builder", "wrong_repository", "wrong_branch", "wrong_commit", "archive_source",
)
SIGNATURE_NOT_VERIFIED = "not_verified_od3"  # signature verification waits on OD-3
PROVENANCE_REFUSED = 3  # the exit code of a refusal: a signature-gate stop (E25)
# --owner-exception: a reference to the owner's approval record (a FREEZE.md release record id or an incident reference),
# never a path or free prose.
OWNER_EXCEPTION_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._#-]{0,79}")
# The repository the build runbook clones (deployment.md section 1): the only source a bound image may name.
BUILD_RUNBOOK = Path(__file__).resolve().parents[1] / "infra" / "cloudrun" / "deployment.md"
CLONE_LINE = re.compile(r"git clone (https://github\.com/[A-Za-z0-9-]+/[A-Za-z0-9_.-]+?)(?:\.git)? build-src\b")


def _gcloud(arguments: list[str]) -> str:
    completed = subprocess.run(
        [shutil.which("gcloud") or "gcloud", *arguments], capture_output=True, text=True, timeout=600, check=True
    )
    return completed.stdout


def resolve_digest(image: str, commit: str, project: str) -> str:
    output = _gcloud(["artifacts", "docker", "images", "describe", f"{image}:{commit}", "--project", project, "--format=value(image_summary.digest)"])
    digest = output.strip()
    if not DIGEST_PATTERN.fullmatch(digest):
        raise RuntimeError(f"{image}:{commit} did not resolve to a digest (got {digest!r})")
    return digest


def source_repository() -> str:
    """The repository URL the build runbook clones; exactly one, or the gate cannot run (fail closed: RuntimeError)."""
    try:
        text = BUILD_RUNBOOK.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise RuntimeError(f"{BUILD_RUNBOOK.name} cannot be read ({type(error).__name__})") from error
    found = set(CLONE_LINE.findall(text))
    if len(found) != 1:
        raise RuntimeError(f"{BUILD_RUNBOOK.name} must name exactly one source repository to clone (found {len(found)})")
    return found.pop()


def read_provenance(image: str, digest: str, project: str) -> dict | None:
    """The digest's provenance document (a cloud read). A failed read or an unparsable output is None, which the gate
    refuses as missing provenance; it is never raised."""
    try:
        output = _gcloud(["artifacts", "docker", "images", "describe", f"{image}@{digest}", "--project", project, "--show-provenance", "--format=json"])
        document = json.loads(output)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError, ValueError):
        return None
    return document if isinstance(document, dict) else None


def _field(value, *keys):
    for key in keys:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def verify_provenance(document: dict | None, commit: str, allow_unbound: bool, repository: str | None = None,
                      project: str = DEFAULT_PROJECT) -> dict:
    """Pure: the verdict on one provenance document. Keys: verification (fields_verified or refused), refusal_reason (one of
    REFUSAL_REASONS, or None), binding (bound, unbound_owner_exception, or None when refused), builder, source.
    allow_unbound admits only an archive source in `project`'s Cloud Build source bucket with a material digest (the
    source then names it); it never overrides any other refusal. Without `repository` the runbook is read here."""

    def refused(reason: str, builder=None, source=None) -> dict:
        return {"verification": "refused", "refusal_reason": reason, "binding": None, "builder": builder, "source": source}

    entries = _field(document, "provenance_summary", "provenance")
    if not entries:
        return refused("missing_provenance")
    if not isinstance(entries, list) or len(entries) != 1:
        return refused("unknown_shape")
    statement = _field(entries[0], "build", "intotoStatement", "slsaProvenance")
    builder = _field(statement, "builder", "id")
    materials = _field(statement, "materials")
    if not isinstance(builder, str) or not isinstance(materials, list) or len(materials) != 1:
        return refused("unknown_shape", builder if isinstance(builder, str) else None)
    uri, material_digest = _field(materials[0], "uri"), _field(materials[0], "digest")
    if not isinstance(uri, str) or not isinstance(material_digest, dict):
        return refused("unknown_shape", builder)
    if uri.startswith("git+"):
        kind = "git"
    elif uri.startswith(ARCHIVE_SOURCE_PREFIXES):
        kind = "archive"
    else:
        return refused("unknown_shape", builder)
    source = {"kind": kind, "uri": uri, "branch": None, "commit": None}
    if kind == "archive":
        source["digest"] = material_digest
    if builder != CLOUD_BUILD_BUILDER_ID:
        return refused("wrong_builder", builder, source)
    if kind == "archive":
        if not allow_unbound or not uri.startswith(tuple(prefix.format(project=project) for prefix in PROJECT_ARCHIVE_PREFIXES)):
            return refused("archive_source", builder, source)
        if not material_digest or not all(isinstance(value, str) and MATERIAL_DIGEST_VALUE.fullmatch(value)
                                          for value in material_digest.values()):
            return refused("unknown_shape", builder, source)
        return {"verification": "fields_verified", "refusal_reason": None, "binding": "unbound_owner_exception",
                "builder": builder, "source": source}
    branch = _field(statement, "recipe", "arguments", "substitutions", "BRANCH_NAME")
    built_commit = material_digest.get("sha1")
    if not isinstance(branch, str) or not isinstance(built_commit, str):
        return refused("unknown_shape", builder, source)
    source.update(branch=branch, commit=built_commit)
    named = uri.removeprefix("git+")
    if (named[:-4] if named.endswith(".git") else named) != (repository or source_repository()):
        return refused("wrong_repository", builder, source)
    if branch != SOURCE_BRANCH:
        return refused("wrong_branch", builder, source)
    if built_commit != commit:
        return refused("wrong_commit", builder, source)
    return {"verification": "fields_verified", "refusal_reason": None, "binding": "bound", "builder": builder, "source": source}


def provenance_result(digest: str, commit: str, document: dict | None, owner_exception: str | None,
                      repository: str | None = None, project: str = DEFAULT_PROJECT) -> dict:
    """The result JSON (the contract deployment_record.py --provenance-result and Phase 12 read)."""
    verdict = verify_provenance(document, commit, allow_unbound=owner_exception is not None, repository=repository, project=project)
    return {
        "digest": digest,
        "commit": commit,
        **verdict,
        "owner_exception": owner_exception if verdict["binding"] == "unbound_owner_exception" else None,
        "signature": SIGNATURE_NOT_VERIFIED,
    }


def revision_tag(commit: str) -> str:
    return f"c-{commit[:12]}"


def repoint_tag(commit: str, connection_name: str) -> str:
    """The repointed revision's own tag: the commit's tag plus a suffix derived from the instance it now reaches."""
    return f"{revision_tag(commit)}-r{hashlib.sha256(connection_name.encode('utf-8')).hexdigest()[:6]}"


def parse_update_env(values: list[str]) -> tuple[tuple[str, str], ...]:
    """NAME=VALUE pairs for --update-env: only the keys of UPDATE_ENV_KEYS, each at most once, each a valid value."""
    pairs: list[tuple[str, str]] = []
    for value in values:
        name, separator, setting = value.partition("=")
        if not separator or name not in UPDATE_ENV_KEYS:
            raise ValueError(f"--update-env accepts only {', '.join(UPDATE_ENV_KEYS)}=<value>")
        if any(name == seen for seen, _ in pairs):
            raise ValueError(f"--update-env names {name} more than once")
        if not CONNECTION_NAME_PATTERN.fullmatch(setting):
            raise ValueError(f"--update-env {name} must be <project>:<region>:<instance>")
        pairs.append((name, setting))
    return tuple(pairs)


def deploy_command(
    service: str, image: str, digest: str, commit: str, project: str, region: str, secrets: tuple[str, ...] = (),
    env_vars: tuple[tuple[str, str], ...] = (), tag: str | None = None,
) -> list[str]:
    bindings = ["--update-secrets", ",".join(secrets)] if secrets else []
    variables = ["--update-env-vars", ",".join(f"{name}={value}" for name, value in env_vars)] if env_vars else []
    return [
        "run", "deploy", service,
        "--image", f"{image}@{digest}",
        "--project", project,
        "--region", region,
        "--no-traffic",
        "--tag", tag or revision_tag(commit),
        *bindings,
        *variables,
        "--quiet",
    ]


def pin_command(service: str, revision: str, project: str, region: str) -> list[str]:
    return ["run", "services", "update-traffic", service, "--to-revisions", f"{revision}=100", "--project", project, "--region", region, "--quiet"]


def tagged_revision(service_description: dict, tag: str) -> tuple[str, str]:
    """The revision and URL that carry `tag`, from `gcloud run services describe --format=json`."""
    for route in service_description.get("status", {}).get("traffic", []):
        if route.get("tag") == tag and route.get("revisionName") and route.get("url"):
            return route["revisionName"], route["url"]
    raise RuntimeError(f"no revision carries the tag {tag}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--service", required=True, choices=["qcai-api", "qcai-frontend"])
    parser.add_argument("--commit", required=True)
    parser.add_argument("--digest", help="sha256:..., if already known (else resolved from the commit tag)")
    parser.add_argument("--project", default=DEFAULT_PROJECT)
    parser.add_argument("--region", default=DEFAULT_REGION)
    parser.add_argument("--update-secret", action="append", default=[], help="NAME=secret:version to bind on the new revision (repeatable)")
    parser.add_argument("--update-env", action="append", default=[],
                        help="CLOUD_SQL_CONNECTION_NAME=<project>:<region>:<instance>: repoint to a restored instance (the only key)")
    parser.add_argument("--no-pin", action="store_true", help="stop after the /health check, with no traffic moved")
    parser.add_argument("--execute", action="store_true", help="make the Cloud Run writes (needs owner and D-05 approval)")
    parser.add_argument("--allow-unbound-provenance", action="store_true",
                        help="admit an image built from an uploaded archive (commit binding unverified); needs --owner-exception")
    parser.add_argument("--owner-exception", help="the owner's approval reference for --allow-unbound-provenance (never a pass)")
    parser.add_argument("--provenance-out", type=Path, help="also write the provenance result JSON here (a refusal included)")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not COMMIT_PATTERN.fullmatch(args.commit):
        parser.error("--commit must be a full 40-character commit")
    if args.digest and not DIGEST_PATTERN.fullmatch(args.digest):
        parser.error("--digest must be sha256:<64 hex>; a tag is never deployed")
    if any(not SECRET_BINDING_PATTERN.fullmatch(binding) for binding in args.update_secret):
        parser.error("--update-secret must be NAME=secret:version; a secret value never goes on the command line")
    try:
        env_vars = parse_update_env(args.update_env)
    except ValueError as exc:
        parser.error(str(exc))
    if args.allow_unbound_provenance != (args.owner_exception is not None):
        parser.error("--allow-unbound-provenance and --owner-exception <reference> go together: the exception is the owner's")
    if args.owner_exception is not None and not OWNER_EXCEPTION_PATTERN.fullmatch(args.owner_exception):
        parser.error("--owner-exception must be a reference (letters, digits, . _ # -), not a path or prose")

    try:  # the repository a bound image must name, read before any cloud read (fail closed: a usage error, exit 2)
        repository = source_repository()
    except RuntimeError as error:
        parser.error(f"the provenance gate cannot run: {error}")

    image = f"{REGISTRY.format(project=args.project)}/{args.service}"
    digest = args.digest or resolve_digest(image, args.commit, args.project)
    # The provenance gate: after the digest is known, before any deploy command is built (design E17f).
    result = provenance_result(digest, args.commit, read_provenance(image, digest, args.project), args.owner_exception,
                               repository, args.project)
    print("provenance result:", json.dumps(result, sort_keys=True))
    if args.provenance_out is not None:
        args.provenance_out.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    saved = args.provenance_out.as_posix() if args.provenance_out is not None else "<the provenance result above, saved to a file>"
    if result["verification"] != "fields_verified":
        print(f"refused: provenance ({result['refusal_reason']}) for {image}@{digest}; no deploy command was built.", file=sys.stderr)
        print("Record the refusal before any retry: python scripts/deployment_record.py --commit <serving commit> "
              f"--provenance-result {saved} --write deploy/records", file=sys.stderr)
        return PROVENANCE_REFUSED
    if result["binding"] == "unbound_owner_exception":
        print(f"commit binding unverified: {image}@{digest} was built from an uploaded archive; admitted only under the owner "
              f"exception {args.owner_exception}, an owner-approved exception, never a pass.")
    print("signatures: not verified (OD-3).")
    tag = repoint_tag(args.commit, env_vars[0][1]) if env_vars else revision_tag(args.commit)
    deploy = deploy_command(args.service, image, digest, args.commit, args.project, args.region, tuple(args.update_secret), env_vars, tag)
    print("1. digest:", f"{image}@{digest}")
    print("2. deploy without traffic: gcloud", " ".join(deploy))
    print(f"3. check /health on the {tag} tagged URL reports {args.commit}")
    print("4. pin traffic: gcloud", " ".join(pin_command(args.service, "<new revision>", args.project, args.region)))
    print(f"5. record: python scripts/deployment_record.py --commit {args.commit} --backup-id <backup id> --write deploy/records")
    print(f"   with --provenance-result {saved} (and one for every other serving digest) --sbom-digest "
          "<service>=<sbom sha256> per service --sbom-ci-run <CI run id> (the check_sbom.py CI output); without them the record fails")
    if not args.execute:
        print("Plan only. Nothing was changed; rerun with --execute to deploy.")
        return 0

    _gcloud(deploy)
    description = json.loads(
        _gcloud(["run", "services", "describe", args.service, "--project", args.project, "--region", args.region, "--format=json(status.traffic)"])
    )
    revision, tagged_url = tagged_revision(description, tag)
    reported = fetch_health(tagged_url).get("commit")
    if reported != args.commit:
        print(f"Stopped before any traffic moved: {tagged_url}/health reports {reported!r}, not {args.commit}.", file=sys.stderr)
        return 1
    if args.no_pin:
        print(f"{args.service}: {revision} is up at {tagged_url} with no traffic. To move traffic: gcloud", " ".join(pin_command(args.service, revision, args.project, args.region)))
        return 0
    _gcloud(pin_command(args.service, revision, args.project, args.region))
    print(f"{args.service}: 100% of traffic now on {revision} ({image}@{digest}). Next: step 5.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
