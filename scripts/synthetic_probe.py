"""External synthetic probe of the public API and frontend hosts (Phase 11 design E20; plan Phase 11 I and exit P).

Read-only GETs of /health and /ready on each host, and nothing else: no answer-pipeline POST, no learner data, no
credential, no cookie. Each host is checked against its own service's commit (release_commits): the newest committed
deployment record (deploy/records/, by file name; refused attempts are not releases) whose entry for that service has
exactly one route serving 100% (rollback_by_digest.serving_route; DI-198: a split, canary, record is never read), and
the commit that service reported there (rollback_by_digest.service_commit: its /health, /ready and provenance commits,
the record's top-level commit only for a passing record whose entry names none). Only the records of one project and
region are read, as the planner and PD-123 read theirs (rollback_by_digest.scoped_records; L79-5, SC-11D-33): --project
and --region, the planner's defaults unless given. A release of the frontend alone names
the frontend's commit and leaves the API at its own earlier release. With no such record for a service, or no one full
commit for it (commits that disagree, or a short one), the probe stops (exit 2). The checks are per host (design E20,
corrected under G6, M 5.10), because the
frontend's /ready carries only status, api_origin and api_status (apps/frontend/src/app/ready/route.ts), and, from
DI-421, the image's commit (its GIT_SHA, as /health reports it; never the API's):

  API host       /health commit equals the API's commit;
                 /ready status is "ready", its commit equals the API's, governance_enforced is true, and
                 source_assets equals source_assets_approved (AC-11-5's /ready probe; design E15).
  frontend host  /health commit (the image's GIT_SHA) equals the frontend's commit;
                 /ready status is "ready", its commit equals the frontend's once the frontend's release record shows
                 its /ready reporting one (ready_commit_recorded; DI-421), and api_status is "ready".

A frontend image built before DI-421 reports no /ready commit, and its record shows none, so that check is not made
for it. While the frontend's newest release record shows one, its /ready is checked for it, and a /ready that drops it
fails; a newer release whose record shows none (a rollback to an earlier image) turns the check off again.

A field a response does not carry is reported "not yet reported" and FAILS the probe; it never passes it. Production
served commit f0beef5 when this was written (deploy/records/2026-11-18T063307Z.json), whose /ready has no
source_assets_approved, so the API check fails there until a Phase 11 build serves. A /ready that answers 503 is read
for its body, and its status fails the check.

The probe prints a JSON record, adds a summary to a GitHub Actions run (GITHUB_STEP_SUMMARY), and exits 1 when any check
fails. .github/workflows/synthetic-probe.yml runs it on workflow_dispatch only: a schedule needs the owner's go-ahead.
Standard library only, with scripts/rollback_by_digest.py (its route rule) and the app package module it imports, both
standard library only. It starts no process and writes nothing anywhere but its own record (the plan-only class of
apps/api/tests/test_cloud_write_gate.py, design E2).

Run: python scripts/synthetic_probe.py --api https://api.qantumlearn.academy --frontend https://qantumlearn.academy \
         [--records deploy/records] [--project ID] [--region REGION] [--json probe.json]
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import sys
import urllib.error
import urllib.request

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_ROOT = REPO_ROOT / "scripts"
if str(SCRIPTS_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_ROOT))

import rollback_by_digest  # noqa: E402  (plan-only and process-free: the one release-route rule, DI-198)

DEFAULT_RECORDS = REPO_ROOT / "deploy" / "records"
DEFAULT_API = "https://api.qantumlearn.academy"
DEFAULT_FRONTEND = "https://qantumlearn.academy"
PROBED_PATHS = ("/health", "/ready")
NOT_YET_REPORTED = "not yet reported"
_TIMEOUT_SECONDS = 20
_USER_AGENT = "qcai-synthetic-probe/1"
_MISSING = object()


@dataclass(frozen=True)
class Check:
    host: str
    name: str
    ok: bool
    detail: str


def in_scope(name: str, record: dict, service: str | None, project: str, region: str) -> bool:
    """Whether the record is of project/region (L79-5, SC-11D-33): with a service, rollback_by_digest.scoped_records' rule,
    the planner's and PD-123's (the record names that project and region and lists the service); without one, the
    record names that project and region."""
    if service is not None:
        return bool(rollback_by_digest.scoped_records([(name, record)], service, project, region))
    return record.get("project") == project and record.get("region") == region


def latest_record(directory: Path, service: str | None = None, project: str = rollback_by_digest.DEFAULT_PROJECT,
                  region: str = rollback_by_digest.DEFAULT_REGION) -> tuple[Path, dict]:
    """The newest committed deployment record of project/region (in_scope; file names are the recorded UTC time, so they
    sort in time order; a refused attempt records a refusal, not a release) whose entry for `service` has one route
    serving 100%; without a service, the newest in which every service it lists has one
    (rollback_by_digest.every_service_released). A split (canary) record, or one whose traffic was not read, is skipped
    (DI-198), and so is a record of another project or region, or naming neither (SC-11D-33). Raises FileNotFoundError
    with no record at all, LookupError with none of that kind, and RollbackRefused for a record the planner cannot read."""
    paths = sorted(directory.glob("*.json"))
    if not paths:
        raise FileNotFoundError(f"no deployment record in {directory}")
    for path in reversed(paths):
        record = json.loads(path.read_text(encoding="utf-8"))
        if not in_scope(path.name, record, service, project, region):
            continue
        if rollback_by_digest.record_kind(path.name, record) != "deployment":
            continue
        if (rollback_by_digest.every_service_released(record) if service is None
                else rollback_by_digest.serving_route(record, service) is not None):
            return path, record
    which = "every service it lists has" if service is None else f"{service} has"
    raise LookupError(f"no deployment record in {directory} in which {which} one route serving 100% "
                      f"(a split, canary, record is never read: DI-198), among the records of {project}/{region}")


def release_commits(directory: Path, project: str = rollback_by_digest.DEFAULT_PROJECT,
                    region: str = rollback_by_digest.DEFAULT_REGION) -> dict[str, tuple[str, str]]:
    """{service: (record name, commit)} for each service in rollback_by_digest.SERVICES: its own newest release record
    of project/region (latest_record with the service) and the commit the service itself reported there (service_commit).
    Raises FileNotFoundError with no record at all and LookupError when a service has no such record or no one commit in
    it."""
    commits = {}
    for service in rollback_by_digest.SERVICES:
        try:
            path, record = latest_record(directory, service, project, region)
            commits[service] = (path.name, rollback_by_digest.service_commit(path.name, record, service))
        except rollback_by_digest.RollbackRefused as refusal:
            raise LookupError(str(refusal)) from refusal
    return commits


def ready_commit_recorded(directory: Path, service: str, project: str = rollback_by_digest.DEFAULT_PROJECT,
                          region: str = rollback_by_digest.DEFAULT_REGION) -> bool:
    """Whether the service's own newest release record (latest_record, as release_commits reads it) shows its /ready
    reporting a commit. A frontend built with DI-421 does (deployment_record.py keeps every READY_VERSION_KEYS field the
    response carries); one built before it does not, and neither does its record. Raises as latest_record does."""
    _path, record = latest_record(directory, service, project, region)
    matches = [entry for entry in record.get("services", []) if entry.get("service") == service]
    ready = matches[0].get("ready") if len(matches) == 1 else None
    return isinstance(ready, dict) and "commit" in ready


def fetch(base_url: str, path: str) -> dict:
    """GET base_url + path. Returns {"http_status": int, "body": dict} or {"error": text}; never raises."""
    if path not in PROBED_PATHS:
        raise ValueError(f"the probe reads only {', '.join(PROBED_PATHS)}")
    request = urllib.request.Request(
        base_url.rstrip("/") + path,
        method="GET",
        headers={"Accept": "application/json", "Cache-Control": "no-cache", "User-Agent": _USER_AGENT},
    )
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as response:
            status, raw = response.status, response.read()
    except urllib.error.HTTPError as error:  # A 503 /ready still has a body worth reporting.
        status, raw = error.code, error.read()
    except Exception as error:  # Reported in the record; every check on this response then fails.
        return {"error": f"{type(error).__name__}: {error}"}
    try:
        body = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {"http_status": status, "error": "the response is not JSON"}
    if not isinstance(body, dict):
        return {"http_status": status, "error": "the response is not a JSON object"}
    return {"http_status": status, "body": body}


def _field(response: dict, key: str):
    return response.get("body", {}).get(key, _MISSING)


def _unreadable(host: str, name: str, response: dict) -> Check | None:
    if "body" in response:
        return None
    return Check(host, name, False, f"could not be read ({response.get('error', 'no response')})")


def _equals(host: str, name: str, response: dict, key: str, expected) -> Check:
    failed = _unreadable(host, name, response)
    if failed:
        return failed
    value = _field(response, key)
    if value is _MISSING:
        return Check(host, name, False, NOT_YET_REPORTED)
    if value != expected or type(value) is not type(expected):
        return Check(host, name, False, f"reports {value!r}, expected {expected!r}")
    return Check(host, name, True, f"{value!r}")


def api_checks(host: str, health: dict, ready: dict, commit: str) -> list[Check]:
    checks = [
        _equals(host, "/health commit", health, "commit", commit),
        _equals(host, "/ready status", ready, "status", "ready"),
        _equals(host, "/ready commit", ready, "commit", commit),
        _equals(host, "/ready governance_enforced", ready, "governance_enforced", True),
    ]
    name = "/ready source_assets == source_assets_approved"
    failed = _unreadable(host, name, ready)
    if failed:
        checks.append(failed)
        return checks
    served, approved = _field(ready, "source_assets"), _field(ready, "source_assets_approved")
    missing = [key for key, value in (("source_assets", served), ("source_assets_approved", approved)) if value is _MISSING]
    if missing:
        checks.append(Check(host, name, False, f"{' and '.join(missing)} {NOT_YET_REPORTED}"))
    elif not all(type(value) is int for value in (served, approved)):
        checks.append(Check(host, name, False, f"not counts: {served!r} and {approved!r}"))
    elif served != approved:
        checks.append(Check(host, name, False, f"{served} served, {approved} approved"))
    else:
        checks.append(Check(host, name, True, f"{served} == {approved}"))
    return checks


def frontend_checks(host: str, health: dict, ready: dict, commit: str, ready_commit: bool = False) -> list[Check]:
    """The frontend host's checks; with ready_commit (its release record shows a /ready commit: DI-421), the /ready
    commit as well."""
    checks = [
        _equals(host, "/health commit", health, "commit", commit),
        _equals(host, "/ready status", ready, "status", "ready"),
    ]
    if ready_commit:
        checks.append(_equals(host, "/ready commit", ready, "commit", commit))
    checks.append(_equals(host, "/ready api_status", ready, "api_status", "ready"))
    return checks


def run_probe(api: str, frontend: str, api_commit: str, frontend_commit: str, frontend_ready_commit: bool = False) -> list[Check]:
    return [
        *api_checks(api, fetch(api, "/health"), fetch(api, "/ready"), api_commit),
        *frontend_checks(frontend, fetch(frontend, "/health"), fetch(frontend, "/ready"), frontend_commit,
                         frontend_ready_commit),
    ]


def summary_markdown(report: dict) -> str:
    lines = [
        "## Synthetic probe",
        "",
        f"Probed {report['probed_utc']}: the API against `{report['commits']['qcai-api']}` (`{report['records']['qcai-api']}`), "
        f"the frontend against `{report['commits']['qcai-frontend']}` (`{report['records']['qcai-frontend']}`).",
        "",
        "| Host | Check | Result | Detail |",
        "|---|---|---|---|",
    ]
    lines += [f"| {c['host']} | {c['name']} | {'pass' if c['ok'] else 'FAIL'} | {c['detail']} |" for c in report["checks"]]
    lines += ["", "Every check passed." if report["ok"] else "**At least one check failed.**"]
    return "\n".join(lines) + "\n"


def _https(value: str) -> str:
    if not value.startswith("https://") or "?" in value or "#" in value:
        raise argparse.ArgumentTypeError("expected an https:// origin")
    return value.rstrip("/")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--api", type=_https, default=DEFAULT_API)
    parser.add_argument("--frontend", type=_https, default=DEFAULT_FRONTEND)
    parser.add_argument("--records", type=Path, default=DEFAULT_RECORDS, help="the committed deployment records")
    parser.add_argument("--project", default=rollback_by_digest.DEFAULT_PROJECT, help="the records' project (SC-11D-33)")
    parser.add_argument("--region", default=rollback_by_digest.DEFAULT_REGION, help="the records' region (SC-11D-33)")
    parser.add_argument("--json", type=Path, help="also write the record to this file")
    args = parser.parse_args(argv)

    try:
        releases = release_commits(args.records, args.project, args.region)
        frontend_ready_commit = ready_commit_recorded(args.records, "qcai-frontend", args.project, args.region)
    except (OSError, ValueError, LookupError) as error:  # FileNotFoundError is an OSError; a JSON error a ValueError
        parser.error(str(error))
    checks = run_probe(args.api, args.frontend, releases["qcai-api"][1], releases["qcai-frontend"][1], frontend_ready_commit)
    report = {
        "probed_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "records": {service: name for service, (name, _commit) in releases.items()},
        "commits": {service: commit for service, (_name, commit) in releases.items()},
        "checks": [asdict(check) for check in checks],
        "ok": all(check.ok for check in checks),
    }
    text = json.dumps(report, indent=2, sort_keys=True)
    print(text)
    if args.json:
        args.json.write_text(text + "\n", encoding="utf-8")
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as summary:
            summary.write(summary_markdown(report))
    for check in checks:
        if not check.ok:
            print(f"::error title=Synthetic probe::{check.host} {check.name}: {check.detail}", file=sys.stderr)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
