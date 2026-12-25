"""Machine-generated deployment record (plan task 1.9, AC-1-7).

AC-1-7: "A committed deployment record names digest and commit; /health returns that commit." For each
Cloud Run service this reads which revisions serve traffic and their image digests (read-only `gcloud`
describes) and the public /health and /ready, then checks that:
  - traffic is pinned to named revisions (no "latest revision" routing);
  - every serving revision's image digest is recorded;
  - /health reports the expected commit;
  - /ready can be read and reports status "ready", and its commit, where it reports one, is the expected commit;
  - a backup id was supplied (FREEZE.md: "A backup id taken immediately before").
It writes the record (JSON) either way, lists any failure, and exits 1 if a check fails; a service whose traffic cannot be
read (gcloud fails, or its output is not the expected shape) is a failed check of an otherwise written record. A passing record is committed by pull request
(infra/cloudrun/deployment.md). Each record is a new file, never an overwrite: its name is the recorded UTC second, then
_<microseconds>_<sequence> (two records of one second keep their order); the earlier names, the second alone, stay readable
and sort before it.

Record version 2 (Phase 11 design E17f, the slice 11-A half; design C3: Phase 12 reads record_version). Each service
entry keeps its /ready versions: the fields READY_VERSION_KEYS names that the response carries (the API's commit,
Cloud Run revision, corpus_version and configuration package version and sha256, governance and the served and approved
asset counts; the frontend's status and api_status, and its commit from DI-421, compared as the API's is). The record
names the operator-supplied --backup-id: no gcloud read
is added for it. A record without record_version is version 1 (every record before slice 11-A).

Record version 3 (Phase 11 design E17f, the slice 11-E half; E25) adds only provenance, binding state, SBOM digest and
verification result (M 5.8), from files the operator passes; it adds no gcloud read:
  - --provenance-result <path> (repeatable): the JSON object scripts/deploy_by_digest.py prints and writes with
    --provenance-out. A result whose digest a service serves is copied into that service's entry (provenance, verification,
    binding, owner_exception, signature); binding unbound_owner_exception is written with the note "commit binding
    unverified", an owner-approved exception, never a pass. Every refused result is a deploy attempt and its
    outcome, so it goes into the top-level attempts list (E25) whatever the traffic snapshot shows: a retry of the digest
    that already serves, and a run whose traffic could not be read, included. It is recorded with --commit equal
    to the commit the services serve, never the refused commit. A verified result whose digest no service serves is the
    operator's wrong file, never an attempt: when what every service serves is known, the run stops with a usage error
    (exit 2) and writes nothing (the pure add_supply_chain records it as a failed check); when it is not (traffic unread, or
    a serving revision without a digest), nothing shows the file is wrong, so it is a failed check of a written record. A record whose every result is refused is kind
    "refused_attempt", a digest that serves included; any other record is kind "deployment" (a record without kind reads as "deployment").
  - --sbom-digest <service>=sha256:<64 hex> (repeatable) and --sbom-ci-run <run id>: the SBOM digests check_sbom.py prints
    in CI ("sbom-sha256 ..."), copied by the operator; the record reads no CI output itself.
  It adds the checks: every serving digest has a recorded provenance result naming the record's commit, that result was
  not refused, and every service has an SBOM digest. "ok" says the record's checks hold; it never means that provenance
  signatures verify (they are not verified while OD-3 is open). A record of an earlier version has none of these fields;
  a reader reads them as "not recorded", never as a failure (scripts/rollback_by_digest.py).

Record version 4 (PD-265). Without stage input the version-3 fields, checks and exit codes are unchanged.
The optional stage belongs to one service and carries both release identities, even at zero traffic.
Exit 0 for valid evidence, 1 for a failed check and 2 for invalid arguments.
An invalid stage file is a usage error. Only complete stage records may be published. A supported hold or rollback is a successful observation.
Unlike the records above, a stage record is named by its UTC second alone, and a refused stage is printed and never written.

Run: python scripts/deployment_record.py --commit <40-char commit> --backup-id <id> --provenance-result <path>
         --sbom-digest <service>=sha256:<hex> --sbom-ci-run <run id> [--write deploy/records]
"""

from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request

DEFAULT_PROJECT = "naylinnaung"
DEFAULT_REGION = "us-central1"
DEFAULT_SERVICES = ("qcai-api=https://api.qantumlearn.academy", "qcai-frontend=https://qantumlearn.academy")
COMMIT_PATTERN = re.compile(r"[0-9a-f]{40}")
DIGEST_PATTERN = re.compile(r".+@sha256:[0-9a-f]{64}")
RECORD_VERSION = 4
STAGE_PACKAGE_PATH = Path(__file__).resolve().parents[1] / "apps/api/app/config_package/v11.json"
# The /ready fields a record keeps: versions and the AC-11-5 counts, never a URL, a count of learners or a ledger head.
READY_VERSION_KEYS = (
    "status", "commit", "revision", "corpus_version", "config_package_version", "config_package_sha256",
    "governance_enforced", "source_assets", "source_assets_approved", "asset_source", "api_status",
)
# A Cloud SQL backup id as the operator copies it from the backup listing (INFERRED: numeric today); never a URL.
BACKUP_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_TIMEOUT_SECONDS = 20
TRAFFIC_UNREAD = "traffic could not be read"  # how the problem of an unread service starts (traffic_known reads it)
# The provenance result contract (scripts/deploy_by_digest.py provenance_result; Phase 12 reads it). The enumerations
# equal the deploy script's (a test pins them equal); a file that does not match is refused, never guessed.
PROVENANCE_RESULT_KEYS = frozenset(
    {"digest", "commit", "verification", "refusal_reason", "binding", "owner_exception", "signature", "builder", "source"}
)
VERIFICATIONS = ("fields_verified", "refused")
BINDINGS = ("bound", "unbound_owner_exception")
REFUSAL_REASONS = (
    "missing_provenance", "unknown_shape", "wrong_builder", "wrong_repository", "wrong_branch", "wrong_commit", "archive_source",
)
SIGNATURE_NOT_VERIFIED = "not_verified_od3"
# The owner-exception reference deploy_by_digest.py accepts (a test pins it equal): a record id, never a path, prose or an
# address, because the record copies it verbatim into a committed file.
OWNER_EXCEPTION_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._#-]{0,79}")
BINDING_UNVERIFIED_NOTE = "commit binding unverified"
RECORD_KINDS = ("deployment", "refused_attempt")
RESULT_DIGEST_PATTERN = re.compile(r"sha256:[0-9a-f]{64}")
SBOM_DIGEST_PATTERN = re.compile(r"sha256:[0-9a-f]{64}")
CI_RUN_PATTERN = re.compile(r"[1-9][0-9]{0,19}")


def gcloud_json(arguments: list[str]) -> dict:
    # Resolved to a full path: on Windows gcloud is a .cmd file, which a bare name does not find.
    completed = subprocess.run(
        [shutil.which("gcloud") or "gcloud", *arguments], capture_output=True, text=True, timeout=120, check=True
    )
    return json.loads(completed.stdout)


def describe_service(service: str, project: str, region: str) -> dict:
    return gcloud_json(
        ["run", "services", "describe", service, "--project", project, "--region", region,
         "--format=json(metadata.name,status.url,status.traffic)"]
    )


def describe_revision(revision: str, project: str, region: str) -> dict:
    return gcloud_json(
        ["run", "revisions", "describe", revision, "--project", project, "--region", region,
         "--format=json(metadata.name,metadata.creationTimestamp,status.imageDigest)"]
    )


def fetch_health(base_url: str) -> dict:
    request = urllib.request.Request(base_url.rstrip("/") + "/health", headers={"Accept": "application/json", "Cache-Control": "no-cache"})
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as response:
            body = json.loads(response.read().decode("utf-8"))
        return body if isinstance(body, dict) else {"error": "the /health response is not a JSON object"}
    except Exception as error:  # Reported in the record; a missing commit fails the check.
        return {"error": f"{type(error).__name__}: {error}"}


def fetch_ready(base_url: str) -> dict:
    """The public /ready body, also when it answers 503 (status "degraded" or "building"); {"error": ...} otherwise."""
    request = urllib.request.Request(base_url.rstrip("/") + "/ready", headers={"Accept": "application/json", "Cache-Control": "no-cache"})
    try:
        try:
            with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as response:
                body = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            body = json.loads(error.read().decode("utf-8"))
        if not isinstance(body, dict):
            return {"error": "the /ready response is not a JSON object"}
        return body
    except Exception as error:  # Reported in the record; an unreadable /ready fails the check.
        return {"error": f"{type(error).__name__}: {error}"}


def ready_versions(ready: dict) -> dict:
    """The /ready fields a record keeps (READY_VERSION_KEYS), or the read error."""
    if ready.get("error"):
        return {"error": ready["error"]}
    return {key: ready[key] for key in READY_VERSION_KEYS if key in ready}


def service_entry(
    name: str, public_url: str | None, service: dict, revisions: dict[str, dict], health: dict, commit: str, ready: dict | None = None
) -> dict:
    """The record for one service, from `describe_service`, `describe_revision` per serving revision, /health and /ready."""
    traffic = []
    for route in service.get("status", {}).get("traffic", []):
        revision_name = route.get("revisionName")
        revision = revisions.get(revision_name, {})
        traffic.append(
            {
                "revision": revision_name,
                "percent": int(route.get("percent") or 0),
                "latest_revision": bool(route.get("latestRevision")),
                "tag": route.get("tag"),
                "image_digest": revision.get("status", {}).get("imageDigest"),
                "created_utc": revision.get("metadata", {}).get("creationTimestamp"),
            }
        )
    serving = [route for route in traffic if route["percent"] > 0]
    problems = []
    if not serving:
        problems.append("no revision serves traffic")
    if any(route["latest_revision"] for route in serving):
        problems.append("traffic follows the latest revision instead of a named one")
    for route in serving:
        if not route["image_digest"] or not DIGEST_PATTERN.fullmatch(route["image_digest"]):
            problems.append(f"no image digest recorded for {route['revision']}")
    reported = health.get("commit")
    if health.get("error"):
        problems.append(f"/health could not be read ({health['error']})")
    elif reported != commit:
        problems.append(f"/health reports commit {reported!r}, expected {commit}")
    versions = ready_versions(ready if ready is not None else {"error": "not read"})
    if versions.get("error"):
        problems.append(f"/ready could not be read ({versions['error']})")
    else:
        if versions.get("status") != "ready":
            problems.append(f"/ready reports status {versions.get('status')!r}, expected 'ready'")
        if "commit" in versions and versions["commit"] != commit:
            problems.append(f"/ready reports commit {versions['commit']!r}, expected {commit}")
    return {
        "service": name,
        "public_url": public_url,
        "run_url": service.get("status", {}).get("url"),
        "traffic": traffic,
        "health": health,
        "ready": versions,
        "problems": problems,
    }


class _UnexpectedOutput(ValueError):
    """gcloud answered, but not with the shape the record reads."""


def _checked_routes(service: object) -> list[dict]:
    """The traffic routes of a `describe_service` output; _UnexpectedOutput unless every field the record reads is as
    expected (an absent status or traffic says nothing about what serves, so it is not)."""
    status = service.get("status") if isinstance(service, dict) else None
    routes = status.get("traffic") if isinstance(status, dict) else None
    if not isinstance(routes, list):
        raise _UnexpectedOutput
    for route in routes:
        if not isinstance(route, dict) or not isinstance(route.get("revisionName"), str | None):
            raise _UnexpectedOutput
        percent = route.get("percent")
        if percent is not None and (type(percent) is not int or not 0 <= percent <= 100):
            raise _UnexpectedOutput
    return routes


def _checked_revision(revision: object) -> dict:
    """A `describe_revision` output; _UnexpectedOutput unless its objects are objects and its digest a string (or absent)."""
    if not isinstance(revision, dict) or not all(isinstance(revision.get(key, {}), dict) for key in ("metadata", "status")):
        raise _UnexpectedOutput
    if not isinstance(revision.get("status", {}).get("imageDigest"), str | None):
        raise _UnexpectedOutput
    return revision


def traffic_known(entry: dict) -> bool:
    """Whether a service entry says which digests serve: its traffic was read, and each serving revision has a digest."""
    return not any(problem.startswith(TRAFFIC_UNREAD) for problem in entry["problems"]) and all(
        route["image_digest"] and DIGEST_PATTERN.fullmatch(route["image_digest"]) for route in entry["traffic"] if route["percent"] > 0)


def build_record(
    commit: str, project: str, region: str, services: list[tuple[str, str | None]], now: datetime, backup_id: str | None = None,
    *, stage_read: bool = False,
) -> dict:
    entries = []
    for name, public_url in services:
        unread = None
        try:
            service = describe_service(name, project, region)
            routes = _checked_routes(service)
            if stage_read:
                _require(service.get("metadata", {}).get("name") == name, "unexpected service description")
                _require(all(_revision(route.get("revisionName"), name) and route.get("latestRevision", False) is False
                             for route in routes), "unnamed or floating route")
            revisions = {}
            for route in routes:
                revision = route.get("revisionName")
                if revision and route.get("percent") and (not stage_read or revision not in revisions):
                    detail = _checked_revision(describe_revision(revision, project, region))
                    if stage_read:
                        _require(detail.get("metadata", {}).get("name") == revision, "revision description mismatch")
                    revisions[revision] = detail
        except StageRefused:
            raise  # retain the fixed diagnostic for a contradictory observation
        except (subprocess.SubprocessError, OSError, ValueError) as error:
            if stage_read:
                raise StageRefused("service or revision observation failed") from None
            # A refused attempt is recorded even when the traffic cannot be read; the failed read is a failed check.
            reason = "unexpected describe output" if isinstance(error, _UnexpectedOutput) else type(error).__name__
            service, revisions, unread = {}, {}, f"{TRAFFIC_UNREAD} ({reason})"
        if public_url is None:
            discovered = service.get("status", {}).get("url")
            if isinstance(discovered, str) and discovered.startswith("https://"):
                public_url = discovered
        if public_url:
            health, ready = fetch_health(public_url), fetch_ready(public_url)
        else:
            health = ready = {"error": "the selected service has no HTTPS URL"}
        entry = service_entry(name, public_url, service, revisions, health, commit, ready)
        if unread:
            entry["problems"].insert(0, unread)
        entries.append(entry)
    problems = [] if backup_id else ["no backup id recorded (--backup-id: the backup taken immediately before, FREEZE.md)"]
    return {
        "record_version": RECORD_VERSION,
        "recorded_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "commit": commit,
        "project": project,
        "region": region,
        "backup_id": backup_id,
        "services": entries,
        "problems": problems,
        "ok": not problems and all(not entry["problems"] for entry in entries),
    }


def provenance_result_problems(result: object) -> list[str]:
    """Why a provenance result does not match the contract (empty when it does). Pure."""
    if not isinstance(result, dict):
        return ["not a JSON object"]
    if set(result) != PROVENANCE_RESULT_KEYS:
        return [f"keys {sorted(set(result) ^ PROVENANCE_RESULT_KEYS)} differ from the provenance result contract"]
    problems = []
    if not isinstance(result["digest"], str) or not RESULT_DIGEST_PATTERN.fullmatch(result["digest"]):
        problems.append("digest is not sha256:<64 hex>")
    if not isinstance(result["commit"], str) or not COMMIT_PATTERN.fullmatch(result["commit"]):
        problems.append("commit is not a full 40-character commit")
    if result["signature"] != SIGNATURE_NOT_VERIFIED:
        problems.append(f"signature is not {SIGNATURE_NOT_VERIFIED!r} (signatures are not verified while OD-3 is open)")
    if result["verification"] == "refused":
        if result["refusal_reason"] not in REFUSAL_REASONS:
            problems.append("a refused result names no known refusal_reason")
        if result["binding"] is not None or result["owner_exception"] is not None:
            problems.append("a refused result has no binding and no owner_exception")
    elif result["verification"] == "fields_verified":
        if result["refusal_reason"] is not None:
            problems.append("a verified result has no refusal_reason")
        if result["binding"] not in BINDINGS:
            problems.append("a verified result names no known binding")
        exception = result["owner_exception"]
        if result["binding"] == "unbound_owner_exception":
            if not isinstance(exception, str) or not OWNER_EXCEPTION_PATTERN.fullmatch(exception):
                problems.append("binding unbound_owner_exception needs an owner_exception reference matching the pattern")
        elif exception is not None:
            problems.append("an owner_exception goes with binding unbound_owner_exception, and only with it")
    else:
        problems.append("verification is neither fields_verified nor refused")
    if result["builder"] is not None and not isinstance(result["builder"], str):
        problems.append("builder is not a string")
    if result["source"] is not None and not isinstance(result["source"], dict):
        problems.append("source is not an object")
    return problems


def serving_digests(entry: dict) -> list[str]:
    """The distinct sha256 digests of a service entry's serving revisions (a route without a digest is already a problem)."""
    return sorted({
        route["image_digest"].rpartition("@")[2] for route in entry["traffic"]
        if route["percent"] > 0 and route["image_digest"] and DIGEST_PATTERN.fullmatch(route["image_digest"])
    })


def add_supply_chain(record: dict, results: list[dict], sbom_digests: dict[str, str], sbom_ci_run: str | None) -> dict:
    """Slice 11-E's fields and checks (record versions 3 and 4 without a stage), from the operator's files only: no read of any kind. Pure."""
    by_digest = {result["digest"]: result for result in results}
    served: set[str] = set()
    for entry in record["services"]:
        digests = serving_digests(entry)
        served.update(digests)
        result = by_digest.get(digests[0]) if len(digests) == 1 else None
        if len(digests) > 1:
            entry["problems"].append(f"provenance not recorded: {len(digests)} digests serve traffic (a record states one per service)")
        for route in entry["traffic"]:
            digest = (route["image_digest"] or "").rpartition("@")[2]
            if route["percent"] > 0 and digest in digests and digest not in by_digest:
                entry["problems"].append(f"provenance not recorded for {route['revision']}")
        if result is not None and result["verification"] == "refused":
            entry["problems"].append(f"provenance refused ({result['refusal_reason']})")
        elif result is not None and result["commit"] != record["commit"]:
            entry["problems"].append(f"provenance result names commit {result['commit']}, expected {record['commit']}")
        unbound = result is not None and result["binding"] == "unbound_owner_exception"
        entry.update(
            provenance=result,
            verification=result["verification"] if result else None,
            binding=result["binding"] if result else None,
            binding_note=BINDING_UNVERIFIED_NOTE if unbound else None,
            owner_exception=result["owner_exception"] if result else None,
            signature=result["signature"] if result else None,
            sbom_digest=sbom_digests.get(entry["service"]),
        )
        if entry["sbom_digest"] is None:
            entry["problems"].append("sbom digest not recorded")
    # Every refused result is an attempted deploy and its outcome, whatever serves now; a verified result is one only when
    # no service serves its digest (the operator's wrong file, a failed check below). When what a service serves is not
    # known, nothing shows that: the result is a failed check only.
    unknown = [entry["service"] for entry in record["services"] if not traffic_known(entry)]
    attempts = []
    for result in results:
        if result["verification"] == "refused":
            attempts.append(result)
        elif result["digest"] not in served:
            if unknown:
                record["problems"].append(f"provenance result for {result['digest']} is {result['verification']}, but what "
                                          f"{', '.join(unknown)} serves is not known, so nothing shows that its digest serves")
                continue
            attempts.append(result)
            record["problems"].append(f"provenance result for {result['digest']} is {result['verification']}, but no recorded "
                                      "service serves that digest (only a refused result records an attempt)")
    # A refused deploy moved nothing: a record of refusals only. A verified result for a digest nothing serves is never a
    # reason to read a release as a refusal.
    refusals_only = bool(results) and all(result["verification"] == "refused" for result in results)
    record.update(
        kind="refused_attempt" if refusals_only else "deployment",
        attempts=attempts,
        sbom_ci_run=sbom_ci_run,
    )
    record["ok"] = not record["problems"] and all(not entry["problems"] for entry in record["services"])
    return record


def write_record(directory: Path, text: str, recorded_utc: str, microsecond: int = 0) -> Path:
    """Publish a completed record under a new name. Readers see whole records and concurrent writers never overwrite.
    Names sort in recorded order (rollback_by_digest.load_records), after the one-per-second names of earlier records."""
    directory.mkdir(parents=True, exist_ok=True)
    stamp = f"{recorded_utc.replace(':', '')}_{microsecond:06d}"
    pending = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, suffix=".tmp", delete=False)
    try:
        with pending:
            pending.write(text + "\n")
            pending.flush()
            os.fsync(pending.fileno())
        for sequence in range(10_000):
            path = directory / f"{stamp}_{sequence:04d}.json"
            try:
                os.link(pending.name, path)  # Publish the complete file only if the name is free.
            except FileExistsError:
                continue
            return path
        raise FileExistsError(f"{directory}: 10000 records named {stamp}")
    finally:
        Path(pending.name).unlink(missing_ok=True)


# PD-265. This pure section also runs in the standalone recorder, which cannot import the application.
# test_phase12_stage_records pins the two copies, including the decision order.
STAGE_PERCENT = {"shadow": 0, "internal": 0, "opt-in-cohort": 0, "canary": 10, "production": 100}
MINIMUM_SOAK = timedelta(hours=24)
SAMPLE_DEADLINE = timedelta(days=7)
MINIMUM_ANSWER_REQUESTS = 200
SIDES = ("candidate", "incumbent")
STAGE_KEYS = frozenset({
    "service", "name", "environment", "outcome", "reason", "comparison_package", *SIDES,
    "window", "slis", "answer_requests", "timely_answer_requests", "stop_basis",
})
SIDE_KEYS = frozenset({"revision", "commit", "digest", "percent", "provenance", "health", "ready"})
EXTERNAL_STOPS = ("stop_the_line", "cusum_alarm", "smoke_failed")
ROLLBACK_ORDER = ("stop_the_line", "eg_sli_miss", "ot_sli_miss", "sample_deadline")
HOLD_ORDER = ("shared_ot_miss", "hold_sli_miss", "evidence_missing")
STAGE_HOSTS = {"qcai-api": "https://api.qantumlearn.academy", "qcai-frontend": "https://qantumlearn.academy"}
# The website writes no request lines of its own. Its canary is judged from the platform's request log (PD-268).
WEBSITE = "qcai-frontend"
WEBSITE_SLIS = ("frontend-ready-availability", "privacy-incidents")
WEBSITE_REQUESTS = "website-request-success"


class StageRefused(ValueError):
    """Messages are fixed strings. Never echo a path, evidence value or JSON key."""


def _require(ok, problem):
    if not ok:
        raise StageRefused(problem)


def _fields(obj, keys):
    _require(isinstance(obj, dict) and set(obj) == set(keys), "missing or unexpected record field")


def _matches(value, pattern):
    return isinstance(value, str) and re.fullmatch(pattern, value, re.ASCII) is not None


def _count(value):
    return type(value) is int and 0 <= value < 2**63


def _stamp(text):
    _require(_matches(text, r"[0-9]{4}-[0-9]{2}-[0-9]{2}T(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]Z"),
             "expected a UTC second")
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        raise StageRefused("invalid observation date") from None


def _gap(code):
    return {"not_measured": code}


def _revision(name, service):
    return _matches(name, service + r"-[a-z0-9](?:[a-z0-9-]*[a-z0-9])?") and len(name) <= 63


def _validate_proof(side, repository):
    proof = side["provenance"]
    _fields(proof, {"commit", "digest", "verification", "refusal_reason", "signature", "binding",
                    "owner_exception", "builder", "source"})
    _require(proof["verification"] == "fields_verified" and proof["binding"] == "bound"
             and proof["refusal_reason"] is None and proof["owner_exception"] is None
             and proof["signature"] == "not_verified_od3", "stage provenance requires verified binding")
    _require(proof["commit"] == side["commit"] and proof["digest"] == side["digest"],
             "provenance differs from the named release")
    _require(proof["builder"] in ("https://cloudbuild.googleapis.com/GoogleHostedWorker",
                                  "https://cloudbuild.googleapis.com/GoogleHostedWorker@v0.3"),
             "unrecognized build service")
    source = proof["source"]
    _fields(source, {"kind", "branch", "uri", "commit"})
    _require(_matches(repository, r"https://github\.com/[A-Za-z0-9-]{1,39}/qcai-studio")
             and source["kind"] == "git" and source["branch"] == "main" and source["commit"] == side["commit"]
             and isinstance(source["uri"], str) and source["uri"] in {f"git+{repository}{suffix}" for suffix in ("", ".git", "@refs/heads/main",
                                                                               ".git@refs/heads/main")},
             "stage source is not the trusted repository and commit")


def _validate_side(side, service, repository, *, may_be_missing, package_sha):
    _fields(side, SIDE_KEYS)
    _require(_revision(side["revision"], service) and _matches(side["commit"], r"[0-9a-f]{40}")
             and _matches(side["digest"], r"sha256:[0-9a-f]{64}"), "invalid stage identity")
    _require(_count(side["percent"]) and side["percent"] <= 100, "invalid traffic percentage")
    _validate_proof(side, repository)
    health, ready = side["health"], side["ready"]
    api = service == "qcai-api"
    absent = _gap("not_reported_by_service")

    def missing(value):
        return may_be_missing and value == absent

    if not (may_be_missing and health == _gap("unreachable")):
        keys = {"status", "commit"}
        if api:
            keys.add("tutor_submission_keys")
            if isinstance(health, dict) and "claude_tutor" in health:
                keys.add("claude_tutor")
                _require(health["claude_tutor"] == "grounded", "invalid tutor observation")
        _fields(health, keys)
        _require(health["status"] == "ok" and (missing(health["commit"]) or health["commit"] == side["commit"]),
                 "release health differs")
        if api:
            mode = health["tutor_submission_keys"]
            _require(missing(mode) or mode in ("uuidv7", "replay-only"), "unknown paid-submission mode")
    if may_be_missing and ready == _gap("unreachable"):
        return
    _fields(ready, {"status", "revision", "commit", "config_package_sha256", "corpus_version"} |
            ({"asset_source", "governance_enforced", "source_assets", "source_assets_approved", "config_package_version"}
             if api else {"api_status"}))
    statuses = ("ready", "degraded", "building") if api else ("ready", "degraded")
    _require((ready["status"] in statuses if may_be_missing else ready["status"] == "ready")
             and (missing(ready["revision"]) or ready["revision"] == side["revision"])
             and (missing(ready["commit"]) or ready["commit"] == side["commit"]), "release readiness differs")
    if api:
        _require((missing(ready["asset_source"]) or ready["asset_source"] in ("mount", "checkout"))
                 and (missing(ready["governance_enforced"]) or type(ready["governance_enforced"]) is bool)
                 and all(missing(ready[k]) or _count(ready[k]) for k in ("source_assets", "source_assets_approved")),
                 "invalid asset measurements")
        if package_sha is not None and not may_be_missing:
            _require(ready["governance_enforced"] is True and ready["source_assets"] == ready["source_assets_approved"],
                     "unverified candidate assets")
        version, digest = ready["config_package_version"], ready["config_package_sha256"]
        _require((missing(ready["corpus_version"]) or _matches(ready["corpus_version"], r"corpus-[0-9a-f]{16}"))
                 and (missing(version) or _matches(version, r"[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}"))
                 and (missing(digest) or (_matches(digest, r"[0-9a-f]{64}") and
                      (package_sha is None or digest == package_sha))), "invalid package or corpus evidence")
    else:
        _require((ready["api_status"] == "ready" or (may_be_missing and (missing(ready["api_status"])
                  or ready["api_status"] in ("degraded", "building", "unavailable"))))
                 and ready["config_package_sha256"] == ready["corpus_version"] == absent,
                 "frontend readiness or missing-version marker invalid")


LOG_STOP_TRIGGERS = (
    "unresolvable_citation", "corpus_governance_override", "delivered_v1_hard_failure",
    "learner_state_in_prompt", "secret_in_logs",
)
STOP_SOURCES = {
    "stop_the_line": frozenset(
        {(trigger, basis) for trigger in LOG_STOP_TRIGGERS for basis in ("log_export", "statement")}
        | {("sustained_cusum_alarm", "log_export"), ("licensed_text_in_logs", "statement"),
           ("privacy_incident", "statement"), ("red_main", "result")}
    ),
    "cusum_alarm": frozenset({("cusum_alarm", "log_export")}),
    "smoke_failed": frozenset({("smoke_failed", "result")}),
    "sample_deadline": frozenset({("sample_deadline", "log_export")}),
}
OPERATOR_SOURCES = frozenset({("operator_decision", "operator"), ("sample_deadline", "log_export")})


def _check_stop_basis(stage):
    """Retain only the basis for the recorded reason. Other causes belong to the decision report."""
    entries = stage["stop_basis"]
    reason = stage["reason"]
    _require(isinstance(entries, list) and isinstance(reason, str), "invalid stop basis")
    if reason == "operator_decision" and stage["outcome"] == "rolled_back":
        allowed = OPERATOR_SOURCES
    else:
        allowed = STOP_SOURCES.get(reason, ())
    _require(len(entries) <= len(allowed) and (entries or reason not in STOP_SOURCES), "invalid stop basis count")
    previous = None
    for entry in entries:
        _fields(entry, ("trigger", "basis"))
        pair = entry["trigger"], entry["basis"]
        _require(all(isinstance(value, str) for value in pair) and pair in allowed
                 and (previous is None or previous < pair), "invalid or unordered stop basis")
        previous = pair


def _incident_gap(entry, pair):
    """Unknown attribution obscures both counts unless a candidate incident is also confirmed."""
    gap = _gap("incident_not_attributed")
    if gap not in pair.values():
        return False
    _require(entry["source"]["kind"] == "incident_record" and pair["incumbent"] == gap,
             "invalid incident attribution gap")
    value = pair["candidate"]
    if value != gap:
        _require(_matches(value, r"[0-9]{1,64}/[1-9][0-9]{0,63}") and Fraction(value) >= 1
                 and Fraction(value).denominator == 1, "invalid attributed incident count")
    return True


def _metric_missed(entry, raw):
    if raw == _gap("not_established"):
        return None
    _require(_matches(raw, r"[0-9]{1,64}/[1-9][0-9]{0,63}"), "invalid SLI value")
    value = Fraction(raw)
    objective = entry["objective"]
    _require(objective["unit"] != "share" or value <= 1, "invalid SLI share")
    if objective["comparator"] == "report_only":
        return False
    target = objective["target"]
    goal = (Fraction(target["numerator"], target["denominator"]) if isinstance(target, dict)
            else Fraction(str(target)))
    return {">=": value < goal, "<=": value > goal, "==": value != goal}[objective["comparator"]]


def website_missed(good, counted):
    """The objective is 199/200. One failure in a sample below 200 could still meet it, so it is no miss yet."""
    return (counted - good) * 200 > max(counted, MINIMUM_ANSWER_REQUESTS)


def _website_requests(raw):
    """Good over counted requests, never shortened. None if the side has no measurement."""
    if raw == _gap("not_established"):
        return None
    _require(_matches(raw, r"(?:0|[1-9][0-9]{0,17})/[1-9][0-9]{0,17}"), "invalid website request count")
    good, counted = map(int, raw.split("/"))
    _require(good <= counted, "invalid website request count")
    return good, counted


def _website_causes(pair, total):
    """Judge the request share of both sides. A measured total must be the candidate's own denominator."""
    _fields(pair, SIDES)
    new, old = (_website_requests(pair[key]) for key in SIDES)
    _require(total == _gap("not_established") or total == (new[1] if new else 0), "contradictory website request counts")
    causes = set() if new and old else {"evidence_missing"}
    if new and website_missed(*new):
        causes.add("shared_ot_miss" if old and website_missed(*old) else "ot_sli_miss")
    return causes


def _replay(stage, catalogue, recorded):
    """One half-open observation window for every measurement, on both sides."""
    window, total, timely, slis = (stage[k] for k in ("window", "answer_requests", "timely_answer_requests", "slis"))
    missing = _gap("not_established")
    causes = set()
    if window == missing:
        _require(total == timely == missing, "unbound counts without a window")
    else:
        _fields(window, ("since", "until"))
        since, until = _stamp(window["since"]), _stamp(window["until"])
        _require(since < until <= recorded, "invalid or future observation window")
        duration = until - since
    if total == timely == missing:
        causes.add("evidence_missing")
    else:
        _require(_count(total) and _count(timely) and timely <= total
                 and (duration > SAMPLE_DEADLINE or total == timely), "contradictory request counts")
        if duration >= SAMPLE_DEADLINE and timely < MINIMUM_ANSWER_REQUESTS:
            causes.add("sample_deadline")
        elif duration < MINIMUM_SOAK or timely < MINIMUM_ANSWER_REQUESTS:
            causes.add("evidence_missing")
    if slis == missing:
        causes.add("evidence_missing")
    else:
        website = stage["service"] == WEBSITE
        _fields(slis, (*catalogue, WEBSITE_REQUESTS) if website else catalogue)
        if website:
            causes |= _website_causes(slis[WEBSITE_REQUESTS], total)
        for name, entry in catalogue.items():
            pair = slis[name]
            _fields(pair, SIDES)
            if website and name not in WEBSITE_SLIS:
                _require(all(pair[key] == _gap("not_applicable") for key in SIDES), "website row is not applicable")
                continue
            if _incident_gap(entry, pair):
                causes.add("evidence_missing")
                if pair["candidate"] != _gap("incident_not_attributed"):
                    causes.add("stop_the_line")
                continue
            candidate, incumbent = (_metric_missed(entry, pair[key]) for key in SIDES)
            if candidate is None or incumbent is None:
                causes.add("evidence_missing")
            if not candidate:
                continue
            if entry["class"] == "EG":
                causes.add("eg_sli_miss")
            elif entry["class"] == "OT":
                causes.add("shared_ot_miss" if incumbent else "ot_sli_miss")
            elif entry["class"] == "plan":
                causes.add("stop_the_line" if entry["source"]["kind"] == "incident_record" else "hold_sli_miss")
            elif entry.get("reuses") == "v3.slo.escalation_share_max":
                causes.add("hold_sli_miss")
    return next((cause for cause in ROLLBACK_ORDER + HOLD_ORDER if cause in causes), "checks_passed")


def _reason_allowed(stage, catalogue, recorded):
    name, outcome, reason = stage["name"], stage["outcome"], stage["reason"]
    if name in ("canary", "production"):
        result = _replay(stage, catalogue, recorded)
        if outcome == "passed":
            return result == reason == "checks_passed"
        if outcome == "held":
            return result not in ROLLBACK_ORDER and reason == (
                "operator_decision" if result == "checks_passed" else result)
        return reason in EXTERNAL_STOPS or reason == (result if result in ROLLBACK_ORDER else "operator_decision")
    for key in ("window", "answer_requests", "timely_answer_requests", "slis"):
        _require(stage[key] == _gap("no_split"), "expected no-split evidence marker")
    if outcome == "passed":
        return reason == "checks_passed"
    if outcome == "held":
        return reason in ("operator_decision", *EXTERNAL_STOPS, *HOLD_ORDER) or (name == "opt-in-cohort" and reason == "cohort_held")
    return reason in (*ROLLBACK_ORDER, *EXTERNAL_STOPS, "operator_decision")


def _check_cohort(stage):
    cohort = stage["cohort"]
    _fields(cohort, ("setting", "fixture", "product_opt_in", "disposition", "reason"))
    dev = stage["environment"] == "development"
    enabled = cohort["setting"] == "on"
    _require(cohort["setting"] in ("on", "off") and cohort["fixture"] in (None, "opted-in", "declined")
             and (dev and enabled or cohort["fixture"] is None), "invalid cohort observation")
    eligible = dev and enabled and cohort["fixture"] == "opted-in"
    reason = ("H10, D-27" if not dev else "cohort disabled" if not enabled else
              "synthetic product opt-in" if eligible else "no synthetic product opt-in")
    _require(cohort["product_opt_in"] is eligible and cohort["reason"] == reason
             and cohort["disposition"] == ("eligible" if eligible else "held")
             and (eligible or stage["outcome"] != "passed"), "contradictory opt-in evidence")


def _comparison_major(stage):
    _require(isinstance(stage, dict), "stage must be an object")
    pin = stage.get("comparison_package")
    _fields(pin, ("version", "sha256"))
    _require(_matches(pin["version"], r"[1-9][0-9]{0,4}\.[0-9]{1,5}\.[0-9]{1,5}")
             and _matches(pin["sha256"], r"[0-9a-f]{64}"), "invalid comparison package")
    return int(pin["version"].split(".", 1)[0])


def validate_stage(stage, *, package, repository, recorded_utc):
    """Validate the operator's closed projection before reading a service or accepting its evidence."""
    _require(isinstance(stage, dict), "stage must be an object")
    _fields(stage, STAGE_KEYS | ({"cohort"} if stage.get("name") == "opt-in-cohort" else set()))
    service, name, outcome = stage["service"], stage["name"], stage["outcome"]
    _require(service in tuple(STAGE_HOSTS) and name in tuple(STAGE_PERCENT)
             and stage["environment"] in ("development", "staging", "preview", "production")
             and outcome in ("passed", "held", "rolled_back"), "unknown service, environment, stage or outcome")
    _check_stop_basis(stage)
    if name == "opt-in-cohort":
        _check_cohort(stage)
    recorded = _stamp(recorded_utc)
    _comparison_major(stage)
    sha = sha256(json.dumps(package, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
    _require(stage["comparison_package"] == {"version": package["package_version"], "sha256": sha},
             "comparison package differs from stage evidence")
    for key in SIDES:
        _validate_side(stage[key], service, repository, may_be_missing=key == "candidate" and outcome != "passed",
                       package_sha=sha if key == "candidate" else None)
    new, old = stage["candidate"], stage["incumbent"]
    if new["ready"] != _gap("unreachable") and service == "qcai-api":
        version = new["ready"]["config_package_version"]
        _require(version == _gap("not_reported_by_service") or version == package["package_version"],
                 "candidate version differs from the comparison package")
    _require(new["revision"] != old["revision"], "stage needs two distinct revisions")
    _require(new["digest"] != old["digest"] or new["commit"] == old["commit"],
             "one image cannot identify two build commits")
    _require(new["percent"] + old["percent"] == 100, "stage traffic must add to 100")
    allowed = ({"canary": (0, 10), "production": (10,)}.get(name, (0,)) if outcome == "held"
               else (0,) if outcome == "rolled_back" else (STAGE_PERCENT[name],))
    _require(new["percent"] in allowed, "traffic does not match the stage outcome")
    catalogue = {entry["id"]: entry for entry in package["operations"]["slo"]["entries"]}
    _require(catalogue and _reason_allowed(stage, catalogue, recorded), "decision differs from stage evidence")
    return new if new["percent"] == 100 else old


def valid_stage_tag(tag, commit):
    """The exact build tag or one of the three documented revision suffixes."""
    return _matches(commit, r"[0-9a-f]{40}") and _matches(tag, "c-" + commit[:12] + r"(?:-pa|-t[0-9]{1,6}|-r[0-9a-f]{6})?")


def _observed_traffic(stage, rows):
    service = stage["service"]
    _require(isinstance(rows, list), "stage traffic missing")
    by_name = {stage[key]["revision"]: stage[key] for key in SIDES}
    totals, observed, tags = {}, [], set()
    for row in rows:
        _fields(row, {"revision", "percent", "latest_revision", "tag", "created_utc", "image_digest"})
        name, percent, tag = row["revision"], row["percent"], row["tag"]
        _require(_revision(name, service) and _count(percent) and percent <= 100
                 and row["latest_revision"] is False, "traffic must be explicitly pinned")
        if name not in by_name:
            _require(percent == 0, "traffic reaches an unnamed side")
            continue  # unrelated dormant tags are not part of this evidence
        side = by_name[name]
        if tag is not None:
            _require(valid_stage_tag(tag, side["commit"]) and tag not in tags, "invalid traffic tag")
            tags.add(tag)
        if row["created_utc"] is not None:
            _require(_matches(row["created_utc"], r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?Z"),
                     "invalid revision timestamp")
            created = _stamp(row["created_utc"][:19] + "Z")
            if side is stage["candidate"] and "since" in stage["window"]:
                since = _stamp(stage["window"]["since"])
                # Keep all nine fractional digits. datetime would truncate sub-microsecond creation times.
                _require(created < since or (created == since and not row["created_utc"][19:-1].strip(".0")),
                         "soak begins before the candidate existed")
        digest = f"us-central1-docker.pkg.dev/naylinnaung/qcai-repo/{service}@" + side["digest"]
        _require(row["image_digest"] == digest or (percent == 0 and row["image_digest"] is None),
                 "live image differs from stage evidence")
        totals[name] = totals.get(name, 0) + percent
        observed.append({**row, "image_digest": digest})
    for key in SIDES:
        side = stage[key]
        name = side["revision"]
        _require(name in totals, f"{key} {name} missing from traffic")
        _require(totals[name] == side["percent"], "traffic share differs from supplied observation")
    return observed


def _verify_public(stage, primary, field, actual):
    """Public GETs during a split are independent. Neither GET proves both sides."""
    sides = [stage[key] for key in SIDES if stage[key]["percent"]]
    _require(isinstance(actual, dict) and "error" not in actual, "public endpoint unavailable")
    if field == "health" and "environment" in actual:
        _require(actual["environment"] == stage["environment"], "live environment differs from stage")
    for side in sides:
        if actual.get("commit") != side["commit"] or actual.get("revision", side["revision"]) != side["revision"]:
            continue
        expected = side[field]
        if expected == _gap("unreachable") and side is not primary:
            statuses = ("ready", "degraded", "building") if stage["service"] == "qcai-api" else ("ready", "degraded")
            _require(actual.get("status") in (("ok",) if field == "health" else statuses), "invalid public status")
            return
        match = {k: v for k, v in expected.items() if v != _gap("not_reported_by_service")}
        if stage["service"] == "qcai-frontend":
            match.pop("revision", None)
        if all(type(actual.get(k)) is type(v) and actual[k] == v for k, v in match.items()):
            if field != "health" or expected.get("claude_tutor") == actual.get("claude_tutor"):
                return
    raise StageRefused("public health or readiness disagrees with serving evidence")


def build_stage_record(stage, observation, *, package, repository):
    """Build a single-service record. Inputs are observations, never shell commands or mutable settings."""
    _fields(observation, {"commit", "project", "region", "backup_id", "recorded_utc", "sbom_ci_run",
                          "sbom_digest", "public_url", "run_url", "traffic", "health", "ready"})
    primary = validate_stage(stage, package=package, repository=repository, recorded_utc=observation["recorded_utc"])
    service = stage["service"]
    _require(observation["commit"] == primary["commit"] and observation["project"] == "naylinnaung"
             and observation["region"] == "us-central1", "record scope or serving commit differs")
    _require(_matches(observation["backup_id"], "[0-9]{1,32}") and _matches(observation["sbom_ci_run"], "[1-9][0-9]{0,19}")
             and _matches(observation["sbom_digest"], "sha256:[0-9a-f]{64}"), "missing backup or SBOM evidence")
    _require(observation["public_url"] == STAGE_HOSTS[service]
             and _matches(observation["run_url"], rf"https://{service}-[a-z0-9-]{{1,63}}(?:\.[a-z0-9-]{{1,63}})?\.run\.app"),
             "invalid service URL")
    traffic = _observed_traffic(stage, observation["traffic"])
    for row in traffic:
        if row["created_utc"] is not None:
            _require(_stamp(row["created_utc"][:19] + "Z") <= _stamp(observation["recorded_utc"]),
                     "revision creation follows the deployment")
    for field in ("health", "ready"):
        _verify_public(stage, primary, field, observation[field])
    proof = primary["provenance"]
    entry = {key: observation[key] for key in ("public_url", "run_url", "sbom_digest")}
    entry.update(service=service, traffic=traffic, stage=stage, problems=[], provenance=proof, binding_note=None,
                 health=primary["health"], ready=primary["ready"])
    entry.update({k: proof[k] for k in ("verification", "binding", "owner_exception", "signature")})
    result = {key: observation[key] for key in ("commit", "project", "region", "recorded_utc", "backup_id", "sbom_ci_run")}
    result.update(record_version=4, kind="deployment", ok=True, problems=[], attempts=[], services=[entry])
    return deepcopy(result)


def check_stage_record(record, *, package, repository):
    """Rebuild the canonical record so redundant fields, missing keys and extra data cannot disagree."""
    try:
        _require(isinstance(record, dict) and isinstance(record.get("services"), list)
                 and len(record["services"]) == 1, "expected a single service")
        entry = record["services"][0]
        data = {k: record[k] for k in ("commit", "project", "region", "recorded_utc", "backup_id", "sbom_ci_run")}
        data.update({k: entry[k] for k in ("public_url", "run_url", "sbom_digest", "traffic", "health", "ready")})
        expected = build_stage_record(entry["stage"], data, package=package, repository=repository)
        _require(json.dumps(record, sort_keys=True, allow_nan=False) == json.dumps(expected, sort_keys=True, allow_nan=False),
                 "stage record differs from reconstructed evidence")
    except (KeyError, TypeError, ValueError, OverflowError, RecursionError):
        raise StageRefused("invalid deployment stage record") from None


def _stage_now():
    return datetime.now(UTC)


def _unique_stage_fields(pairs):
    obj = dict(pairs)
    _require(len(obj) == len(pairs), "repeated JSON field")
    return obj


def _stage_package():
    # Read the same canonical bytes as the application's governed package loader. No new network read.
    path = STAGE_PACKAGE_PATH
    package = json.loads(path.read_bytes(), object_pairs_hook=_unique_stage_fields)
    actual = sha256(json.dumps(package, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
    _require(actual == path.with_suffix(".json.sha256").read_text(encoding="utf-8").strip(), "stage package mismatch")
    return package


def _publish_stage(directory, text, stamp):
    # One canonical name per second across writers. Hard-link publication cannot overwrite a concurrent winner.
    _require(not directory.is_symlink() and not directory.is_junction(), "unsafe stage output directory")
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise StageRefused("the stage output directory cannot be used") from None
    prefix = stamp.replace(":", "")
    for existing in directory.iterdir():
        if existing.suffix != ".json":
            continue
        saved = _stage_document(existing)
        if any("stage" in row for row in saved.get("services", [])):
            earlier = _stamp(saved["recorded_utc"])
            _require(earlier <= _stamp(stamp), "a later stage record exists: check the clock")
            if earlier == _stamp(stamp):
                raise FileExistsError
    # One exclusive attempt. On Windows a denied directory can make NamedTemporaryFile retry indefinitely.
    pending = directory / (".stage-" + os.urandom(16).hex() + ".tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(pending, flags, 0o600)
    except OSError:
        raise StageRefused("cannot create a temporary stage file") from None
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.link(pending, directory / (prefix + ".json"))
    finally:
        try:
            pending.unlink(missing_ok=True)
        except OSError:
            pass  # A scanner holding the temporary link cannot undo a completed publication.


def _stage_document(path):
    # A record contains a fixed number of fields, with no raw log export. Open one bounded regular file.
    _require(not path.is_symlink() and not path.is_junction() and path.is_file(), "expected one regular file")
    limit = 1024 * 1024
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    _require(len(data) <= limit, "stage file too large")
    return json.loads(data.decode("utf-8-sig"), object_pairs_hook=_unique_stage_fields)


def _prepare_stage(args, parser, stamp):
    if (not args.service or len(args.service) != 1 or args.provenance_result or not args.repository
            or len(args.sbom_digest) != 1 or not args.sbom_ci_run or not args.backup_id):
        parser.error("a stage requires one service, a repository, a backup and the service SBOM with its CI run")
    service, url = args.service[0]
    if (STAGE_HOSTS.get(service) != url or args.sbom_digest[0][0] != service
            or (args.project, args.region) != (DEFAULT_PROJECT, DEFAULT_REGION)
            or not _matches(args.backup_id, "[0-9]{1,32}")):
        parser.error("invalid service, location, backup or SBOM for a stage")
    try:
        package = _stage_package()
        stage = _stage_document(args.stage_input)
        primary = validate_stage(stage, package=package, repository=args.repository, recorded_utc=stamp)
        _require(stage["service"] == service and args.commit == primary["commit"], "stage service or commit differs")
    except StageRefused as error:
        parser.exit(2, f"deployment_record: {error}\n")  # only fixed diagnostics
    except Exception:  # no path, parser detail or raw evidence may reach the caller
        parser.error("stage input is unreadable, incomplete or contradictory")
    return stage, package


def _finish_stage(args, prepared, snapshot):
    # Only the projection is published. The public reads in a split may independently name either side.
    stage, package = prepared
    stamp = snapshot["recorded_utc"]
    try:
        entry, = snapshot["services"]
        observation = {k: snapshot[k] for k in ("commit", "project", "region", "backup_id", "recorded_utc")}
        observation.update({k: entry[k] for k in ("run_url", "traffic", "ready", "health", "public_url")})
        observation.update(sbom_digest=args.sbom_digest[0][1], sbom_ci_run=args.sbom_ci_run)
        record = build_stage_record(stage, observation, package=package, repository=args.repository)
        _require(record["record_version"] == RECORD_VERSION, "unsupported stage writer version")
        check_stage_record(record, package=package, repository=args.repository)
        text = json.dumps(record, indent=2, sort_keys=True, allow_nan=False)
        if args.write:
            _publish_stage(args.write, text, stamp)
    except FileExistsError:
        print("record: this UTC second already has a stage record", file=sys.stderr)
        return 1
    except StageRefused as error:
        print(f"record: {error}", file=sys.stderr)
        return 1
    except Exception:  # fail closed on a failed publication, preserving a fixed diagnostic
        print("record: failed to read or publish stage evidence", file=sys.stderr)
        return 1
    try:
        print(text, flush=True)
    except (OSError, ValueError):
        # A failed stdout copy after publication must never invite a second publication.
        if __name__ == "__main__" and sys.stdout is sys.__stdout__:
            try:
                sys.stdout.close()  # prevent a second failed flush at interpreter shutdown
            except (OSError, ValueError):
                pass
        if not args.write:
            print("record: failed to output stage evidence", file=sys.stderr)
            return 1
    return 0


def _sbom_pair(value: str) -> tuple[str, str]:
    name, separator, digest = value.partition("=")
    if not separator or not name or not SBOM_DIGEST_PATTERN.fullmatch(digest):
        raise argparse.ArgumentTypeError("expected SERVICE=sha256:<64 hex> (the check_sbom.py CI output)")
    return name, digest


def _ci_run(value: str) -> str:
    if not CI_RUN_PATTERN.fullmatch(value):
        raise argparse.ArgumentTypeError("expected the CI run id (digits)")
    return value


def _service_pair(value: str) -> tuple[str, str]:
    name, separator, url = value.partition("=")
    if not separator or not name or not url.startswith("https://"):
        raise argparse.ArgumentTypeError("expected SERVICE=https://public.host")
    return name, url


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    supplied = sys.argv[1:] if argv is None else argv
    if any(option.startswith("--st") for option in supplied):
        # argparse can echo invalid option values before the evidence validator runs.
        def stage_error(_message):
            parser.exit(2, "deployment_record: invalid stage arguments or evidence\n")
        parser.error = stage_error
        parser.allow_abbrev = False
        for option in ("--stage-input", "--commit", "--repository", "--project", "--region", "--sbom-ci-run",
                       "--backup-id", "--write"):
            if sum(arg.split("=", 1)[0] == option for arg in supplied) > 1:
                parser.error("repeated stage option")
    parser.add_argument("--commit", required=True, help="the full commit the services should be serving")
    parser.add_argument("--project", default=DEFAULT_PROJECT)
    parser.add_argument("--region", default=DEFAULT_REGION)
    parser.add_argument("--service", action="append", type=_service_pair, help="SERVICE=https://public.host (repeatable); outside the default scope, omitted URLs come from service discovery")
    parser.add_argument("--backup-id", help="the Cloud SQL backup taken immediately before the rollout (FREEZE.md)")
    parser.add_argument("--provenance-result", action="append", type=Path, default=[],
                        help="a deploy_by_digest.py provenance result JSON file (repeatable; a refusal included)")
    parser.add_argument("--sbom-digest", action="append", type=_sbom_pair, default=[],
                        help="SERVICE=sha256:<64 hex> from the check_sbom.py CI output (repeatable)")
    parser.add_argument("--sbom-ci-run", type=_ci_run, help="the CI run id whose check_sbom.py output gave the SBOM digests")
    parser.add_argument("--write", type=Path, help="directory to write the record into, as a new file named by its UTC time")
    parser.add_argument("--stage-input", type=Path, help="operator evidence for one service, including both provenance results")
    parser.add_argument("--repository", help="trusted source URL for the stage evidence only")
    args = parser.parse_args(argv)
    prepared = None
    if args.stage_input is not None:
        stage_time = _stage_now()
        prepared = _prepare_stage(args, parser, stage_time.strftime("%Y-%m-%dT%H:%M:%SZ"))
    elif args.repository is not None:
        parser.error("--repository requires --stage-input")
    if not COMMIT_PATTERN.fullmatch(args.commit):
        parser.error("--commit must be a full 40-character commit")
    if args.backup_id is not None and not BACKUP_ID_PATTERN.fullmatch(args.backup_id):
        parser.error("--backup-id must be the backup's id as the backup listing shows it")
    services = args.service
    if not services:
        use_public_domains = (args.project, args.region) == (DEFAULT_PROJECT, DEFAULT_REGION)
        services = [(name, url if use_public_domains else None) for name, url in map(_service_pair, DEFAULT_SERVICES)]
    # Every input is checked before any read: a malformed file or value stops the run with nothing read or written.
    results = []
    for path in args.provenance_result:
        try:
            result = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as error:
            parser.error(f"--provenance-result {path.name} cannot be read ({type(error).__name__})")
        problems = provenance_result_problems(result)
        if problems:
            parser.error(f"--provenance-result {path.name} is not a provenance result: {'; '.join(problems)}")
        if any(result["digest"] == seen["digest"] for seen in results):
            parser.error(f"--provenance-result names {result['digest']} twice")
        results.append(result)
    names = [name for name, _ in services]
    sbom_digests = dict(args.sbom_digest)
    if len(sbom_digests) != len(args.sbom_digest) or not set(sbom_digests) <= set(names):
        parser.error(f"--sbom-digest names each recorded service ({', '.join(names)}) at most once")
    if bool(sbom_digests) != (args.sbom_ci_run is not None):
        parser.error("--sbom-digest and --sbom-ci-run go together: the run id says where the digests come from")

    now = stage_time if prepared else datetime.now(UTC)
    try:
        options = {"stage_read": True} if prepared else {}
        record = build_record(args.commit, args.project, args.region, services, now, args.backup_id, **options)
    except StageRefused as error:
        if not prepared:
            raise
        print(f"record: {error}", file=sys.stderr)
        return 1
    except Exception:  # the legacy caller retains the original error
        if not prepared:
            raise
        print("record: service or revision observation failed", file=sys.stderr)
        return 1
    if prepared:
        return _finish_stage(args, prepared, record)
    add_supply_chain(record, results, sbom_digests, args.sbom_ci_run)
    for result in record["attempts"]:  # nothing is written for an operator's wrong file: only a refusal is an attempt
        if result["verification"] != "refused":
            parser.error(f"--provenance-result names {result['digest']} ({result['verification']}), which no recorded service "
                         "serves: only a refused result may name a digest that does not serve (a refused deploy's attempt)")
    text = json.dumps(record, indent=2, sort_keys=True)
    print(text)
    if args.write:
        write_record(args.write, text, record["recorded_utc"], now.microsecond)
    for problem in record["problems"]:
        print(f"record: {problem}", file=sys.stderr)
    for entry in record["services"]:
        for problem in entry["problems"]:
            print(f"{entry['service']}: {problem}", file=sys.stderr)
    return 0 if record["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
