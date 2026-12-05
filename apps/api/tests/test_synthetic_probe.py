"""The external synthetic probe, offline (Phase 11 design E20; plan Phase 11 I and exit P). Real runs: the workflow.

Per-host checks (M 5.10): the API host's /health and /ready (status, commit, governance_enforced, source_assets equal to
source_assets_approved) and the frontend host's /health and /ready (status, api_status), each commit against the newest
committed deployment record in which every service has one route serving 100% (DI-198: never a split, canary, record).
A field a host does not report fails as "not yet reported". Read-only GETs only.
Synthetic responses only; nothing here reaches a network.
"""

import importlib.util
import io
import json
from pathlib import Path
import sys
import urllib.error

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location("synthetic_probe", REPO_ROOT / "scripts" / "synthetic_probe.py")
probe = importlib.util.module_from_spec(_spec)
sys.modules["synthetic_probe"] = probe  # dataclasses looks the module up while building its classes
_spec.loader.exec_module(probe)

COMMIT = "95336ed886c620d9a639ef0250daa99c1fcf1549"
OTHER_COMMIT = "27ff1da105ed3d6fa7836b5994e23c4fe3338cbf"
API = "https://api.example.test"
FRONTEND = "https://www.example.test"
API_HEALTH = {"status": "ok", "app": "QC+AI Learning API", "environment": "production", "commit": COMMIT}
API_READY = {"status": "ready", "database": "ok", "commit": COMMIT, "governance_enforced": True, "source_assets": 3,
             "source_assets_approved": 3, "corpus_version": "sha256:" + "a" * 64}
FRONTEND_HEALTH = {"status": "ok", "app": "QC+AI Studio Frontend", "environment": "production", "commit": COMMIT}
FRONTEND_READY = {"status": "ready", "api_origin": API, "api_status": "ready"}


def _ok(body: dict) -> dict:
    return {"http_status": 200, "body": body}


def _failed(checks) -> dict[tuple[str, str], str]:
    return {(check.host, check.name): check.detail for check in checks if not check.ok}


def test_missing_field_fails_as_not_yet_reported():
    # Today's production shape (f0beef5): /ready has no source_assets_approved. Each missing field fails, never passes.
    production = {key: value for key, value in API_READY.items() if key != "source_assets_approved"}
    checks = probe.api_checks(API, _ok(API_HEALTH), _ok(production), COMMIT)
    assert _failed(checks) == {(API, "/ready source_assets == source_assets_approved"): "source_assets_approved not yet reported"}

    for key in ("commit", "governance_enforced", "status"):
        ready = {name: value for name, value in API_READY.items() if name != key}
        assert _failed(probe.api_checks(API, _ok(API_HEALTH), _ok(ready), COMMIT)) == {(API, f"/ready {key}"): "not yet reported"}
    no_commit = {key: value for key, value in API_HEALTH.items() if key != "commit"}
    assert _failed(probe.api_checks(API, _ok(no_commit), _ok(API_READY), COMMIT)) == {(API, "/health commit"): "not yet reported"}
    no_api_status = {"status": "ready", "api_origin": API}
    assert _failed(probe.frontend_checks(FRONTEND, _ok(FRONTEND_HEALTH), _ok(no_api_status), COMMIT)) == {
        (FRONTEND, "/ready api_status"): "not yet reported"
    }
    # Both counts missing, and a response that could not be read at all.
    bare = {"status": "ready", "commit": COMMIT, "governance_enforced": True}
    assert _failed(probe.api_checks(API, _ok(API_HEALTH), _ok(bare), COMMIT))[(API, "/ready source_assets == source_assets_approved")] == (
        "source_assets and source_assets_approved not yet reported"
    )
    unreadable = probe.api_checks(API, {"error": "URLError: timed out"}, {"error": "URLError: timed out"}, COMMIT)
    assert all(not check.ok and check.detail == "could not be read (URLError: timed out)" for check in unreadable) and len(unreadable) == 5


def test_api_and_frontend_hosts_use_their_own_checks():
    # The frontend /ready carries only status, api_origin and api_status (apps/frontend/src/app/ready/route.ts), so an
    # API check there could never pass; each host has its own list.
    api = probe.api_checks(API, _ok(API_HEALTH), _ok(API_READY), COMMIT)
    frontend = probe.frontend_checks(FRONTEND, _ok(FRONTEND_HEALTH), _ok(FRONTEND_READY), COMMIT)
    assert [check.name for check in api] == ["/health commit", "/ready status", "/ready commit", "/ready governance_enforced",
                                             "/ready source_assets == source_assets_approved"]
    assert [check.name for check in frontend] == ["/health commit", "/ready status", "/ready api_status"]
    assert all(check.ok for check in api + frontend)
    # The frontend's own /ready passes its checks with none of the API fields.
    route = (REPO_ROOT / "apps" / "frontend" / "src" / "app" / "ready" / "route.ts").read_text(encoding="utf-8")
    assert "api_status" in route and "governance_enforced" not in route and "source_assets" not in route

    # Each value is compared strictly: another commit, governance off (or 1), unequal or non-integer counts, an API that
    # the frontend reports as not ready, and a 503 /ready with status "degraded" all fail.
    cases = [
        ("api", "/health commit", {"health": {**API_HEALTH, "commit": OTHER_COMMIT}}),
        ("api", "/ready commit", {"ready": {**API_READY, "commit": OTHER_COMMIT}}),
        ("api", "/ready governance_enforced", {"ready": {**API_READY, "governance_enforced": False}}),
        ("api", "/ready governance_enforced", {"ready": {**API_READY, "governance_enforced": 1}}),
        ("api", "/ready source_assets == source_assets_approved", {"ready": {**API_READY, "source_assets": 2}}),
        ("api", "/ready source_assets == source_assets_approved", {"ready": {**API_READY, "source_assets": True, "source_assets_approved": True}}),
        ("frontend", "/health commit", {"health": {**FRONTEND_HEALTH, "commit": "unknown"}}),
        ("frontend", "/ready api_status", {"ready": {**FRONTEND_READY, "api_status": "building"}}),
    ]
    for host, name, change in cases:
        if host == "api":
            checks = probe.api_checks(API, _ok(change.get("health", API_HEALTH)), _ok(change.get("ready", API_READY)), COMMIT)
        else:
            checks = probe.frontend_checks(FRONTEND, _ok(change.get("health", FRONTEND_HEALTH)), _ok(change.get("ready", FRONTEND_READY)), COMMIT)
        assert list(_failed(checks)) == [(API if host == "api" else FRONTEND, name)], (host, name, change)
    degraded = {"http_status": 503, "body": {"status": "degraded", "database": "unavailable", "commit": COMMIT,
                                             "governance_enforced": True}}
    failed = _failed(probe.api_checks(API, _ok(API_HEALTH), degraded, COMMIT))
    assert failed[(API, "/ready status")] == "reports 'degraded', expected 'ready'"


class _Response(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _fake_hosts(monkeypatch, bodies: dict[str, dict | int]) -> list:
    requests = []

    def urlopen(request, timeout=None):
        requests.append(request)
        body = bodies[request.full_url]
        if isinstance(body, int):
            raise urllib.error.HTTPError(request.full_url, body, "Service Unavailable", {}, io.BytesIO(b'{"status": "degraded"}'))
        return _Response(json.dumps(body).encode("utf-8"))

    monkeypatch.setattr(probe.urllib.request, "urlopen", urlopen)
    return requests


def _records(tmp_path: Path) -> Path:
    directory = tmp_path / "records"
    directory.mkdir(parents=True)
    for name, commit in (("2026-11-17T124046Z.json", OTHER_COMMIT), ("2026-11-18T063307Z.json", COMMIT)):
        (directory / name).write_text(json.dumps(_released(commit)), encoding="utf-8")
    return directory


def test_probe_makes_only_get_requests(monkeypatch, tmp_path, capsys):
    bodies = {f"{API}/health": API_HEALTH, f"{API}/ready": API_READY, f"{FRONTEND}/health": FRONTEND_HEALTH,
              f"{FRONTEND}/ready": FRONTEND_READY}
    requests = _fake_hosts(monkeypatch, bodies)
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    record = tmp_path / "probe.json"

    assert probe.main(["--api", API, "--frontend", FRONTEND, "--records", str(_records(tmp_path)), "--json", str(record)]) == 0

    # Four GETs with no body, to the two paths on the two hosts, and nothing else.
    assert [(request.get_method(), request.full_url, request.data) for request in requests] == [
        ("GET", url, None) for url in bodies
    ]
    assert all("Cookie" not in request.headers and "Authorization" not in request.headers for request in requests)
    report = json.loads(record.read_text(encoding="utf-8"))
    # The commit comes from the newest record by name, not from any host.
    assert (report["ok"], report["commit"], report["record"]) == (True, COMMIT, "2026-11-18T063307Z.json")
    assert "Every check passed." in summary.read_text(encoding="utf-8")
    with pytest.raises(ValueError):
        probe.fetch(API, "/api/tutor/turns")

    # A 503 /ready is read, and the run exits 1 with an error line per failed check.
    _fake_hosts(monkeypatch, {**bodies, f"{API}/ready": 503})
    monkeypatch.delenv("GITHUB_STEP_SUMMARY")
    assert probe.main(["--api", API, "--frontend", FRONTEND, "--records", str(_records(tmp_path / "again"))]) == 1
    errors = capsys.readouterr().err
    assert f"::error title=Synthetic probe::{API} /ready status: reports 'degraded', expected 'ready'" in errors
    assert f"::error title=Synthetic probe::{API} /ready commit: not yet reported" in errors


def test_the_workflow_is_dispatch_only_read_only_and_tag_pinned_like_main():
    text = (REPO_ROOT / ".github" / "workflows" / "synthetic-probe.yml").read_text(encoding="utf-8").replace("\r\n", "\n")
    workflow = yaml.safe_load(text)
    monitor = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "domain-monitor.yml").read_text(encoding="utf-8"))

    assert workflow[True] == {"workflow_dispatch": None}  # PyYAML reads the bare key `on` as True; no schedule (DI-156)
    assert workflow["permissions"] == {"contents": "read"} and all("permissions" not in job for job in workflow["jobs"].values())
    steps = [step for job in workflow["jobs"].values() for step in job["steps"]]
    runs = [step["run"] for step in steps if "run" in step]
    assert runs and all("${{" not in run for run in runs)
    assert "--api https://api.qantumlearn.academy" in runs[0] and "--frontend https://qantumlearn.academy" in runs[0]
    # The actions are pinned exactly as the rest of main pins them (design E17h: 11-E pins every step present at its merge).
    pinned = {step["uses"] for job in monitor["jobs"].values() for step in job["steps"] if "uses" in step}
    assert {step["uses"] for step in steps if "uses" in step} <= pinned


def _entry(service: str, *percents: int) -> dict:
    """A record's service entry whose routes serve the given percents (a split when there are two)."""
    return {"service": service, "traffic": [{"revision": f"{service}-{index}", "percent": percent,
                                             "image_digest": f"registry.example.test/p/{service}@sha256:{str(index) * 64}"}
                                            for index, percent in enumerate(percents)]}


def _released(commit: str, api=(100,), frontend=(100,)) -> dict:
    return {"commit": commit, "ok": True, "services": [_entry("qcai-api", *api), _entry("qcai-frontend", *frontend)]}


def _history(directory: Path, *records: dict) -> Path:
    directory.mkdir(parents=True)
    for number, record in enumerate(records, 1):
        (directory / f"2026-12-0{number}T000000Z.json").write_text(json.dumps(record), encoding="utf-8")
    return directory


def test_the_record_is_the_newest_in_which_every_service_has_one_full_route(tmp_path):
    # DI-198 (P2-12-D-44): a split (canary) record's top-level commit is the incumbent's while the candidate also serves,
    # so it never names what every host serves. The Phase 12 brief's three split sequences (incumbent OTHER_COMMIT,
    # candidate COMMIT): two consecutive splits, a split then the candidate at 100%, a split then the incumbent back.
    split = _released(OTHER_COMMIT, api=(90, 10))
    for name, records, expected in (
        ("two-splits", (_released(OTHER_COMMIT), split, split), ("2026-12-01T000000Z.json", OTHER_COMMIT)),
        ("promoted", (_released(OTHER_COMMIT), split, _released(COMMIT)), ("2026-12-03T000000Z.json", COMMIT)),
        ("rolled-back", (_released(OTHER_COMMIT), split, _released(OTHER_COMMIT)), ("2026-12-03T000000Z.json", OTHER_COMMIT)),
    ):
        path, record = probe.latest_record(_history(tmp_path / name, *records))
        assert (path.name, record["commit"]) == expected, name
    # Every service the record lists: a split of the frontend alone is skipped too, and a record of one service at 100%
    # (a release of that service alone) is read.
    frontend_split = _released(COMMIT, frontend=(50, 50))
    one_service = {"commit": COMMIT, "ok": True, "services": [_entry("qcai-frontend", 100)]}
    assert probe.latest_record(_history(tmp_path / "frontend", _released(OTHER_COMMIT), frontend_split))[1]["commit"] == OTHER_COMMIT
    assert probe.latest_record(_history(tmp_path / "one", _released(OTHER_COMMIT), one_service))[0].name == "2026-12-02T000000Z.json"
    # A record that lists no service, or a service whose traffic was not read, shows nothing serving: never read.
    empty, unread = {"commit": COMMIT, "ok": True, "services": []}, _released(COMMIT, api=())
    assert probe.latest_record(_history(tmp_path / "unread", _released(OTHER_COMMIT), empty, unread))[1]["commit"] == OTHER_COMMIT
    # No such record: the probe stops (exit 2), never falling back to the newest file.
    directory = _history(tmp_path / "none", split, split)
    with pytest.raises(LookupError, match="every service it lists has one route serving 100%"):
        probe.latest_record(directory)
    with pytest.raises(SystemExit) as stopped:
        probe.main(["--api", API, "--frontend", FRONTEND, "--records", str(directory)])
    assert stopped.value.code == 2
