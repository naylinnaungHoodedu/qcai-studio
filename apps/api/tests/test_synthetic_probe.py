"""The external synthetic probe, offline (Phase 11 design E20; plan Phase 11 I and exit P). Real runs: the workflow.

Per-host checks (M 5.10): the API host's /health and /ready (status, commit, governance_enforced, source_assets equal to
source_assets_approved) and the frontend host's /health and /ready (status, api_status, and the /ready commit once the
frontend's own release record shows one: DI-421), each against the commit its own service reported in the newest
committed deployment record in which that service has one route serving 100% (DI-198: never a split, canary, record; a
release of one service leaves the other at its own earlier release), among the records of the planner's project and
region only (L79-5, SC-11D-33).
A field a host does not report fails as "not yet reported". Read-only GETs only.
Synthetic responses only; nothing here reaches a network.
"""

import importlib.util
import io
import json
from pathlib import Path
import subprocess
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
# Every synthetic record names the planner's default project and region, which the probe reads by default (SC-11D-33).
SCOPE = {"project": probe.rollback_by_digest.DEFAULT_PROJECT, "region": probe.rollback_by_digest.DEFAULT_REGION}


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
    # The frontend /ready carries status, api_origin and api_status (apps/frontend/src/app/ready/route.ts; from DI-421
    # its own commit too, checked as the last test below shows) and none of the API's fields, so an API check there could
    # never pass; each host has its own list.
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
    # Each host's commit comes from its own service's newest release record by name, not from any host.
    assert report["ok"] is True
    assert report["commits"] == {"qcai-api": COMMIT, "qcai-frontend": COMMIT}
    assert report["records"] == {"qcai-api": "2026-11-18T063307Z.json", "qcai-frontend": "2026-11-18T063307Z.json"}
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

    # A release of the frontend alone (as deploy/records holds today): the frontend host is checked against its new
    # commit and the API host against its own earlier release, never against the frontend's (DI-198, SC-11D-31).
    history = _records(tmp_path / "frontend-only")
    (history / "2026-11-19T000000Z.json").write_text(
        json.dumps({**SCOPE, "commit": OTHER_COMMIT, "ok": True, "services": [_entry("qcai-frontend", 100)]}), encoding="utf-8")
    _fake_hosts(monkeypatch, {**bodies, f"{FRONTEND}/health": {**FRONTEND_HEALTH, "commit": OTHER_COMMIT}})
    assert probe.main(["--api", API, "--frontend", FRONTEND, "--records", str(history), "--json", str(record)]) == 0
    report = json.loads(record.read_text(encoding="utf-8"))
    assert report["commits"] == {"qcai-api": COMMIT, "qcai-frontend": OTHER_COMMIT}
    assert report["records"] == {"qcai-api": "2026-11-18T063307Z.json", "qcai-frontend": "2026-11-19T000000Z.json"}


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
    return {**SCOPE, "commit": commit, "ok": True, "services": [_entry("qcai-api", *api), _entry("qcai-frontend", *frontend)]}


def _history(directory: Path, *records: dict) -> Path:
    directory.mkdir(parents=True)
    for number, record in enumerate(records, 1):
        (directory / f"2026-12-0{number}T000000Z.json").write_text(json.dumps(record), encoding="utf-8")
    return directory


def test_each_host_is_checked_against_its_own_services_newest_full_route(tmp_path):
    # DI-198 (P2-12-D-44; SC-11D-31), per service: each host's commit is the one its own service reported in the newest
    # record in which that service has one route serving 100%. A split (canary) record's top-level commit is the
    # incumbent's while the candidate also serves, so it is never read for the split service. The Phase 12 brief's three
    # split sequences (incumbent OTHER_COMMIT, candidate COMMIT, the API split, the frontend at 100% throughout):
    split = _released(OTHER_COMMIT, api=(90, 10))
    for name, records, api, frontend in (
        ("two-splits", (_released(OTHER_COMMIT), split, split), ("2026-12-01T000000Z.json", OTHER_COMMIT),
         ("2026-12-03T000000Z.json", OTHER_COMMIT)),
        ("promoted", (_released(OTHER_COMMIT), split, _released(COMMIT)), ("2026-12-03T000000Z.json", COMMIT),
         ("2026-12-03T000000Z.json", COMMIT)),
        ("rolled-back", (_released(OTHER_COMMIT), split, _released(OTHER_COMMIT)), ("2026-12-03T000000Z.json", OTHER_COMMIT),
         ("2026-12-03T000000Z.json", OTHER_COMMIT)),
    ):
        assert probe.release_commits(_history(tmp_path / name, *records)) == {"qcai-api": api, "qcai-frontend": frontend}, name
    # A release of the frontend alone names the frontend's commit; the API stays at its own earlier release.
    frontend_only = {**SCOPE, "commit": COMMIT, "ok": True, "services": [_entry("qcai-frontend", 100)]}
    assert probe.release_commits(_history(tmp_path / "frontend-only", _released(OTHER_COMMIT), frontend_only)) == {
        "qcai-api": ("2026-12-01T000000Z.json", OTHER_COMMIT), "qcai-frontend": ("2026-12-02T000000Z.json", COMMIT)}
    # A service's own /health, /ready or provenance commit is read before the record's top-level commit.
    own = _released(COMMIT)
    own["services"][0]["health"] = {"status": "ok", "commit": OTHER_COMMIT}
    assert probe.release_commits(_history(tmp_path / "own", own)) == {
        "qcai-api": ("2026-12-01T000000Z.json", OTHER_COMMIT), "qcai-frontend": ("2026-12-01T000000Z.json", COMMIT)}
    # A split of the frontend alone is skipped for the frontend only; a record that lists no service, or a service whose
    # traffic was not read, shows that service nothing serving.
    frontend_split = _released(COMMIT, frontend=(50, 50))
    assert probe.release_commits(_history(tmp_path / "frontend", _released(OTHER_COMMIT), frontend_split)) == {
        "qcai-api": ("2026-12-02T000000Z.json", COMMIT), "qcai-frontend": ("2026-12-01T000000Z.json", OTHER_COMMIT)}
    empty, unread = {**SCOPE, "commit": COMMIT, "ok": True, "services": []}, _released(COMMIT, api=())
    assert probe.release_commits(_history(tmp_path / "unread", _released(OTHER_COMMIT), empty, unread)) == {
        "qcai-api": ("2026-12-01T000000Z.json", OTHER_COMMIT), "qcai-frontend": ("2026-12-03T000000Z.json", COMMIT)}
    # A refused attempt records a refusal, not a release: never read, even with every service at 100%.
    attempt = {**_released(COMMIT), "kind": "refused_attempt"}
    assert probe.release_commits(_history(tmp_path / "attempt", _released(OTHER_COMMIT), attempt)) == {
        "qcai-api": ("2026-12-01T000000Z.json", OTHER_COMMIT), "qcai-frontend": ("2026-12-01T000000Z.json", OTHER_COMMIT)}
    # latest_record without a service keeps its reading: the newest record in which every service it lists has one route
    # serving 100% (a one-service record among them); with a service, that service's own newest release.
    assert probe.latest_record(_history(tmp_path / "every", _released(OTHER_COMMIT), frontend_only))[0].name == "2026-12-02T000000Z.json"
    assert probe.latest_record(_history(tmp_path / "split-last", _released(OTHER_COMMIT), split))[0].name == "2026-12-01T000000Z.json"
    assert probe.latest_record(_history(tmp_path / "api", _released(OTHER_COMMIT), frontend_only), "qcai-api")[0].name == (
        "2026-12-01T000000Z.json")
    # A service with no such record, or whose record cannot show one commit: the probe stops (exit 2), never falling back
    # to the newest file.
    short = _released(COMMIT)
    short["services"][0]["health"] = {"status": "ok", "commit": COMMIT[:12]}  # a /health that reports a short commit
    for name, records, message in (
        ("none", (split, split), "in which qcai-api has one route serving 100%"),
        ("failed", ({**_released(COMMIT), "ok": False},), "its checks failed"),
        ("short", (short,), "names no full commit for qcai-api"),
    ):
        directory = _history(tmp_path / name, *records)
        with pytest.raises(LookupError, match=message):
            probe.release_commits(directory)
        with pytest.raises(SystemExit) as stopped:
            probe.main(["--api", API, "--frontend", FRONTEND, "--records", str(directory)])
        assert stopped.value.code == 2, name


def test_the_probe_reads_only_the_releases_of_its_project_and_region(monkeypatch, tmp_path):
    # L79-5 (SC-11D-33): each service's history is scoped to one project and region before its release is chosen, as the
    # planner and PD-123 scope theirs (rollback_by_digest.scoped_records). A newer release record of another project, of
    # another region, or naming neither, was read as the release, so a host was checked against another deployment's
    # commit. The probe reads the planner's default project and region unless --project and --region name others.
    rollback = probe.rollback_by_digest
    other_project = {**_released(COMMIT), "project": "other-placeholder-project"}
    other_region = {**_released(COMMIT), "region": "other-placeholder-region"}
    unscoped = {key: value for key, value in _released(COMMIT).items() if key not in SCOPE}
    older = {service: ("2026-12-01T000000Z.json", OTHER_COMMIT) for service in rollback.SERVICES}
    for name, newer in (("project", other_project), ("region", other_region), ("unscoped", unscoped)):
        directory = _history(tmp_path / name, _released(OTHER_COMMIT), newer)
        assert probe.release_commits(directory) == older, name
        assert probe.latest_record(directory)[0].name == "2026-12-01T000000Z.json", name
        assert probe.latest_record(directory, "qcai-api")[0].name == "2026-12-01T000000Z.json", name
    newer = {service: ("2026-12-02T000000Z.json", COMMIT) for service in rollback.SERVICES}
    assert probe.release_commits(tmp_path / "project", "other-placeholder-project", rollback.DEFAULT_REGION) == newer
    assert probe.release_commits(tmp_path / "region", rollback.DEFAULT_PROJECT, "other-placeholder-region") == newer
    # main takes the scope from --project and --region; with no release in it the probe stops (exit 2), never reading
    # another project's newer record.
    bodies = {f"{API}/health": API_HEALTH, f"{API}/ready": API_READY, f"{FRONTEND}/health": FRONTEND_HEALTH,
              f"{FRONTEND}/ready": FRONTEND_READY}
    _fake_hosts(monkeypatch, bodies)
    record = tmp_path / "probe.json"
    assert probe.main(["--api", API, "--frontend", FRONTEND, "--records", str(tmp_path / "project"),
                       "--project", "other-placeholder-project", "--json", str(record)]) == 0
    assert json.loads(record.read_text(encoding="utf-8"))["records"] == {service: name for service, (name, _) in newer.items()}
    only_other = _history(tmp_path / "only-other", other_project)
    with pytest.raises(LookupError, match="in which qcai-api has one route serving 100%"):
        probe.release_commits(only_other)
    with pytest.raises(SystemExit) as stopped:
        probe.main(["--api", API, "--frontend", FRONTEND, "--records", str(only_other)])
    assert stopped.value.code == 2


def test_the_probe_loads_and_reads_the_committed_releases_with_the_standard_library_only(tmp_path):
    # L79-2 (R79-01, SC-11D-32): .github/workflows/synthetic-probe.yml installs no package, and the planner the probe
    # imports reads a qcai-api manifest through corpus governance (the app package, with pydantic and fastapi) at the call,
    # never at load. Without site-packages (-I -S) the probe loads and reads the committed records' releases, and none of
    # those modules is loaded.
    code = "\n".join((
        "import json, sys",
        f"sys.path.insert(0, {str(REPO_ROOT / 'scripts')!r})",
        "import synthetic_probe",
        "releases = synthetic_probe.release_commits(synthetic_probe.DEFAULT_RECORDS)",
        "heavy = ('pydantic', 'fastapi', 'sqlalchemy', 'app.core.config', 'app.core.corpus_governance', 'app.core.manifest_v2')",
        "loaded = sorted(name for name in sys.modules if name in heavy or name.split('.')[0] in heavy)",
        "try:",
        "    import pydantic",
        "except ImportError:",
        "    installed = False",
        "else:",
        "    installed = True",
        "print(json.dumps({'loaded': loaded, 'pydantic_importable': installed, 'services': sorted(releases)}))",
    ))
    completed = subprocess.run([sys.executable, "-I", "-S", "-c", code], cwd=tmp_path, capture_output=True, text=True,
                               timeout=120)
    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout) == {"loaded": [], "pydantic_importable": False,
                                            "services": sorted(probe.rollback_by_digest.SERVICES)}


def test_the_runbook_and_the_test_strategy_state_the_per_service_rule_and_its_stops():
    # SC-11D-31 per service (P2-12-D-44 amendment (5)): the record's top-level commit stands in only for a passing record
    # whose entry names none, and a failing one stops the probe, as release_commits does above.
    runbook = " ".join((REPO_ROOT / "infra" / "cloudrun" / "deployment.md").read_text(encoding="utf-8").split())
    assert ("the commit that service reported (its `/health`, `/ready` or provenance commit; the record's top-level commit "
            "only for a passing record whose entry names none)") in runbook
    assert ("With no such record for a service, one whose commits disagree, one whose commit is not a full 40-character "
            "commit (a short `/health` commit, for one), or a failing one whose entry names no commit, the probe stops "
            "(exit 2).") in runbook
    doc = " ".join((probe.__doc__ or "").split())
    assert ("With no such record for a service, or no one full commit for it (commits that disagree, or a short one), the "
            "probe stops (exit 2).") in doc
    assert "else the record's)" not in runbook
    strategy = " ".join((REPO_ROOT / "docs" / "testing" / "test-strategy.md").read_text(encoding="utf-8").split())
    assert ("slice 11-D (DI-198, SC-11D-31, P2-12-D-44 amendment (5)): per service, the record is the newest in which that "
            "host's own service has one route serving 100%, never a split (canary) record of that service, and the commit "
            "is the one that service reported there (the record's top-level commit only for a passing record whose entry "
            "names none), and with no such record, or no commit, for a service the probe stops)") in strategy
    assert "the record is the newest in which every service it lists has one route serving 100%" not in strategy


def test_the_frontend_ready_commit_is_checked_once_its_release_record_shows_one(monkeypatch, tmp_path, capsys):
    # DI-421 (PD-252): a frontend image built with DI-421 reports its own commit (GIT_SHA) on /ready as on /health; one
    # built before it reports none, and its record shows none. The /ready commit is checked only once the frontend's own
    # newest release record shows one, so an earlier image is never failed for it, and a later /ready that drops it, or
    # names another commit (the API's, in a mixed release), fails.
    ready = {**FRONTEND_READY, "commit": COMMIT}
    assert [check.name for check in probe.frontend_checks(FRONTEND, _ok(FRONTEND_HEALTH), _ok(ready), COMMIT)] == [
        "/health commit", "/ready status", "/ready api_status"]
    checks = probe.frontend_checks(FRONTEND, _ok(FRONTEND_HEALTH), _ok(ready), COMMIT, ready_commit=True)
    assert [check.name for check in checks] == ["/health commit", "/ready status", "/ready commit", "/ready api_status"]
    assert all(check.ok for check in checks)
    for body, detail in (({**ready, "commit": OTHER_COMMIT}, f"reports {OTHER_COMMIT!r}, expected {COMMIT!r}"),
                         (FRONTEND_READY, "not yet reported")):
        assert _failed(probe.frontend_checks(FRONTEND, _ok(FRONTEND_HEALTH), _ok(body), COMMIT, ready_commit=True)) == {
            (FRONTEND, "/ready commit"): detail}

    # The record decides: the frontend's own newest release record (never the API's entry, never a split record of the
    # frontend, never the newest record of every service: an API canary leaves the frontend's own release the one read),
    # and a newer record of an earlier image (a rollback) turns the check off again.
    def showing(service_index: int, **routes) -> dict:
        released = _released(COMMIT, **routes)
        released["services"][service_index]["ready"] = {"status": "ready", "commit": COMMIT, "api_status": "ready"}
        return released

    shown, api_shown, split_shown = showing(1), showing(0), showing(1, frontend=(50, 50))
    frontend_only = {**SCOPE, "commit": COMMIT, "ok": True, "services": [
        {**_entry("qcai-frontend", 100), "ready": {"status": "ready", "commit": COMMIT, "api_status": "ready"}}]}
    for name, records, expected in (
        ("before", (_released(COMMIT),), False),
        ("after", (_released(COMMIT), shown), True),
        ("api-entry", (api_shown,), False),
        ("split", (_released(COMMIT), split_shown), False),
        ("rolled-back", (shown, _released(COMMIT)), False),
        ("api-canary", (_released(COMMIT), showing(1, api=(90, 10))), True),
        ("rolled-back-in-api-canary", (shown, _released(COMMIT, api=(90, 10))), False),
        ("frontend-only", (_released(COMMIT), frontend_only), True),
    ):
        assert probe.ready_commit_recorded(_history(tmp_path / name, *records), "qcai-frontend") is expected, name
    # Only the records of the probe's project and region decide (SC-11D-33), as release_commits reads them.
    rollback, other = probe.rollback_by_digest, "other-placeholder-project"
    elsewhere = _history(tmp_path / "elsewhere", _released(COMMIT), {**shown, "project": other})
    assert probe.ready_commit_recorded(elsewhere, "qcai-frontend") is False
    assert probe.ready_commit_recorded(elsewhere, "qcai-frontend", other, rollback.DEFAULT_REGION) is True
    other_region = _history(tmp_path / "other-region", _released(COMMIT), {**shown, "region": "other-placeholder-region"})
    assert probe.ready_commit_recorded(other_region, "qcai-frontend") is False
    assert probe.ready_commit_recorded(other_region, "qcai-frontend", rollback.DEFAULT_PROJECT, "other-placeholder-region")
    here = _history(tmp_path / "here", {**_released(COMMIT), "project": other}, shown)
    assert probe.ready_commit_recorded(here, "qcai-frontend", other, rollback.DEFAULT_REGION) is False

    # main, end to end: no check before, a failing one when the /ready commit is missing, a passing one when it is there.
    bodies = {f"{API}/health": API_HEALTH, f"{API}/ready": API_READY, f"{FRONTEND}/health": FRONTEND_HEALTH,
              f"{FRONTEND}/ready": FRONTEND_READY}
    _fake_hosts(monkeypatch, bodies)
    report_path = tmp_path / "probe.json"
    assert probe.main(["--api", API, "--frontend", FRONTEND, "--records", str(tmp_path / "before"),
                       "--json", str(report_path)]) == 0
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert [check["name"] for check in report["checks"] if check["host"] == FRONTEND] == [
        "/health commit", "/ready status", "/ready api_status"]
    capsys.readouterr()
    assert probe.main(["--api", API, "--frontend", FRONTEND, "--records", str(tmp_path / "after")]) == 1
    assert f"::error title=Synthetic probe::{FRONTEND} /ready commit: not yet reported" in capsys.readouterr().err
    _fake_hosts(monkeypatch, {**bodies, f"{FRONTEND}/ready": ready})
    assert probe.main(["--api", API, "--frontend", FRONTEND, "--records", str(tmp_path / "after"),
                       "--json", str(report_path)]) == 0
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert {"host": FRONTEND, "name": "/ready commit", "ok": True, "detail": repr(COMMIT)} in report["checks"]
    # main passes --project and --region to the gate: another project's record that shows a /ready commit turns the
    # check on for that project, and the default project's newer one never turns it on for another.
    assert probe.main(["--api", API, "--frontend", FRONTEND, "--records", str(elsewhere), "--project", other,
                       "--json", str(report_path)]) == 0
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert {"host": FRONTEND, "name": "/ready commit", "ok": True, "detail": repr(COMMIT)} in report["checks"]
    _fake_hosts(monkeypatch, bodies)
    assert probe.main(["--api", API, "--frontend", FRONTEND, "--records", str(here), "--project", other,
                       "--json", str(report_path)]) == 0
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert [check["name"] for check in report["checks"] if check["host"] == FRONTEND] == [
        "/health commit", "/ready status", "/ready api_status"]

    # A region other than the default, through main (Codex's R86-01 and R86-02): one project, two regions whose releases
    # and gates differ. In the selected region a release of both services at COMMIT is followed by a release of the
    # frontend alone at OTHER_COMMIT whose /ready shows it, so the API is checked against COMMIT and the frontend against
    # OTHER_COMMIT, its /ready commit included; the default region (another commit, the opposite gate) is never read for
    # it. A newer release there of the frontend alone to an image built before DI-421 turns the check off again.
    region, third = "other-placeholder-region", "c" * 40

    def in_region(record: dict) -> dict:
        return {**record, "region": region}

    def frontend_release(commit: str, ready_commit: bool) -> dict:
        ready = {"status": "ready", "api_status": "ready", **({"commit": commit} if ready_commit else {})}
        return in_region({**SCOPE, "commit": commit, "ok": True,
                          "services": [{**_entry("qcai-frontend", 100), "ready": ready}]})

    def probe_region(directory: Path, frontend_health: dict, frontend_ready: dict) -> tuple[int, dict, list, list]:
        _fake_hosts(monkeypatch, {**bodies, f"{FRONTEND}/health": frontend_health, f"{FRONTEND}/ready": frontend_ready})
        code = probe.main(["--api", API, "--frontend", FRONTEND, "--records", str(directory), "--region", region,
                           "--json", str(report_path)])
        report = json.loads(report_path.read_text(encoding="utf-8"))
        failed = [(check["host"], check["name"], check["detail"]) for check in report["checks"] if not check["ok"]]
        return code, report, failed, [check["name"] for check in report["checks"] if check["host"] == FRONTEND]

    on = _history(tmp_path / "region-on", in_region(_released(COMMIT)), frontend_release(OTHER_COMMIT, True),
                  _released(third))
    moved = {**FRONTEND_HEALTH, "commit": OTHER_COMMIT}
    code, report, failed, names = probe_region(on, moved, {**FRONTEND_READY, "commit": OTHER_COMMIT})
    assert (code, failed) == (0, []) and names == ["/health commit", "/ready status", "/ready commit", "/ready api_status"]
    assert report["records"] == {"qcai-api": "2026-12-01T000000Z.json", "qcai-frontend": "2026-12-02T000000Z.json"}
    assert report["commits"] == {"qcai-api": COMMIT, "qcai-frontend": OTHER_COMMIT}
    for live, detail in (({**FRONTEND_READY, "commit": COMMIT}, f"reports {COMMIT!r}, expected {OTHER_COMMIT!r}"),
                         (FRONTEND_READY, "not yet reported")):
        code, _report, failed, _names = probe_region(on, moved, live)
        assert (code, failed) == (1, [(FRONTEND, "/ready commit", detail)]), detail
    default_on = _released(third)
    default_on["services"][1]["ready"] = {"status": "ready", "commit": third, "api_status": "ready"}
    off = _history(tmp_path / "region-off", in_region(_released(COMMIT)), frontend_release(OTHER_COMMIT, True),
                   frontend_release(COMMIT, False), default_on)
    code, report, failed, names = probe_region(off, FRONTEND_HEALTH, FRONTEND_READY)
    assert (code, failed) == (0, []) and names == ["/health commit", "/ready status", "/ready api_status"]
    assert report["records"] == {"qcai-api": "2026-12-01T000000Z.json", "qcai-frontend": "2026-12-03T000000Z.json"}
