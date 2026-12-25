"""Synthetic operator evidence for the offline Phase 12 decision. Expected states are literal."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path

import pytest

from app.core.config_package import DEFAULT_PACKAGE_PATH, canonical_sha256, load_config_package
from app.services.rollout import decision, results


NOW = datetime(2027, 1, 13, 11, tzinfo=UTC)
START = NOW - timedelta(days=1, minutes=30)
END = NOW - timedelta(minutes=30)
OPENED = START - timedelta(minutes=40)
API = "qcai-api"
WEB = "qcai-frontend"
REPO = "https://github.com/example/qcai-studio"
REGISTRY = "us-central1-docker.pkg.dev/naylinnaung/qcai-repo"
QUESTIONS = {"out_of_scope": list(range(10)), "in_scope": list(range(5))}
INDEX = ("| Id | Started (UTC) | Severity | Kind | Summary | Status | Post-mortem |\n"
         "|---|---|---|---|---|---|---|\n")
MISSING = {"not_measured": "not_supplied"}


@pytest.fixture(scope="module")
def package():
    return load_config_package(DEFAULT_PACKAGE_PATH, governed=True)


def utc(when):
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def sides(service=API):
    return ((service + "-00110-abc", "1"*40, "sha256:" + "2"*64),
            (service + "-00109-def", "3"*40, "sha256:" + "4"*64))


def identity(side):
    return dict(zip(("revision", "commit", "digest"), side, strict=True))


def live(service=API, percent=10):
    new, old = sides(service)

    def export(who, when):
        return {"metadata": {"name": who[0], "creationTimestamp": utc(when)},
                "status": {"imageDigest": REGISTRY + "/" + service + "@" + who[2]}}

    rows = [{"revisionName": who[0], "percent": share, "tag": "c-" + who[1][:12],
             "url": f"https://c-{who[1][:12]}---{service}-abc-uc.a.run.app"}
            for who, share in ((new, percent), (old, 100-percent))]
    return {"report": "qcai-live", "format_version": 1, "observed_utc": utc(END),
            "service_export": {"metadata": {"name": service}, "status": {"traffic": rows}},
            "candidate_export": export(new, START - timedelta(hours=2)),
            "incumbent_export": export(old, START - timedelta(days=2))}


def read_live(data, **kw):
    return results.read_live(data, now=NOW, service=API, candidate=sides()[0], incumbent=sides()[1],
                             expected_share=kw.get("expected_share", 10))


def main_ci():
    run = {"id": 21, "run_attempt": 1, "created_at": utc(OPENED), "repository": {"html_url": REPO},
           "path": ".github/workflows/ci.yml", "head_branch": "main", "head_sha": "1"*40,
           "event": "push", "status": "completed", "conclusion": "success"}
    return {"report": "qcai-main-ci", "format_version": 1, "observed_utc": utc(END),
            "candidate_run": run, "latest_run": dict(run, id=22, head_sha="5"*40, created_at=utc(START))}


def read_ci(data):
    return results.read_main_ci(data, now=NOW, repository=REPO, commit="1"*40)


def smoke(service=API, stage="canary"):
    return {"report": "qcai-smoke", "format_version": 1, "service": service, "environment": "development",
            "stage": stage, "candidate": identity(sides(service)[0]),
            "api_commit": "1"*40 if service == API else "7"*40,
            "config_package_sha256": "8"*64 if service == API else {"not_measured": "not_reported_by_service"},
            "question_set_sha256": canonical_sha256(QUESTIONS), "tutor_mode": "off",
            "tutor_scope": {"not_measured": "mode_off"},
            "started_utc": utc(OPENED + timedelta(seconds=1)), "finished_utc": utc(START - timedelta(minutes=1)),
            "out_of_scope": {"asked": 10, "abstained": 10, "cited": 0, "server_error": 0, "no_reply": 0},
            "in_scope": {"asked": 5, "abstained": 5, "verified": 0, "generated": 0, "server_error": 0, "no_reply": 0}}


def read_smoke(data, service=API, **changes):
    args = dict(now=NOW, service=service, environment="development", stage="canary", candidate=sides(service)[0],
                api_commit="1"*40 if service == API else "7"*40, package_sha="8"*64, question_set=QUESTIONS,
                tutor_mode="off", opened=OPENED, since=START, export_end=END)
    return results.read_smoke(data, **(args | changes))


def statement(index=INDEX):
    return {"report": "qcai-operator-statement", "format_version": 1, "owner_role": "Platform Owner",
            "stated_utc": utc(NOW), "service": API, "environment": "development", "candidate": identity(sides()[0]),
            "covers": {"since": utc(OPENED), "until": utc(END)},
            "index_sha256": sha256(index.encode()).hexdigest(), "unfiled_incidents": 0, "triggers": []}


def read_statement(data, index=INDEX):
    return results.read_operator_statement(data, now=NOW, service=API, environment="development",
                                           candidate=sides()[0], index=index, export_start=OPENED, export_end=END)


def supplied():
    new, old = sides()
    values = {"frontend-ready-availability": "1440/1440", "correct-abstention": "19/20",
              "escalation-share": "3/50", "residual-error": "1/100", "panel-availability": "2/1"}
    rows = {k: {side: {"value": v, "observations": 20} for side in ("candidate", "incumbent")}
            for k, v in values.items()}
    return {"report": "qcai-supplied-slis", "format_version": 1, "since": utc(START), "until": utc(END),
            "candidate": {"revision": new[0], "commit": new[1]}, "incumbent": {"revision": old[0], "commit": old[1]},
            "rows": rows}


def read_slis(data, package, **kw):
    return results.read_supplied_slis(data, now=NOW, candidate=sides()[0], incumbent=sides()[1], package=package,
                                      since=kw.get("since", START), until=END, before_canary=kw.get("before", False))


@pytest.mark.parametrize("key,make", [("live", live), ("main_ci", main_ci), ("smoke", smoke),
                                      ("operator_statement", statement), ("supplied_slis", supplied)])
def test_each_report_is_closed_and_computes_its_own_state(key, make, package):
    reader = {"live": read_live, "main_ci": read_ci, "smoke": read_smoke, "operator_statement": read_statement,
              "supplied_slis": lambda data: read_slis(data, package)}[key]
    original = make()
    assert reader(original).state == "passed"
    assert reader(MISSING).state == "missing"
    for bad in (None, [], "private-marker", dict(original, result="passed"), dict(original, format_version=True),
                dict(original, report="other"), dict(reversed(original.items())),
                *({k: v for k, v in original.items() if k != missing} for missing in original)):
        result = reader(bad)
        assert result.state == "malformed"
        assert result.problem.startswith(f"refused: {key}: malformed: ") and "private-marker" not in result.problem


def test_live_shares_are_added_per_revision_and_bound_to_images():
    data = live()
    rows = data["service_export"]["status"]["traffic"]
    rows[0]["percent"] = 7
    rows.extend([{"revisionName": rows[0]["revisionName"], "percent": 3}, {"revisionName": rows[1]["revisionName"]}])
    data["candidate_export"]["metadata"]["creationTimestamp"] = "2027-01-12T08:00:00.123456789Z"
    result = read_live(data)
    assert result.state == "passed" and result.values["shares"] == {sides()[0][0]: 10, sides()[1][0]: 90}
    assert read_live(data, expected_share=0).state == "failed"
    assert read_live(dict(data, incumbent_export={"not_measured": "absent"})).state == "failed"
    data["incumbent_export"]["status"]["imageDigest"] = REGISTRY + "/qcai-api@" + "sha256:" + "5"*64
    assert read_live(data).state == "other_candidate"


@pytest.mark.parametrize("fault", [{"percent": True}, {"percent": 9}, {"percent": -1}, {"latestRevision": True},
                                   {"revisionName": "qcai-api-x --bad"}, {"tag": []}, {"extra": 1}])
def test_live_refuses_ambiguous_traffic(fault):
    data = live()
    data["service_export"]["status"]["traffic"][0].update(fault)
    assert read_live(data).state == "malformed"


@pytest.mark.parametrize("read,make,time", [(read_live, live, "observed_utc"), (read_ci, main_ci, "observed_utc"),
                                            (read_statement, statement, "stated_utc")])
def test_observation_time_boundaries(read, make, time):
    data = make()
    for seconds, state in ((1, "malformed"), (0, "passed"), (-3600, "passed"), (-3601, "stale")):
        data[time] = utc(NOW + timedelta(seconds=seconds))
        if time == "stated_utc":
            # The observation must be made after the export, even at the age boundary.
            data["covers"]["until"] = utc(END - timedelta(hours=1))
            result = results.read_operator_statement(data, now=NOW, service=API, environment="development",
                        candidate=sides()[0], index=INDEX, export_start=OPENED, export_end=END - timedelta(hours=1))
        else:
            result = read(data)
        assert result.state == state
    for bad in ("2027-01-13T24:00:00Z", "2027-01-13T10:00:00.0Z", "2027-01-13T10:00:00+00:00", True):
        assert read(dict(make(), **{time: bad})).state == "malformed"


@pytest.mark.parametrize("red", ["failure", "timed_out", "startup_failure"])
def test_red_candidate_and_later_red_main_are_distinct(red):
    data = main_ci()
    data["latest_run"]["conclusion"] = red
    assert read_ci(data).state == "failed" and read_ci(data).values["red_candidate"] is False
    data["latest_run"]["head_sha"] = "1"*40
    assert read_ci(data).values["red_candidate"] is True
    data["candidate_run"]["conclusion"] = red
    data["latest_run"]["conclusion"] = "success"
    assert read_ci(data).values["red_candidate"] is True
    data["candidate_run"]["event"] = "pull_request"
    assert read_ci(data).state == "other_candidate"


def test_inconsistent_and_incomplete_ci():
    data = main_ci()
    data["candidate_run"].update(status="queued", conclusion=None)
    assert read_ci(data).state == "no_verdict"
    data["candidate_run"]["conclusion"] = "success"
    assert read_ci(data).state == "malformed"
    data = main_ci()
    data["latest_run"]["id"] = data["candidate_run"]["id"]
    assert read_ci(data).state == "malformed"


@pytest.mark.parametrize("where,changes,state", [
    ("out_of_scope", {"abstained": 9}, "failed"),
    ("out_of_scope", {"cited": 1}, "failed"),
    ("out_of_scope", {"abstained": 9, "server_error": 1}, "failed"),
    ("in_scope", {"abstained": 4, "server_error": 1}, "failed"),
    ("in_scope", {"abstained": 4, "no_reply": 1}, "no_verdict"),
    ("in_scope", {"abstained": 4, "verified": 1}, "passed"),
    ("in_scope", {"abstained": 4, "generated": 1}, "malformed"),
    ("in_scope", {"no_reply": True}, "malformed"),
    ("out_of_scope", {"abstained": 9, "no_reply": 1, "cited": 1}, "failed"),
    ("out_of_scope", {"abstained": 11}, "malformed"),
    ("out_of_scope", {"asked": 11}, "other_candidate"),
])
def test_smoke_evidence_subtotals_and_precedence(where, changes, state):
    data = smoke()
    data[where].update(changes)
    assert read_smoke(data).state == state


def test_smoke_matches_stage_identity_scope_and_api():
    data = smoke()
    assert read_smoke(data, question_set=None).state == "missing"
    for field, value in (("environment", "production"), ("stage", "production"),
                         ("candidate", identity(sides()[1])), ("api_commit", "3"*40),
                         ("config_package_sha256", "a"*64), ("question_set_sha256", "b"*64)):
        assert read_smoke(dict(data, **{field: value})).state == "other_candidate"
    data["api_commit"] = {"not_measured": "api_split"}
    assert read_smoke(data).state == "malformed"
    data = smoke(WEB)
    assert read_smoke(data, WEB).state == "passed"
    data["out_of_scope"]["cited"] = 1
    data["api_commit"] = {"not_measured": "api_split"}
    assert read_smoke(data, WEB).state == "no_verdict"


@pytest.mark.parametrize("service,gap,field", [
    (API, {"tutor_mode": None}, "tutor_mode"), (API, {"tutor_mode": "private-marker"}, "tutor_mode"),
    (API, {"package_sha": None}, "config_package_sha256"), (WEB, {"api_commit": None}, "api_commit"),
    *((service, dict(question_set=None, question_set_sha256=canonical_sha256(QUESTIONS)), "question_set")
      for service in (API, WEB))])
def test_an_unknown_live_value_keeps_a_failed_smoke_and_blocks_a_passed_one(service, gap, field):
    data = smoke(service)
    assert read_smoke(data, service, **gap).problem == f"refused: smoke: missing: {field}"
    data["in_scope"].update(abstained=4, no_reply=1)
    assert read_smoke(data, service, **gap).state == "missing"
    data["out_of_scope"]["cited"] = 1
    assert read_smoke(data, service, **gap).problem == "refused: smoke: failed: out_of_scope"
    # A known difference refuses the failure also beside an unknown value, and is the one that is named.
    for name, value in (("candidate", identity(sides(service)[1])), ("stage", "production"),
                        ("environment", "production"), ("question_set_sha256", "b"*64)):
        assert read_smoke(dict(data, **{name: value}), service, **gap).state == "other_candidate"
    other = smoke(WEB if service == API else API)
    other["out_of_scope"]["cited"] = 1
    assert read_smoke(other, service, **gap).state == "other_candidate"
    for part in ("revision", "commit", "digest"):
        changed = dict(data, candidate=dict(data["candidate"], **{part: identity(sides(service)[1])[part]}))
        assert read_smoke(changed, service, **gap).problem == f"refused: smoke: other_candidate: candidate.{part}"


@pytest.mark.parametrize("service", [API, WEB])
def test_the_pinned_hash_binds_a_smoke_without_its_question_set(service):
    pin = canonical_sha256(QUESTIONS)
    gap = dict(question_set=None, question_set_sha256=pin)
    data = smoke(service)
    failed = json.loads(json.dumps(data))
    failed["out_of_scope"]["cited"] = 1
    # Without the set and without the pin nothing binds the report to the questions.
    for report in (data, failed):
        assert read_smoke(report, service, question_set=None).problem == "refused: smoke: missing: question_set"
    # The set gives the number of questions. Its absence may not turn another number into a pass.
    short = dict(data, in_scope=dict(data["in_scope"], asked=1, abstained=1))
    assert read_smoke(short, service).state == "other_candidate"
    assert read_smoke(short, service, **gap).problem == "refused: smoke: missing: question_set"
    empty = dict(data, **{name: dict.fromkeys(data[name], 0) for name in ("out_of_scope", "in_scope")})
    assert read_smoke(empty, service, **gap).problem == "refused: smoke: missing: question_set"
    # The other checks still apply to a failure.
    assert read_smoke(dict(failed, question_set_sha256="private-marker"), service, **gap).state == "malformed"
    assert read_smoke(dict(failed, started_utc=utc(END)), service, **gap).state == "malformed"
    assert read_smoke(failed, service, question_set=None, question_set_sha256="b"*64).problem == (
        "refused: smoke: other_candidate: question_set_sha256")
    # A set that can be read decides by its own hash.
    assert read_smoke(data, service, question_set_sha256=pin).state == "passed"


@pytest.mark.parametrize("service,known,field", [
    (API, {"tutor_mode": "grounded"}, "tutor_mode"), (API, {"package_sha": "a"*64}, "config_package_sha256"),
    (WEB, {"api_commit": "3"*40, "api_recorded": START}, "api_commit"),
    (WEB, {"api_commit": {"not_measured": "api_split"}, "api_recorded": START}, "api_commit")])
def test_a_known_live_difference_still_refuses_a_failed_smoke(service, known, field):
    data = smoke(service)
    data["out_of_scope"]["cited"] = 1
    assert read_smoke(data, service, **known).problem == f"refused: smoke: other_candidate: {field}"


@pytest.mark.parametrize("commit", ["3"*40, {"not_measured": "api_split"}])
def test_only_a_later_api_record_shows_that_the_api_moved(commit):
    data = smoke(WEB)
    failed = json.loads(json.dumps(data))
    failed["out_of_scope"]["cited"] = 1
    end = datetime.fromisoformat(data["finished_utc"])
    for when in (None, OPENED, end - timedelta(seconds=1), end):
        seen = dict(api_commit=commit, api_recorded=when)
        assert read_smoke(data, WEB, **seen).problem == "refused: smoke: missing: api_commit"
        assert read_smoke(failed, WEB, **seen).problem == "refused: smoke: failed: out_of_scope"
    for report in (data, failed):
        seen = read_smoke(report, WEB, api_commit=commit, api_recorded=end + timedelta(seconds=1))
        assert seen.problem == "refused: smoke: other_candidate: api_commit"
    # A record that agrees confirms the release at any time.
    for when in (OPENED, end, START):
        assert read_smoke(data, WEB, api_recorded=when).state == "passed"


def _routes(*pairs):
    return [{"revision": f"qcai-api-{number:05d}-abc", "percent": share} for number, share in pairs]


def _api_record(when, commit="7"*40, *, environment=None, **entry):
    row = {"service": API, "traffic": _routes((7, 100)), "ready": {"commit": commit}}
    if environment:
        row["health"] = {"commit": commit, "environment": environment}
    return "name", {"recorded_utc": utc(when), "kind": "deployment", "services": [row | entry]}


def _api_release(*history):
    return decision._api_commit(list(history), "development")


def test_the_newest_api_record_of_the_environment_decides():
    old, new = _api_record(OPENED, "6"*40), _api_record(START)
    assert _api_release() == (None, None)
    assert _api_release(old, new) == ("7"*40, START)
    # An unknown newest release is not replaced by an older one.
    assert _api_release(old, _api_record(START, MISSING))[0] is None
    assert _api_release(old, _api_record(START, traffic=_routes((8, 10), (7, 90)))) == (results.API_SPLIT, START)
    # A record without a readable time cannot be placed before or after the smoke.
    for value in (None, "private-marker", "2027-01-12T10:30:00"):
        _, undated = _api_record(START)
        undated["recorded_utc"] = value
        assert _api_release(old, ("name", undated)) == (None, None)
    del undated["recorded_utc"]
    assert _api_release(old, ("name", undated)) == (None, None)
    # Another environment is not used, whether the stage or the health response names it.
    assert _api_release(old, _api_record(START, environment="production")) == ("6"*40, OPENED)
    assert _api_release(old, _api_record(START, stage={"environment": "production"})) == ("6"*40, OPENED)
    assert _api_release(old, _api_record(START, environment="development")) == ("7"*40, START)
    assert _api_release(_api_record(START, environment="production")) == (None, None)
    # A refused attempt or another service says nothing about the API release.
    refused = _api_record(START)
    refused[1]["kind"] = "refused_attempt"
    assert _api_release(old, refused, _api_record(START, service=WEB)) == ("6"*40, OPENED)


@pytest.mark.parametrize("stage,health,expected", [
    ({}, {}, "used"), ({"environment": "development"}, {}, "used"), ({}, {"environment": "DEVELOPMENT"}, "used"),
    ({"environment": "development"}, {"environment": "Development"}, "used"),
    ({}, {"environment": "Preview"}, "skipped"), ({"environment": "staging"}, {}, "skipped"),
    ({"environment": "production"}, {"environment": "Production"}, "skipped"),
    # A gap says that the label is not known. That is not the older record that has no label.
    *(({}, {"environment": label}, "unknown") for label in ("", " ", "dev", " production", None, 0, ["production"], MISSING)),
    ({"environment": ""}, {}, "unknown"), ({"environment": "development"}, {"environment": "production"}, "unknown"),
    ({"environment": "production"}, {"environment": "development"}, "unknown"),
    ({"environment": "production"}, {"environment": "staging"}, "unknown"),
    ({"environment": "production"}, {"environment": MISSING}, "unknown")])
def test_only_another_supported_environment_takes_a_record_out(stage, health, expected):
    old, new = _api_record(OPENED, "6"*40), _api_record(START, stage=stage, health=health)
    assert _api_release(old, new)[0] == {"used": "7"*40, "skipped": "6"*40, "unknown": None}[expected]


def test_one_record_with_two_api_entries_names_no_release():
    old, new = _api_record(OPENED, "6"*40), _api_record(START, environment="production")
    new[1]["services"] += _api_record(START)[1]["services"]
    assert _api_release(old, new) == (None, None)


@pytest.mark.parametrize("traffic,expected", [
    (_routes((7, 60), (7, 40)), "7"*40), (_routes((8, 0), (7, 60), (7, 40)), "7"*40),
    ([*_routes((7, 100)), {"revision": None, "percent": 0}], "7"*40),
    (_routes((7, 50), (7, 10), (8, 40)), results.API_SPLIT),
    *((rows, None) for rows in (
        [], None, _routes((7, 60)), _routes((7, 60), (8, 60)), _routes((7, 100), (7, 100)), [{"percent": 100}],
        [*_routes((7, 60)), {"percent": 40}], [*_routes((7, 60)), {"revision": " ", "percent": 40}],
        [*_routes((7, 60)), {"revision": "private-marker", "percent": 40}],
        [dict(row, image_digest=image) for row, image in zip(_routes((7, 60), (7, 40)), "ab")]))])
def test_the_shares_are_added_per_revision_before_a_split_is_seen(traffic, expected):
    assert _api_release(_api_record(OPENED, "6"*40), _api_record(START, traffic=traffic))[0] == expected


@pytest.mark.parametrize("bad", ["100", True, 100.0, -1, None])
def test_a_share_that_is_not_a_count_is_no_known_split(bad):
    record = _api_record(START, traffic=[*_routes((7, 100)), *_routes((8, bad))])
    assert _api_release(_api_record(OPENED, "6"*40), record) == (None, None)


def test_a_rolled_back_api_record_names_the_release_that_serves_again():
    row = _api_record(START, "6"*40, traffic=_routes((7, 0), (6, 100)),
                      stage={"environment": "development", "outcome": "rolled_back"})
    assert _api_release(_api_record(OPENED), row) == ("6"*40, START)
    failed = smoke(WEB)
    failed["out_of_scope"]["cited"] = 1
    seen = dict(zip(("api_commit", "api_recorded"), _api_release(row)))
    assert read_smoke(failed, WEB, **seen).state == "other_candidate"
    row[1]["recorded_utc"] = utc(OPENED)
    seen = dict(zip(("api_commit", "api_recorded"), _api_release(row)))
    assert read_smoke(failed, WEB, **seen).state == "failed"


UNREPORTED = {"not_measured": "not_reported_by_service"}
# Each value is there, but it is neither a full commit nor the exact gap of the tools.
NO_COMMIT = [None, "", "unknown", "7"*12, "8"*12, 8, False, [], ["7"*40], {}, MISSING, {"not_measured": False},
             {"not_measured": []}, {"not_measured": "private-marker"}, dict(UNREPORTED, commit="8"*40)]


@pytest.mark.parametrize("ready,health,expected", [
    ("7"*40, UNREPORTED, "7"*40), (UNREPORTED, "7"*40, "7"*40), ("7"*40, "7"*40, "7"*40),
    (UNREPORTED, UNREPORTED, None),
    ("7"*40, "8"*40, None), ("8"*40, "7"*40, None),  # Two different answers do not name one release.
    *((value, "7"*40, None) for value in NO_COMMIT), *(("7"*40, value, None) for value in NO_COMMIT)])
def test_api_release_takes_a_full_commit_from_either_response(ready, health, expected):
    assert _api_release(_api_record(START, ready={"commit": ready}, health={"commit": health}))[0] == expected


@pytest.mark.parametrize("name", ["ready", "health"])
def test_api_release_uses_the_other_response_only_for_an_absent_one(name):
    whole = {"ready": {"commit": "7"*40}, "health": {"commit": "7"*40}}
    for gap in ({}, {"error": "timeout"}, {"not_measured": "unreachable"}):
        assert _api_release(_api_record(START, **(whole | {name: gap}))) == ("7"*40, START)
    record = _api_record(START, **whole)
    del record[1]["services"][0][name]
    assert _api_release(record) == ("7"*40, START)
    # A malformed response is no gap. An older record does not replace it.
    old = _api_record(OPENED)
    for part in (None, "private-marker", [], 7, False, {"not_measured": False}, {"not_measured": "private-marker"},
                 {"not_measured": "unreachable", "commit": "8"*40}, dict(MISSING, commit="7"*40)):
        assert _api_release(old, _api_record(START, **(whole | {name: part})))[0] is None


def test_one_api_revision_has_one_image_on_all_its_routes():
    def released(*rows):
        return _api_release(_api_record(START, traffic=[
            {"revision": f"qcai-api-0000{number}-abc", "percent": share, "image_digest": image}
            for number, share, image in rows]))[0]

    assert released((7, 60, "a"), (7, 40, "a"), (7, 0, "a")) == released((7, 100, "a"), (7, 0, None)) == "7"*40
    assert released((7, 100, "a"), (8, 0, "b")) == "7"*40  # Another revision without a share.
    assert released((7, 60, "a"), (7, 40, "a"), (7, 0, "b")) is released((7, 100, None), (7, 0, "a"), (7, 0, "b")) is None
    # A damaged revision does not establish a split either.
    assert released((7, 60, "a"), (8, 40, "b")) == results.API_SPLIT
    assert released((7, 60, "a"), (8, 40, "b"), (8, 0, "c")) is None


def test_smoke_d29_grounded_and_switched_off():
    data = smoke()
    scope = {"excluded_from": ["recommissioning", "CUSUM", "X6"],
             "no_claude_evidence_for": ["AC-12-4", "AC-12-5"], "claude_answer_verification": "unverified"}
    data["tutor_scope"] = scope
    assert read_smoke(data).state == "passed"
    data["tutor_mode"] = "grounded"
    assert read_smoke(data).state == "other_candidate"
    assert read_smoke(data, tutor_mode="grounded").state == "no_verdict"
    data["in_scope"].update(generated=1, abstained=4)
    assert read_smoke(data, tutor_mode="grounded").state == "passed"
    for gap in ("mode_off", "d29_not_established"):
        data["tutor_scope"] = {"not_measured": gap}
        assert read_smoke(data, tutor_mode="grounded").state != "passed"
    data["out_of_scope"]["cited"] = 1
    assert read_smoke(data, tutor_mode="grounded").state == "failed"
    data["tutor_scope"] = dict(scope, excluded_from=["X6"])
    assert read_smoke(data, tutor_mode="grounded").state == "malformed"


@pytest.mark.parametrize("offset,verdict", [(59, "stale"), (60, "passed"), (604800, "passed"), (604801, "stale")])
def test_smoke_age_is_against_soak_start_even_on_day_nine(offset, verdict):
    end = START - timedelta(seconds=offset)
    data = dict(smoke(), started_utc=utc(end-timedelta(seconds=2)), finished_utc=utc(end))
    result = read_smoke(data, opened=START-timedelta(days=8), now=START+timedelta(days=2))
    assert result.state == verdict


@pytest.mark.parametrize("stage", ["shadow", "production"])
def test_outside_split_smoke_uses_the_end_of_the_export(stage):
    data = smoke(stage=stage)
    for age, state in ((-1, "stale"), (604800, "passed"), (604801, "stale")):
        finish = END - timedelta(seconds=age)
        data.update(started_utc=utc(finish-timedelta(minutes=1)), finished_utc=utc(finish))
        assert read_smoke(data, stage=stage, since=None, opened=END-timedelta(days=8)).state == state
    assert read_smoke(smoke(stage=stage), stage=stage, opened=END, since=None).state == "stale"


def incident(day, *, kind="privacy", status="resolved"):
    return f"| INC-{day} | {day} (about 00:48Z) | SEV-1 | {kind} | synthetic | {status} | pending |\n"


def test_index_windows_and_incident_attribution():
    index = INDEX + "".join(incident(day) for day in ("2026-12-15", "2026-12-16", "2027-01-13"))
    data = statement(index)
    gap = {"not_measured": "incident_not_attributed"}
    unknown = read_statement(data, index.replace("\n", "\r\n"))
    assert unknown.state != "passed" and unknown.values["privacy"] == {"candidate": gap, "incumbent": gap}
    data["triggers"] = [{"trigger": "privacy_incident", "attribution": "candidate", "incident": "INC-2026-12-16"}]
    one = read_statement(data, index)
    assert one.state == "failed" and one.values["confirmed"] == ("privacy_incident",)
    assert one.values["privacy"] == {"candidate": "1/1", "incumbent": gap}
    data["triggers"].append(dict(data["triggers"][0], incident="INC-2027-01-13", attribution="other"))
    assert read_statement(data, index).values["privacy"] == one.values["privacy"]
    data["triggers"][1]["attribution"] = "candidate"
    assert read_statement(data, index).values["privacy"] == {"candidate": "2/1", "incumbent": "0/1"}
    data["triggers"].append(deepcopy(data["triggers"][1]))
    assert read_statement(data, index).state == "malformed"


def test_statement_open_incident_and_trust_checks():
    index = INDEX + incident("2026-12-15", kind="outage", status="open")
    data = statement(index)
    assert read_statement(data, index).values["open_sev1"] == 1
    assert read_statement(data, index).state != "passed"
    assert read_statement(data).state == "other_candidate"
    assert read_statement(statement(), "").state == "malformed"
    assert read_statement(dict(statement(), unfiled_incidents=1)).state == "failed"
    assert read_statement(dict(statement(), unfiled_incidents=False)).state == "malformed"
    data = statement()
    data["covers"]["since"] = utc(OPENED + timedelta(seconds=1))
    assert read_statement(data).state == "stale"
    actual = (Path(__file__).resolve().parents[3] / "docs/operations/incidents/INDEX.md").read_text(encoding="utf-8")
    assert isinstance(results.incident_index(actual, END.date())[0], int)


@pytest.mark.parametrize("trigger", ["privacy_incident", "corpus_governance_override", "secret_in_logs",
                                     "unresolvable_citation", "learner_state_in_prompt", "licensed_text_in_logs",
                                     "delivered_v1_hard_failure"])
def test_statement_does_not_assume_which_revision_caused_a_stop(trigger):
    index = INDEX + incident("2027-01-12")
    data = statement(index)
    for who in ("other", "unknown", "candidate"):
        data["triggers"] = [{"trigger": trigger, "attribution": who, "incident": "INC-2027-01-12"}]
        result = read_statement(data, index)
        assert result.state == "failed"
        assert result.values["confirmed"] == ((trigger,) if who == "candidate" else ())
    for field, invalid in (("trigger", "red_main"), ("attribution", "we"), ("incident", "private-marker")):
        changed = deepcopy(data)
        changed["triggers"][0][field] = invalid
        assert read_statement(changed, index).state == "malformed"


def test_only_the_five_outside_measurements_can_be_supplied(package):
    data = supplied()
    rows = data["rows"]
    for name in rows:
        changed = deepcopy(data)
        del changed["rows"][name]
        assert read_slis(changed, package).state == "malformed"
    for name in ("privacy-incidents", "api-availability", "unknown"):
        assert read_slis(dict(data, rows={**rows, name: rows["residual-error"]}), package).state == "malformed"
    assert read_slis(dict(data, since=utc(START-timedelta(seconds=1))), package).state == "other_candidate"
    assert read_slis(dict(data, incumbent=data["candidate"]), package).state == "other_candidate"
    for bad in ({"value": "1/0", "observations": 1}, {"value": "2/1", "observations": 1},
                {"value": "1/1", "observations": True}, {"value": "1/1", "observations": 0}):
        rows["escalation-share"]["candidate"] = bad
        assert read_slis(data, package).state == "malformed"
    rows["escalation-share"]["candidate"] = {"value": "11/100", "observations": 100}
    rows["correct-abstention"]["incumbent"] = MISSING
    answer = read_slis(data, package)
    assert answer.state == "no_verdict" and answer.values["rows"]["escalation-share"]["candidate"]["value"] == "11/100"
    data["since"] = utc(END - timedelta(days=7))
    assert read_slis(data, package, before=True).state == "passed"
    data["since"] = utc(END - timedelta(days=7, seconds=1))
    assert read_slis(data, package, before=True).state != "passed"


@pytest.mark.parametrize("key", ["live", "main_ci", "smoke", "operator_statement", "supplied_slis"])
def test_each_report_refuses_hostile_fields_and_never_echoes_them(key, package):
    data, read = {"live": (live(), read_live), "main_ci": (main_ci(), read_ci),
                  "smoke": (smoke(), read_smoke), "operator_statement": (statement(), read_statement),
                  "supplied_slis": (supplied(), lambda value: read_slis(value, package))}[key]

    def paths(obj):
        if isinstance(obj, (list, dict)):
            for k, v in enumerate(obj) if isinstance(obj, list) else obj.items():
                yield (k,)
                for tail in paths(v):
                    yield (k, *tail)

    assert read(data).state == "passed"
    for path in paths(data):
        for bad in (None, False, True, -1, float("nan"), {}, [False], "private-marker"):
            copy = deepcopy(data)
            row = copy
            for field in path[:-1]:
                row = row[field]
            row[path[-1]] = bad
            result = read(copy)
            assert result.state != "passed", path
            assert "private-marker" not in result.problem
            assert result.state in {"malformed", "other_candidate", "no_verdict", "failed"}


def test_report_ages_are_checked_even_on_an_unexpected_traffic_split():
    data = live(percent=0)
    data["observed_utc"] = utc(NOW - timedelta(hours=1, seconds=1))
    result = read_live(data)
    assert result.state == "failed" and result.values["fresh"] is False
    data["candidate_export"]["metadata"]["creationTimestamp"] = "2027-01-13T09:59:59.000000001Z"
    assert read_live(data).state == "malformed"


def test_smoke_needs_the_record_before_the_first_request():
    data = smoke()
    for seconds in (-1, 0, 1):
        data["started_utc"] = utc(OPENED + timedelta(seconds=seconds))
        assert read_smoke(data).state == ("passed" if seconds == 1 else "stale")


def test_ci_checks_the_workflow_and_dates_for_both_runs():
    for side in ("candidate_run", "latest_run"):
        for field, value in (("repository", {"html_url": "https://github.com/example/unrelated"}),
                             ("path", ".github/workflows/other.yml"), ("head_branch", "elsewhere"), ("event", "schedule")):
            data = main_ci()
            data[side][field] = value
            assert read_ci(data).state == "other_candidate"
        data = main_ci()
        data[side]["created_at"] = utc(NOW)
        assert read_ci(data).state == "malformed"
        data = main_ci()
        data[side]["conclusion"] = "cancelled"
        assert read_ci(data).state == "no_verdict"
    data = main_ci()
    data["latest_run"] = dict(data["candidate_run"])
    assert read_ci(data).state == "passed"


def test_supplied_escalation_has_both_pre_canary_age_bounds(package):
    for age in (-1, 86400, 86401):
        end = NOW - timedelta(seconds=age)
        report = dict(supplied(), since=utc(end-timedelta(days=7)), until=utc(end))
        assert read_slis(report, package, before=True).state == (
            "malformed" if age < 0 else "passed" if age == 86400 else "stale")


def test_incident_index_rejects_a_damaged_table():
    row = incident("2027-01-13")
    for bad in (INDEX+row+row, INDEX+row.replace("privacy", ""), INDEX+row.replace("SEV-1", "bad"),
                INDEX+row.replace("2027-01-13 (", "2027-01-12 ("), INDEX+row.replace("2027-01-13", "2027-02-30")):
        assert read_statement(statement(bad), bad).state == "malformed"


# Decision tests supply their own revision identities and build the record bytes through the v4 writer.
def release_rows(package, service=API, *, settings_only=False, split=True, incumbent_mode="uuidv7"):
    import test_phase12_stage_records as t
    from test_phase12_stage_rules import rename

    new, old = sides(service)
    if settings_only:
        old = (old[0], *new[1:])
    records = []
    steps = (*t.EARLY, "canary") if split else t.EARLY
    for no, name in enumerate(steps):
        stage = t._example(package, name, service=service)
        for side, (rev, commit, digest) in zip(t.SIDES, (new, old), strict=True):
            rename(stage[side], commit, digest, rev)
        if service == API:
            stage["incumbent"]["health"]["tutor_submission_keys"] = incumbent_mode
        if name == "canary":
            stage.update(outcome="held", reason="evidence_missing")
            for field in ("window", "slis", "answer_requests", "timely_answer_requests"):
                stage[field] = {"not_measured": "not_established"}
        seen = t._observation(stage, OPENED - timedelta(minutes=3-no))
        if settings_only:
            seen["traffic"][1]["tag"] += "-pa"
        records.append(t.writer.build_stage_record(stage, seen, package=package.raw, repository=REPO))
    assert t._recheck(package, records) == len(records)
    return records


def case(package, service=API, *, settings_only=False, split=True, incumbent_mode="uuidv7"):
    from test_phase12_stage_records import _packet
    from test_phase12_rollback_freeze import _pin

    rows = release_rows(package, service, settings_only=settings_only, split=split, incumbent_mode=incumbent_mode)
    files = _packet(rows)
    snapshot = live(service, 10 if split else 0)
    if settings_only:
        traffic = snapshot["service_export"]["status"]["traffic"]
        traffic[1]["tag"] = traffic[0]["tag"] + "-pa"
        traffic[1]["url"] = traffic[0]["url"].replace(traffic[0]["tag"], traffic[1]["tag"])
        snapshot["incumbent_export"]["status"] = snapshot["candidate_export"]["status"].copy()
    origin = snapshot["service_export"]["status"]["traffic"][0]["url"]
    side = rows[-1]["services"][0]["stage"]["candidate"]
    health = dict(side["health"], environment="production" if service == WEB else "development")
    ready = dict(side["ready"], ranking_mode="off", ranking_setting="off")
    if service == WEB:
        for name in ("revision", "corpus_version", "config_package_sha256"):
            ready.pop(name, None)
    packet = {"record_files": files, "live": snapshot,
              "health": {"url": origin+"/health", "http_status": 200, "body": health},
              "ready": {"url": origin+"/ready", "http_status": 200, "body": ready}}
    scope = dict(now=NOW, environment="development", service=service, candidate=sides(service)[0],
                 records_tree=_pin(files), repository=REPO, stage="canary" if split else "internal",
                 since=START if split else None, until=END if split else None)
    return packet, scope


def load_context(packet, scope, package):
    from app.services.rollout import decision

    by_major = lambda major: package if major == int(package.package_version.split(".")[0]) else None
    return decision.context(packet, decision.Scope(**scope), package_for_major=by_major, default_package=package)


def target(packet, scope, package, manifest=("corpus-" + "e"*16, False)):
    from app.services.rollout import decision

    return decision.rollback_target(load_context(packet, scope, package), manifest)


def alter_latest(packet, scope, edit):
    from test_phase12_rollback_freeze import _pin

    files = packet["record_files"]
    key = max(files)
    row = json.loads(files[key])
    edit(row["services"][0]["stage"])
    files[key] = json.dumps(row)
    scope["records_tree"] = _pin(files)


@pytest.mark.parametrize("service", [API, WEB])
@pytest.mark.parametrize("same_image", [True, False])
def test_only_the_recorded_live_incumbent_can_be_the_target(package, service, same_image):
    packet, scope = case(package, service, settings_only=same_image)
    ctx = load_context(packet, scope, package)
    assert ctx.history_ok and ctx.opening == OPENED and ctx.current_share == 10
    assert ctx.package.sha256 == package.sha256
    assert ctx.incumbent[0] == sides(service)[1][0]
    assert ctx.incumbent[2] == sides(service)[int(not same_image)][2]
    answer = target(packet, scope, package)
    assert (answer.code, answer.revision, answer.problem) == (3, sides(service)[1][0], None)
    packet["live"]["incumbent_export"] = {"not_measured": "absent"}
    refused = target(packet, scope, package)
    assert (refused.code, refused.revision) == (4, None)
    text = "refused: incumbent revision absent"
    if service == WEB:
        text += "; a full rollback by digest is the operator's (scripts/rollback_by_digest.py); it refuses until a full release is recorded"
    assert refused.problem == text


def test_target_order_and_discrepant_shares(package):
    packet, scope = case(package)
    rows = packet["live"]["service_export"]["status"]["traffic"]
    rows[0]["percent"], rows[1]["percent"] = 5, 95
    answer = target(packet, scope, package)
    assert answer.code == 3 and answer.revision == sides()[1][0]
    assert any("5%" in item and "10%" in item for item in answer.warnings)
    rows[1]["percent"] = 85
    rows.append({"revisionName": "qcai-api-00999-new", "percent": 10})
    assert target(packet, scope, package).problem == "refused: a third revision serves: qcai-api-00999-new"
    scope["records_tree"] = "0"*40
    assert target(packet, scope, package).problem == (
        "refused: deployment history not established; use the by-name rollback of the runbook")
    rows[0]["percent"], rows[1]["percent"], rows[2]["percent"] = 0, 0, 100
    answer = target(packet, scope, package)
    assert (answer.code, answer.revision) == (3, None)
    assert any("qcai-api-00999-new" in item for item in answer.warnings)
    packet["live"]["observed_utc"] = utc(NOW-timedelta(hours=2))
    assert target(packet, scope, package).problem == "refused: live traffic not established"


def test_api_paid_modes_and_manifest_are_independent_refusals(package):
    packet, scope = case(package, settings_only=True, incumbent_mode="replay-only")
    assert target(packet, scope, package).problem == "refused: incumbent mode replay-only differs from the candidate's uuidv7"
    packet, scope = case(package)
    assert target(packet, scope, package, None).problem == "refused: the incumbent's manifest not established"
    assert target(packet, scope, package, ("corpus-"+"f"*16, False)).problem == "refused: the incumbent's manifest not established"
    assert target(packet, scope, package, ("corpus-"+"e"*16, True)).problem == (
        "refused: the incumbent's manifest approves a withdrawn item")
    packet["health"] = {"not_measured": "unreachable"}
    alter_latest(packet, scope, lambda s: s["candidate"].update(health={"not_measured": "unreachable"}))
    assert target(packet, scope, package).revision == sides()[1][0]
    alter_latest(packet, scope, lambda s: s["incumbent"]["health"].pop("tutor_submission_keys"))
    assert target(packet, scope, package).problem == "refused: incumbent paid-request mode not recorded"


def test_invalid_target_is_not_replaced_by_an_older_stage(package):
    packet, scope = case(package)
    alter_latest(packet, scope, lambda s: s.update(reason="private-marker"))
    answer = target(packet, scope, package)
    assert (answer.code, answer.revision, answer.problem) == (4, None, "refused: stage record of the candidate invalid")
    assert "private-marker" not in str(answer)
    packet, scope = case(package)
    alter_latest(packet, scope, lambda s: s["incumbent"].update(revision="unsafe --bad"))
    answer = target(packet, scope, package)
    assert answer.code == 4 and "unsafe" not in str(answer)


def test_rollback_does_not_depend_on_a_different_records_content(package):
    packet, scope = case(package)
    from test_phase12_rollback_freeze import _pin

    packet["record_files"]["2026-01-01T000000Z.json"] = json.dumps({
        "recorded_utc": "2026-01-01T00:00:00Z", "services": False})
    scope["records_tree"] = _pin(packet["record_files"])
    ctx = load_context(packet, scope, package)
    assert not ctx.history_ok
    answer = target(packet, scope, package)
    assert answer.code == 3 and answer.revision == sides()[1][0] and answer.warnings


def test_another_service_stage_never_supplies_the_rollback_target(package):
    packet, scope = case(package)
    other, other_scope = case(package, WEB)
    other["record_files"] = packet["record_files"]
    other_scope["records_tree"] = scope["records_tree"]
    assert target(other, other_scope, package).problem == "refused: stage record of the candidate missing"
    other["live"]["service_export"]["status"]["traffic"][0]["percent"] = 90
    assert target(other, other_scope, package).problem == "refused: live traffic not established"


def test_the_literal_priority_of_the_decision_causes():
    from app.services.rollout.decision import CAUSES

    assert CAUSES == ("stop_the_line", "cusum_alarm", "eg_sli_miss", "ot_sli_miss", "smoke_failed", "sample_deadline",
                      "operator_decision", "shared_ot_miss", "hold_sli_miss", "evidence_missing", "checks_passed")


def log(package, who, when, event, **values):
    return {"time": utc(when), "versions": {"commit": who[1], "cloud_run_revision": who[0],
            "config_package_sha256": package.sha256}, "event": event, **values}


def full_case(package, *, total=200, step="canary"):
    packet, args = case(package, split=step == "canary")
    new, old = sides()
    lines = [log(package, new, START-timedelta(hours=2), "startup", governance_enforced=True)]
    for side in (new, old):
        for i in range(total if side == new else 5):
            lines.append(log(package, side, START+timedelta(seconds=i), "http.request",
                             method="POST", route="/assistant/chat", status=200, latency_ms=500))
        for route in ("/search", "/health"):
            lines.append(log(package, side, START, "http.request", method="GET", route=route, status=200, latency_ms=100))
        lines.extend([log(package, side, START, "tutor.v2.run", passed_v1=True, completed=True, cost_units=1),
                      log(package, side, START, "tutor.ledger.attempted", decision="answer"),
                      log(package, side, START, "tutor.ledger.appended", delivery="legacy",
                          seq=1 if side == new else 2, record_hash="d"*64, duplicate=False),
                      log(package, side, START, "v3.status", queue={"age_p90_s": 40}),
                      log(package, side, START, "v3.scan", drawn_x6=1, deliveries=20)])
    start = utc(START-timedelta(hours=2))
    interval = {"service": API, "since": utc(START), "until": utc(END),
                "candidate": identity(new), "incumbent": identity(old),
                "traffic": [{"revision": who[0], "image_digest": f"{REGISTRY}/{API}@{who[2]}",
                             "latest_revision": False, "percent": pct} for who, pct in ((new, 10), (old, 90))]}
    attestation = statement()
    attestation["covers"]["since"] = start
    packet.update(export={"since": start, "until": utc(END), "lines": lines}, traffic_intervals=[interval],
                  ranking_rows=[], x5_closures=[], main_ci=main_ci(), operator_statement=attestation,
                  supplied_slis=supplied(), smoke=dict(smoke(stage=step), config_package_sha256=package.sha256))
    args["stage"] = step
    return packet, args


def assess(packet, args, package, *, index=INDEX, operator=False, manifest=("corpus-"+"e"*16, False), load=None):
    from app.services.rollout import decision
    from scripts import rollout_guard

    return decision.decide(packet, decision.Scope(**args, operator_rollback=operator), reports=rollout_guard,
                           package_for_major=load or (lambda major: package if major == int(package.package_version.split(".")[0]) else None),
                           default_package=package, question_set=QUESTIONS, index=index, manifest=manifest)


def test_the_full_window_is_one_decision_with_no_execution_authority(package):
    data, scope = full_case(package)
    snapshot = deepcopy(data)
    answer = assess(data, scope, package)
    assert answer.decision == "promote", (answer.causes, answer.problems)
    assert answer.causes == ["checks_passed"] and not answer.problems
    assert answer.record["outcome"] == "passed" and answer.record["answer_requests"] == 200
    assert answer.record["slis"]["escalation-share"] == {"candidate": "3/50", "incumbent": "3/50"}
    assert answer.record["slis"]["privacy-incidents"] == {"candidate": "0/1", "incumbent": "0/1"}
    assert answer.record["stop_basis"] == []
    assert data == snapshot


def test_no_promotion_without_a_real_opening_record(package):
    from test_phase12_rollback_freeze import _pin

    data, scope = full_case(package)
    del data["record_files"][max(data["record_files"])]
    scope["records_tree"] = _pin(data["record_files"])
    result = assess(data, scope, package)
    assert result.decision == "hold" and "evidence_missing" in result.causes
    assert "refused: opening record missing" in result.problems
    data["main_ci"]["candidate_run"]["conclusion"] = "failure"
    stopped = assess(data, scope, package)
    assert stopped.decision == "rollback" and stopped.target.revision == sides()[1][0]


@pytest.mark.parametrize("cause", ["log", "smoke", "statement", "red", "operator"])
def test_an_independent_stop_overrides_missing_or_bad_measurements(package, cause):
    data, scope = full_case(package)
    data["export"]["lines"].append({"event": "http.request", "status": []})
    data["supplied_slis"] = {"bogus": "private-marker"}
    data.pop("ranking_rows")
    data["private-marker"] = None
    trigger = {"log": "learner_state_in_prompt", "smoke": "smoke_failed", "statement": "licensed_text_in_logs",
               "red": "red_main", "operator": "operator_decision"}[cause]
    if cause == "log":
        data["export"]["lines"].append(log(package, sides()[0], OPENED, "gateway.stopped",
                                            origin="instance", reason="payload_violation"))
    elif cause == "smoke":
        data["smoke"]["out_of_scope"]["cited"] = 1
    elif cause == "statement":
        data["operator_statement"]["triggers"] = [{"trigger": trigger, "attribution": "candidate",
                                                   "incident": "INC-2027-01-12"}]
    elif cause == "red":
        data["main_ci"]["candidate_run"]["conclusion"] = "timed_out"
    answer = assess(data, scope, package, operator=cause == "operator")
    assert answer.decision == "rollback" and answer.target.code == 3
    assert answer.causes == [{"smoke": "smoke_failed", "operator": "operator_decision"}.get(cause, "stop_the_line"),
                             "evidence_missing"]
    assert answer.record["stop_basis"] == [{"trigger": trigger, "basis": {
        "log": "log_export", "smoke": "result", "red": "result", "statement": "statement",
        "operator": "operator"}[cause]}]
    assert "private-marker" not in str(answer.problems)


def test_absent_candidate_package_still_counts_a_verified_event(package):
    data, scope = full_case(package)
    data["export"]["lines"].append(log(package, sides()[0], OPENED, "tutor.v1.legacy_guard_withheld", check_id="V1.1"))
    answer = assess(data, scope, package, load=lambda _: None)
    assert answer.decision == "rollback" and answer.causes[0] == "stop_the_line"
    assert answer.record is None and answer.target.code == 4


@pytest.mark.parametrize("which", ["shared", "missing", "incumbent_good"])
@pytest.mark.parametrize("name", ["api-availability", "latency-p95-read", "latency-p95-search", "latency-p95-answer",
                                  "answer-rate", "v3-queue-age", "frontend-ready-availability", "correct-abstention",
                                  "panel-availability"])
def test_ac_12_2_a_candidate_ot_breach_never_yields_promote(package, which, name):
    data, scope = full_case(package)
    for i, side in enumerate(sides()):
        if i and which == "incumbent_good":
            continue
        missing = bool(i and which == "missing")
        if name in data["supplied_slis"]["rows"]:
            data["supplied_slis"]["rows"][name]["incumbent" if i else "candidate"] = (
                MISSING if missing else {"observations": 30, "value": "0/1"})
            continue
        for line in data["export"]["lines"]:
            if line["versions"]["cloud_run_revision"] != side[0]:
                continue
            if name == "api-availability" and line["event"] == "http.request":
                line["status"] = 404 if missing else 500
            if name == "answer-rate" and line["event"] == "tutor.ledger.attempted":
                line.update(event="other" if missing else line["event"], decision="abstain")
            if name == "v3-queue-age" and line["event"] == "v3.status":
                line["queue"] = {} if missing else {"age_p90_s": 300000}
            if name.startswith("latency-") and line.get("route") == {
                    "latency-p95-answer": "/assistant/chat", "latency-p95-search": "/search",
                    "latency-p95-read": "/health"}[name]:
                line["latency_ms"] = None if missing else 10000
    answer = assess(data, scope, package)
    cause = "shared_ot_miss" if which == "shared" else "ot_sli_miss"
    assert answer.decision == ("hold" if which == "shared" else "rollback")
    assert answer.causes[0] == cause and answer.breached[cause] == [name]
    assert answer.record["reason"] == cause


def test_unattributed_privacy_row_keeps_an_attributed_candidate_stop(package):
    index = INDEX + incident("2027-01-12") + incident("2027-01-13")
    data, scope = full_case(package)
    data["operator_statement"]["index_sha256"] = sha256(index.encode()).hexdigest()
    hold = assess(data, scope, package, index=index)
    gap = {"not_measured": "incident_not_attributed"}
    assert hold.decision == "hold" and hold.record["slis"]["privacy-incidents"] == dict.fromkeys(
        ("candidate", "incumbent"), gap)
    data["operator_statement"]["triggers"] = [
        {"trigger": "privacy_incident", "incident": "INC-2027-01-13", "attribution": "candidate"}]
    answer = assess(data, scope, package, index=index)
    assert answer.decision == "rollback"
    assert answer.record["slis"]["privacy-incidents"] == {"candidate": "1/1", "incumbent": gap}
    assert answer.record["stop_basis"] == [{"trigger": "privacy_incident", "basis": "statement"}]


def test_plan_j_a_failed_smoke_is_a_rollback_trigger(package):
    data, scope = full_case(package)
    for change in (MISSING, dict(data["smoke"], stage="internal"),
                   dict(data["smoke"], finished_utc=utc(START))):
        assert assess(dict(data, smoke=change), scope, package).decision == "hold"
    data["smoke"]["out_of_scope"]["cited"] = 1
    answer = assess(data, scope, package)
    assert answer.causes[0] == "smoke_failed" and answer.record["reason"] == "smoke_failed"


@pytest.mark.parametrize("sustained", [False, True])
def test_alarm_before_soak_or_after_measured_window_is_not_hidden(package, sustained):
    for when in (OPENED + timedelta(seconds=2), END + timedelta(seconds=1)):
        data, scope = full_case(package)
        data["export"]["until"] = data["operator_statement"]["covers"]["until"] = utc(NOW)
        data["export"]["lines"].append(log(package, sides()[0], when,
            "ranking.sustained_alarm" if sustained else "ranking.alarm",
            stream="canary:qcai-api:"+sides()[0][0], sustained=sustained, observations=4, statistic="4.3"))
        result = assess(data, scope, package)
        assert result.decision == "rollback"
        assert result.causes[0] == ("stop_the_line" if sustained else "cusum_alarm")


@pytest.mark.parametrize("field", ["record_files", "live", "export", "health", "ready", "traffic_intervals",
                                   "main_ci", "smoke", "supplied_slis", "operator_statement", "ranking_rows",
                                   "x5_closures"])
def test_partial_evidence_neither_promotes_nor_swallows_independent_stops(package, field):
    packet, scope = full_case(package)
    for bad in (None, {"private-marker": False}, MISSING, "private-marker"):
        sample = deepcopy(packet)
        if bad is None:
            sample.pop(field)
        else:
            sample[field] = bad
        result = assess(sample, scope, package)
        assert result.decision == "hold", (field, bad)
        assert "private-marker" not in str(result.problems)
        if field not in ("record_files", "supplied_slis"):
            row = sample["supplied_slis"]["rows"]["correct-abstention"]
            row["candidate"] = {"observations": 30, "value": "0/1"}
            breached = assess(sample, scope, package)
            assert breached.decision == "rollback" and breached.breached["ot_sli_miss"] == ["correct-abstention"]
        if field == "main_ci":
            sample["export"]["lines"].append(log(package, sides()[0], START, "citations.unresolved_on_read"))
        else:
            sample["main_ci"]["candidate_run"]["conclusion"] = "failure"
        answer = assess(sample, scope, package)
        assert answer.decision == "rollback" and answer.causes[0] == "stop_the_line"
        assert "private-marker" not in str(answer.problems)


def age_window(packet, args, end):
    args.update(now=end+timedelta(seconds=60), until=end)
    packet["main_ci"]["observed_utc"] = packet["live"]["observed_utc"] = utc(end)
    packet["operator_statement"]["stated_utc"] = utc(end)
    packet["operator_statement"]["covers"]["until"] = packet["export"]["until"] = utc(end)
    packet["supplied_slis"]["until"] = packet["traffic_intervals"][0]["until"] = utc(end)


@pytest.mark.parametrize("seconds,total,smokes,state", [(-1, 199, 0, "hold"), (0, 199, 0, "rollback"),
                                                        (0, 185, 15, "rollback"), (0, 200, 0, "promote")])
def test_plan_j_a_low_traffic_canary_that_misses_its_sample_by_the_deadline_rolls_back(package, seconds, total, smokes, state):
    packet, args = full_case(package, total=total)
    end = OPENED + timedelta(days=7, seconds=seconds)
    age_window(packet, args, end)
    for i in range(smokes):
        packet["export"]["lines"].append(log(package, sides()[0], OPENED + timedelta(seconds=i+2),
            "http.request", method="POST", route="/assistant/chat", status=200, latency_ms=50))
    result = assess(packet, args, package)
    assert result.decision == state
    if state == "rollback":
        assert result.causes[0] == "sample_deadline"
        assert result.record["reason"] == "operator_decision"
        assert result.record["stop_basis"] == [{"trigger": "sample_deadline", "basis": "log_export"}]


def test_window_deadline_and_measured_zero_have_their_own_evidence(package):
    data, args = full_case(package, total=199)
    age_window(data, args, START + timedelta(days=7))
    # A request after the smoke but before --since makes the split clock pass, but not the window clock.
    data["export"]["lines"].append(log(package, sides()[0], START-timedelta(seconds=1),
                                      "http.request", method="POST", route="/qa/ask", status=200))
    answer = assess(data, args, package)
    assert answer.causes[0] == "sample_deadline" and answer.record["reason"] == "sample_deadline"
    assert answer.record["timely_answer_requests"] == 199
    data["export"]["lines"] = [line for line in data["export"]["lines"]
                               if line["versions"]["cloud_run_revision"] == sides()[1][0]]
    assert assess(data, args, package).causes[0] == "sample_deadline"
    data["operator_statement"] = MISSING
    assert assess(data, args, package).decision == "hold"


def test_a_late_reassessment_cannot_restart_an_expired_split(package):
    data, args = full_case(package)
    first = START + timedelta(days=7)
    age_window(data, args, first + timedelta(days=1))
    args["since"] = first
    data["traffic_intervals"][0]["since"] = data["supplied_slis"]["since"] = utc(first)
    data["smoke"]["started_utc"] = utc(first-timedelta(minutes=3))
    data["smoke"]["finished_utc"] = utc(first-timedelta(minutes=2))
    for row in data["export"]["lines"]:
        if row["event"] != "startup":
            row["time"] = utc(datetime.fromisoformat(row["time"])+timedelta(days=7))
    result = assess(data, args, package)
    assert result.decision == "rollback" and result.causes[0] == "sample_deadline"
    assert result.record["answer_requests"] == 200 and result.record["reason"] == "operator_decision"


def test_measured_incident_alarm_eg_ot_smoke_and_operator_are_all_visible(package):
    data, args = full_case(package)
    new = sides()[0]
    lines = data["export"]["lines"]
    lines.extend([log(package, new, START, "gateway.stopped", origin="instance", reason="secret_in_logs"),
                  log(package, new, START, "ranking.alarm", stream=f"canary:{API}:{new[0]}",
                      sustained=False, observations=4, statistic="4.4")])
    for row in lines:
        if row["versions"]["cloud_run_revision"] != new[0]:
            continue
        if row["event"] == "tutor.v2.run":
            row["completed"] = False
        elif row["event"] == "http.request":
            row["status"] = 500
    data["smoke"]["out_of_scope"]["cited"] = 1
    report = assess(data, args, package, operator=True)
    assert report.causes[:5] == ["stop_the_line", "cusum_alarm", "eg_sli_miss", "ot_sli_miss", "smoke_failed"]
    assert "operator_decision" in report.causes and "checks_passed" not in report.causes
    assert report.breached["eg_sli_miss"] == ["verification-completion"]
    assert report.breached["ot_sli_miss"] == ["api-availability"]
    assert report.record["stop_basis"] == [{"trigger": "secret_in_logs", "basis": "log_export"}]


def test_a_rollback_without_a_safe_target_keeps_the_decision(package):
    data, scope = full_case(package)
    answer = assess(data, scope, package, manifest=None, operator=True)
    assert answer.decision == "rollback" and answer.target.code == 4 and answer.target.revision is None
    assert answer.target.problem == "refused: the incumbent's manifest not established"


def steady_case(package, step):
    from test_phase12_rollback_freeze import _pin
    from test_phase12_stage_records import _packet, _example, _build, _observation
    from test_phase12_stage_rules import rename

    packet, args = full_case(package, step=step)
    rows = release_rows(package, split=step == "production")
    if step == "internal":
        rows = rows[:1]
    else:
        # Complete a measured canary with both identities and an unchanged, repeated soak.
        for n, stage_name in enumerate(("canary", "production")):
            stage = _example(package, stage_name)
            for key, who in zip(("candidate", "incumbent"), sides(), strict=True):
                rename(stage[key], who[1], who[2], who[0])
            stage["window"] = {"since": utc(START), "until": utc(END)}
            rows.append(_build(package, stage, _observation(stage, END + timedelta(seconds=n+1))))
        packet["live"] = live(percent=100)
        packet["live"]["observed_utc"] = utc(NOW)
        packet["smoke"]["started_utc"] = utc(END+timedelta(minutes=1))
        packet["smoke"]["finished_utc"] = utc(END+timedelta(minutes=3))
    packet["record_files"] = _packet(rows)
    args["records_tree"] = _pin(packet["record_files"])
    packet["export"]["until"] = packet["operator_statement"]["covers"]["until"] = utc(NOW)
    packet["export"]["lines"] = packet["export"]["lines"][:1]
    packet.update(traffic_intervals=MISSING, supplied_slis=MISSING)
    return packet, args


@pytest.mark.parametrize("step", ["internal", "production"])
def test_zero_and_full_share_need_no_new_ledger_append_or_measurement_window(package, step):
    packet, args = steady_case(package, step)
    result = assess(packet, args, package)
    assert result.decision == "promote", result.problems
    assert (result.record is None) == (step == "production")
    if step == "internal":
        assert result.record["name"] == "internal" and result.record["share"] == 0
    packet["health"] = {"not_measured": "unreachable"}
    hold = assess(packet, args, package)
    assert hold.decision == "hold" and hold.record is None and hold.problems


@pytest.mark.parametrize("count", [4, 8])
@pytest.mark.parametrize("after", [False, True])
def test_chart_replay_detects_alarms_on_either_side_of_review_window(package, count, after):
    data, args = full_case(package)
    data["ready"]["body"].update(ranking_mode="shadow", ranking_setting="shadow",
                                ranking={"parameters_sha256": package.ranking.parameters_sha256, "available": True},
                                gateway={"registry": "development"})
    data["export"]["until"] = data["operator_statement"]["covers"]["until"] = utc(NOW)
    for row in data["export"]["lines"]:
        if row["event"] == "tutor.ledger.appended" and not after:
            row["seq"] += 20
    for i in range(count):
        seq = (10 if after else 1) + i
        at = (END if after else OPENED) + timedelta(seconds=i+1)
        data["export"]["lines"].append(log(package, sides()[0], at, "tutor.ledger.appended",
                                           seq=seq, record_hash=f"{seq:064x}", duplicate=False, delivery="delivered"))
        data["ranking_rows"].append({"kind": "outcome", "ledger_seq": seq, "record_hash": f"{seq:064x}",
                                     "model": package.ranking.static_models[0], "y": 0})
    answer = assess(data, args, package)
    assert answer.decision == "rollback"
    assert answer.causes[0] == ("stop_the_line" if count == 8 else "cusum_alarm")


def passed_case(package):
    from test_phase12_stage_records import _example, _build, _observation
    from test_phase12_stage_rules import rename
    from test_phase12_rollback_freeze import _pin

    packet, scope = full_case(package)
    first = assess(packet, scope, package)
    stage = _example(package)
    for key, who in zip(("candidate", "incumbent"), sides(), strict=True):
        rename(stage[key], who[1], who[2], who[0])
    stage.update({key: first.record[key] for key in first.measurements})
    row = _build(package, stage, _observation(stage, END + timedelta(seconds=1)))
    packet["record_files"]["2027-01-13T103001Z.json"] = json.dumps(row)
    scope["records_tree"] = _pin(packet["record_files"])
    packet["live"]["observed_utc"] = utc(NOW)
    return packet, scope


def test_a_passed_canary_requires_a_production_trial_and_an_existing_share(package):
    packet, scope = passed_case(package)
    result = assess(packet, scope, package)
    assert result.decision == "promote"
    assert result.record["name"] == "production" and result.record["share"] == 100
    packet["supplied_slis"]["rows"]["correct-abstention"]["candidate"]["value"] = "20/20"
    result = assess(packet, scope, package)
    assert result.decision == "hold" and result.record is None and result.problems


def test_only_the_current_attempt_controls_the_deadline(package):
    from test_phase12_rollback_freeze import _pin

    data, scope = full_case(package, total=199)
    age_window(data, scope, START+timedelta(days=7))
    prior = release_rows(package)
    earlier = deepcopy(prior[-1])
    stage = earlier["services"][0]["stage"]
    stage.update(name="canary", outcome="passed")
    earlier["recorded_utc"] = utc(OPENED - timedelta(days=5))
    data["record_files"]["2027-01-07T095000Z.json"] = json.dumps(earlier)
    scope["records_tree"] = _pin(data["record_files"])
    assert "sample_deadline" in assess(data, scope, package).causes


def test_live_snapshot_older_than_recorded_opening_cannot_establish_the_stage(package):
    packet, scope = full_case(package)
    from test_phase12_rollback_freeze import _pin

    files = packet["record_files"]
    latest = json.loads(files.pop(max(files)))
    when = NOW - timedelta(minutes=20)
    latest["recorded_utc"] = utc(when)
    files[utc(when).replace(":", "")+".json"] = json.dumps(latest)
    scope["records_tree"] = _pin(files)
    rows = packet["live"]["service_export"]["status"]["traffic"]
    rows[0]["percent"], rows[1]["percent"] = 0, 100
    for offset, expected in ((-1, 4), (0, 4), (1, 3)):
        packet["live"]["observed_utc"] = utc(when+timedelta(seconds=offset))
        answer = assess(packet, scope, package, operator=True)
        assert answer.decision == "rollback" and answer.target.code == expected
        assert ("refused: live traffic not established" in answer.problems) is (expected == 4)
        if expected == 4:
            assert answer.record is None


def test_an_earlier_measurement_does_not_erase_an_attributed_stop_with_a_damaged_window(package):
    packet, scope = full_case(package)
    packet["export"]["lines"].append(log(package, sides()[0], START, "gateway.stopped",
                                          origin="instance", reason="secret_in_logs"))
    packet["export"]["since"] = "not-a-date"
    result = assess(packet, scope, package)
    assert result.decision == "rollback" and result.causes[0] == "stop_the_line"
    assert result.record["window"] == {"not_measured": "not_established"}


def test_wrong_stage_does_not_silently_skip_production_or_soak(package):
    packet, scope = full_case(package)
    for stage in ("shadow", "production", "internal"):
        result = assess(packet, dict(scope, stage=stage, since=None, until=None), package)
        assert result.decision == "hold" and result.record is None
        assert "refused: live share differs from stage" in result.problems


def test_discrepant_shares_warn_both_on_a_hold_and_a_rollback(package):
    data, args = full_case(package)
    rows = data["live"]["service_export"]["status"]["traffic"]
    rows[0]["percent"], rows[1]["percent"] = 5, 95
    for operator in (False, True):
        result = assess(data, args, package, operator=operator)
        assert result.decision == ("rollback" if operator else "hold")
        assert sum("5%" in msg and "10%" in msg for msg in result.warnings) == 1


def test_canary_requires_a_current_candidate_health_mode(package):
    data, args = full_case(package)
    data["health"]["body"].pop("tutor_submission_keys")
    assert assess(data, args, package).decision == "hold"
    data["health"]["body"]["tutor_submission_keys"] = "replay-only"
    result = assess(data, args, package, operator=True)
    assert result.target.problem == "refused: incumbent mode uuidv7 differs from the candidate's replay-only"


def test_no_commitment_to_an_interval_after_the_export_or_before_creation(package):
    data, args = full_case(package)
    data["export"]["until"] = utc(END-timedelta(seconds=1))
    assert assess(data, args, package).decision == "hold"
    data, args = full_case(package)
    data["export"]["since"] = utc(OPENED)
    data["export"]["lines"][0]["time"] = utc(OPENED)
    result = assess(data, args, package)
    assert result.decision == "hold"
    assert result.problems == ["refused: export: candidate lifetime not established"]


def test_the_recorded_package_controls_measurements_and_chart_even_if_checkout_is_newer(tmp_path, monkeypatch):
    from test_phase12_stage_records import _two_packages

    before, later = _two_packages(tmp_path, monkeypatch, add_sli=True)
    packet, args = full_case(before)
    load = {11: before, 12: later}.get
    result = assess(packet, args, later, load=load)
    assert result.decision == "promote"
    assert result.record["comparison_package"] == {"version": "11.0.0", "sha256": before.sha256}
    assert "another-indicator" not in result.record["slis"]
    packet["export"]["lines"].append(log(before, sides()[0], START, "ranking.sustained_alarm",
                                           stream="canary:qcai-api:"+sides()[0][0], observations=4,
                                           statistic="4.3", sustained=True))
    alarm = assess(packet, args, later, load=load)
    assert alarm.record["stop_basis"] == [{"trigger": "sustained_cusum_alarm", "basis": "log_export"}]


def test_a_refused_governed_package_does_not_erase_a_confirmed_stop(package):
    from app.core.config_package import ConfigPackageError

    def refused(major):
        raise ConfigPackageError("private-marker")

    packet, args = full_case(package)
    packet["export"]["lines"].append(log(package, sides()[0], START, "tutor.v1.run", hard_fail=True, final="deliver"))
    answer = assess(packet, args, package, load=refused)
    assert answer.decision == "rollback" and answer.causes[0] == "stop_the_line"
    assert answer.target.code == 4 and answer.record is None and "private-marker" not in str(answer.problems)


def test_a_known_and_a_conflicting_mode_never_give_a_safe_target(package):
    data, args = full_case(package)
    data["health"]["body"]["tutor_submission_keys"] = "other"
    result = assess(data, args, package, operator=True)
    assert result.target.code == 4 and result.target.problem == "refused: candidate paid-request mode not recorded"


@pytest.mark.parametrize("field", ["asset_source", "status", "commit", "tutor_submission_keys"])
def test_opening_requires_both_sides_measured(package, field):
    data, args = full_case(package)
    def damage(stage):
        key = "ready" if field == "asset_source" else "health"
        stage["candidate"][key][field] = {"not_measured": "not_reported_by_service"}
    alter_latest(data, args, damage)
    assert assess(data, args, package).decision == "hold"


def test_a_broken_metrics_report_keeps_the_soak_and_the_confirmed_stop(package, monkeypatch):
    from scripts import rollout_guard

    def unavailable(*a, **kw):
        raise RuntimeError("private-marker")

    monkeypatch.setattr(rollout_guard.slo_report, "report", unavailable)
    data, args = full_case(package)
    data["export"]["lines"].append(log(package, sides()[0], START, "gateway.stopped",
                                       reason="secret_in_logs", origin="instance"))
    answer = assess(data, args, package)
    assert answer.decision == "rollback" and answer.target.code == 3
    assert answer.record["answer_requests"] == 200
    # The log reader lost its counters. The five matching independent measurements remain reportable.
    rows = data["supplied_slis"]["rows"]
    assert answer.record["slis"] == {
        entry.id: {side: rows.get(entry.id, {}).get(side, {}).get("value", {"not_measured": "not_established"})
                   for side in ("candidate", "incumbent")} for entry in package.operations.slo}
    assert "refused: service level report malformed" in answer.problems
    assert "private-marker" not in str(answer.problems)


@pytest.mark.parametrize("when, outside", [
    (END - timedelta(seconds=1), False), (END, True), (END + timedelta(minutes=1), True),
    (START - timedelta(hours=2, seconds=1), True), (NOW, True),
])
def test_stop_evidence_survives_a_contradictory_export_boundary(package, when, outside):
    data, scope = full_case(package)
    data["export"]["lines"].append(log(package, sides()[0], when, "gateway.stopped",
                                       origin="instance", reason="secret_in_logs"))
    result = assess(data, scope, package)
    assert result.decision == "rollback" and result.causes[0] == "stop_the_line"
    assert result.target.code == 3
    assert result.record["stop_basis"] == [{"trigger": "secret_in_logs", "basis": "log_export"}]
    assert ("refused: export: line outside its bounds" in result.problems) is outside


@pytest.mark.parametrize("sustained", [False, True])
def test_exported_alarm_immediately_after_the_declared_export(package, sustained):
    data, scope = full_case(package)
    new = sides()[0]
    data["export"]["lines"].append(log(package, new, END+timedelta(seconds=5),
        "ranking.sustained_alarm" if sustained else "ranking.alarm",
        stream=f"canary:{API}:{new[0]}", observations=4, sustained=sustained, statistic="4.3"))
    result = assess(data, scope, package)
    assert result.decision == "rollback" and result.causes[0] == ("stop_the_line" if sustained else "cusum_alarm")
    assert "refused: export: line outside its bounds" in result.problems


@pytest.mark.parametrize("breach", [False, True])
def test_outside_request_cannot_hide_a_measured_miss_or_enter_the_denominator(package, breach):
    data, scope = full_case(package)
    new = sides()[0]
    if breach:
        for row in data["export"]["lines"]:
            if row["event"] == "http.request" and row["versions"]["cloud_run_revision"] == new[0]:
                row["status"] = 503
    data["export"]["lines"].append(log(package, new, END, "http.request",
                                       status=503, route="/assistant/chat", method="POST", latency_ms=9999))
    result = assess(data, scope, package)
    assert result.decision == ("rollback" if breach else "hold")
    assert result.causes[0] == ("ot_sli_miss" if breach else "evidence_missing")
    assert "refused: export: line outside its bounds" in result.problems
    assert result.record["answer_requests"] == 200


@pytest.mark.parametrize("change, keep", [("extra", True), ("wrong_commit", False), ("unknown", False),
                                          ("other_stop", False), ("ordinary", False)])
def test_conflicting_identity_requires_every_copy_to_confirm_the_same_trigger(package, change, keep):
    data, scope = full_case(package)
    first = log(package, sides()[0], START, "gateway.stopped", origin="instance", reason="secret_in_logs")
    conflicting = dict(first, extra="synthetic")
    if change == "wrong_commit":
        conflicting["versions"] = dict(first["versions"], commit="a"*40)
    elif change == "unknown":
        conflicting["origin"] = "unknown"
    elif change == "other_stop":
        conflicting["reason"] = "payload_violation"
    elif change == "ordinary":
        conflicting["event"] = "v3.status"
    delivery = {"logName": "fixture", "insertId": "duplicate", "timestamp": utc(START)}
    data["export"]["lines"].extend(dict(delivery, jsonPayload=p) for p in (first, conflicting, first))
    result = assess(data, scope, package)
    assert "refused: export: inconsistent observations" in result.problems
    assert result.decision == ("rollback" if keep else "hold")
    assert ("stop_the_line" in result.causes) is keep
    if keep:
        assert result.record["stop_basis"] == [{"trigger": "secret_in_logs", "basis": "log_export"}]


def test_future_lines_cannot_trigger_an_out_of_bounds_stop(package):
    data, scope = full_case(package)
    data["export"]["lines"].append(log(package, sides()[0], NOW+timedelta(seconds=1),
                                       "gateway.stopped", origin="instance", reason="secret_in_logs"))
    result = assess(data, scope, package)
    assert result.decision == "hold" and "stop_the_line" not in result.causes


def test_later_service_levels_are_not_judged_and_the_operator_is_warned(package):
    data, scope = full_case(package)
    warning = "warning: service levels after --until are not judged"
    assert warning not in assess(data, scope, package).warnings
    data["export"]["until"] = data["operator_statement"]["covers"]["until"] = utc(NOW)
    data["export"]["lines"].extend(log(package, sides()[0], END+timedelta(seconds=i),
        "http.request", method="POST", route="/assistant/chat", status=503, latency_ms=50) for i in range(500))
    result = assess(data, scope, package)
    assert result.decision == "promote" and result.warnings == [warning]
    assert result.record["answer_requests"] == 200


@pytest.mark.parametrize("second, keep", [("same", True), ("wrong_commit", False), ("ordinary", False)])
def test_two_copies_of_an_exported_alarm_must_agree_on_the_trigger(package, second, keep):
    data, scope = full_case(package)
    first = log(package, sides()[0], START, "ranking.sustained_alarm",
                stream=f"canary:{API}:{sides()[0][0]}", observations=4, sustained=True, statistic="4.1")
    other = dict(first, extra=True)
    if second == "wrong_commit":
        other["versions"] = dict(first["versions"], commit="a"*40)
    elif second == "ordinary":
        other.update(event="http.request", status=[])
    for payload in (first, other):
        data["export"]["lines"].append(dict(logName="fixture", insertId="same", timestamp=utc(START),
                                              jsonPayload=payload))
    result = assess(data, scope, package)
    assert "refused: export: inconsistent observations" in result.problems
    assert result.decision == ("rollback" if keep else "hold")
    assert ("stop_the_line" in result.causes) is keep


@pytest.mark.parametrize("issue,expected", [
    ("hash", "other_candidate: index_sha256"), ("absent", "missing: index"),
    ("foreign", "other_candidate: candidate.revision"), ("environment", "other_candidate: environment"),
    ("unknown", "failed: triggers"), ("bad", "malformed: incident"),
])
def test_statement_stops_need_matching_identity_but_not_a_matching_index(package, issue, expected):
    data, scope = full_case(package)
    report = data["operator_statement"]
    trigger = {"trigger": "secret_in_logs", "attribution": "candidate", "incident": "INC-2027-01-12"}
    report["triggers"] = [trigger]
    if issue == "hash":
        report["index_sha256"] = "a"*64
    elif issue == "foreign":
        report["candidate"] = identity(sides()[1])
    elif issue == "environment":
        report["environment"] = "staging"
    elif issue == "unknown":
        trigger["attribution"] = "unknown"
    elif issue == "bad":
        report["triggers"].append(dict(trigger, incident="bad"))
    answer = assess(data, scope, package, index=None if issue == "absent" else INDEX)
    stopped = issue in ("hash", "absent")
    assert answer.decision == ("rollback" if stopped else "hold")
    assert ("stop_the_line" in answer.causes) is stopped
    assert "refused: operator_statement: " + expected in answer.problems
    if stopped:
        assert answer.target.code == 3
        assert answer.record["stop_basis"] == [{"trigger": "secret_in_logs", "basis": "statement"}]
        assert answer.record["slis"]["privacy-incidents"]["candidate"] == {"not_measured": "not_established"}


@pytest.mark.parametrize("bad,value", [
    ("repository", {"html_url": "https://github.com/elsewhere/qcai-studio"}),
    ("event", "pull_request"), ("path", ".github/workflows/other.yml"),
    ("head_branch", "other"), ("head_sha", "b"*40),
])
def test_an_unrelated_red_run_is_never_attributed_to_the_candidate(package, bad, value):
    data, scope = full_case(package)
    data["main_ci"]["candidate_run"].update(conclusion="failure")
    data["main_ci"]["candidate_run"][bad] = value
    answer = assess(data, scope, package)
    assert answer.decision == "hold"
    assert f"refused: main_ci: other_candidate: candidate_run.{bad}" in answer.problems


@pytest.mark.parametrize("red,wrong", [("candidate_run", "latest_run"), ("latest_run", "candidate_run")])
def test_either_red_push_is_independent_of_a_different_run(package, red, wrong):
    data, scope = full_case(package)
    data["main_ci"][red].update(head_sha=sides()[0][1], conclusion="failure")
    data["main_ci"][wrong].update(event="schedule")
    result = assess(data, scope, package)
    assert result.decision == "rollback" and result.target.code == 3
    assert result.causes[0] == "stop_the_line"
    assert f"refused: main_ci: other_candidate: {wrong}.event" in result.problems
    assert result.record["stop_basis"] == [{"trigger": "red_main", "basis": "result"}]
    data["main_ci"][wrong]["id"] = -1
    malformed = assess(data, scope, package)
    assert malformed.decision == "hold" and "stop_the_line" not in malformed.causes
    assert f"refused: main_ci: malformed: {wrong}.id" in malformed.problems


def test_run_age_cannot_cancel_a_valid_red_push_and_inconsistent_dates_hold(package):
    data, scope = full_case(package)
    data["main_ci"]["observed_utc"] = utc(NOW-timedelta(hours=2))
    assert "refused: main_ci: stale: observed_utc" in assess(data, scope, package).problems
    data["main_ci"]["candidate_run"]["conclusion"] = "timed_out"
    result = assess(data, scope, package)
    assert result.decision == "rollback" and result.causes[0] == "stop_the_line"
    data["main_ci"] = main_ci()
    data["main_ci"]["latest_run"]["created_at"] = utc(OPENED-timedelta(seconds=1))
    result = assess(data, scope, package)
    assert result.decision == "hold" and "refused: main_ci: malformed: latest_run" in result.problems


@pytest.mark.parametrize("damage", ["missing", "bad_line"])
@pytest.mark.parametrize("name,value,incumbent,cause", [
    ("frontend-ready-availability", "0/1", "good", "ot_sli_miss"),
    ("correct-abstention", "0/1", "good", "ot_sli_miss"),
    ("panel-availability", "0/1", "good", "ot_sli_miss"),
    ("escalation-share", "11/100", "good", "hold_sli_miss"),
    ("residual-error", "1/1", "good", "evidence_missing"),
    ("correct-abstention", "0/1", "bad", "shared_ot_miss"),
    ("correct-abstention", "0/1", "missing", "ot_sli_miss"),
])
def test_supplied_observations_survive_a_lost_export(package, damage, name, value, incumbent, cause):
    data, scope = full_case(package)
    row = data["supplied_slis"]["rows"][name]
    row["candidate"] = {"value": value, "observations": 30}
    if incumbent == "bad":
        row["incumbent"] = dict(row["candidate"])
    elif incumbent == "missing":
        row["incumbent"] = MISSING
    if damage == "missing":
        data["export"] = MISSING
    else:
        data["export"]["lines"].append({"event": "http.request", "status": []})
    result = assess(data, scope, package)
    assert result.decision == ("rollback" if cause == "ot_sli_miss" else "hold")
    assert result.causes[0] == cause and "evidence_missing" in result.causes
    assert result.breached == ({} if cause == "evidence_missing" else {cause: [name]})
    assert result.record and result.record["reason"] == cause
    gap = {"not_measured": "not_established"}
    for field in ("window", "answer_requests", "timely_answer_requests"):
        assert result.record[field] == gap
    for metric, pair in result.record["slis"].items():
        for side in ("candidate", "incumbent"):
            expected = data["supplied_slis"]["rows"].get(metric, {}).get(side, {}).get("value", gap)
            assert pair[side] == expected


@pytest.mark.parametrize("export_missing", [True, False])
@pytest.mark.parametrize("wrong", ["until", "candidate.commit"])
def test_misaligned_outside_measurements_never_create_a_rollback(package, export_missing, wrong):
    data, scope = full_case(package)
    if export_missing:
        data["export"] = MISSING
    supplied_report = data["supplied_slis"]
    supplied_report["rows"]["correct-abstention"]["candidate"]["value"] = "0/1"
    if wrong == "until":
        supplied_report["until"] = utc(END-timedelta(seconds=1))
    else:
        supplied_report["candidate"]["commit"] = "e"*40
    result = assess(data, scope, package)
    assert result.decision == "hold" and not result.breached
    assert f"refused: supplied_slis: other_candidate: {wrong}" in result.problems


@pytest.mark.parametrize("seconds", [3600, 3601])
def test_zero_share_export_age_is_bounded_independently_of_the_statement(package, seconds):
    data, scope = steady_case(package, "internal")
    data["export"]["until"] = utc(NOW - timedelta(seconds=seconds))
    answer = assess(data, scope, package)
    assert answer.decision == ("promote" if seconds == 3600 else "hold")
    assert answer.problems == ([] if seconds == 3600 else ["refused: export: stale"])


def test_zero_share_still_needs_the_operator_statement(package):
    data, scope = steady_case(package, "internal")
    data["operator_statement"] = MISSING
    answer = assess(data, scope, package)
    assert answer.decision == "hold"
    assert "refused: operator_statement: missing: operator_statement" in answer.problems


@pytest.mark.parametrize("step", ["internal", "production"])
@pytest.mark.parametrize("offset", [-1, 0, 1])
def test_smoke_must_start_strictly_after_creation_or_the_full_share_record(package, step, offset):
    data, scope = steady_case(package, step)
    boundary = START - timedelta(hours=2) if step == "internal" else END + timedelta(seconds=2)
    data["smoke"]["started_utc"] = utc(boundary + timedelta(seconds=offset))
    result = assess(data, scope, package)
    assert result.decision == ("promote" if offset > 0 else "hold")
    assert result.problems == ([] if offset > 0 else ["refused: smoke: stale: started_utc"])


@pytest.mark.parametrize("step", ["canary", "production"])
@pytest.mark.parametrize("sustained", [False, True])
def test_only_a_sustained_alarm_carries_over_from_before_the_active_stage(package, step, sustained):
    data, scope = steady_case(package, step) if step == "production" else full_case(package)
    before = END + timedelta(seconds=1) if step == "production" else OPENED - timedelta(seconds=1)
    data["export"]["lines"].append(log(package, sides()[0], before,
        "ranking.sustained_alarm" if sustained else "ranking.alarm", sustained=sustained,
        stream="canary:qcai-api:"+sides()[0][0], observations=4, statistic="4.3"))
    result = assess(data, scope, package)
    assert result.decision == ("rollback" if sustained else "promote")
    assert result.causes == (["stop_the_line"] if sustained else ["checks_passed"])
    assert not result.problems


@pytest.mark.parametrize("age", [172800, 86401, 86400])
def test_zero_share_limits_uncertain_stops_to_the_last_day(package, age):
    data, scope = steady_case(package, "internal")
    created = utc(NOW - timedelta(days=3))
    data["live"]["candidate_export"]["metadata"]["creationTimestamp"] = created
    data["operator_statement"]["covers"]["since"] = data["export"]["since"] = created
    data["export"]["lines"][0]["time"] = created
    data["export"]["lines"].append(log(package, sides()[0], NOW - timedelta(seconds=age),
                                        "gateway.stopped", reason="secret_in_logs", origin="shared"))
    answer = assess(data, scope, package)
    assert answer.decision == ("hold" if age == 86400 else "promote")
    assert answer.problems == (["refused: export: secret_in_logs lacks confirmed candidate evidence"] if age == 86400 else [])


@pytest.mark.parametrize("step", ["production", "canary"])
def test_replay_must_close_x5_at_full_share_and_cover_every_canary_append(package, step):
    data, args = steady_case(package, step) if step == "production" else full_case(package)
    data["ready"]["body"].update(ranking_mode="shadow", ranking_setting="shadow",
                                ranking={"parameters_sha256": package.ranking.parameters_sha256, "available": True},
                                gateway={"registry": "development"})
    if step == "canary":
        receipt = next(row for row in data["export"]["lines"] if row["event"] == "tutor.ledger.appended")
        receipt["delivery"] = "delivered"
    else:
        for seq in range(1, 5):
            data["export"]["lines"].append(log(package, sides()[0], OPENED + timedelta(seconds=seq),
                "tutor.ledger.appended", seq=seq, record_hash=f"{seq:064x}", duplicate=False, delivery="delivered"))
            data["ranking_rows"].append({"kind": "outcome", "ledger_seq": seq, "record_hash": f"{seq:064x}",
                                         "model": package.ranking.static_models[0], "y": 0})
    result = assess(data, args, package)
    assert result.decision == "hold"
    assert "refused: chart: incomplete replay or open X5 window" in result.problems


@pytest.mark.parametrize("change,problem", [
    ("startup", "export: candidate startup not established"),
    ("other_environment", "stage record of the candidate missing"),
    ("measured", "opening record missing"),
    ("health", "/health environment differs"),
    ("ready", "/ready revision missing"),
    ("pin", "/ready comparison package differs"),
    ("mode", "smoke: other_candidate: tutor_mode"),
    ("ranking", "ranking_rows: inconsistent chart evidence"),
    ("no_reply", "smoke: no_verdict: out_of_scope"),
    ("soak", "observation interval or sample requirement unmet"),
])
def test_each_missing_or_mismatched_observation_holds_a_complete_canary(package, change, problem):
    data, scope = full_case(package, total=199 if change == "soak" else 200)
    if change == "startup":
        data["export"]["lines"].pop(0)
    elif change == "other_environment":
        scope["environment"] = data["health"]["body"]["environment"] = "staging"
        data["operator_statement"]["environment"] = data["smoke"]["environment"] = "staging"
    elif change == "measured":
        result = assess(data, scope, package)
        assert result.decision == "promote"
        alter_latest(data, scope, lambda stage: stage.update(result.measurements))
    elif change == "health":
        data["health"]["body"]["environment"] = "staging"
    elif change == "ready":
        data["ready"]["body"].pop("revision")
    elif change == "pin":
        data["ready"]["body"]["config_package_sha256"] = "b"*64
    elif change == "mode":
        data["health"]["body"]["claude_tutor"] = "grounded"
    elif change == "ranking":
        data["ranking_rows"].append({"kind": "outcome", "ledger_seq": 1, "record_hash": "d"*64,
                                     "model": package.ranking.static_models[0], "y": 1})
    elif change == "no_reply":
        data["smoke"]["out_of_scope"].update(abstained=0, no_reply=10)
    answer = assess(data, scope, package)
    assert answer.decision == "hold", answer
    assert "refused: " + problem in answer.problems, answer.problems


@pytest.mark.parametrize("numerator", [10, 11])
def test_escalation_threshold_is_inclusive_and_a_miss_is_recorded_as_held(package, numerator):
    data, scope = full_case(package)
    data["supplied_slis"]["rows"]["escalation-share"]["candidate"]["value"] = f"{numerator}/100"
    result = assess(data, scope, package)
    assert result.decision == ("hold" if numerator == 11 else "promote")
    assert result.causes == (["hold_sli_miss"] if numerator == 11 else ["checks_passed"])
    assert result.breached == ({"hold_sli_miss": ["escalation-share"]} if numerator == 11 else {})
    assert result.record["outcome"] == ("held" if numerator == 11 else "passed")


def test_missing_candidate_status_alone_requires_a_held_record(package):
    data, scope = full_case(package)
    lines = data["export"]["lines"]
    lines.remove(next(row for row in lines if row["event"] == "v3.status"
                      and row["versions"]["cloud_run_revision"] == sides()[0][0]))
    result = assess(data, scope, package)
    assert result.decision == "hold" and result.record and result.record["outcome"] == "held"
    assert result.problems == ["refused: service levels not fully measured"]


@pytest.mark.parametrize("gap", ["covers", "unfiled", "absent", "filed"])
def test_only_complete_privacy_evidence_is_measured_and_only_a_filed_row_is_counted(package, gap):
    data, scope = full_case(package)
    report = data["operator_statement"]
    index = INDEX
    if gap == "covers":
        report["covers"]["until"] = utc(END - timedelta(seconds=1))
    elif gap == "unfiled":
        report["unfiled_incidents"] = 1
    else:
        report["triggers"] = [{"trigger": "privacy_incident", "attribution": "candidate",
                               "incident": "INC-2027-01-12"}]
        if gap == "filed":
            index += incident("2027-01-12")
            report["index_sha256"] = sha256(index.encode()).hexdigest()
    answer = assess(data, scope, package, index=index)
    values = answer.record["slis"]["privacy-incidents"]
    if gap in ("covers", "unfiled"):
        assert answer.decision == "hold"
        problem = "stale: covers" if gap == "covers" else "failed: unfiled_incidents"
        assert "refused: operator_statement: " + problem in answer.problems
        assert values == {side: {"not_measured": "not_established"} for side in ("candidate", "incumbent")}
    else:
        assert answer.decision == "rollback" and answer.causes == ["stop_the_line"]
        assert answer.record["stop_basis"] == [{"trigger": "privacy_incident", "basis": "statement"}]
        assert values == {"candidate": "1/1" if gap == "filed" else "0/1", "incumbent": "0/1"}


@pytest.mark.parametrize("offset", [-1, 0])
def test_privacy_calendar_ends_on_the_export_day_even_if_the_statement_covers_tomorrow(package, offset):
    data, scope = full_case(package)
    midnight = datetime(2027, 1, 14, tzinfo=UTC)
    age_window(data, scope, midnight + timedelta(seconds=offset))
    index = INDEX + incident("2027-01-14")
    report = data["operator_statement"]
    report["index_sha256"] = sha256(index.encode()).hexdigest()
    report["covers"]["until"] = report["stated_utc"] = utc(scope["now"])
    answer = assess(data, scope, package, index=index)
    assert answer.decision == ("hold" if offset == 0 else "promote")
    if offset == 0:
        assert "refused: operator_statement: failed: triggers" in answer.problems
    else:
        assert answer.causes == ["checks_passed"] and not answer.problems


@pytest.mark.parametrize("during_split", [True, False])
def test_a_passed_canary_ends_both_deadlines_even_under_a_new_low_sample(package, during_split):
    data, scope = passed_case(package)
    age_window(data, scope, START + timedelta(days=8))
    lines = data["export"]["lines"]
    lines.pop(1)
    if not during_split:
        # Only the new window is short. The extra request predates it and follows smoke.
        lines.append(log(package, sides()[0], START-timedelta(seconds=1),
                         "http.request", method="POST", route="/assistant/chat", status=200, latency_ms=500))
    answer = assess(data, scope, package)
    assert answer.decision == "hold" and "sample_deadline" not in answer.causes
    assert "refused: observation interval or sample requirement unmet" in answer.problems


@pytest.mark.parametrize("change,problem", [
    ("start", "split start not covered"),
    ("revision", "split request attribution missing"),
    ("commit", "split request evidence incomplete"),
])
def test_failure_to_measure_the_first_seven_days_is_not_low_traffic(package, change, problem):
    data, scope = full_case(package, total=199)
    age_window(data, scope, OPENED + timedelta(days=7))
    # The split clock has expired but the later measurement window has not.
    if change == "start":
        stamp = utc(OPENED + timedelta(seconds=1))
        data["export"]["since"] = data["export"]["lines"][0]["time"] = stamp
    else:
        request = log(package, sides()[0], START-timedelta(seconds=1),
                      "http.request", method="POST", route="/assistant/chat", status=200, latency_ms=500)
        if change == "revision":
            del request["versions"]["cloud_run_revision"]
        else:
            request["versions"]["commit"] = "9"*40
        data["export"]["lines"].append(request)
    answer = assess(data, scope, package)
    assert answer.decision == "hold" and "sample_deadline" not in answer.causes
    assert "refused: export: " + problem in answer.problems


@pytest.mark.parametrize("offset", [-1, 0])
def test_earlier_since_starts_the_split_clock_even_while_the_window_is_short(package, offset):
    data, scope = full_case(package, total=199)
    early = OPENED - timedelta(minutes=20)
    scope["since"] = early
    data["supplied_slis"]["since"] = data["traffic_intervals"][0]["since"] = utc(early)
    # Export extends beyond --until. A late window deadline cannot explain this rollback.
    until = early + timedelta(days=7, seconds=-2)
    age_window(data, scope, until)
    stamp = utc(early + timedelta(days=7, seconds=offset))
    data["export"]["until"] = data["operator_statement"]["covers"]["until"] = stamp
    data["operator_statement"]["stated_utc"] = utc(scope["now"])
    result = assess(data, scope, package)
    assert result.decision == ("rollback" if offset == 0 else "hold")
    assert ("sample_deadline" in result.causes) is (offset == 0)
    if offset == 0:
        assert result.causes[0] == "sample_deadline"
        assert result.record["stop_basis"] == [{"trigger": "sample_deadline", "basis": "log_export"}]


@pytest.mark.parametrize("case,expected", [
    ("same_tag", "malformed: tag"),
    ("same_revision", "malformed: incumbent_export"),
    ("registry", "other_candidate: incumbent_export.imageDigest"),
])
def test_ambiguous_live_observations_never_clear_the_decision(package, case, expected):
    data, scope = full_case(package)
    snapshot = data["live"]
    if case == "same_tag":
        first, second = snapshot["service_export"]["status"]["traffic"]
        second.update(tag=first["tag"], url=first["url"])
    elif case == "same_revision":
        snapshot["incumbent_export"] = deepcopy(snapshot["candidate_export"])
    else:
        snapshot["incumbent_export"]["status"]["imageDigest"] = "elsewhere/repo/qcai-api@" + sides()[1][2]
    result = assess(data, scope, package)
    assert result.decision == "hold" and "refused: live: " + expected in result.problems


def test_excessive_citation_count_invalidates_a_failed_smoke(package):
    data, scope = full_case(package)
    data["smoke"]["out_of_scope"].update(cited=11, abstained=0)
    answer = assess(data, scope, package)
    assert answer.decision == "hold"
    assert "refused: smoke: malformed: out_of_scope.cited" in answer.problems
    data["smoke"]["out_of_scope"]["cited"] = 10
    answer = assess(data, scope, package)
    assert answer.decision == "rollback" and "smoke_failed" in answer.causes


@pytest.mark.parametrize("offset", [-1, 0])
def test_smoke_with_a_daily_tutor_check_cannot_cross_midnight(package, offset):
    data, scope = steady_case(package, "internal")
    smoke_case = data["smoke"]
    midnight = datetime(2027, 1, 13, tzinfo=UTC)
    smoke_case["started_utc"] = utc(midnight+timedelta(seconds=offset))
    smoke_case["finished_utc"] = utc(midnight+timedelta(minutes=2))
    smoke_case["tutor_scope"] = {"excluded_from": ["recommissioning", "CUSUM", "X6"],
                                 "no_claude_evidence_for": ["AC-12-4", "AC-12-5"],
                                 "claude_answer_verification": "unverified"}
    answer = assess(data, scope, package)
    assert answer.decision == ("hold" if offset < 0 else "promote")
    assert answer.problems == (["refused: smoke: no_verdict: tutor_scope"] if offset < 0 else [])


@pytest.mark.parametrize("change,problem", [
    ("identity", "stage record of the candidate missing"),
    ("reason", "opening record missing"),
    ("history", "deployment history inconsistent"),
    ("package", "comparison package not established"),
    ("image", "candidate tag or revision unconfirmed"),
    ("end", "chart: invalid window"),
])
def test_each_link_from_the_committed_opening_to_the_current_report_is_required(package, change, problem):
    from test_phase12_rollback_freeze import _pin

    data, scope = full_case(package)
    if change == "identity":
        scope["candidate"] = (*sides()[0][:2], "sha256:" + "f"*64)
    elif change == "reason":
        alter_latest(data, scope, lambda stage: stage.update(reason="operator_decision"))
    elif change == "history":
        files = data["record_files"]
        del files[min(files)]
        scope["records_tree"] = _pin(files)
    elif change == "package":
        alter_latest(data, scope, lambda stage: stage["comparison_package"].update(version="11.9.9"))
    elif change == "image":
        data["live"]["candidate_export"]["status"]["imageDigest"] = f"{REGISTRY}/{API}@sha256:" + "9"*64
    elif change == "end":
        scope.update(since=END, until=NOW)
    answer = assess(data, scope, package)
    assert answer.decision == "hold"
    assert "refused: " + problem in answer.problems, answer.problems


def test_a_subsequent_hold_does_not_turn_a_missed_opening_into_an_observation(package):
    from test_phase12_rollback_freeze import _pin

    data, scope = full_case(package)
    files = data["record_files"]
    first = max(files)
    next_hold = json.loads(files[first])
    next_hold["recorded_utc"] = utc(OPENED+timedelta(minutes=1))
    alter_latest(data, scope, lambda stage: stage.update(reason="operator_decision"))
    files[next_hold["recorded_utc"].replace(":", "")+".json"] = json.dumps(next_hold)
    scope["records_tree"] = _pin(files)
    answer = assess(data, scope, package)
    assert answer.decision == "hold" and "refused: opening record missing" in answer.problems


def test_production_needs_the_committed_promotion_even_after_a_passed_canary(package):
    from test_phase12_rollback_freeze import _pin

    data, scope = steady_case(package, "production")
    files = data["record_files"]
    del files[max(files)]
    scope["records_tree"] = _pin(files)
    answer = assess(data, scope, package)
    assert answer.decision == "hold" and "refused: no committed promotion" in answer.problems


def test_a_missing_endpoint_cannot_supply_a_trial_even_if_the_first_decision_passed(package):
    from app.services.rollout import decision, records

    packet, scope = full_case(package)
    result = assess(packet, scope, package)
    assert result.decision == "promote"
    context = load_context(packet, scope, package)
    context.health = None
    with pytest.raises(records.StageRefused, match="^endpoint evidence missing$"):
        decision._trial_stage(context, result)


def test_first_alarm_between_earlier_since_and_recorded_opening_is_in_the_split(package, monkeypatch):
    from app.services.rollout import decision

    data, scope = full_case(package)
    early = OPENED - timedelta(minutes=20)
    scope["since"] = early
    data["traffic_intervals"][0]["since"] = data["supplied_slis"]["since"] = utc(early)
    data["export"]["lines"].append(log(package, sides()[0], OPENED-timedelta(seconds=1),
        "ranking.alarm", sustained=False, stream="canary:qcai-api:"+sides()[0][0], observations=4, statistic="4.3"))
    # The window replay can mask an incorrect split boundary. Observe the real replays independently.
    starts = []
    original = decision._chart

    def replay(packet, ctx, export, start, end, created, answer):
        starts.append(start)
        return original(packet, ctx, export, start, end, created, answer)

    monkeypatch.setattr(decision, "_chart", replay)
    result = assess(data, scope, package)
    assert result.decision == "rollback" and result.causes[0] == "cusum_alarm"
    assert early in starts and OPENED not in starts


def test_the_opening_tag_binds_all_twelve_commit_characters(package):
    from test_phase12_rollback_freeze import _pin

    data, scope = full_case(package)
    files = data["record_files"]
    name = max(files)
    row = json.loads(files[name])
    tag = row["services"][0]["traffic"][0]
    assert len(tag["tag"]) == 14
    tag["tag"] = tag["tag"][:-1] + "f"
    files[name] = json.dumps(row)
    scope["records_tree"] = _pin(files)
    result = assess(data, scope, package, operator=True)
    assert result.decision == "rollback" and result.target.code == 4
    assert "refused: stage record of the candidate invalid" in result.problems


@pytest.mark.parametrize("event,field,name", [
    ("http.request", "latency_ms", "latency-p95-answer"),
    ("http.request", "status", "api-availability"),
    ("tutor.ledger.attempted", "decision", "answer-rate"),
    ("tutor.v2.run", "completed", "verification-completion"),
    ("tutor.v2.run", "cost_units", "cost-per-verified-answer"),
    ("v3.status", "queue", "v3-queue-age"),
    ("tutor.ledger.appended", "delivery", "provenance"),
    ("v3.scan", "deliveries", "audit-coverage"),
])
def test_unreadable_native_evidence_holds_without_erasing_the_window_or_an_independent_stop(package, event, field, name):
    data, scope = full_case(package)
    lines = data["export"]["lines"]
    selected = [row for row in lines if row["event"] == event and row["versions"]["cloud_run_revision"] == sides()[0][0]]
    for row in selected[:12 if field == "latency_ms" else 1]:
        row[field] = None
    result = assess(data, scope, package)
    assert result.decision == "hold" and result.causes == ["evidence_missing"]
    assert "refused: service levels not fully measured" in result.problems
    assert result.record["outcome"] == "held" and result.record["answer_requests"] == 200
    assert result.record["slis"][name]["candidate"] == {"not_measured": "not_established"}
    assert result.record["slis"][name]["incumbent"] != {"not_measured": "not_established"}
    lines.append(log(package, sides()[0], START, "gateway.stopped", origin="instance", reason="secret_in_logs"))
    stopped = assess(data, scope, package)
    assert stopped.decision == "rollback" and stopped.causes == ["stop_the_line", "evidence_missing"]
    assert stopped.target.code == 3 and stopped.record["stop_basis"] == [{"trigger": "secret_in_logs", "basis": "log_export"}]


@pytest.mark.parametrize("field,errors,expected", [("latency_ms", 10, "hold"), ("latency_ms", 11, "rollback"),
                                                   ("status", 1, "hold"), ("status", 2, "rollback")])
def test_worst_readable_requests_still_need_a_best_case_miss_to_rollback(package, field, errors, expected):
    data, scope = full_case(package)
    lines = data["export"]["lines"]
    for row in lines[1:errors+1]:
        row[field] = 30000 if field == "latency_ms" else 500
    for row in lines[errors+1:errors+13]:
        row[field] = None
    result = assess(data, scope, package)
    assert result.decision == expected and result.record["answer_requests"] == 200
    name = "latency-p95-answer" if field == "latency_ms" else "api-availability"
    if expected == "rollback":
        assert result.causes[0] == "ot_sli_miss" and result.breached["ot_sli_miss"] == [name]
        assert result.record["slis"][name]["candidate"] == ("30000/1" if field == "latency_ms" else "100/101")
    else:
        assert not result.breached and result.record["slis"][name]["candidate"] == {"not_measured": "not_established"}


def test_an_unreadable_status_cannot_swallow_a_different_native_miss(package):
    data, scope = full_case(package)
    data["export"]["lines"][1]["status"] = []
    next(line for line in data["export"]["lines"] if line["event"] == "tutor.ledger.attempted")["decision"] = "abstain"
    result = assess(data, scope, package)
    assert result.decision == "rollback" and result.breached == {"ot_sli_miss": ["answer-rate"]}
    assert result.record["answer_requests"] == 200 and "evidence_missing" in result.causes
