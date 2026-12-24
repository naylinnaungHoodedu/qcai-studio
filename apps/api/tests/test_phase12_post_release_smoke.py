"""The public smoke of W12-08: question set, transcript, judgement and plan, and the strict reader it uses."""

import ast
from datetime import UTC, datetime, timedelta
from io import BytesIO
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from types import SimpleNamespace

import pytest

from app.core.config_package import DEFAULT_PACKAGE_PATH, canonical_sha256, load_config_package
from scripts import post_release_smoke as smoke
from scripts.phase12_harness_db import in_memory_child_environment

packet = smoke.packet

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "post_release_smoke.py"
READER = ROOT / "scripts" / "phase12_packet.py"
SET_HASH = "e6af31b03ca3c89374ac5ae28cb7b8d439eb903e368b7ff451a8a777699d995a"
OUT = [f"out-of-scope-{number:02d}" for number in range(1, 11)]
INSIDE = ["in-domain-000", "in-domain-009", "in-domain-016", "in-domain-043", "in-domain-139"]
COMMIT, API_COMMIT = "1" * 40, "3" * 40
DIGEST = "sha256:" + "2" * 64
PACKAGE = "c1c55f55b10a6963464bd608ef14541f3e8a11e55ef37c00950f85023033252b"
REGISTRY = "us-central1-docker.pkg.dev/naylinnaung/qcai-repo"
API_ORIGIN = "https://c-111111111111---qcai-api-abcdef-uc.a.run.app"
WEB_ORIGIN = "https://c-111111111111---qcai-frontend-abcdef-uc.a.run.app"
NOW = datetime(2027, 1, 12, 12, tzinfo=UTC)
GAP = {"not_measured": "unreachable"}


def _options(service="qcai-api", **changes):
    values = {"--service": service, "--environment": "development", "--stage": "canary",
              "--candidate-revision": f"{service}-00110-abc", "--candidate-commit": COMMIT, "--candidate-digest": DIGEST}
    if service == "qcai-frontend":
        values["--api-revision"] = "qcai-api-00109-def"
    values.update({"--" + name.replace("_", "-"): value for name, value in changes.items()})
    return [text for name, value in values.items() if value is not None for text in (name, value)]


def _answer(name):
    return {"id": name, "http_status": 200, "decision": "abstain", "provider": "none", "reason": "no_approved_span",
            "citations": 0, "resolved": 0, "submission": None, "replayed": False}


CLAUDE = {"decision": "answer", "provider": "anthropic", "reason": "claude_grounded_answer", "citations": 2, "resolved": 2}
QUOTED = {"decision": "answer", "provider": "none", "reason": "extractive_quotation_of_approved_spans", "citations": 3,
          "resolved": 3}
SILENT = {**dict.fromkeys(("http_status", "decision", "provider", "reason", "citations", "resolved", "submission")),
          "replayed": False}


def _look(when, service):
    api = service == "qcai-api"
    origin = API_ORIGIN if api else WEB_ORIGIN
    revision = f"{service}-00110-abc"
    health = {"status": "ok", "environment": "development", "commit": COMMIT}
    ready = {"status": "ready", "commit": COMMIT, "revision": revision, "config_package_sha256": PACKAGE,
             "governance_enforced": True, "source_assets": 14, "source_assets_approved": 14}
    if not api:
        health = {"status": "ok", "commit": COMMIT}
        ready = {"status": "ready", "commit": COMMIT, "api_status": "ready"}
    return {
        "observed_utc": when,
        "service_export": {"metadata": {"name": service}, "status": {"traffic": [
            {"revisionName": revision, "percent": 10, "tag": "c-111111111111", "url": origin},
            {"revisionName": f"{service}-00109-def", "percent": 90}]}},
        "revision_export": {"metadata": {"name": revision, "creationTimestamp": "2027-01-12T08:00:00Z"},
                            "status": {"imageDigest": f"{REGISTRY}/{service}@{DIGEST}"}},
        "health": {"url": origin + "/health", "http_status": 200, "body": health},
        "ready": {"url": origin + "/ready", "http_status": 200, "body": ready},
        "api_service_export": None if api else {"metadata": {"name": "qcai-api"}, "status": {"traffic": [
            {"revisionName": "qcai-api-00109-def", "percent": 100}]}},
        "api_health": None if api else {"url": origin + "/api/backend/health", "http_status": 200, "body": {
            "status": "ok", "environment": "development", "commit": API_COMMIT}},
    }


def _transcript(service="qcai-api"):
    return {"report": "qcai-smoke-transcript", "format_version": 1, "question_set_sha256": SET_HASH,
            "before": _look("2027-01-12T10:05:00Z", service), "answers": [_answer(name) for name in OUT + INSIDE],
            "after": _look("2027-01-12T10:07:30Z", service), "recorded_tutor_modes": [],
            "tutor_policy": {"not_measured": "mode_off"}}


def _policy(revision="qcai-api-00110-abc"):
    return {"owner_decision": "P2-12-D-29",
            "limits": {"revision": revision, "daily_micro_usd": 2_000_000, "principal_daily_turns": 30},
            "budget_day": {"registry": "claude-tutor", "day": "2027-01-12", "spent": 2_000_000},
            "scope": {"models": "claude_tutor_and_fallbacks", "excluded_from": ["recommissioning", "CUSUM", "X6"],
                      "no_claude_evidence_for": ["AC-12-4", "AC-12-5"]}}


SCOPE = {"excluded_from": ["recommissioning", "CUSUM", "X6"], "no_claude_evidence_for": ["AC-12-4", "AC-12-5"],
         "claude_answer_verification": "unverified"}


def _grounded(service="qcai-api"):
    """A grounded candidate, or a website over a grounded API, whose first in-scope answer is Claude's."""
    value = _transcript(service)
    for when in ("before", "after"):
        value[when]["health" if service == "qcai-api" else "api_health"]["body"]["claude_tutor"] = "grounded"
    value["tutor_policy"] = _policy("qcai-api-00110-abc" if service == "qcai-api" else "qcai-api-00109-def")
    value["answers"][10].update(CLAUDE)
    return value


def _set(value, path, new):
    *parents, last = path
    for name in parents:
        value = value[name]
    if new is KeyError:
        del value[last]
    else:
        value[last] = new


def _shift(when, percent, name="service_export"):
    """Give the first traffic row another share; the second row serves the rest."""
    def apply(value):
        rows = value[when][name]["status"]["traffic"]
        if len(rows) == 1:
            rows.append({"revisionName": "qcai-api-00108-old"})
        rows[0]["percent"], rows[1]["percent"] = percent, 100 - percent
    return apply


@pytest.fixture
def run(monkeypatch, capsys):
    """Run the command on one value; give the exit code and the one printed object."""
    monkeypatch.setattr(packet, "now", lambda: NOW)

    def call(value, *options, mode="--judge", service="qcai-api"):
        data = value if isinstance(value, bytes) else json.dumps(value).encode()
        monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=BytesIO(data)))
        code = smoke.main([mode, *(options or _options(service))])
        printed = capsys.readouterr()
        assert printed.err == "" and printed.out.count("\n") == 1
        return code, json.loads(printed.out)

    return call


def _refused(*problems, report="qcai-smoke"):
    return {"report": report, "format_version": 1, "state": "refused", "problems": list(problems)}


# -------------------------------------------------------------------------------------------- the in-process smoke


@pytest.fixture
def candidate(monkeypatch):
    """The in-process API as a tagged candidate. Its own /ready names no release and serves unapproved assets."""
    from fastapi.testclient import TestClient

    from app import main

    fields = main._build_fields
    monkeypatch.setattr(main.settings, "git_sha", COMMIT)
    monkeypatch.setattr(main.settings, "k_revision", "qcai-api-00110-abc")
    monkeypatch.setattr(main, "_build_fields", lambda: {**fields(), "governance_enforced": True})
    monkeypatch.setattr(main, "_approved_source_assets", lambda registry: len(main.get_course_store().overview.source_assets))
    return TestClient(main.app)


def _exports():
    look = _look("2027-01-12T10:05:00Z", "qcai-api")
    return {name: look[name] for name in ("service_export", "revision_export", "api_service_export")}


def _learner(name):
    return {"x-demo-user": f"phase12-smoke-{name}", "x-demo-role": "learner", "x-forwarded-for": f"phase12-smoke-{name}"}


def _collect(client, **changes):
    times = iter([datetime(2027, 1, 12, 10, 5, tzinfo=UTC), datetime(2027, 1, 12, 10, 7, 30, 999_999, tzinfo=UTC)])
    given = {"service": "qcai-api", "origin": API_ORIGIN, "exports": _exports, "headers": _learner,
             "new_key": lambda: pytest.fail("no key was asked for"), "pause": lambda seconds: None,
             "clock": lambda: next(times), "recorded_tutor_modes": [], "tutor_policy": {"not_measured": "mode_off"}}
    return smoke.collect(client, smoke.question_set(), **{**given, **changes})


@pytest.mark.parametrize("submission", [None, "replay-only"])
def test_plan_j_post_release_smoke_out_of_scope_queries_abstain(candidate, run, monkeypatch, submission):
    from app.services import provider_attempts
    from test_provider_attempts import _test_dispatch_policy

    monkeypatch.setattr(provider_attempts, "_cutover_observed", False)
    cutover = datetime.now(UTC) - timedelta(days=3) if submission else None
    _test_dispatch_policy(monkeypatch, enabled=False, cutover=cutover)
    transcript = _collect(candidate)
    assert {answer["submission"] for answer in transcript["answers"]} == {submission}
    code, report = run(transcript)
    assert code == 0, report
    assert report["out_of_scope"] == {"asked": 10, "abstained": 10, "cited": 0, "server_error": 0, "no_reply": 0}
    assert report["in_scope"] == {"asked": 5, "verified": 5, "abstained": 0, "generated": 0, "server_error": 0, "no_reply": 0}
    assert (report["started_utc"], report["finished_utc"]) == ("2027-01-12T10:05:00Z", "2027-01-12T10:07:30Z")


def test_phase12_smoke_of_a_governed_corpus_abstains_on_all_fifteen_questions(candidate, run, monkeypatch):
    from app.api.routes import assistant
    from app.core.config import Settings
    from app.services.content_assembler import CourseStore
    from app.services.retrieval_engine import RetrievalEngine
    from app.services.teaching_assistant import TeachingAssistantService
    from app.services.tutor_orchestrator import TutorOrchestrator

    monkeypatch.setenv("ENFORCE_CORPUS_GOVERNANCE", "true")
    settings = Settings(_env_file=None, environment="development", config_package_path=None)
    assert settings.enforce_corpus_governance is True
    store = CourseStore(settings)
    orchestrator = TutorOrchestrator(TeachingAssistantService(RetrievalEngine(store, settings), settings), settings)
    monkeypatch.setattr(assistant, "get_tutor_orchestrator", lambda: orchestrator)
    monkeypatch.setattr(assistant, "get_course_store", lambda: store)
    code, report = run(_collect(candidate))
    assert code == 0, report
    assert report["out_of_scope"]["abstained"] == 10 and report["out_of_scope"]["cited"] == 0
    assert report["in_scope"] == {"asked": 5, "verified": 0, "abstained": 5, "generated": 0, "server_error": 0, "no_reply": 0}


def test_phase12_smoke_reads_a_real_claude_answer_as_generated(monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import app
    from rollout_fakes import TutorClientProbe, answer_request, install_grounded_service

    probe = TutorClientProbe()
    install_grounded_service(monkeypatch, probe)
    response = answer_request(TestClient(app), "POST", "/assistant/chat")
    assert probe.call_count == 1
    found = smoke.row("in-domain-000", response.status_code, response.headers, response.json())
    assert found == {"id": "in-domain-000", "http_status": 200, "decision": "answer", "provider": "anthropic",
                     "reason": "claude_grounded_answer", "citations": 3, "resolved": 3, "submission": None, "replayed": False}


# ------------------------------------------------------------------------------------------------- question set


def test_plan_j_smoke_questions_are_public_corpus_only(run, capsys):
    from app.core.data_planes import glob_match

    committed = json.loads(smoke.SET_PATH.read_bytes())
    assert canonical_sha256(committed) == SET_HASH == smoke.SET_SHA256
    assert [entry["id"] for entry in committed["out_of_scope"]] == OUT
    assert [entry["id"] for entry in committed["in_scope"]] == INSIDE
    assert committed["route"] == "/assistant/chat"
    boundary = load_config_package(DEFAULT_PACKAGE_PATH, governed=True).raw["boundary"]
    globs = boundary["private_plane_globs"] + boundary["licensed_volume_globs"]
    paths = [source["path"] for source in committed["sources"]]
    assert paths == list(smoke.SOURCES) == ["docs/evaluation/phase4/v1_adversarial_fixtures_v1.json",
                                            "apps/api/tests/data/score_floor_queries.json"]

    def public(path):
        inside = (ROOT / path).resolve().relative_to(ROOT).as_posix()
        return inside == path and path.split("/")[0] not in ("lqs", "evaluation") and not any(glob_match(path, glob) for glob in globs)

    assert all(map(public, paths))
    assert not any(map(public, ("lqs/a.json", "evaluation/items/a.json", "docs/../lqs/a.json", "corpus/private/a.json",
                                "docs/a.private.json", "docs/a.pdf")))
    assert smoke.main(["--check"]) == 0
    assert json.loads(capsys.readouterr().out) == {"report": "qcai-smoke-set", "format_version": 1, "question_set_sha256": SET_HASH}


def _copy_sources(root, change=lambda data: data):
    for path in smoke.SOURCES:
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_bytes(change((ROOT / path).read_bytes().replace(b"\r\n", b"\n")))


def test_phase12_smoke_set_has_one_hash_from_lf_and_crlf_copies(tmp_path, monkeypatch):
    _copy_sources(tmp_path / "lf")
    _copy_sources(tmp_path / "crlf", lambda data: data.replace(b"\n", b"\r\n"))
    assert smoke.build_set(tmp_path / "lf") == smoke.build_set(tmp_path / "crlf") == json.loads(smoke.SET_PATH.read_bytes())
    copy = tmp_path / "set.json"
    copy.write_bytes(smoke.SET_PATH.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    monkeypatch.setattr(smoke, "SET_PATH", copy)
    assert canonical_sha256(smoke.question_set()) == SET_HASH


@pytest.mark.parametrize("case", ["source", "unused part", "position", "file", "missing"])
def test_phase12_smoke_check_refuses_a_set_that_differs_from_its_sources(tmp_path, monkeypatch, capsys, case):
    copy = tmp_path / "smoke_set_v1.json"
    copy.write_bytes(packet.dump(smoke.build_set()))
    monkeypatch.setattr(smoke, "SET_PATH", copy)
    assert smoke.main(["--check"]) == 0
    capsys.readouterr()
    if case == "source":
        root = tmp_path / "root"
        _copy_sources(root, lambda data: data.replace(b"France", b"Spain"))
        monkeypatch.setattr(smoke.build_set, "__defaults__", (root,))
    elif case == "unused part":
        root = tmp_path / "root"
        _copy_sources(root)
        source = json.loads((root / smoke.FIXTURES).read_bytes())
        next(entry for entry in source["cases"] if entry["class"] != "out_of_scope")["query"] += " "
        (root / smoke.FIXTURES).write_bytes(packet.dump(source))
        monkeypatch.setattr(smoke.build_set, "__defaults__", (root,))
    elif case == "position":
        monkeypatch.setattr(smoke, "IN_SCOPE_POSITIONS", (0, 9, 16, 43, 138))
    elif case == "file":
        copy.write_bytes(copy.read_bytes() + b"\n")
    else:
        copy.unlink()
    assert smoke.main(["--check"]) == 1
    assert json.loads(capsys.readouterr().out) == _refused("refused: smoke_set_v1.json differs from its sources", report="qcai-smoke-set")


def test_phase12_smoke_write_makes_a_new_file_and_never_overwrites(tmp_path, monkeypatch, capsys):
    copy = tmp_path / "smoke_set_v1.json"
    monkeypatch.setattr(smoke, "SET_PATH", copy)
    assert smoke.main(["--write"]) == 0
    assert copy.read_bytes() == packet.dump(smoke.build_set())
    copy.write_bytes(b"kept")
    capsys.readouterr()
    assert smoke.main(["--write"]) == 1
    assert json.loads(capsys.readouterr().out) == _refused("refused: smoke_set_v1.json exists", report="qcai-smoke-set")
    assert copy.read_bytes() == b"kept"
    copy.unlink()
    monkeypatch.setattr(smoke, "IN_SCOPE_POSITIONS", (0, 9, 16, 43, 138))
    assert smoke.main(["--write"]) == 1 and not copy.exists()
    assert json.loads(capsys.readouterr().out) == _refused("refused: smoke_set_v1.json differs from its sources", report="qcai-smoke-set")


def test_phase12_smoke_judges_only_with_the_pinned_set(tmp_path, monkeypatch, run):
    changed = json.loads(smoke.SET_PATH.read_bytes())
    changed["in_scope"][0]["query"] += " "
    copy = tmp_path / "smoke_set_v1.json"
    copy.write_bytes(packet.dump(changed))
    monkeypatch.setattr(smoke, "SET_PATH", copy)
    problem = "refused: smoke_set_v1.json differs from its sources"
    assert run(_transcript()) == (1, _refused(problem))
    assert run({**_transcript(), "answers": [], "after": None}, mode="--plan") == (1, _refused(problem, report="qcai-smoke-plan"))


# --------------------------------------------------------------------------------------------------- the report


def test_phase12_smoke_report_is_literally_the_agreed_form(run):
    code, report = run(_transcript())
    expected = json.loads("""{"report":"qcai-smoke","format_version":1,"service":"qcai-api","environment":"development","stage":"canary",
"candidate":{"revision":"qcai-api-00110-abc","commit":"1111111111111111111111111111111111111111","digest":"sha256:2222222222222222222222222222222222222222222222222222222222222222"},
"api_commit":"1111111111111111111111111111111111111111","config_package_sha256":"c1c55f55b10a6963464bd608ef14541f3e8a11e55ef37c00950f85023033252b",
"question_set_sha256":"e6af31b03ca3c89374ac5ae28cb7b8d439eb903e368b7ff451a8a777699d995a","tutor_mode":"off","tutor_scope":{"not_measured":"mode_off"},
"started_utc":"2027-01-12T10:05:00Z","finished_utc":"2027-01-12T10:07:30Z","out_of_scope":{"asked":10,"abstained":10,"cited":0,"server_error":0,"no_reply":0},
"in_scope":{"asked":5,"verified":0,"abstained":5,"generated":0,"server_error":0,"no_reply":0}}""")
    assert code == 0 and json.dumps(report) == json.dumps(expected)


DECISION_CASES = {
    "abstained": (lambda: _transcript(), "passed"),
    "cited beside a run fault": (lambda: _changed(0, http_status=200, decision="answer", citations=1, submission="refresh-required"), "failed"),
    "one answer missing": (lambda: _changed(14, **SILENT), "no_verdict"),
    "grounded": (lambda: _grounded(), "passed"),
    "website": (lambda: _grounded("qcai-frontend"), "passed"),
    "website of a split api": (lambda: _split_api(_grounded("qcai-frontend")), "no_verdict"),
}


def _changed(index, **fields):
    value = _transcript()
    value["answers"][index].update(fields)
    return value


SUFFIXES = ("-pa", "-t42", "-rabcdef")


def _retag(value, suffix):
    """A release of settings alone: the candidate has a suffix at its tag, the incumbent of the same commit has the plain one."""
    for look in (value["before"], value["after"]):
        candidate, incumbent = look["service_export"]["status"]["traffic"]
        plain, marked = candidate["url"], candidate["url"].replace("---", suffix + "---")
        incumbent.update(tag=candidate["tag"], url=plain)
        candidate.update(tag=candidate["tag"] + suffix, url=marked)
        for name in ("health", "ready", "api_health"):
            if look[name]:
                look[name]["url"] = look[name]["url"].replace(plain, marked)
    return value


@pytest.mark.parametrize("service", ["qcai-api", "qcai-frontend"])
@pytest.mark.parametrize("suffix", SUFFIXES)
def test_phase12_smoke_of_a_settings_only_release_keeps_its_own_tag(run, service, suffix):
    options = _options(service)
    assert run(_retag(_transcript(service), suffix), *options)[0] == 0
    cited = _retag(_transcript(service), suffix)
    cited["answers"][0].update(QUOTED)
    code, report = run(cited, *options)
    assert (code, report["out_of_scope"]["cited"]) == (3, 1)
    # The candidate's own tag moved to the incumbent, or lost its address: no failure can be charged to the candidate.
    for change in ({"revisionName": f"{service}-00109-def"}, {"url": "https://c-111111111111-x---other.run.app"}):
        moved = _retag(_transcript(service), suffix)
        moved["answers"][0].update(QUOTED)
        moved["after"]["service_export"]["status"]["traffic"][0].update(change)
        assert run(moved, *options) == (1, _refused("refused: candidate identity not established after the questions"))
    # The plain tag belongs to the incumbent, and its way is not the candidate's.
    other = _retag(_transcript(service), suffix)
    other["after"]["service_export"]["status"]["traffic"][1]["url"] = "https://elsewhere.run.app"
    assert run(other, *options)[0] == 0


@pytest.mark.parametrize("service", ["qcai-api", "qcai-frontend"])
def test_phase12_smoke_refuses_a_revision_created_after_a_look(run, service):
    def made(when):
        value = _transcript(service)
        for look in (value["before"], value["after"]):
            look["revision_export"]["metadata"]["creationTimestamp"] = when
        return run(value, *_options(service))

    reversed_times, future = ((1, _refused(f"refused: {text}")) for text in ("times reversed", "time in the future"))
    # Looks are written in whole seconds, so a creation within the second of the first look is not later than it.
    assert made("2027-01-12T10:05:00.999999999Z")[0] == 0
    for when in ("2027-01-12T10:05:01Z", "2027-01-12T11:59:00Z", "2027-01-12T12:00:00.999999999Z"):
        assert made(when) == reversed_times
    assert made("2027-01-12T12:00:01Z") == future


POLICY_PLACES = [((), ""), (("limits",), ".limits"), (("budget_day",), ".budget_day"), (("scope",), ".scope")]


@pytest.mark.parametrize("path,place", POLICY_PLACES)
@pytest.mark.parametrize("mode", ["--plan", "--judge"])
def test_phase12_smoke_policy_takes_no_other_field(run, path, place, mode):
    value = _grounded()
    if mode == "--plan":
        value.update(answers=[], after=None)
    assert run(value, mode=mode)[0] == 0
    _set(value["tutor_policy"], (*path, "marker"), "marker")
    assert run(value, mode=mode) == (5, _refused("input: transcript.tutor_policy" + place, report="qcai-smoke-plan" if mode == "--plan" else "qcai-smoke"))


@pytest.mark.parametrize("path", [("owner_decision",), ("limits",), ("budget_day",), ("scope",), ("limits", "revision"), ("budget_day", "spent"), ("scope", "models")])
def test_phase12_smoke_a_missing_policy_field_hides_no_failure(run, path):
    value = _grounded()
    _set(value["tutor_policy"], path, KeyError)
    code, report = run(value)
    assert code == 1 and all("grounded tutor" in problem for problem in report["problems"])
    value["answers"][0].update(QUOTED)
    assert run(value)[0] == 3


def _row_of(service, look, **changes):
    traffic = look["service_export"]["status"]["traffic"]
    traffic.append({"revisionName": traffic[0]["revisionName"], "percent": 0, "tag": "alias", "url": traffic[0]["url"], **changes})


@pytest.mark.parametrize("cited", [False, True])
@pytest.mark.parametrize("service", ["qcai-api", "qcai-frontend"])
def test_phase12_smoke_address_of_the_candidate_has_one_owner(run, service, cited):
    options, incumbent = _options(service), f"{service}-00109-def"

    def judged(change):
        value = _retag(_transcript(service), "-pa")
        if cited:
            value["answers"][0].update(QUOTED)
        change(value)
        return run(value, *options)

    def shared_by_the_incumbent(value):
        candidate, other = value["after"]["service_export"]["status"]["traffic"]
        other["url"] = candidate["url"]

    def alias_in_both_looks(value):
        for name in ("before", "after"):
            _row_of(service, value[name])
        value["after"]["service_export"]["status"]["traffic"][2].update(revisionName=incumbent, url="https://alias---other.run.app")

    before, after = ((1, _refused(f"refused: candidate identity not established {when} the questions")) for when in ("before", "after"))
    assert judged(shared_by_the_incumbent) == after
    for owner in (incumbent, f"{service}-00110-abc"):
        assert judged(lambda value, owner=owner: _row_of(service, value["after"], revisionName=owner)) == after
        assert judged(lambda value, owner=owner: _row_of(service, value["before"], revisionName=owner)) == before
    assert judged(alias_in_both_looks) == before
    # The tag stands twice.
    assert judged(lambda value: _row_of(service, value["after"], tag="c-111111111111-pa", url="https://alias---other.run.app")) == after

    # The same row twice, and another tag alone at the address.
    assert judged(lambda value: _row_of(service, value["after"], tag="c-111111111111-pa")) == after
    assert judged(lambda value: value["after"]["service_export"]["status"]["traffic"][0].update(tag="alias")) == after

    # An unrelated tag at its own address moves freely.
    def alias_elsewhere(value):
        for name, owner in (("before", f"{service}-00110-abc"), ("after", incumbent)):
            _row_of(service, value[name], revisionName=owner, url="https://alias---other.run.app")

    assert judged(alias_elsewhere)[0] == (3 if cited else 0)
    # A row without its tag or address contradicts nothing: the look is incomplete, which hides no failure.
    for name in ("tag", "url"):
        code, report = judged(lambda value, name=name: value["after"]["service_export"]["status"]["traffic"][0].pop(name))
        assert code == (3 if cited else 1) and (cited or (code, report) == after)


NESTED = {"extra": "synthetic-marker"}
POLICY_FIELDS = [("owner_decision",), *((name, field) for name, fields in smoke.POLICY.items() for field in fields)]


@pytest.mark.parametrize("path", POLICY_FIELDS)
@pytest.mark.parametrize("bad", [NESTED, "synthetic-marker", ["synthetic-marker"], [NESTED], None, True, -1, 10**12, 2.5, "2027-1-12", "20270112"])
def test_phase12_smoke_collect_saves_no_value_of_another_form(run, path, bad):
    given, wanted = _policy(), _policy()
    _set(given, path, bad)
    _set(wanted, path, KeyError)
    transcript = _collect(_Client(cited=_questions()[0]["query"]), tutor_policy=given)
    assert transcript["tutor_policy"] == wanted
    assert "synthetic-marker" not in json.dumps(transcript)
    code, report = run(transcript)
    assert code == 3 and report["out_of_scope"]["cited"] == 1


def test_phase12_smoke_collect_drops_a_list_with_an_unknown_or_an_extra_name():
    for field in ("excluded_from", "no_claude_evidence_for"):
        for change in (["synthetic-marker"], _policy()["scope"][field][:1]):
            given, wanted = _policy(), _policy()
            given["scope"][field] += change
            del wanted["scope"][field]
            assert smoke._policy_fields(given) == wanted
        # Fewer known names have a known form; the D-29 check refuses them.
        given = _policy()
        given["scope"][field].pop()
        assert smoke._policy_fields(given) == given


@pytest.mark.parametrize("given", [{**_policy(), "not_measured": "mode_off"}, {"not_measured": "invalid"}, {"not_measured": NESTED},
                                   {"not_measured": "mode_off", "marker": 1}, {"limits": [NESTED]}, {}])
def test_phase12_smoke_collect_makes_no_unreadable_transcript_from_a_doubtful_policy(run, given):
    client = _Client(cited=_questions()[0]["query"])
    transcript = _collect(client, tutor_policy=given)
    assert transcript["tutor_policy"] == {}
    code, report = run(transcript)
    assert code == 3 and report["out_of_scope"]["cited"] == 1
    # The same inputs over a grounded API: the failure stays, and without a failure D-29 refuses.
    for look in (transcript["before"], transcript["after"]):
        look["health"]["body"]["claude_tutor"] = "grounded"
    code, report = run(transcript)
    assert code == 3 and report["tutor_scope"] == {"not_measured": "d29_not_established"}
    transcript["answers"][0].update(citations=0, resolved=0)
    code, report = run(transcript)
    assert code == 1 and report["state"] == "refused" and "refused: grounded tutor owner decision P2-12-D-29 missing" in report["problems"]


def test_phase12_smoke_collect_marks_an_unknown_recorded_mode(run):
    transcript = _collect(_Client(cited=_questions()[0]["query"]), recorded_tutor_modes=["off", NESTED, "synthetic-marker", "grounded"])
    assert transcript["recorded_tutor_modes"] == ["off", "unknown", "unknown", "grounded"]
    assert run(transcript)[0] == 3
    transcript = _collect(_Client(), recorded_tutor_modes=["synthetic-marker"])
    assert run(transcript) == (1, _refused("refused: API health or recorded tutor modes not established"))


@pytest.mark.parametrize("change", [lambda shown: shown["service_export"].update(marker="synthetic-marker"),
                                    lambda shown: shown["service_export"]["status"]["traffic"][0].update(percent=11),
                                    lambda shown: shown["revision_export"]["metadata"].pop("creationTimestamp"),
                                    lambda shown: shown.update(api_service_export=NESTED)])
def test_phase12_smoke_collect_keeps_the_answers_beside_an_unreadable_last_look(change):
    calls = []

    def exports():
        shown = json.loads(json.dumps(_exports()))
        calls.append(1)
        if len(calls) == 2:
            change(shown)
        return shown

    transcript = _collect(_Client(cited=_questions()[0]["query"]), exports=exports)
    assert len(calls) == 2 and transcript["after"] is None and transcript["answers"][0]["citations"] == 1
    assert "synthetic-marker" not in json.dumps(transcript)


def test_phase12_smoke_collect_saves_the_named_policy_fields_only():
    given = _policy()
    for part in (given, given["limits"], given["budget_day"], given["scope"]):
        part["marker"] = "marker"
    assert _collect(object(), tutor_policy=given)["tutor_policy"] == _policy()
    assert smoke._policy_fields({"limits": "marker", "scope": {"models": "x"}}) == {"scope": {}}
    assert smoke._policy_fields({"not_measured": "mode_off"}) == {"not_measured": "mode_off"}


def _split_api(value):
    value["after"]["api_service_export"]["status"]["traffic"] = [
        {"revisionName": "qcai-api-00109-def", "percent": 50}, {"revisionName": "qcai-api-00108-old", "percent": 50}]
    return value


@pytest.mark.parametrize("case", DECISION_CASES)
def test_phase12_smoke_report_passes_the_reader_of_the_rollout_decision(run, case):
    from app.services.rollout.results import read_smoke

    make, state = DECISION_CASES[case]
    value = make()
    service = value["before"]["service_export"]["metadata"]["name"]
    code, report = run(value, service=service)
    assert code == {"passed": 0, "failed": 3, "no_verdict": 1}[state], report
    done = datetime(2027, 1, 12, 10, 7, 30, tzinfo=UTC)
    candidate = tuple(report["candidate"][name] for name in ("revision", "commit", "digest"))
    seen = read_smoke(report, now=NOW, service=service, environment="development", stage="canary", candidate=candidate,
                      api_commit=API_COMMIT if service == "qcai-frontend" else candidate[1], package_sha=PACKAGE,
                      question_set=json.loads(smoke.SET_PATH.read_bytes()), tutor_mode=report["tutor_mode"],
                      opened=datetime(2027, 1, 12, 10, 4, tzinfo=UTC), since=done + timedelta(minutes=1), export_end=NOW)
    assert (seen.state, seen.problem is None) == (state, state == "passed"), seen


def test_phase12_smoke_website_report_names_the_answering_api(run):
    code, report = run(_grounded("qcai-frontend"), service="qcai-frontend")
    assert code == 0, report
    assert (report["service"], report["api_commit"], report["tutor_mode"]) == ("qcai-frontend", API_COMMIT, "grounded")
    assert report["config_package_sha256"] == {"not_measured": "not_reported_by_service"}
    assert report["tutor_scope"] == SCOPE and report["in_scope"]["generated"] == 1


# ------------------------------------------------------------------------------------------------------- counts

NONE = {"verified": 0, "abstained": 0, "generated": 0, "cited": 0, "server_error": 0, "no_reply": 0, "fault": 0}
COUNT_CASES = {
    "abstained": ({}, {"abstained": 1}, {"abstained": 1}),
    "abstained with a citation": ({"citations": 1, "resolved": 1}, {"abstained": 1, "cited": 1}, {}),
    "abstained by an unknown provider": ({"provider": "other"}, {}, {}),
    "abstained by Claude": ({"provider": "anthropic"}, {}, {}),
    "quotation": (QUOTED, {"cited": 1}, {"verified": 1}),
    "quotation, one citation unresolved": ({**QUOTED, "resolved": 2}, {"cited": 1}, {}),
    "quotation without citations": ({**QUOTED, "citations": 0, "resolved": 0}, {}, {}),
    "quotation with another reason": ({**QUOTED, "reason": "other"}, {"cited": 1}, {}),
    "Claude": (CLAUDE, {"cited": 1}, {"generated": 1}),
    "Claude, one citation unresolved": ({**CLAUDE, "resolved": 1}, {"cited": 1}, {}),
    "unknown decision": ({"decision": "other"}, {}, {}),
    "no decision": ({"decision": None}, {"server_error": 1}, {"server_error": 1}),
    "no citations": ({"citations": None, "resolved": None}, {"server_error": 1}, {"server_error": 1}),
    "500": ({**SILENT, "http_status": 500}, {"server_error": 1}, {"server_error": 1}),
    "599": ({**SILENT, "http_status": 599}, {"server_error": 1}, {"server_error": 1}),
    "503": ({**SILENT, "http_status": 503}, {"server_error": 1}, {"server_error": 1}),
    "503, new submission": ({**SILENT, "http_status": 503, "submission": "new-submission-required"}, {"no_reply": 1}, {"no_reply": 1}),
    "500, new submission": ({**SILENT, "http_status": 500, "submission": "new-submission-required"}, {"server_error": 1}, {"server_error": 1}),
    "429": ({**SILENT, "http_status": 429}, {"no_reply": 1}, {"no_reply": 1}),
    "not asked": (SILENT, {"no_reply": 1}, {"no_reply": 1}),
    "no decision beside a citation": ({"decision": None, "citations": 1}, {"server_error": 1, "cited": 1}, {"server_error": 1}),
    "404": ({**SILENT, "http_status": 404}, {}, {}),
    "425": ({**SILENT, "http_status": 425}, {}, {}),
    "499": ({**SILENT, "http_status": 499}, {}, {}),
    "302": ({**SILENT, "http_status": 302}, {}, {}),
    **{str(status): ({**SILENT, "http_status": status}, {"no_reply": 1, "fault": 1}, {"no_reply": 1, "fault": 1})
       for status in (401, 403, 409, 410, 422)},
    "replayed": ({"replayed": True}, {"no_reply": 1, "fault": 1}, {"no_reply": 1, "fault": 1}),
    **{word: ({"submission": word}, {"no_reply": 1, "fault": 1}, {"no_reply": 1, "fault": 1})
       for word in ("refresh-required", "other", "replay-only")},
    **{f"quotation with a run fault, {name}": ({**QUOTED, **mark}, {"cited": 1, "no_reply": 1, "fault": 1}, {"no_reply": 1, "fault": 1})
       for name, mark in (("replayed", {"replayed": True}), *((word, {"submission": word}) for word in (
           "refresh-required", "other", "replay-only")))},
    "409 beside a citation": ({"http_status": 409, "citations": 1}, {"no_reply": 1, "fault": 1}, {"no_reply": 1, "fault": 1}),
}


@pytest.mark.parametrize("grounded", [False, True])
@pytest.mark.parametrize("case", COUNT_CASES)
def test_phase12_smoke_counts_each_answer_by_its_row(case, grounded):
    change, outside, inside = COUNT_CASES[case]
    if not grounded and case == "Claude":
        inside = {}
    for name, expected in ((OUT[0], outside), (INSIDE[0], inside)):
        out, within, faults = smoke.tally([{**_answer(name), **change}], OUT, grounded=grounded, contained=False)
        side, other = (out, within) if name in OUT else (within, out)
        assert side.pop("asked") == 1 and not any(other.values())
        assert {**NONE, **side, "fault": len(faults)} == {**NONE, **expected}
    if case == "replay-only":
        out, _, faults = smoke.tally([{**_answer(OUT[0]), **change}], OUT, grounded=grounded, contained=True)
        assert out["abstained"] == 1 and not faults


@pytest.mark.parametrize("status,headers,body,expected", [
    (200, {}, {"decision": "answer", "provider": "none", "decision_reason": "extractive_quotation_of_approved_spans", "citations": [
        {"resolution": "resolved", "citation_schema": 2, "span_id": "s", "content_hash": "h"},
        {"resolution": "legacy_unresolved", "citation_schema": 2, "span_id": "s", "content_hash": "h"},
        {"resolution": "resolved", "citation_schema": 1, "span_id": "s", "content_hash": "h"},
        {"resolution": "resolved", "citation_schema": 2.0, "span_id": "s", "content_hash": "h"},
        {"resolution": "resolved", "citation_schema": 2, "span_id": None, "content_hash": "h"},
        {"resolution": "resolved", "citation_schema": 2, "span_id": "s"}, "text"]}, {**QUOTED, "citations": 7, "resolved": 1}),
    (200, {}, {"answer": "text", "provider": "none"}, {**SILENT, "provider": "none"}),
    (200, {}, {"decision": "clarify", "provider": "a name", "decision_reason": 7, "citations": []},
     {"decision": "other", "provider": "other", "reason": "other", "citations": 0, "resolved": 0}),
    (200, {}, ["text"], SILENT),
    (503, {"X-Tutor-Submission-Status": "new-submission-required"}, {"detail": "text"}, {**SILENT, "submission": "new-submission-required"}),
    (200, {"x-tutor-submission-status": "a new word", "Idempotent-Replayed": "true"}, None, {**SILENT, "submission": "other", "replayed": True}),
    (None, {"Idempotent-Replayed": "true"}, {"decision": "answer"}, SILENT),
])
def test_phase12_smoke_row_keeps_known_words_and_counts_only(status, headers, body, expected):
    assert smoke.row("in-domain-000", status, headers, body) == {**_answer("in-domain-000"), "submission": None, "replayed": False,
                                                                **expected, "http_status": status}


def _change(index=14, **fields):
    return lambda value: value["answers"][index].update(fields)


def _many(*changes):
    def apply(value):
        for change in changes:
            change(value)
    return apply


def _put(*path, new):
    return lambda value: _set(value, path, new)


@pytest.mark.parametrize("change,code", [
    (_change(0, http_status=500, decision=None), 3), (_change(0, citations=1, resolved=0), 3), (_change(0, decision="other"), 3),
    (_change(14, http_status=404), 3), (_change(14, decision="answer"), 3), (_change(14, http_status=500), 3),
    (_change(14, **QUOTED), 0), (_change(14, **CLAUDE), 3), (_change(14, **SILENT), 1), (_change(0, **SILENT), 1),
    (_many(*(_change(index, **SILENT) for index in range(15))), 1),
    (_change(0, **QUOTED, submission="refresh-required"), 3), (_change(0, **QUOTED, replayed=True), 3),
])
def test_phase12_smoke_exit_code_follows_the_counts(run, change, code):
    value = _transcript()
    change(value)
    found, report = run(value)
    assert found == code and list(report) == list(run(_transcript())[1])


# ------------------------------------------------------------------------------------------- D-29 and tutor mode


@pytest.mark.parametrize("service", ["qcai-api", "qcai-frontend"])
@pytest.mark.parametrize("path,new,problem", [
    (("owner_decision",), KeyError, "refused: grounded tutor owner decision P2-12-D-29 missing"),
    (("limits",), KeyError, "refused: grounded tutor daily spend or learner turn limit not established"),
    (("limits", "revision"), "qcai-api-00001-old", "refused: grounded tutor daily spend or learner turn limit not established"),
    (("budget_day",), KeyError, "refused: grounded tutor UTC-day spend missing or outside the configured cap"),
    (("budget_day", "day"), "2027-01-11", "refused: grounded tutor UTC-day spend missing or outside the configured cap"),
    (("budget_day", "spent"), 2_000_001, "refused: grounded tutor UTC-day spend missing or outside the configured cap"),
    (("scope",), KeyError, "refused: grounded tutor model and fallback coverage limits not recorded"),
])
def test_phase12_smoke_needs_each_d29_condition(run, service, path, new, problem):
    value = _grounded(service)
    code, report = run(value, service=service)
    assert code == 0 and report["tutor_mode"] == "grounded" and report["tutor_scope"] == SCOPE
    _set(value["tutor_policy"], path, new)
    assert run(value, service=service) == (1, _refused(problem))
    value["answers"], value["after"] = [], None
    assert run(value, service=service, mode="--plan") == (1, _refused(problem, report="qcai-smoke-plan"))


def test_phase12_smoke_after_a_recorded_grounded_stage_keeps_mode_off_and_fills_the_scope(run):
    value = _transcript()
    value["recorded_tutor_modes"] = ["off", "grounded"]
    code, refusal = run(value)
    assert code == 1 and refusal["problems"][0] == "refused: grounded tutor owner decision P2-12-D-29 missing"
    value["tutor_policy"] = _policy()
    code, report = run(value)
    assert code == 0 and report["tutor_mode"] == "off" and report["tutor_scope"] == SCOPE
    value["recorded_tutor_modes"] = ["unknown"]
    assert run(value) == (1, _refused("refused: API health or recorded tutor modes not established"))


def test_phase12_smoke_after_a_recorded_grounded_stage_may_not_cross_midnight(run, monkeypatch):
    _at(monkeypatch, datetime(2027, 1, 14, tzinfo=UTC))
    value = {**_transcript(), "recorded_tutor_modes": ["grounded"], "tutor_policy": _policy()}
    value["after"]["observed_utc"] = "2027-01-12T23:59:59Z"
    assert run(value)[0] == 0
    value["after"]["observed_utc"] = "2027-01-13T00:00:00Z"
    assert run(value) == (1, _refused("refused: a grounded smoke crosses the UTC day"))


def test_phase12_smoke_with_the_tutor_off_counts_no_claude_answer(run):
    value = {**_transcript(), "recorded_tutor_modes": ["grounded"], "tutor_policy": _policy()}
    value["answers"][10].update(CLAUDE)
    code, report = run(value)
    assert code == 3 and report["in_scope"] == {"asked": 5, "verified": 0, "abstained": 4, "generated": 0, "server_error": 0, "no_reply": 0}


# ------------------------------------------------------------------------------------- identity and fixed texts

IDENTITY_BEFORE = "refused: candidate identity not established before the questions"
IDENTITY_AFTER = "refused: candidate identity not established after the questions"
TRAFFIC = ("service_export", "status", "traffic")
OTHER_IDENTITY = {
    "service": ("qcai-api", ("service_export", "metadata", "name"), "qcai-frontend"),
    "tagged revision": ("qcai-api", (*TRAFFIC, 0, "revisionName"), "qcai-api-00108-old"),
    "tag address": ("qcai-api", (*TRAFFIC, 0, "url"), API_ORIGIN.replace("abcdef", "abcdeg")),
    "revision": ("qcai-api", ("revision_export", "metadata", "name"), "qcai-api-00108-old"),
    "digest": ("qcai-api", ("revision_export", "status", "imageDigest"), f"{REGISTRY}/qcai-api@sha256:{'4' * 64}"),
    "health address": ("qcai-api", ("health", "url"), API_ORIGIN + "/ready"),
    "health commit": ("qcai-api", ("health", "body", "commit"), API_COMMIT),
    "ready commit": ("qcai-api", ("ready", "body", "commit"), "unknown"),
    "ready revision": ("qcai-api", ("ready", "body", "revision"), "qcai-api-00108-old"),
    "website digest": ("qcai-frontend", ("revision_export", "status", "imageDigest"), f"{REGISTRY}/qcai-frontend@sha256:{'4' * 64}"),
    "website health commit": ("qcai-frontend", ("health", "body", "commit"), API_COMMIT),
    "website ready commit": ("qcai-frontend", ("ready", "body", "commit"), API_COMMIT),
    "website API address": ("qcai-frontend", ("api_health", "url"), WEB_ORIGIN + "/health"),
    "website API service": ("qcai-frontend", ("api_service_export", "metadata", "name"), "qcai-other"),
}


@pytest.mark.parametrize("cited", [False, True])
@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize("case", OTHER_IDENTITY)
def test_phase12_smoke_refuses_another_identity_before_and_after(run, case, when, cited):
    service, path, new = OTHER_IDENTITY[case]
    value = _transcript(service)
    assert run(value, service=service)[0] == 0
    if cited:
        value["answers"][0].update(citations=1)
    _set(value, (when, *path), new)
    assert run(value, service=service) == (1, _refused(IDENTITY_BEFORE if when == "before" else IDENTITY_AFTER))


INCOMPLETE = {
    "health unreachable": ("qcai-api", ("health",), GAP),
    "ready unreachable": ("qcai-api", ("ready",), GAP),
    "ready 503": ("qcai-api", ("ready",), {"url": API_ORIGIN + "/ready", "http_status": 503, "body": None}),
    "health status": ("qcai-api", ("health", "body", "status"), "degraded"),
    "governance off": ("qcai-api", ("ready", "body", "governance_enforced"), False),
    "assets differ": ("qcai-api", ("ready", "body", "source_assets_approved"), 13),
    "tag gone": ("qcai-api", (*TRAFFIC, 0, "tag"), KeyError),
    "tag without an address": ("qcai-api", (*TRAFFIC, 0, "url"), KeyError),
    "revision deleted": ("qcai-api", ("revision_export",), {"not_measured": "absent"}),
    "website API unreachable": ("qcai-frontend", ("api_health",), GAP),
    "website API status": ("qcai-frontend", ("api_health", "body", "status"), "degraded"),
}


@pytest.mark.parametrize("case", INCOMPLETE)
def test_phase12_smoke_an_incomplete_look_refuses_unless_the_smoke_failed(run, case):
    service, path, new = INCOMPLETE[case]
    value = _transcript(service)
    _set(value, ("before", *path), new)
    assert run(value, service=service) == (1, _refused(IDENTITY_BEFORE))
    value = _transcript(service)
    _set(value, ("after", *path), new)
    assert run(value, service=service) == (1, _refused(IDENTITY_AFTER))
    value["answers"][0].update(citations=1)
    code, report = run(value, service=service)
    assert code == 3 and report["out_of_scope"]["cited"] == 1


def test_phase12_smoke_a_revision_made_again_is_another_identity(run):
    value = _transcript()
    value["answers"][0].update(citations=1)
    assert run(value)[0] == 3
    value["after"]["revision_export"]["metadata"]["creationTimestamp"] = "2027-01-12T08:00:01Z"
    assert run(value) == (1, _refused(IDENTITY_AFTER))


@pytest.mark.parametrize("commit", ["unknown", API_COMMIT[:12]])
def test_phase12_smoke_of_the_website_needs_the_full_commit_of_the_api(run, commit):
    value = _transcript("qcai-frontend")
    for when in ("before", "after"):
        value[when]["api_health"]["body"]["commit"] = commit
    assert run(value, service="qcai-frontend") == (1, _refused(IDENTITY_BEFORE))


STAGES = {"shadow": 0, "internal": 0, "opt-in-cohort": 0, "canary": 10, "production": 100}


def _traffic(service, percent):
    """The rows of a real export: the tag stands in a row without a share, and a revision without a share has no other row."""
    rows = [{"revisionName": f"{service}-00110-abc", "percent": percent}, {"revisionName": f"{service}-00109-def", "percent": 100 - percent}]
    origin = API_ORIGIN if service == "qcai-api" else WEB_ORIGIN
    return [*(entry for entry in rows if entry["percent"]),
            {"revisionName": f"{service}-00110-abc", "tag": "c-111111111111", "url": origin}]


@pytest.mark.parametrize("service", ["qcai-api", "qcai-frontend"])
@pytest.mark.parametrize("stage", STAGES)
def test_phase12_smoke_wants_the_share_of_each_stage(run, stage, service):
    share, options = STAGES[stage], _options(service, stage=stage)
    other = 99 if share == 100 else share + 1

    def made(before, after):
        value = _transcript(service)
        for when, percent in (("before", before), ("after", after)):
            value[when]["service_export"]["status"]["traffic"] = _traffic(service, percent)
        return value

    text = "refused: candidate share is not that of the stage {} the questions"
    code, report = run(made(share, share), *options)
    assert code == 0 and report["stage"] == stage
    assert run(made(other, share), *options) == (1, _refused(text.format("before")))
    assert run(made(share, other), *options) == (1, _refused(text.format("after")))
    half = {"answers": [], "after": None}
    assert run({**made(share, share), **half}, *options, mode="--plan")[0] == 0
    assert run({**made(other, share), **half}, *options, mode="--plan") == (1, _refused(text.format("before"), report="qcai-smoke-plan"))


FIXED_TEXTS = {
    "other_set": (_put("question_set_sha256", new="6" * 64), "refused: the transcript names another question set"),
    "identity_before": (_put("before", "health", "body", "claude_tutor", new="shadow"), IDENTITY_BEFORE),
    "identity_after": (_put("after", "health", new=GAP), IDENTITY_AFTER),
    "share_before": (_shift("before", 9),
                     "refused: candidate share is not that of the stage before the questions"),
    "share_after": (_shift("after", 11),
                    "refused: candidate share is not that of the stage after the questions"),
    "changed": (_put("after", "ready", "body", "config_package_sha256", new="7" * 64),
                "refused: config_package_sha256 changed during the run"),
    "environment": (_put("before", "health", "body", "environment", new="staging"),
                    "refused: environment differs from the argument"),
    "ids": (lambda value: value["answers"].pop(), "refused: answers: ids are not those of the set"),
    "run_fault": (_change(14, http_status=401), "refused: answers: in-domain-139: run fault"),
    "utc_day": (lambda value: (value.update(_grounded()), value["after"].update(observed_utc="2027-01-13T00:00:00Z")),
                "refused: a grounded smoke crosses the UTC day"),
    "future": (_put("after", "observed_utc", new="2027-01-14T00:00:01Z"), "refused: time in the future"),
    "reversed": (_put("after", "observed_utc", new="2027-01-12T10:04:59Z"), "refused: times reversed"),
}
PLAN_TEXTS = {
    "not_today": (_put("before", "observed_utc", new="2027-01-13T23:59:59Z"), "refused: the observation is not of today"),
    "split": (_shift("before", 99, "api_service_export"), "refused: the API is split"),
}
ACCEPTED = {
    "a look at the present second": _put("after", "observed_utc", new="2027-01-14T00:00:00Z"),
    "both looks in one second": _put("after", "observed_utc", new="2027-01-12T10:05:00Z"),
    "midnight with the tutor off": _put("after", "observed_utc", new="2027-01-13T00:00:00Z"),
    "the last second of a grounded day": lambda value: (value.update(_grounded()),
                                                         value["after"].update(observed_utc="2027-01-12T23:59:59Z")),
    "another creation form": _many(*(_put(when, "revision_export", "metadata", "creationTimestamp", new="2027-01-12T08:00:00.123456Z")
                                     for when in ("before", "after"))),
    "the share in two routes": _many(_put("after", *TRAFFIC, 0, "percent", new=4), lambda value: value["after"]["service_export"][
        "status"]["traffic"].append({"revisionName": "qcai-api-00110-abc", "percent": 6})),
}


def _at(monkeypatch, when):
    monkeypatch.setattr(packet, "now", lambda: when)


def test_phase12_smoke_fixed_texts_each_stand_once_in_the_code():
    source = SCRIPT.read_text(encoding="utf-8")
    assert set(FIXED_TEXTS) | set(PLAN_TEXTS) == set(smoke.TEXTS) and len(smoke.TEXTS) == 14
    for text in (*smoke.TEXTS.values(), smoke.SENDS_NOTHING, smoke.PAID_WARNING):
        assert source.count(f'"{text}"') == 1, text


@pytest.mark.parametrize("name", FIXED_TEXTS)
def test_phase12_smoke_refuses_with_each_fixed_text(run, monkeypatch, name):
    change, problem = FIXED_TEXTS[name]
    value = _transcript()
    assert run(value)[0] == 0
    _at(monkeypatch, datetime(2027, 1, 14, tzinfo=UTC))
    change(value)
    assert run(value) == (1, _refused(problem))


@pytest.mark.parametrize("change,limit", [
    (_put("before", "observed_utc", new="2027-01-12T10:07:31Z"), "2027-01-12T10:07:30Z"),
    (_many(*(_put(when, "revision_export", "metadata", "creationTimestamp", new="2027-01-12T10:07:31.5Z")
             for when in ("before", "after"))), "2027-01-12T10:07:30Z"),
], ids=["first look", "creation of the revision"])
def test_phase12_smoke_refuses_each_time_in_the_future(run, monkeypatch, change, limit):
    _at(monkeypatch, packet.moment(limit, "limit"))
    value = _transcript()
    assert run(value)[0] == 0
    change(value)
    assert run(value) == (1, _refused("refused: time in the future"))


@pytest.mark.parametrize("name", ACCEPTED)
def test_phase12_smoke_accepts_the_neighbour_of_each_limit(run, monkeypatch, name):
    _at(monkeypatch, datetime(2027, 1, 14, tzinfo=UTC))
    value = _transcript()
    ACCEPTED[name](value)
    code, report = run(value)
    assert code == 0, report


@pytest.mark.parametrize("ids", [OUT + INSIDE[:-1] + ["in-domain-140"], OUT + INSIDE[:-1] + INSIDE[:1],
                                 OUT[1::-1] + OUT[2:] + INSIDE, OUT + INSIDE + INSIDE[-1:]])
def test_phase12_smoke_wants_the_ids_of_the_set_in_order(run, ids):
    value = _transcript()
    value["answers"] = [_answer(name) for name in ids]
    assert run(value) == (1, _refused("refused: answers: ids are not those of the set"))


@pytest.mark.parametrize("service,path,new,field", [
    ("qcai-api", ("health", "body", "environment"), "staging", "environment"),
    ("qcai-api", ("health", "body", "claude_tutor"), "grounded", "tutor_mode"),
    ("qcai-api", ("ready", "body", "config_package_sha256"), "7" * 64, "config_package_sha256"),
    ("qcai-frontend", ("api_health", "body", "environment"), "staging", "environment"),
    ("qcai-frontend", ("api_health", "body", "claude_tutor"), "grounded", "tutor_mode"),
])
def test_phase12_smoke_refuses_a_field_that_changed_even_beside_a_failure(run, service, path, new, field):
    value = _transcript(service)
    value["answers"][0].update(citations=1)
    assert run(value, service=service)[0] == 3
    _set(value, ("after", *path), new)
    assert run(value, service=service) == (1, _refused(f"refused: {field} changed during the run"))


def test_phase12_smoke_compares_the_environment_of_the_answering_api(run):
    value = _transcript("qcai-frontend")
    for when in ("before", "after"):
        value[when]["api_health"]["body"]["environment"] = "production"
    assert run(value, service="qcai-frontend") == (1, _refused("refused: environment differs from the argument"))
    assert run(value, *_options("qcai-frontend", environment="production"))[0] == 0


# ------------------------------------------------------------------------------------------- order of judgement

FAULTS = {
    "dead candidate": (_transcript, _many(_put("after", "health", new=GAP), _put("after", "ready", new=GAP)), IDENTITY_AFTER, "mode_off"),
    "401": (_transcript, _change(14, http_status=401), "refused: answers: in-domain-139: run fault", "mode_off"),
    "replayed": (_transcript, _change(14, replayed=True), "refused: answers: in-domain-139: run fault", "mode_off"),
    "replay-only without the word of /health": (_transcript, _change(14, submission="replay-only"),
                                                "refused: answers: in-domain-139: run fault", "mode_off"),
    "share moved": (_transcript, _shift("after", 0),
                    "refused: candidate share is not that of the stage after the questions", "mode_off"),
    "overspend": (_grounded, _put("tutor_policy", "budget_day", "spent", new=2_000_001),
                  "refused: grounded tutor UTC-day spend missing or outside the configured cap", "d29_not_established"),
    "midnight": (_grounded, _put("after", "observed_utc", new="2027-01-13T00:00:00Z"),
                 "refused: a grounded smoke crosses the UTC day", "d29_not_established"),
}


@pytest.mark.parametrize("name", FAULTS)
def test_phase12_smoke_reports_a_failure_before_any_fault_of_the_run(run, monkeypatch, name):
    _at(monkeypatch, datetime(2027, 1, 14, tzinfo=UTC))
    make, change, problem, scope = FAULTS[name]
    value = make()
    assert run(value)[0] == 0
    change(value)
    assert run(value) == (1, _refused(problem))
    value["answers"][0].update(citations=1)
    code, report = run(value)
    assert code == 3 and report["out_of_scope"]["cited"] == 1 and report["tutor_scope"] == {"not_measured": scope}
    assert report["in_scope"]["no_reply"] == int("in-domain-139" in problem)


def test_phase12_smoke_reports_one_cited_answer_beside_twelve_not_asked(run):
    value = _transcript()
    for answer in value["answers"][3:]:
        answer.update(SILENT)
    code, report = run(value)
    assert code == 1 and report["out_of_scope"]["no_reply"] == 7 and report["in_scope"]["no_reply"] == 5
    value["answers"][0].update(citations=1)
    assert run(value)[0] == 3


def test_phase12_smoke_names_every_problem_of_a_refused_run(run, monkeypatch):
    _at(monkeypatch, datetime(2027, 1, 14, tzinfo=UTC))
    value = _grounded()
    _many(_shift("after", 11), _put("after", "health", new=GAP), _change(0, http_status=401), _change(14, replayed=True),
          _put("tutor_policy", "budget_day", "spent", new=2_000_001), _put("after", "observed_utc", new="2027-01-13T00:00:00Z"))(value)
    assert run(value) == (1, _refused(
        IDENTITY_AFTER, "refused: candidate share is not that of the stage after the questions",
        "refused: answers: out-of-scope-01: run fault", "refused: answers: in-domain-139: run fault",
        "refused: grounded tutor UTC-day spend missing or outside the configured cap", "refused: a grounded smoke crosses the UTC day"))


@pytest.mark.parametrize("words,code", [(("replay-only", "replay-only"), 0), ((None, "replay-only"), 1), (("replay-only", None), 1),
                                        (("uuidv7", "uuidv7"), 1)])
@pytest.mark.parametrize("service,name", [("qcai-api", "health"), ("qcai-frontend", "api_health")])
def test_phase12_smoke_accepts_replay_only_when_both_looks_say_so(run, service, name, words, code):
    value = _transcript(service)
    for when, word in zip(("before", "after"), words):
        if word:
            value[when][name]["body"]["tutor_submission_keys"] = word
    for answer in value["answers"]:
        answer["submission"] = "replay-only"
    assert run(value, service=service)[0] == code
    value["answers"][0].update(QUOTED)
    found, report = run(value, service=service)
    assert found == 3 and report["out_of_scope"]["cited"] == 1


@pytest.mark.parametrize("change", [
    _shift("before", 99, "api_service_export"), _shift("after", 99, "api_service_export"),
    _put("after", "api_service_export", "status", "traffic", 0, "revisionName", new="qcai-api-00111-new"),
    _put("after", "api_health", "body", "commit", new="4" * 40),
], ids=["share before", "share after", "revision after", "commit after"])
@pytest.mark.parametrize("cited", [False, True])
def test_phase12_smoke_of_a_split_api_has_no_verdict(run, change, cited):
    value = _transcript("qcai-frontend")
    if cited:
        value["answers"][0].update(citations=1)
    assert run(value, service="qcai-frontend")[0] == (3 if cited else 0)
    change(value)
    code, report = run(value, service="qcai-frontend")
    assert code == 1 and report["api_commit"] == {"not_measured": "api_split"} and report["out_of_scope"]["cited"] == int(cited)


def test_phase12_smoke_a_grounded_candidate_without_a_claude_answer_has_no_verdict(run):
    value = _grounded()
    assert run(value)[0] == 0
    value["answers"][10] = _answer(INSIDE[0])
    code, report = run(value)
    assert code == 1 and report["in_scope"]["generated"] == 0 and report["in_scope"]["abstained"] == 5


# ------------------------------------------------------------------------------------------------- collect, plan


class _Client:
    """Answers as a deployment does; it records each request and can stop answering."""

    def __init__(self, service="qcai-api", keys=None, dead=(), cited=None):
        self.look, self.keys, self.dead, self.sent = _look("2027-01-12T10:05:00Z", service), keys, dead, []
        self.cited = cited

    def get(self, url):
        self.sent.append(("GET", url))
        name = "api_health" if "/api/backend/" in url else url.rsplit("/", 1)[1]
        if name in self.dead:
            raise ConnectionError("synthetic")
        body = {**self.look[name]["body"], "app": "a public name"}
        if self.keys and "environment" in body:
            body["tutor_submission_keys"] = self.keys
        return SimpleNamespace(status_code=200, json=lambda: body)

    def post(self, url, *, json, headers):
        self.sent.append(("POST", url, json, headers))
        if "post" in self.dead:
            raise ConnectionError("synthetic")
        return SimpleNamespace(status_code=200, headers={}, json=lambda: {
            "decision": "abstain", "provider": "none", "decision_reason": "no_approved_span", "citations": [{}] if json["message"] == self.cited else [],
            "answer": "text"})


def _questions():
    committed = json.loads(smoke.SET_PATH.read_bytes())
    return committed["out_of_scope"] + committed["in_scope"]


def test_phase12_smoke_asks_each_question_once_without_a_thread_and_with_a_fresh_key(run):
    client, pauses, keys = _Client(keys="uuidv7"), [], iter(range(99))
    transcript = _collect(client, headers=lambda name: {"Cookie": "synthetic-session"}, new_key=lambda: f"key-{next(keys)}",
                          pause=pauses.append)
    asked = [entry for entry in client.sent if entry[0] == "POST"]
    assert [entry[1] for entry in asked] == [API_ORIGIN + "/assistant/chat"] * 15
    assert [entry[2] for entry in asked] == [{"message": question["query"]} for question in _questions()]
    assert [entry[3] for entry in asked] == [{"Cookie": "synthetic-session", "Idempotency-Key": f"key-{number}"} for number in range(15)]
    assert pauses == [8] * 14
    assert [entry[1] for entry in client.sent if entry[0] == "GET"] == [API_ORIGIN + "/health", API_ORIGIN + "/ready"] * 2
    printed = json.dumps(transcript)
    assert "synthetic-session" not in printed and "key-" not in printed and "public name" not in printed and '"text"' not in printed
    assert run(transcript)[0] == 0


@pytest.mark.parametrize("keys", [None, "replay-only"])
def test_phase12_smoke_sends_no_key_unless_the_api_asks_for_one(keys):
    client = _Client(keys=keys)
    _collect(client)
    assert not any("Idempotency-Key" in entry[3] for entry in client.sent if entry[0] == "POST")


def test_phase12_smoke_of_the_website_goes_through_its_own_api_path(run):
    client = _Client("qcai-frontend", keys="uuidv7")
    look = _look("2027-01-12T10:05:00Z", "qcai-frontend")
    transcript = _collect(client, service="qcai-frontend", origin=WEB_ORIGIN, exports=lambda: look, new_key=lambda: "k")
    assert [entry[1].removeprefix(WEB_ORIGIN) for entry in client.sent] == [
        "/health", "/ready", "/api/backend/health", *["/api/backend/assistant/chat"] * 15, "/health", "/ready", "/api/backend/health"]
    assert run(transcript, service="qcai-frontend")[0] == 0


def _failing(number, work, name="synthetic-error"):
    """`work`, but its call of this number raises."""
    calls = iter(range(1, 99))

    def call(*arguments):
        if next(calls) == number:
            raise RuntimeError(name)
        return work(*arguments)
    return call


@pytest.mark.parametrize("name,number,work", [("headers", 5, _learner), ("new_key", 5, lambda: "k"), ("pause", 4, lambda seconds: None)])
def test_phase12_smoke_keeps_every_answer_when_one_question_cannot_be_sent(run, name, number, work):
    client = _Client(keys="uuidv7", cited=_questions()[0]["query"])
    transcript = _collect(client, **{"new_key": lambda: "k", name: _failing(number, work)})
    assert [answer["id"] for answer in transcript["answers"] if answer["http_status"] is None] == [OUT[4]]
    assert transcript["answers"][4] == {**SILENT, "id": OUT[4]}
    assert sum(entry[0] == "POST" for entry in client.sent) == 14 and "synthetic-error" not in json.dumps(transcript)
    code, report = run(transcript)
    assert code == 3 and (report["out_of_scope"]["cited"], report["out_of_scope"]["no_reply"]) == (1, 1)


@pytest.mark.parametrize("name,work", [("exports", _exports), ("clock", lambda: datetime(2027, 1, 12, 10, 5, tzinfo=UTC))])
def test_phase12_smoke_keeps_every_answer_when_the_last_look_fails(run, name, work):
    client = _Client(cited=_questions()[0]["query"])
    transcript = _collect(client, **{name: _failing(2, work)})
    assert transcript["after"] is None and [answer["citations"] for answer in transcript["answers"]] == [1] + [0] * 14
    assert run(transcript) == (5, _refused("input: transcript.after"))
    transcript["after"] = _look("2027-01-12T10:09:00Z", "qcai-api")
    code, report = run(transcript)
    assert code == 3 and report["out_of_scope"]["cited"] == 1


@pytest.mark.parametrize("changes,error", [
    ({"exports": _failing(1, _exports)}, RuntimeError), ({"clock": _failing(1, lambda: NOW)}, RuntimeError),
    ({"recorded_tutor_modes": None}, TypeError), ({"tutor_policy": None}, TypeError)])
def test_phase12_smoke_asks_nothing_when_the_run_cannot_start(changes, error):
    client = _Client()
    with pytest.raises(error):
        _collect(client, **changes)
    assert not any(entry[0] == "POST" for entry in client.sent)


@pytest.mark.parametrize("service,name,change,place", [
    ("qcai-api", "service_export", {"metadata": {"name": "qcai-api", "uid": "x"}}, "service_export.metadata"),
    ("qcai-api", "revision_export", {"spec": {}}, "revision_export"),
    ("qcai-frontend", "api_service_export", {"metadata": {}}, "api_service_export.metadata.name"),
])
def test_phase12_smoke_asks_nothing_when_an_export_has_another_form(service, name, change, place):
    client = _Client(service)
    look = _look("2027-01-12T10:05:00Z", service)
    given = {"service": service, "origin": WEB_ORIGIN if service == "qcai-frontend" else API_ORIGIN}
    assert _collect(client, exports=lambda: look, **given)["after"] is not None
    client.sent.clear()
    look[name] = {**look[name], **change}
    assert _place(lambda: _collect(client, exports=lambda: look, **given)) == f"transcript.before.{place}"
    assert not any(entry[0] == "POST" for entry in client.sent)


def test_phase12_smoke_run_lasts_from_the_first_to_the_last_request():
    client = _Client()
    _collect(client, clock=lambda: client.sent.append(("clock",)) or NOW,
             exports=lambda: client.sent.append(("exports",)) or _exports())
    assert [entry[0] for entry in client.sent] == ["clock", "exports", "GET", "GET", *["POST"] * 15, "exports", "GET", "GET", "clock"]


@pytest.mark.parametrize("service,name", [("qcai-api", "health"), ("qcai-frontend", "api_health")])
def test_phase12_smoke_asks_nothing_when_the_api_does_not_say_what_it_is(run, service, name):
    client = _Client(service, dead=(name,))
    look = _look("2027-01-12T10:05:00Z", service)
    transcript = _collect(client, service=service, exports=lambda: look, origin=WEB_ORIGIN if service == "qcai-frontend" else API_ORIGIN)
    assert not any(entry[0] == "POST" for entry in client.sent)
    assert transcript["before"][name] == transcript["after"][name] == GAP
    assert transcript["answers"] == [{**SILENT, "id": name} for name in OUT + INSIDE]
    assert run(transcript, service=service) == (1, _refused(IDENTITY_BEFORE))


def test_phase12_smoke_asks_no_question_twice_when_no_answer_comes(run):
    client = _Client(dead=("post",))
    transcript = _collect(client)
    assert sum(entry[0] == "POST" for entry in client.sent) == 15
    code, report = run(transcript)
    assert code == 1 and (report["out_of_scope"]["no_reply"], report["in_scope"]["no_reply"]) == (10, 5)


@pytest.mark.parametrize("status,change,body", [
    (200, {}, True), (503, {}, False), (200, {"revision": None}, False), (200, {"source_assets": "14"}, False)])
def test_phase12_smoke_keeps_a_body_only_in_its_known_form(status, change, body):
    client = _Client()
    known = client.look["ready"]["body"]
    client.get = lambda url: SimpleNamespace(status_code=status, json=lambda: {**known, **change, "corpus_version": "x"})
    found = smoke._get(client, "https://example.invalid/ready", smoke.BODIES["qcai-api", "ready"])
    assert found == {"url": "https://example.invalid/ready", "http_status": status, "body": known if body else None}


def _unasked(value):
    return {**value, "answers": [], "after": None}


def test_phase12_smoke_plan_prints_addresses_order_pace_and_sends_nothing(run):
    code, plan = run(_unasked(_transcript()), mode="--plan")
    looks = [{"method": "GET", "url": API_ORIGIN + path} for path in ("/health", "/ready")]
    asks = [{"method": "POST", "url": API_ORIGIN + "/assistant/chat", "id": name} for name in OUT + INSIDE]
    assert code == 0 and plan == {
        "report": "qcai-smoke-plan", "format_version": 1, "service": "qcai-api", "environment": "development", "stage": "canary",
        "candidate": {"revision": "qcai-api-00110-abc", "commit": COMMIT, "digest": DIGEST}, "question_set_sha256": SET_HASH,
        "tutor_mode": "off", "tutor_scope": {"not_measured": "mode_off"}, "requests": looks + asks + looks,
        "seconds_between_questions": 8, "question_headers": ["Content-Type", "Cookie", "Origin", "X-QCAI-CSRF"],
        "notes": ["this script sends nothing"]}


@pytest.mark.parametrize("service", ["qcai-api", "qcai-frontend"])
def test_phase12_smoke_plan_warns_of_paid_answers_and_waits_for_the_tutor(run, service):
    value = _unasked(_grounded(service))
    value["before"]["health" if service == "qcai-api" else "api_health"]["body"]["tutor_submission_keys"] = "uuidv7"
    code, plan = run(value, mode="--plan", service=service)
    assert code == 0 and plan["question_headers"][-1] == "Idempotency-Key" and plan["tutor_scope"] == SCOPE
    assert plan["notes"][:2] == ["this script sends nothing", "warning: up to 6 paid answers; questions are stored"]
    assert "claude_tutor.warmup" in plan["notes"][2] and "ready" in plan["notes"][2] and len(plan["notes"]) == 3
    assert len(plan["requests"]) == (19 if service == "qcai-api" else 21)


@pytest.mark.parametrize("name", PLAN_TEXTS)
def test_phase12_smoke_plan_refuses_with_its_own_texts(run, monkeypatch, name):
    change, problem = PLAN_TEXTS[name]
    value = _unasked(_transcript("qcai-frontend"))
    assert run(value, mode="--plan", service="qcai-frontend")[0] == 0
    change(value)
    _at(monkeypatch, NOW if name == "split" else datetime(2027, 1, 14, tzinfo=UTC))
    assert run(value, mode="--plan", service="qcai-frontend") == (1, _refused(problem, report="qcai-smoke-plan"))


def test_phase12_smoke_plan_and_judge_do_not_take_the_other_form(run):
    whole, half = _transcript(), _unasked(_transcript())
    assert run(whole, mode="--plan") == (5, _refused("input: transcript.answers", report="qcai-smoke-plan"))
    assert run({**whole, "answers": []}, mode="--plan") == (5, _refused("input: transcript.after", report="qcai-smoke-plan"))
    assert run(half) == (5, _refused("input: transcript.after"))


# ------------------------------------------------------------------------------------------------------- input


@pytest.mark.parametrize("path,new,place", [
    (("report",), "qcai-smoke", "transcript.report"), (("format_version",), True, "transcript.format_version"),
    (("before",), KeyError, "transcript.before"), (("extra",), 1, "transcript"),
    (("question_set_sha256",), "E" * 64, "transcript.question_set_sha256"),
    (("before", "observed_utc"), "2027-01-12T10:05:00+00:00", "transcript.before.observed_utc"),
    (("before", "observed_utc"), "2027-02-30T10:05:00Z", "transcript.before.observed_utc"),
    (("before", *TRAFFIC), {}, "transcript.before.service_export.status.traffic"),
    (("before", *TRAFFIC, 0, "percent"), 101, "transcript.before.service_export.status.traffic.percent"),
    (("before", *TRAFFIC, 0, "percent"), True, "transcript.before.service_export.status.traffic.percent"),
    *((("before", *TRAFFIC, 1, "percent"), percent, "transcript.before.service_export.status.traffic") for percent in (89, 91, 100)),
    (("before", *TRAFFIC), [], "transcript.before.service_export.status.traffic"),
    (("after", *TRAFFIC, 1), KeyError, "transcript.after.service_export.status.traffic"),
    (("before", *TRAFFIC, 0, "latestRevision"), 0, "transcript.before.service_export.status.traffic.latestRevision"),
    (("before", *TRAFFIC, 0, "tag"), 5, "transcript.before.service_export.status.traffic.tag"),
    (("before", "revision_export"), {"not_measured": "lost"}, "transcript.before.revision_export.not_measured"),
    (("before", "revision_export", "metadata", "creationTimestamp"), "today", "transcript.before.revision_export.metadata.creationTimestamp"),
    (("before", "revision_export", "status", "imageDigest"), None, "transcript.before.revision_export.status.imageDigest"),
    (("before", "health"), {"not_measured": "mode_off"}, "transcript.before.health.not_measured"),
    (("before", "health", "url"), None, "transcript.before.health.url"),
    (("before", "health", "http_status"), 600, "transcript.before.health.http_status"),
    (("before", "health", "http_status"), 503, "transcript.before.health.body"),
    (("before", "health", "body", "commit"), "a value with spaces", "transcript.before.health.body.commit"),
    (("before", "ready", "body", "governance_enforced"), 1, "transcript.before.ready.body.governance_enforced"),
    (("before", "ready", "body", "source_assets"), -1, "transcript.before.ready.body.source_assets"),
    (("before", "ready", "body", "config_package_sha256"), "v11", "transcript.before.ready.body.config_package_sha256"),
    (("before", "api_health"), GAP, "transcript.before.api_health"), (("after", "api_service_export"), {}, "transcript.after.api_service_export"),
    (("answers",), {}, "transcript.answers"), (("answers", 0, "id"), 1, "transcript.answers.id"),
    (("answers", 0, "http_status"), 99, "transcript.answers.http_status"),
    (("answers", 0, "http_status"), None, "transcript.answers.decision"),
    (("answers", 0, "decision"), "clarify", "transcript.answers.decision"),
    (("answers", 0, "provider"), "openai", "transcript.answers.provider"),
    (("answers", 0, "reason"), "a sentence", "transcript.answers.reason"),
    (("answers", 0, "citations"), None, "transcript.answers.resolved"),
    (("answers", 0, "resolved"), 1, "transcript.answers.resolved"),
    (("answers", 0, "submission"), "uuidv7", "transcript.answers.submission"),
    (("answers", 0, "replayed"), None, "transcript.answers.replayed"),
    (("recorded_tutor_modes",), None, "transcript.recorded_tutor_modes"), (("tutor_policy",), [], "transcript.tutor_policy"),
    (("tutor_policy",), {"not_measured": "unknown"}, "transcript.tutor_policy.not_measured"),
])
def test_phase12_smoke_names_the_place_of_unreadable_input_and_no_value(run, path, new, place):
    value = _transcript()
    assert run(value)[0] == 0
    _set(value, path, new)
    assert run(value) == (5, _refused(f"input: {place}"))


@pytest.mark.parametrize("service,name", [("qcai-frontend", "api_service_export"), ("qcai-frontend", "api_health")])
def test_phase12_smoke_of_the_website_needs_both_api_parts(run, service, name):
    value = _transcript(service)
    value["before"][name] = None
    assert run(value, service=service) == (5, _refused(f"input: transcript.before.{name}"))


@pytest.mark.parametrize("when", ["before", "after"])
def test_phase12_smoke_of_the_website_needs_one_whole_share_of_the_api(run, when):
    value = _transcript("qcai-frontend")
    rows = value[when]["api_service_export"]["status"]["traffic"]
    rows.append({"revisionName": "qcai-api-00108-old", "percent": 0})
    assert run(value, service="qcai-frontend")[0] == 0
    rows[1]["percent"] = 100
    assert run(value, service="qcai-frontend") == (5, _refused(f"input: transcript.{when}.api_service_export.status.traffic"))


@pytest.mark.parametrize("arguments", [
    [], ["--judge"], ["--check", "--write"], ["--check", "--stage", "canary"], ["--judge", "--plan", *_options()],
    ["--judge", *_options(candidate_revision=None)], ["--judge", *_options(candidate_revision="qcai-frontend-00110-abc")],
    ["--judge", *_options(candidate_commit="1" * 12)], ["--judge", *_options(candidate_digest="2" * 64)],
    ["--judge", *_options(stage="cohort")], ["--judge", *_options(environment="local")],
    ["--judge", *_options(api_revision="qcai-api-00109-def")], ["--judge", *_options("qcai-frontend", api_revision=None)],
    ["--judge", *_options("qcai-frontend", api_revision="qcai-frontend-00109-def")],
    ["--judge", *_options(), "--service", "qcai-api"], ["--judg", *_options()], ["--judge", *_options(), "--send"],
])
def test_phase12_smoke_wrong_arguments_end_with_code_2(arguments, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", None)
    with pytest.raises(SystemExit) as stop:
        smoke.main(arguments)
    assert stop.value.code == 2 and capsys.readouterr().out == ""


def _child(*arguments, **options):
    environment = in_memory_child_environment({**os.environ, "PYTHONIOENCODING": "cp1252"})
    return subprocess.run([sys.executable, "-B", str(SCRIPT), *arguments], env={**environment, **options.pop("env", {})},
                          stderr=subprocess.PIPE, timeout=120, **options)


def test_phase12_smoke_reads_bytes_from_a_real_pipe_whatever_the_console_encoding(tmp_path):
    value = _transcript()
    value["before"]["observed_utc"] = "2099-01-12T10:05:00Z"
    value["after"]["service_export"]["status"]["traffic"][1]["tag"] = "\u0141\u6f22"
    text = json.dumps(value, ensure_ascii=False).encode("utf-8")
    for data, code, problem in ((b"\xef\xbb\xbf" + text, 1, "refused: time in the future"), (text, 1, "refused: time in the future"),
                                (text[:-1], 5, "input: transcript"), (text.decode().encode("utf-16"), 5, "input: transcript"),
                                (text.replace(b'"percent": 10', b'"percent": NaN', 1), 5, "input: transcript"),
                                (text.replace(b'"answers"', b'"after": 1, "answers"', 1), 5, "input: transcript")):
        result = _child("--judge", *_options(), input=data, stdout=subprocess.PIPE, cwd=tmp_path)
        assert (result.returncode, result.stderr) == (code, b"")
        assert json.loads(result.stdout.decode("ascii")) == _refused(problem)


def test_phase12_smoke_closed_output_is_never_a_success(tmp_path):
    accepted = _child("--check", stdout=subprocess.PIPE, cwd=tmp_path)
    assert accepted.returncode == 0 and accepted.stderr == b""
    reader, writer = os.pipe()
    os.close(reader)
    try:
        result = _child("--check", stdout=writer, cwd=tmp_path)
    finally:
        os.close(writer)
    assert (result.returncode, result.stderr) == (5, b"")


def test_phase12_smoke_selects_its_database_before_the_first_application_import(tmp_path):
    refused = _child("--check", stdout=subprocess.PIPE, cwd=tmp_path, env={"DATABASE_URL": "sqlite:///data.db"})
    assert refused.returncode == 2 and refused.stdout == b"" and b"Phase 12 harness refused" in refused.stderr
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    first = min(node.lineno for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("app."))
    prepared = [node.lineno for node in ast.walk(tree) if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "prepare_or_exit"]
    assert len(prepared) == 1 and prepared[0] < first


def test_phase12_smoke_and_its_reader_import_no_process_and_no_network_module():
    from test_cloud_write_gate import imported_process_uses

    allowed = {"__future__", "argparse", "collections", "dataclasses", "datetime", "json", "math", "os", "pathlib", "re", "sys",
               "typing", "app", "phase12_harness_db", "phase12_packet"}
    for path in (SCRIPT, READER):
        source = path.read_text(encoding="utf-8")
        names = set()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                names |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom):
                names |= {(node.module or alias.name).split(".")[0] for alias in node.names}
        assert names <= allowed, path.name
        assert imported_process_uses(path.name, source, path=path) == []
        assert "ROLLOUT_" not in source.replace("does not read ROLLOUT_SMOKE", "")


def test_phase12_smoke_prints_no_question_and_no_input_value(run):
    questions = [entry["query"] for entry in _questions()]
    marker = "sentinel-0451"
    outputs = [run(_transcript()), run(_unasked(_grounded()), mode="--plan")]
    for path in (("answers", 0, "id"), ("before", "health", "body", "commit"), ("before", "health", "body", "claude_tutor"),
                 ("before", "health", "body", "environment"), ("answers", 0, "reason"), (marker,), ("before", *TRAFFIC, 0, "tag"),
                 ("after", "health", "url"), ("recorded_tutor_modes",)):
        value = _transcript()
        _set(value, path, [marker] if path == ("recorded_tutor_modes",) else marker)
        outputs.append(run(value))
        assert outputs[-1][0] in (1, 5), path
    printed = json.dumps(outputs)
    assert marker not in printed and not any(question in printed for question in questions)


def test_phase12_smoke_states_its_exit_codes():
    lines = smoke.__doc__.split("Exit codes:\n", 1)[1].splitlines()
    assert [line.split()[0] for line in lines if line.strip()] == ["0", "1", "2", "3", "5"]
    assert (smoke.EXIT_OK, smoke.EXIT_REFUSED, smoke.EXIT_FAILED, smoke.EXIT_UNREADABLE) == (0, 1, 3, 5)


def test_phase12_smoke_fixed_texts_and_exit_codes_stand_in_the_specification_and_the_runbook():
    spec = (ROOT / "docs/architecture/phase12-implementation-spec.md").read_text(encoding="utf-8")
    part = spec.split("\n#### W12-08 public smoke\n", 1)[1].split("\n#### ", 1)[0]
    listed = re.findall(r"^- `([^`]+)`(?:$|[: (])", part.split("The fixed texts, each after", 1)[1], re.MULTILINE)
    assert listed == [*smoke.TEXTS.values(), "smoke_set_v1.json differs from its sources", "smoke_set_v1.json exists"]
    runbook = (ROOT / "infra/cloudrun/deployment.md").read_text(encoding="utf-8")
    steps = runbook.split("\n### Public smoke of a candidate (W12-08)\n", 1)[1].split("\n### ", 1)[0]
    remedies = re.findall(r"^\| `([^`]+)` \| \S", steps, re.MULTILINE)
    assert remedies == listed
    for text in (part, steps):
        assert re.findall(r"^\| (\d) \| ", text, re.MULTILINE) == ["0", "1", "2", "3", "5"]


# ------------------------------------------------------------------------------------------- the shared reader


def _place(work):
    with pytest.raises(packet.Unreadable) as error:
        work()
    assert str(error.value) == error.value.place
    return error.value.place


@pytest.mark.parametrize("data", [b"{", b"\xff", b'{"a": 1, "a": 1}', b'{"a": {"b": 1, "b": 2}}', b"NaN", b"[-Infinity]", b"1e999",
                                  b"[" * 200_000, b"1 2", b"9" * 5000, "text", None],
                         ids=["open", "utf-8", "twice", "twice inside", "nan", "infinity", "overflow", "deep", "two values",
                              "digits", "text", "none"])
def test_phase12_packet_decode_refuses_what_is_not_one_strict_value(data):
    assert _place(lambda: packet.decode(data, "part")) == "part"


def test_phase12_packet_decode_accepts_strict_utf8_with_or_without_a_mark():
    value = {"a": [1, 1.5, None, True, "\u0141"], "b": {"a": -2}}
    data = json.dumps(value, ensure_ascii=False).encode("utf-8")
    assert packet.decode(data, "part") == packet.decode(b"\xef\xbb\xbf" + data, "part") == value


def test_phase12_packet_bounds_each_input_at_its_limit(tmp_path, monkeypatch):
    assert packet.LIMIT == 64 * 1024 * 1024
    monkeypatch.setattr(packet, "LIMIT", 8)
    exact, longer = b"1" + b" " * 7, b"1" + b" " * 8
    file = tmp_path / "input.json"

    def read(data):
        monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=BytesIO(data)))
        return packet.read_stdin("part")

    def load(data):
        file.write_bytes(data)
        return packet.read_file(file, "part")

    assert packet.decode(exact, "part") == 1 and read(exact) == load(exact) == exact
    for work in (lambda: packet.decode(longer, "part"), lambda: read(longer), lambda: load(longer)):
        assert _place(work) == "part"


def test_phase12_packet_reads_only_an_open_stream_and_a_regular_file(tmp_path, monkeypatch):
    closed = BytesIO(b"1")
    closed.close()
    for stream in (None, SimpleNamespace(buffer=closed)):
        monkeypatch.setattr(sys, "stdin", stream)
        assert _place(lambda: packet.read_stdin("part")) == "part"
    for path in (tmp_path, tmp_path / "missing.json", Path("a\0b")):
        assert _place(lambda: packet.read_file(path, "part")) == "part"


SECOND = "2027-01-12T10:05:00Z"


@pytest.mark.parametrize("work,accepted,refused,place", [
    (lambda v: packet.keys(v, ("a",), "p", optional=("b",)), [{"a": 1}, {"b": 1, "a": 1}], {"b": 1}, "p.a"),
    (lambda v: packet.keys(v, ("a",), "p"), [{"a": 1}], {"a": 1, "secret": 1}, "p"),
    (lambda v: packet.keys(v, (), "p"), [{}], [], "p"),
    (lambda v: packet.envelope(v, "r", ("a",), "p"), [{"report": "r", "format_version": 1, "a": 1}],
     {"report": "s", "format_version": 1, "a": 1}, "p.report"),
    (lambda v: packet.envelope(v, "r", ("a",), "p"), [{"report": "r", "format_version": 1, "a": 1}],
     {"a": 1, "report": "r", "format_version": 1}, "p.report"),
    (lambda v: packet.envelope(v, "r", ("a",), "p"), [{"report": "r", "format_version": 1, "a": 1}],
     {"report": "r", "format_version": 1.0, "a": 1}, "p.format_version"),
    (lambda v: packet.envelope(v, "r", ("a",), "p"), [{"report": "r", "format_version": 1, "a": 1}],
     {"report": "r", "a": 1, "format_version": 1}, "p.format_version"),
    (lambda v: packet.text(v, packet.COMMIT, "p"), ["a" * 40], "a" * 40 + "\n", "p"),
    (lambda v: packet.text(v, packet.SHA256, "p"), ["a" * 64], "A" * 64, "p"),
    (lambda v: packet.text(v, packet.DIGEST, "p"), ["sha256:" + "a" * 64], "a" * 64, "p"),
    (lambda v: packet.text(v, packet.CODE, "p"), ["mode_off"], 7, "p"),
    (lambda v: packet.word(v, ("a", "b"), "p"), ["a", "b"], "c", "p"),
    (lambda v: packet.word(v, ("a", "b"), "p"), ["a"], ["a"], "p"),
    (lambda v: packet.flag(v, "p"), [True, False], 1, "p"),
    (lambda v: packet.count(v, "p"), [0, 5], True, "p"),
    (lambda v: packet.count(v, "p"), [0], -1, "p"),
    (lambda v: packet.count(v, "p", minimum=1), [1], 0, "p"),
    (lambda v: packet.count(v, "p"), [1], 1.0, "p"),
    (lambda v: packet.items(v, "p"), [[], [1]], {}, "p"),
    (lambda v: packet.stamp(packet.moment(v, "p")), [SECOND, "0099-02-03T04:05:06Z"], "2027-02-29T10:05:00Z", "p"),
    (lambda v: packet.stamp(packet.moment(v, "p")), [SECOND], "2027-01-12T24:00:00Z", "p"),
    (lambda v: packet.stamp(packet.moment(v, "p")), [SECOND], "2027-01-12T10:05:00.5Z", "p"),
    (lambda v: packet.stamp(packet.moment(v, "p")), [SECOND], "\u0662027-01-12T10:05:00Z", "p"),
])
def test_phase12_packet_fields_name_the_place_and_accept_the_neighbour(work, accepted, refused, place):
    for value in accepted:
        assert work(value) == value
    assert _place(lambda: work(refused)) == place


def test_phase12_packet_reads_a_gap_only_with_a_known_code():
    codes = ("mode_off",)
    assert packet.gap(packet.not_measured("mode_off"), codes, "p") == "mode_off"
    assert packet.gap({"a": 1}, codes, "p") is None and packet.gap(7, codes, "p") is None
    assert _place(lambda: packet.gap({"not_measured": "lost"}, codes, "p")) == "p.not_measured"
    assert _place(lambda: packet.gap({"not_measured": "mode_off", "a": 1}, codes, "p")) == "p"


def test_phase12_packet_need_and_clock():
    packet.need(True, "p")
    assert _place(lambda: packet.need(0, "p")) == "p"
    now = packet.now()
    assert now.tzinfo is UTC and now.microsecond == 0 and abs(datetime.now(UTC) - now) < timedelta(minutes=1)


def test_phase12_packet_parser_takes_each_option_once_and_in_full(capsys):
    parser = packet.Parser(prog="tool")
    parser.add_argument("--value")
    assert parser.parse_args(["--value", "a"]).value == parser.parse_args(["--value=a"]).value == "a"
    for arguments in (["--val", "a"], ["--value", "a", "--value", "b"], ["--value=a", "--value", "b"]):
        with pytest.raises(SystemExit) as stop:
            parser.parse_args(arguments)
        assert stop.value.code == 2
    assert "an option is given twice" in capsys.readouterr().err


@pytest.mark.parametrize("arguments", [["--flag=marker"], ["--marker"], ["marker"], ["--marker=x"], ["--kind", "marker"], ["--kind"], []])
def test_phase12_packet_parser_never_repeats_an_argument(arguments, capsys):
    parser = packet.Parser(prog="tool")
    parser.add_argument("--flag", action="store_true")
    parser.add_argument("--kind", choices=("a", "b"), required=True)
    assert parser.parse_args(["--flag", "--kind", "a"]).kind == "a"
    with pytest.raises(SystemExit) as stop:
        parser.parse_args(arguments)
    said = capsys.readouterr()
    assert stop.value.code == 2 and not said.out and "marker" not in said.err
    assert "tool: error: an option is unknown, missing or has a wrong value" in said.err


HEAD = {"report": "r", "state": "refused"}


def _raise(error):
    raise error


@pytest.mark.parametrize("work,code,printed", [
    (lambda: (3, {"a": "\u0141"}), 3, '{"a": "\\u0141"}\n'),
    (lambda: _raise(packet.Unreadable("p.a")), 5, '{"report": "r", "state": "refused", "problems": ["input: p.a"]}\n'),
    (lambda: _raise(KeyError("secret")), 5, '{"report": "r", "state": "refused", "problems": ["input"]}\n'),
])
def test_phase12_packet_finish_prints_one_object_and_no_exception_text(capsys, work, code, printed):
    assert packet.finish(work, head=HEAD, unreadable=5) == code
    assert capsys.readouterr() == (printed, "")


class _Stream:
    def __init__(self, take):
        self.take, self.data = take, b""

    def write(self, data):
        taken = self.take(len(data))
        if type(taken) is int and taken > 0:
            self.data += bytes(data[:taken])
        return taken


@pytest.mark.parametrize("take,complete", [(lambda size: size, True), (lambda size: 1, True), (lambda size: 0, False),
                                           (lambda size: None, False), (lambda size: _raise(BrokenPipeError()), False)])
def test_phase12_packet_output_is_written_in_full_or_never_a_success(monkeypatch, take, complete):
    stream = _Stream(take)
    monkeypatch.setattr(sys, "stdout", SimpleNamespace(buffer=stream, flush=lambda: None))
    code = packet.finish(lambda: (0, {"a": 1}), head=HEAD, unreadable=5)
    if not complete:
        sys.stdout.close()
    assert code == (0 if complete else 5) and (stream.data == b'{"a": 1}\n') is complete


def test_phase12_packet_emit_refuses_a_value_that_is_not_finite(monkeypatch):
    with pytest.raises(ValueError):
        packet.emit({"a": float("nan")})
    monkeypatch.setattr(sys, "stdout", None)
    with pytest.raises(packet.ClosedOutput):
        packet.emit({"a": 1})


def test_phase12_packet_committed_files_are_compared_by_bytes_and_never_overwritten(tmp_path):
    path, data = tmp_path / "sample.json", packet.dump({"b": "\u0141", "a": [1]})
    assert data == '{\n  "b": "\u0141",\n  "a": [\n    1\n  ]\n}\n'.encode()
    with pytest.raises(packet.Refused, match="^refused: sample.json differs from its sources$"):
        packet.check_file(path, data)
    packet.write_file(path, data)
    packet.check_file(path, data)
    with pytest.raises(packet.Refused, match="^refused: sample.json exists$"):
        packet.write_file(path, b"new")
    assert path.read_bytes() == data
    with pytest.raises(packet.Refused):
        packet.check_file(path, data.replace(b"\n", b"\r\n"))
