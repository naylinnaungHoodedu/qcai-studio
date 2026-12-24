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
   per serving digest, --sbom-digest <service>=sha256:<hex> per service and --sbom-ci-run <run id> (since record version 3; a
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
exactly one repository stops the run with a usage error (exit 2) before any read.

Google documents two statement formats, SLSA v0.1 (build.intotoStatement) and SLSA v1 (build.inTotoSlsaProvenanceV1), both
stored when available. The gate reads one entry of either format, or one of each. It checks every statement on its own
(builder, image subject, source) and refuses a second entry of a format, an entry of neither or of both, and two statements
that do not describe one build of one source. Every subject must be this digest under this image's name. A wrong subject or
a contradiction is refused as unknown_shape, and the "why:" line after the refusal says which. The v1 shape and builder id
are those of Google's documentation page; the v0.1 shape, an archive source in a v1 statement and what this project's images
hold are INFERRED until an owner-run read (DI-170). Evidence beside the source is checked when it is present (an absent
field is no evidence): image_summary must be an object naming this digest, image, registry and repository; REPO_FULL_NAME
and REPO_NAME the runbook's repository; SHORT_SHA a prefix of the commit; TAG_NAME empty; PROJECT_ID and the project of the
invocation and trigger names --project. A project number there is compared with the statement's own PROJECT_NUMBER only:
--project is an id, and no number to compare with it is known without another cloud read. Signatures are not verified (OD-3). The result is one JSON object,
printed on every run that reaches the gate and written with --provenance-out <path>; a refusal is recorded with
deployment_record.py --provenance-result before any retry.

Run: python scripts/deploy_by_digest.py --service qcai-api --commit <40-char commit> [--execute]
"""

from __future__ import annotations

import argparse
import base64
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

# Provenance (design E17f, E25; SC-11E-49). Google's documentation page shows the SLSA v1 `--show-provenance` output with its
# builder id and says the v0.1 and v1 statements are both stored when available; it shows no v0.1 output, so the v0.1 shape
# and builder id stay INFERRED, as does what this project's images hold, until an owner-run read under D-05 (spec conflict
# SC-11E-21, DI-170). Anything else is refused, never guessed.
CLOUD_BUILD_BUILDER_ID = "https://cloudbuild.googleapis.com/GoogleHostedWorker@v0.3"  # v0.1, INFERRED
CLOUD_BUILD_BUILDER_ID_V1 = "https://cloudbuild.googleapis.com/GoogleHostedWorker"  # v1, documented
STATEMENT_KEYS = ("intotoStatement", "inTotoSlsaProvenanceV1")
PREDICATE_V01 = "https://slsa.dev/provenance/v0.1"
PREDICATE_V1 = "https://slsa.dev/provenance/v1"
STATEMENT_V1 = "https://in-toto.io/Statement/v1"
BUILD_TYPE_V1 = "https://cloud.google.com/build/gcb-buildtypes/google-worker/v1"
SERVICES = ("qcai-api", "qcai-frontend")
# A build's name: the bare build id, or the project's builds path, with or without the documented API host. A trigger's name.
INVOCATION = re.compile(r"(?:(?:https://cloudbuild\.googleapis\.com/v1/)?projects/([^/]+)/(?:locations/[^/]+/)?builds/)?([A-Za-z0-9-]+)")
TRIGGER = re.compile(r"projects/([^/]+)/(?:locations/[^/]+/)?triggers/[^/]+")
IMAGE_TAG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
SOURCE_BRANCH = "main"
# A repository-connected trigger build (P2-12-D-37) is admitted only with its own service's build configuration (the
# service of the image its subjects name) and exactly this declared substitution (the trigger definitions in the D-37 runbook; DI-170 read the first real document).
TRIGGER_BUILD_CONFIG_PATHS = {"qcai-api": "infra/cloudbuild/api-image.yaml", "qcai-frontend": "infra/cloudbuild/frontend-image.yaml"}
TRIGGER_DECLARED_SUBSTITUTIONS = {"_GIT_SHA": "$COMMIT_SHA"}
TRIGGER_NAMES = {"qcai-api": "qcai-api-image-main", "qcai-frontend": "qcai-frontend-image-main"}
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


def _digest_bytes(value) -> bytes | None:
    """A digest value as bytes: hex, or the base64 that SLSA v0.1 uses. None for anything else."""
    if not isinstance(value, str) or not MATERIAL_DIGEST_VALUE.fullmatch(value):
        return None
    if len(value) in (32, 40, 64, 96, 128) and re.fullmatch(r"[0-9a-fA-F]+", value):
        return bytes.fromhex(value)
    try:
        return base64.b64decode(value, validate=True)
    except ValueError:  # binascii.Error is one
        return None


def _is_sha256(value, digest: str) -> bool:
    return _digest_bytes(value) == bytes.fromhex(digest.removeprefix("sha256:"))


class _Refused(Exception):
    """One statement is refused: the reason (REFUSAL_REASONS), why, and what was read before it."""

    def __init__(self, reason: str, detail: str, builder=None, source=None):
        super().__init__(detail)
        self.reason, self.detail, self.builder, self.source = reason, detail, builder, source


def _check_trigger_fields(substitutions, service: str | None, builder, source, *, required: bool) -> None:
    """A trigger's attested build configuration path and name are the image's own service's (P2-12-D-37; Codex review of
    023075a): each, when stated (the path always, when required), is a string equal to that service's value."""
    fields = substitutions if isinstance(substitutions, dict) else {}
    expected = {"TRIGGER_BUILD_CONFIG_PATH": TRIGGER_BUILD_CONFIG_PATHS.get(service), "TRIGGER_NAME": TRIGGER_NAMES.get(service)}
    if required and "TRIGGER_BUILD_CONFIG_PATH" not in fields:
        raise _Refused("unknown_shape", "a trigger build states no build configuration path", builder, source)
    for key, value in expected.items():
        if key in fields and (not isinstance(fields[key], str) or value is None or fields[key] != value):
            raise _Refused("unknown_shape", f"the trigger's {key} is not the {service} image's", builder, source)


def _subject_service(statement: dict) -> str | None:
    """The service whose image a statement's (already checked) subjects name: the last path part of the image name."""
    subject = _field(statement, "subject")
    name = _field(subject[0], "name") if isinstance(subject, list) and subject else None
    if not isinstance(name, str):
        return None
    bare = name.removeprefix("https://").split("@", 1)[0]
    image = bare.rsplit(":", 1)[0] if bare.count(":") else bare
    return image.rsplit("/", 1)[-1]


def _subject_problem(subject, context: dict) -> str | None:
    """Why a statement's subjects are not this digest of this image (None when they are). Every subject must match."""
    if not isinstance(subject, list) or not subject:
        return "the statement names no subject"
    images = set()
    for item in subject:
        name = _field(item, "name")
        if not isinstance(name, str) or not _is_sha256(_field(item, "digest", "sha256"), context["digest"]):
            return "a subject is not this image digest"
        bare = name.removeprefix("https://")
        # The documented forms, the bare name and the name with a tag, and nothing else.
        images.add(next((image for image in context["images"] if bare == image or (
            bare.startswith(f"{image}:") and IMAGE_TAG.fullmatch(bare[len(image) + 1:]))), None))
    if None in images:
        return "a subject names another image"
    return None if len(images) == 1 else "the subjects name different images"


def _check_substitutions(substitutions, context: dict, builder, source) -> None:
    """Refuse a substitution that contradicts the repository, branch, commit or project (an absent one is no evidence)."""
    commit = context["commit"]
    if not isinstance(substitutions, dict):
        raise _Refused("unknown_shape", "the substitutions are not an object", builder, source)
    for key in ("BRANCH_NAME", "REF_NAME"):
        if key in substitutions and substitutions[key] != SOURCE_BRANCH:
            raise _Refused("wrong_branch", f"substitution {key} is not {SOURCE_BRANCH}", builder, source)
    for key in ("COMMIT_SHA", "REVISION_ID", "_GIT_SHA"):
        if key in substitutions and substitutions[key] != commit:
            raise _Refused("wrong_commit", f"substitution {key} is not the commit", builder, source)
    short = substitutions.get("SHORT_SHA", commit)
    if not isinstance(short, str) or len(short) < 7 or not commit.startswith(short):
        raise _Refused("wrong_commit", "substitution SHORT_SHA is not a prefix of the commit", builder, source)
    if substitutions.get("TAG_NAME") not in (None, ""):
        raise _Refused("wrong_branch", "substitution TAG_NAME names a tag build", builder, source)
    owner, name = (context["repository"] or source_repository()).rsplit("/", 2)[1:]
    for key, expected in (("REPO_FULL_NAME", f"{owner}/{name}"), ("REPO_NAME", name)):
        if key in substitutions and substitutions[key] != expected:
            raise _Refused("wrong_repository", f"substitution {key} is not the repository", builder, source)
    if "PROJECT_ID" in substitutions and substitutions["PROJECT_ID"] != context["project"]:
        raise _Refused("unknown_shape", "substitution PROJECT_ID is another project", builder, source)


def _named_project_is(named: str, context: dict, number) -> bool:
    """Whether a resource name's project is --project. A project number is compared with the PROJECT_NUMBER the statement
    states; with none stated it cannot be compared and passes."""
    if named.isdigit():
        return number is None or named == str(number)
    return named == context["project"]


def _build_id(invocation, context: dict, builder, source, number=None) -> str | None:
    """The build id of an invocation (None when there is none), refused when it names another project or is no build."""
    if invocation is None:
        return None
    match = INVOCATION.fullmatch(invocation) if isinstance(invocation, str) else None
    if match is None or (match[1] is not None and not _named_project_is(match[1], context, number)):
        raise _Refused("unknown_shape", "the invocation id is not a build of this project", builder, source)
    return match[2]


def _image_summary_problem(summary, digest: str, images: tuple[str, ...]) -> str | None:
    """Why the document's image_summary is not this image's (None when it is); only the fields it has are compared."""
    if not isinstance(summary, dict):
        return "the image_summary is not an object"
    expected = {"digest": {digest}, "fully_qualified_digest": {f"{name}@{digest}" for name in images},
                "registry": {name.split("/")[0] for name in images}, "repository": {name.split("/")[2] for name in images}}
    for key, values in expected.items():
        if key in summary and not any(summary[key] == value for value in values):
            return f"the document describes another image (image_summary.{key})"
    return None


def _check_git(named: str, branch: str, built_commit: str, context: dict, builder, source) -> None:
    if (named[:-4] if named.endswith(".git") else named) != (context["repository"] or source_repository()):
        raise _Refused("wrong_repository", "the source names another repository", builder, source)
    if branch != SOURCE_BRANCH:
        raise _Refused("wrong_branch", f"the source is not branch {SOURCE_BRANCH}", builder, source)
    if built_commit != context["commit"]:
        raise _Refused("wrong_commit", "the source is another commit", builder, source)


def _check_archive(uri: str, value: dict, context: dict, builder, source) -> None:
    prefixes = tuple(prefix.format(project=context["project"]) for prefix in PROJECT_ARCHIVE_PREFIXES)
    if not context["allow_unbound"] or not uri.startswith(prefixes):
        raise _Refused("archive_source", "the source is an uploaded archive", builder, source)
    if not value or not all(_digest_bytes(item) for item in value.values()):
        raise _Refused("unknown_shape", "the archive has no readable digest", builder, source)


def _verify_v01(envelope: dict, context: dict) -> dict:
    """One SLSA v0.1 statement (build.intotoStatement). Raises _Refused."""
    statement = _field(envelope, "slsaProvenance")
    builder = _field(statement, "builder", "id")
    materials = _field(statement, "materials")
    if not isinstance(builder, str) or not isinstance(materials, list) or len(materials) != 1:
        raise _Refused("unknown_shape", "v0.1: no builder id, or not one material", builder if isinstance(builder, str) else None)
    uri, value = _field(materials[0], "uri"), _field(materials[0], "digest")
    if not isinstance(uri, str) or not isinstance(value, dict):
        raise _Refused("unknown_shape", "v0.1: the material has no uri or digest", builder)
    if uri.startswith("git+"):
        kind = "git"
    elif uri.startswith(ARCHIVE_SOURCE_PREFIXES):
        kind = "archive"
    else:
        raise _Refused("unknown_shape", "v0.1: the material is neither git nor an archive", builder)
    source = {"kind": kind, "uri": uri, "branch": None, "commit": None}
    if kind == "archive":
        source["digest"] = value
    if builder != CLOUD_BUILD_BUILDER_ID:
        raise _Refused("wrong_builder", "v0.1: the builder is not Cloud Build", builder, source)
    if envelope.get("predicateType") != PREDICATE_V01:
        raise _Refused("unknown_shape", "v0.1: predicateType is not SLSA v0.1", builder, source)
    problem = _subject_problem(envelope.get("subject"), context)
    if problem:
        raise _Refused("unknown_shape", f"v0.1: {problem}", builder, source)
    substitutions = _field(statement, "recipe", "arguments", "substitutions")
    if kind == "archive":
        _check_archive(uri, value, context, builder, source)
        binding = "unbound_owner_exception"
    else:
        branch, built_commit = _field(substitutions, "BRANCH_NAME"), value.get("sha1")
        if not isinstance(branch, str) or not isinstance(built_commit, str):
            raise _Refused("unknown_shape", "v0.1: no branch or no commit", builder, source)
        source.update(branch=branch, commit=built_commit)
        _check_git(uri.removeprefix("git+"), branch, built_commit, context, builder, source)
        binding = "bound"
    if substitutions is not None:
        _check_substitutions(substitutions, context, builder, source)
    _check_trigger_fields(substitutions, _subject_service(envelope), builder, source, required=False)
    build_id = _build_id(_field(statement, "metadata", "buildInvocationId"), context, builder, source)
    return {"binding": binding, "builder": builder, "source": source, "build_id": build_id}


def _verify_v1(statement: dict, context: dict) -> dict:
    """One SLSA v1 statement (build.inTotoSlsaProvenanceV1), in Google's documented shape. Raises _Refused."""
    definition = _field(statement, "predicate", "buildDefinition")
    builder = _field(statement, "predicate", "runDetails", "builder", "id")
    dependencies = _field(definition, "resolvedDependencies")
    if not isinstance(builder, str) or not isinstance(dependencies, list) or not dependencies:
        raise _Refused("unknown_shape", "v1: no builder id or no resolved dependency", builder if isinstance(builder, str) else None)
    # One source (git or archive); every other dependency is a step image pinned to the digest it states.
    sources = []
    for dependency in dependencies:
        uri, value = _field(dependency, "uri"), _field(dependency, "digest")
        if not isinstance(uri, str) or not isinstance(value, dict):
            raise _Refused("unknown_shape", "v1: a resolved dependency has no uri or digest", builder)
        if uri.startswith(("git+", *ARCHIVE_SOURCE_PREFIXES)):
            sources.append((uri, value))
            continue
        name, _, pinned = uri.rpartition("@")
        if not name or not DIGEST_PATTERN.fullmatch(pinned) or not _is_sha256(value.get("sha256"), pinned):
            raise _Refused("unknown_shape", "v1: a resolved dependency is neither the source nor a step image by digest", builder)
    if len(sources) != 1:
        raise _Refused("unknown_shape", f"v1: {len(sources)} sources among the resolved dependencies, not one", builder)
    uri, value = sources[0]
    source = {"kind": "git" if uri.startswith("git+") else "archive", "uri": uri, "branch": None, "commit": None}
    if source["kind"] == "archive":
        source["digest"] = value
    if builder != CLOUD_BUILD_BUILDER_ID_V1:
        raise _Refused("wrong_builder", "v1: the builder is not Cloud Build", builder, source)
    if (statement.get("_type"), statement.get("predicateType"), definition.get("buildType")) != (STATEMENT_V1, PREDICATE_V1, BUILD_TYPE_V1):
        raise _Refused("unknown_shape", "v1: the statement, predicate or build type is not the documented one", builder, source)
    problem = _subject_problem(statement.get("subject"), context)
    if problem:
        raise _Refused("unknown_shape", f"v1: {problem}", builder, source)
    configuration = _field(definition, "externalParameters", "buildConfigSource")
    system = _field(definition, "internalParameters", "systemSubstitutions")
    if source["kind"] == "archive":
        _check_archive(uri, value, context, builder, source)
        if configuration is not None:
            raise _Refused("unknown_shape", "v1: an archive source with a build configuration from a repository", builder, source)
        binding = "unbound_owner_exception"
        declared = _field(definition, "externalParameters", "substitutions")
    else:
        named, separator, branch = uri.removeprefix("git+").rpartition("@refs/heads/")
        built_commit, system_branch = value.get("gitCommit"), _field(system, "BRANCH_NAME")
        declared = _field(definition, "externalParameters", "substitutions")
        if separator:
            # Google's documented example: the branch in the dependency URI and a repository configuration source.
            config_repository, config_ref = _field(configuration, "repository"), _field(configuration, "ref")
            if (set(value) != {"gitCommit"}
                    or not all(isinstance(item, str) for item in (built_commit, system_branch, config_repository, config_ref))
                    or not config_repository.startswith("git+")):
                raise _Refused("unknown_shape", "v1: the git source, its configuration source or its branch is not as documented", builder, source)
            repositories = (named, config_repository.removeprefix("git+"))
        else:
            # A repository-connected trigger build (P2-12-D-37), as its first real document states it (build 352c86e2,
            # DI-170): no ref in the dependency URI and no configuration source (the trigger reads its build
            # configuration from the commit it builds), the branch and commit in the system substitutions beside the
            # trigger's configuration path and its trigger, and the trigger's declared substitution unexpanded.
            named, config_ref = uri.removeprefix("git+"), None
            if (configuration is not None or set(value) != {"gitCommit"} or not isinstance(built_commit, str)
                    or not isinstance(system_branch, str) or _field(system, "COMMIT_SHA") != built_commit
                    or _field(definition, "internalParameters", "triggerUri") is None
                    or declared != TRIGGER_DECLARED_SUBSTITUTIONS):
                raise _Refused("unknown_shape", "v1: a trigger build's source, branch, configuration path or declared substitutions "
                               "are not as its trigger states them", builder, source)
            branch, repositories, declared = system_branch, (named,), None
        source.update(branch=branch, commit=built_commit)
        _check_trigger_fields(system, _subject_service(statement), builder, source, required=not separator)
        for repository in repositories:
            _check_git(repository, branch, built_commit, context, builder, source)
        if separator and config_ref != f"refs/heads/{SOURCE_BRANCH}":
            raise _Refused("wrong_branch", "v1: the build configuration is from another ref", builder, source)
        binding = "bound"
    for substitutions in (system, declared):
        if substitutions is not None:
            _check_substitutions(substitutions, context, builder, source)
    number = _field(system, "PROJECT_NUMBER")
    trigger = _field(definition, "internalParameters", "triggerUri")
    if trigger is not None:
        match = TRIGGER.fullmatch(trigger) if isinstance(trigger, str) else None
        if match is None or not _named_project_is(match[1], context, number):
            raise _Refused("unknown_shape", "v1: the trigger is not one of this project", builder, source)
    build_id = _build_id(_field(statement, "predicate", "runDetails", "metadata", "invocationId"), context, builder, source, number)
    stated = _field(system, "BUILD_ID")
    if None not in (build_id, stated) and stated != build_id:
        raise _Refused("unknown_shape", "v1: the build id differs inside the statement", builder, source)
    return {"binding": binding, "builder": builder, "source": source, "build_id": build_id}


def _contradiction(first: dict, second: dict) -> str | None:
    """Why two verified statements do not describe one build of one source (None when they do)."""
    if not isinstance(first["build_id"], str) or not first["build_id"] or first["build_id"] != second["build_id"]:
        return "the two statements do not name one build"
    left, right = first["source"], second["source"]
    if any(left[key] != right[key] for key in ("kind", "branch", "commit")):
        return "the two statements name different sources"
    if left["kind"] == "archive":
        if len({source["uri"].replace("https://storage.googleapis.com/", "gs://", 1) for source in (left, right)}) != 1:
            return "the two statements name different archives"
        shared = set(left["digest"]) & set(right["digest"])
        if not shared or any(_digest_bytes(left["digest"][key]) != _digest_bytes(right["digest"][key]) for key in shared):
            return "the two statements' archive digests do not agree"
    return None


def _verify(document: dict | None, commit: str, allow_unbound: bool, repository: str | None, project: str,
            digest: str | None, image: str | None) -> tuple[dict, str | None]:
    """(verdict, why it was refused or None)."""

    def refused(reason: str, detail: str, builder=None, source=None) -> tuple[dict, str]:
        return {"verification": "refused", "refusal_reason": reason, "binding": None, "builder": builder, "source": source}, detail

    entries = _field(document, "provenance_summary", "provenance")
    if not entries:
        return refused("missing_provenance", "no provenance entry")
    if not isinstance(entries, list):
        return refused("unknown_shape", "the provenance is not a list")
    if not isinstance(digest, str) or not DIGEST_PATTERN.fullmatch(digest):
        return refused("unknown_shape", "no image digest to compare the subjects with")
    # The image asked for, or (none given) either service in this project's registry.
    images = (image,) if image else tuple(f"{REGISTRY.format(project=project)}/{service}" for service in SERVICES)
    problem = _image_summary_problem(document["image_summary"], digest, images) if "image_summary" in document else None
    if problem:
        return refused("unknown_shape", problem)
    context = {"commit": commit, "allow_unbound": allow_unbound, "repository": repository, "project": project,
               "digest": digest, "images": images}
    found: dict[str, dict] = {}
    refusals: list[_Refused] = []
    for entry in entries:
        build = _field(entry, "build")
        formats = [key for key in STATEMENT_KEYS if _field(build, key) is not None]
        if len(formats) != 1 or formats[0] in found or not isinstance(build[formats[0]], dict):
            return refused("unknown_shape", "an entry is of no documented format, of two, or repeats one")
        if entry.get("kind", "BUILD") != "BUILD" or entry.get("resourceUri") not in (None, *(f"https://{name}@{digest}" for name in images)):
            return refused("unknown_shape", "an entry is not the build record of this image digest")
        try:
            found[formats[0]] = (_verify_v01 if formats[0] == "intotoStatement" else _verify_v1)(build[formats[0]], context)
        except _Refused as refusal:
            found[formats[0]] = {}
            refusals.append(refusal)
    if refusals:
        # archive_source is the one reason an owner exception can lift, so any other reason is the one reported.
        first = next((refusal for refusal in refusals if refusal.reason != "archive_source"), refusals[0])
        return refused(first.reason, first.detail, first.builder, first.source)
    chosen = found.get("inTotoSlsaProvenanceV1") or found["intotoStatement"]
    problem = _contradiction(*found.values()) if len(found) == 2 else None
    if problem:
        return refused("unknown_shape", problem, chosen["builder"], chosen["source"])
    return {"verification": "fields_verified", "refusal_reason": None, "binding": chosen["binding"],
            "builder": chosen["builder"], "source": chosen["source"]}, None


def verify_provenance(document: dict | None, commit: str, allow_unbound: bool, repository: str | None = None,
                      project: str = DEFAULT_PROJECT, *, digest: str | None = None, image: str | None = None) -> dict:
    """Pure: the verdict on one provenance document. Keys: verification (fields_verified or refused), refusal_reason (one of
    REFUSAL_REASONS, or None), binding (bound, unbound_owner_exception, or None when refused), builder, source (the SLSA v1
    statement's when there is one). Every statement present must verify on its own, and two must agree. `digest` is the image
    digest every subject must be: without one nothing verifies. `image` is the image the subjects must name (without one:
    either service in `project`'s registry). allow_unbound admits only an archive source in `project`'s Cloud Build source
    bucket with a material digest (the source then names it); it never overrides any other refusal. Without `repository` the
    runbook is read here."""
    return _verify(document, commit, allow_unbound, repository, project, digest, image)[0]


def refusal_detail(digest: str, commit: str, document: dict | None, owner_exception: str | None, repository: str | None = None,
                   project: str = DEFAULT_PROJECT, image: str | None = None) -> str | None:
    """Why provenance_result refuses, in words (None when it does not): printed, never part of the result contract."""
    return _verify(document, commit, owner_exception is not None, repository, project, digest, image)[1]


def provenance_result(digest: str, commit: str, document: dict | None, owner_exception: str | None,
                      repository: str | None = None, project: str = DEFAULT_PROJECT, image: str | None = None) -> dict:
    """The result JSON (the contract deployment_record.py --provenance-result and Phase 12 read)."""
    verdict = verify_provenance(document, commit, allow_unbound=owner_exception is not None, repository=repository, project=project,
                                digest=digest, image=image)
    return {
        "digest": digest,
        "commit": commit,
        **verdict,
        "owner_exception": owner_exception if verdict["binding"] == "unbound_owner_exception" else None,
        "signature": SIGNATURE_NOT_VERIFIED,
    }


def selection_arguments(project: str, region: str) -> str:
    """The selected project and region as printed arguments with a leading space (empty for the defaults)."""
    return "" if (project, region) == (DEFAULT_PROJECT, DEFAULT_REGION) else f" --project {project} --region {region}"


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
    parser.add_argument("--service", required=True, choices=SERVICES)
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
    document = read_provenance(image, digest, args.project)
    result = provenance_result(digest, args.commit, document, args.owner_exception, repository, args.project, image)
    print("provenance result:", json.dumps(result, sort_keys=True))
    if args.provenance_out is not None:
        args.provenance_out.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    saved = args.provenance_out.as_posix() if args.provenance_out is not None else "<the provenance result above, saved to a file>"
    selected = selection_arguments(args.project, args.region)
    if result["verification"] != "fields_verified":
        print(f"refused: provenance ({result['refusal_reason']}) for {image}@{digest}; no deploy command was built.", file=sys.stderr)
        print("why:", refusal_detail(digest, args.commit, document, args.owner_exception, repository, args.project, image), file=sys.stderr)
        print("Record the refusal before any retry: python scripts/deployment_record.py --commit <serving commit> "
              f"--provenance-result {saved}{selected} --write deploy/records", file=sys.stderr)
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
    print(f"5. record: python scripts/deployment_record.py --commit {args.commit} --backup-id <backup id>{selected} --write deploy/records")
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
