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
Only complete stage records may be published. A supported hold or rollback is a successful observation.

Run: python scripts/deployment_record.py --commit <40-char commit> --backup-id <id> --provenance-result <path>
         --sbom-digest <service>=sha256:<hex> --sbom-ci-run <run id> [--write deploy/records]
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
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
    commit: str, project: str, region: str, services: list[tuple[str, str | None]], now: datetime, backup_id: str | None = None
) -> dict:
    entries = []
    for name, public_url in services:
        unread = None
        try:
            service = describe_service(name, project, region)
            revisions = {
                route["revisionName"]: _checked_revision(describe_revision(route["revisionName"], project, region))
                for route in _checked_routes(service)
                if route.get("revisionName") and int(route.get("percent") or 0) > 0
            }
        except (subprocess.SubprocessError, OSError, ValueError) as error:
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
    args = parser.parse_args(argv)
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

    now = datetime.now(UTC)
    record = build_record(args.commit, args.project, args.region, services, now, args.backup_id)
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
