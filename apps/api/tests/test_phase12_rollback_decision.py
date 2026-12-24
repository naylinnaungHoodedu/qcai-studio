"""Synthetic operator evidence for the offline Phase 12 decision. Expected states are literal."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

import pytest

from app.core.config_package import DEFAULT_PACKAGE_PATH, canonical_sha256, load_config_package
from app.services.rollout import results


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
