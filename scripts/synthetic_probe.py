"""External synthetic probe of the public API and frontend hosts (Phase 11 design E20; plan Phase 11 I and exit P).

Read-only GETs of /health and /ready on each host, and nothing else: no answer-pipeline POST, no learner data, no
credential, no cookie. The commit each host must report is the commit of the newest committed deployment record
(deploy/records/, by file name) in which every service it lists has exactly one route serving 100%
(rollback_by_digest.every_service_released; DI-198): a split (canary) record's top-level commit is the incumbent's while
the candidate also serves, so it is never read, and with no such record the probe stops (exit 2). The checks are per host (design E20, corrected under G6, M 5.10), because the
frontend's /ready carries only status, api_origin and api_status (apps/frontend/src/app/ready/route.ts):

  API host       /health commit equals the record's commit;
                 /ready status is "ready", its commit equals the record's, governance_enforced is true, and
                 source_assets equals source_assets_approved (AC-11-5's /ready probe; design E15).
  frontend host  /health commit (the image's GIT_SHA) equals the record's commit;
                 /ready status is "ready" and api_status is "ready".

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
         [--records deploy/records] [--json probe.json]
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


def latest_record(directory: Path) -> tuple[Path, dict]:
    """The newest committed deployment record in which every service it lists has one route serving 100% (file names are
    the recorded UTC time, so they sort in time order). A split (canary) record is skipped (DI-198). Raises
    FileNotFoundError with no record at all and LookupError with none of that kind."""
    paths = sorted(directory.glob("*.json"))
    if not paths:
        raise FileNotFoundError(f"no deployment record in {directory}")
    for path in reversed(paths):
        record = json.loads(path.read_text(encoding="utf-8"))
        if rollback_by_digest.every_service_released(record):
            return path, record
    raise LookupError(f"no deployment record in {directory} in which every service it lists has one route serving 100% "
                      "(a split, canary, record is never read: DI-198)")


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


def frontend_checks(host: str, health: dict, ready: dict, commit: str) -> list[Check]:
    return [
        _equals(host, "/health commit", health, "commit", commit),
        _equals(host, "/ready status", ready, "status", "ready"),
        _equals(host, "/ready api_status", ready, "api_status", "ready"),
    ]


def run_probe(api: str, frontend: str, commit: str) -> list[Check]:
    return [
        *api_checks(api, fetch(api, "/health"), fetch(api, "/ready"), commit),
        *frontend_checks(frontend, fetch(frontend, "/health"), fetch(frontend, "/ready"), commit),
    ]


def summary_markdown(report: dict) -> str:
    lines = [
        "## Synthetic probe",
        "",
        f"Probed {report['probed_utc']} against the commit of `{report['record']}`: `{report['commit']}`.",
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
    parser.add_argument("--json", type=Path, help="also write the record to this file")
    args = parser.parse_args(argv)

    try:
        record_path, record = latest_record(args.records)
    except (FileNotFoundError, LookupError) as error:
        parser.error(str(error))
    commit = record.get("commit")
    if not isinstance(commit, str):
        parser.error(f"{record_path.name} names no commit")
    checks = run_probe(args.api, args.frontend, commit)
    report = {
        "probed_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "record": record_path.name,
        "commit": commit,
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
