"""PD-257 counts Phase 9 verdicts only for original, delivered appends on the named canary."""

from datetime import timedelta
from io import StringIO
import json
import sys

import pytest

from test_phase12_stage_build import _packet, phase11
from test_slo_report import START, SR, _line


SERVICE = "qcai-api"
CANDIDATE = ("qcai-api-00001-new", phase11.COMMIT, phase11.DIGEST)
INCUMBENT = ("qcai-api-00002-old", "b"*40, "sha256:"+"c"*64)
END = START + timedelta(hours=1)


@pytest.fixture(scope="module")
def package():
    from app.core.config_package import DEFAULT_PACKAGE_PATH, load_config_package
    return load_config_package(DEFAULT_PACKAGE_PATH, governed=True)


def _evidence(package, outcomes):
    evidence = _packet(SERVICE)
    evidence["health"]["body"]["environment"] = "development"
    created = START - timedelta(minutes=5)
    evidence["revision_export"]["metadata"]["creationTimestamp"] = created.isoformat()
    evidence["ready"]["body"].update(revision=CANDIDATE[0], config_package_sha256=package.sha256,
        ranking_mode="shadow", ranking_setting="shadow", ranking={"parameters_sha256": package.ranking.parameters_sha256, "available":True},
        gateway={"registry":"development"})
    evidence.update(history_since=created.isoformat(), history_until=END.isoformat(), earlier_lines=[],
                    ranking_rows=[], x5_closures=[])
    lines = []
    for seq, y in enumerate(outcomes, start=1):
        record_hash = f"{seq:064x}"
        line = _line(CANDIDATE[0], CANDIDATE[1], seq, event="tutor.ledger.appended", seq=seq, delivery="delivered",
                     record_hash=record_hash, duplicate=False)
        line["versions"]["config_package_sha256"] = package.sha256
        lines.append(line)
        evidence["ranking_rows"].append({"kind":"outcome", "ledger_seq":seq, "record_hash":record_hash,
                                         "model":package.ranking.static_models[0], "y":y})
    return evidence, lines


def _assess(evidence, lines, package):
    from app.services.rollout.canary_cusum import assess_cusum
    if isinstance(evidence, dict):
        evidence = {**evidence, "earlier_lines": [SR.normalise(line) for line in evidence["earlier_lines"]]}
    return assess_cusum(evidence, [SR.normalise(line) for line in lines], package,
                        service=SERVICE, candidate=CANDIDATE, since=START, until=END)


@pytest.mark.parametrize("outcomes,decision,alarms,sustained", [
    ([1]*8, "pass", 0, False), ([0]*3, "pass", 0, False),
    ([0]*4, "rollback", 1, False), ([0]*8, "rollback", 2, True),
])
def test_phase12_first_and_sustained_canary_alarm(outcomes, decision, alarms, sustained, package):
    evidence, lines = _evidence(package, outcomes)
    result = _assess(evidence, lines, package)
    assert result["decision"] == decision and result["stop_the_line"] is sustained
    assert len(result["alarms"]) == alarms and result["verified_outcomes"] == len(outcomes)
    assert result["stream"] == "canary:qcai-api:qcai-api-00001-new"
    if alarms:
        from app.services.v3.contracts import CusumAlarm
        alarm = result["alarms"][0]
        check = CusumAlarm.model_validate({**alarm["x5_alarm"], "source":"synthetic-test"})
        assert check.statistic > check.h and check.observations == 4
        assert result["alarms"][-1]["sustained"] is sustained
    assert not result["promotion_authorized"]


def test_phase12_closing_every_x5_window_before_the_next_alarm_prevents_a_false_sustained_stop(package):
    from app.services.ranking.recommission import hold_id
    evidence, lines = _evidence(package, [0]*8)
    size = package.v3.x5_window_deliveries
    for row, line in zip(evidence["ranking_rows"][4:], lines[4:]):
        row["ledger_seq"] += size
        line["seq"] += size
    evidence["x5_closures"] = [{"after_ledger_seq": 6+size, "checked_utc":lines[5]["time"],
                                "hold_id": hold_id("alarm", "canary:"+SERVICE+":"+CANDIDATE[0], 4),
                                "windows":[{"alarm_ledger_seq":4, "v3_event_seq":1, "from_ledger_seq":4, "kind":"cusum_alarm",
                                            "stream":"canary:"+SERVICE+":"+CANDIDATE[0], "raised_at":lines[3]["time"],
                                            "window_deliveries":size, "draws_seen":size, "remaining":0}]}]
    result = _assess(evidence, lines, package)
    assert result["decision"] == "rollback" and not result["stop_the_line"]
    assert [a["sustained"] for a in result["alarms"]] == [False, False]
    evidence["x5_closures"][0]["windows"][0]["remaining"] = 1
    result = _assess(evidence, lines, package)
    assert result["decision"] == "rollback" and result["stop_the_line"] and result["problems"]


@pytest.mark.parametrize("delivery", ["legacy", "shadow"])
def test_phase12_contained_grounded_and_shadow_appends_never_feed_the_verified_chart(package, delivery):
    evidence, lines = _evidence(package, [0]*4)
    for line in lines:
        line["delivery"] = delivery
    if delivery == "legacy":
        for row in evidence["ranking_rows"]:
            row["model"] = "claude-tutor"
    result = _assess(evidence, lines, package)
    assert not result["alarms"] and result["verified_outcomes"] == 0 and result["state"] == "no_verified_outcomes"


def test_phase12_retries_and_reordered_appends_never_change_the_chart(package):
    evidence, lines = _evidence(package, [0]*4)
    retry = {**lines[0], "duplicate": True, "time": (START+timedelta(minutes=1)).isoformat()}
    evidence["ranking_rows"].reverse()
    result = _assess(evidence, [retry, *reversed(lines), lines[0]], package)
    assert result["verified_outcomes"] == 4 and len(result["alarms"]) == 1
    evidence["ranking_rows"].pop()  # missing verdict for the first original append
    result = _assess(evidence, lines, package)
    assert result["decision"] == "hold" and result["verified_outcomes"] == 0


@pytest.mark.parametrize("change", ["hash", "cross-commit", "wrong-package", "unknown-model", "boolean-y",
                                    "different-tag", "history-gap", "wrong-end", "wrong-parameters", "conflicting-retry",
                                    "registry", "unattributed"])
def test_phase12_cusum_refuses_unbound_or_incomplete_chart_inputs(package, change):
    evidence, lines = _evidence(package, [0]*4)
    row = evidence["ranking_rows"][0]
    if change == "hash":
        row["record_hash"] = "f"*64
    elif change == "cross-commit":
        lines[0]["versions"]["commit"] = INCUMBENT[1]
    elif change == "wrong-package":
        lines[0]["versions"]["config_package_sha256"] = "e"*64
    elif change == "unknown-model":
        row["model"] = "claude-tutor"
    elif change == "boolean-y":
        row["y"] = False
    elif change == "different-tag":
        evidence["ready"]["url"] = "https://example.invalid/ready"
    elif change == "history-gap":
        evidence["history_since"] = START.isoformat()
    elif change == "wrong-end":
        evidence["history_until"] = START.isoformat()
    elif change == "wrong-parameters":
        evidence["ready"]["body"]["ranking"]["parameters_sha256"] = "a"*64
    elif change == "registry":
        evidence["health"]["body"]["environment"] = "production"
    elif change == "unattributed":
        del lines[0]["versions"]["cloud_run_revision"]
    else:
        lines.append({**lines[0], "record_hash":"f"*64})
    result = _assess(evidence, lines, package)
    assert result["decision"] == "hold" and result["problems"] and not result["alarms"]


def test_phase12_cusum_preserves_prior_history_and_prior_open_hold_across_the_soak_boundary(package):
    evidence, lines = _evidence(package, [0]*8)
    for i, line in enumerate(lines[:5]):
        line["time"] = (START-timedelta(seconds=10-i)).isoformat()
    evidence["earlier_lines"] = lines[:5]
    result = _assess(evidence, lines[5:], package)
    assert result["decision"] == "rollback" and result["stop_the_line"]
    assert [a["ledger_seq"] for a in result["alarms"]] == [8]


@pytest.mark.parametrize("carry_in", [False, True])
def test_missing_closures_do_not_clear_a_sustained_alarm(package, carry_in):
    evidence, lines = _evidence(package, [0] * 8)
    del evidence["x5_closures"]
    if carry_in:
        for i, line in enumerate(lines[:4]):
            line["time"] = (START - timedelta(seconds=10 - i)).isoformat()
        evidence["earlier_lines"], lines = lines[:4], lines[4:]
    result = _assess(evidence, lines, package)
    assert result["decision"] == "rollback" and result["stop_the_line"] is True
    assert result["alarms"][-1]["sustained"] is True
    assert result["problems"] == ["X5 closure evidence missing"]


@pytest.mark.parametrize("mismatched", [False, True])
def test_canary_chart_ignores_only_bound_original_incumbent_results(package, mismatched):
    evidence, lines = _evidence(package, [0] * 4)
    for row, line in zip(evidence["ranking_rows"], lines, strict=True):
        row["ledger_seq"] *= 2
        line["seq"] *= 2
    for seq in (1, 3, 5, 7):
        digest = f"{seq + 100:064x}"
        other = _line(INCUMBENT[0], INCUMBENT[1], seq, event="tutor.ledger.appended", seq=seq,
                      delivery="delivered", record_hash=digest, duplicate=False)
        lines.append(other)
        evidence["ranking_rows"].append({
            "ledger_seq": seq, "record_hash": "f" * 64 if mismatched else digest,
            "kind": "outcome", "model": package.ranking.static_models[0], "y": 1,
        })
    result = _assess(evidence, lines, package)
    if mismatched:
        assert result["decision"] == "hold" and result["verified_outcomes"] == 0
        assert result["problems"]
    else:
        assert result["decision"] == "rollback" and result["verified_outcomes"] == 4
        assert not result["problems"]
        assert [alarm["ledger_seq"] for alarm in result["alarms"]] == [8]


@pytest.mark.parametrize("fault", ["late-hash", "late-commit", "missing-closures"])
def test_phase12_a_proven_first_alarm_survives_unusable_later_evidence(package, fault):
    evidence, lines = _evidence(package, [0]*5)
    if fault == "late-hash":
        evidence["ranking_rows"][-1]["record_hash"] = "d"*64
    elif fault == "late-commit":
        lines[-1]["versions"]["commit"] = INCUMBENT[1]
    else:
        del evidence["x5_closures"]
    result = _assess(evidence, lines, package)
    assert result["decision"] == "rollback" and result["problems"]
    assert [row["ledger_seq"] for row in result["alarms"]] == [4]


def test_phase12_unsafe_or_stale_x5_closures_cannot_erase_a_second_alarm(package):
    from copy import deepcopy
    from app.services.ranking.recommission import hold_id

    evidence, lines = _evidence(package, [0]*8)
    size = package.v3.x5_window_deliveries
    for row, line in zip(evidence["ranking_rows"][4:], lines[4:]):
        row["ledger_seq"] += size
        line["seq"] += size
    stream = f"canary:{SERVICE}:{CANDIDATE[0]}"
    good = {"after_ledger_seq":size+6, "checked_utc":lines[5]["time"], "hold_id":hold_id("alarm",stream,4),
            "windows":[{"alarm_ledger_seq":4, "v3_event_seq":2, "kind":"cusum_alarm", "stream":stream,
                        "raised_at":lines[3]["time"], "from_ledger_seq":4, "window_deliveries":size,
                        "draws_seen":size, "remaining":0}]}
    evidence["x5_closures"] = [good]
    assert not _assess(evidence, lines, package)["stop_the_line"]
    for field, value in (("stream","model:another"), ("kind","model_change"), ("raised_at",lines[6]["time"]),
                         ("v3_event_seq",0), ("draws_seen",size-1), ("remaining",False), ("unexpected_field","fixture")):
        bad = deepcopy(good)
        bad["windows"][0][field] = value
        evidence["x5_closures"] = [bad]
        result = _assess(evidence, lines, package)
        assert result["problems"] and result["stop_the_line"], field
    evidence["x5_closures"] = [{**good, "checked_utc":lines[7]["time"]}]
    assert _assess(evidence, lines, package)["stop_the_line"]
    conflicting = deepcopy(good)
    conflicting["windows"][0]["remaining"] = 1
    for pair in ([good, conflicting], [conflicting, good]):
        evidence["x5_closures"] = pair
        result = _assess(evidence, lines, package)
        assert result["problems"] and result["stop_the_line"]


def test_phase12_off_mode_requires_a_bound_ready_and_never_counts_verdicts(package):
    evidence, lines = _evidence(package, [])
    evidence["ready"]["body"].update(ranking_setting="off", ranking_mode="off")
    result = _assess(evidence, lines, package)
    assert result["state"] == "ranking_off" and not result["alarms"]
    evidence["ready"]["body"]["ranking_setting"] = "shadow"
    assert _assess(evidence, lines, package)["decision"] == "hold"
    assert _assess(None, lines, package)["decision"] == "hold"


def test_phase12_an_earlier_unclosed_alarm_holds_without_claiming_a_new_rollback(package):
    evidence, lines = _evidence(package, [0]*4+[1])
    for i, line in enumerate(lines[:4]):
        line["time"] = (START-timedelta(seconds=10-i)).isoformat()
    evidence["earlier_lines"] = lines[:4]
    result = _assess(evidence, lines[4:], package)
    assert result["decision"] == "hold" and result["open_x5_windows"] == 1
    assert not result["alarms"] and not result["stop_the_line"]


def test_phase12_a_global_x5_closure_can_fall_between_two_canary_appends(package):
    from app.services.ranking.recommission import hold_id
    evidence, lines = _evidence(package, [0]*8)
    size = package.v3.x5_window_deliveries
    for row, line in zip(evidence["ranking_rows"][4:], lines[4:]):
        row["ledger_seq"] += size
        line["seq"] += size
    stream = f"canary:{SERVICE}:{CANDIDATE[0]}"
    evidence["x5_closures"] = [{"after_ledger_seq":4+size, "checked_utc":(START+timedelta(seconds=4.5)).isoformat(),
        "hold_id":hold_id("alarm",stream,4), "windows":[{"alarm_ledger_seq":4, "v3_event_seq":99, "from_ledger_seq":4,
        "kind":"cusum_alarm","stream":stream,"raised_at":lines[3]["time"],"window_deliveries":size,"draws_seen":size,"remaining":0}]}]
    result = _assess(evidence, lines, package)
    assert not result["problems"] and result["decision"] == "rollback"
    assert [alarm["sustained"] for alarm in result["alarms"]] == [False, False]


def test_phase12_every_x5_window_under_the_hold_must_be_closed(package):
    from app.services.ranking.recommission import hold_id
    evidence, lines = _evidence(package, [0]*12)
    size = package.v3.x5_window_deliveries
    for row, line in zip(evidence["ranking_rows"][8:], lines[8:]):
        row["ledger_seq"] += size
        line["seq"] += size
    stream = f"canary:{SERVICE}:{CANDIDATE[0]}"
    all_windows = [{"alarm_ledger_seq":seq, "v3_event_seq":seq+20, "from_ledger_seq":seq, "kind":"cusum_alarm",
                    "stream":stream,"raised_at":lines[seq-1]["time"], "window_deliveries":size,"draws_seen":size,"remaining":0}
                   for seq in (4,8)]
    closure = {"after_ledger_seq":9+size,"checked_utc":lines[8]["time"],"hold_id":hold_id("alarm",stream,4),"windows":all_windows}
    evidence["x5_closures"] = [closure]
    result = _assess(evidence, lines, package)
    assert [alarm["sustained"] for alarm in result["alarms"]] == [False, True, False]
    closure["windows"] = all_windows[:1]
    result = _assess(evidence, lines, package)
    assert result["problems"] and result["alarms"][-1]["sustained"] is True


def test_phase12_cusum_exactly_at_threshold_is_not_an_alarm(package, monkeypatch):
    from app.services.ranking import cusum
    from app.services.ranking.numeric import D
    evidence, lines = _evidence(package, [0])
    monkeypatch.setattr(cusum, "update", lambda *args: D(package.ranking.block["cusum"]["h"]))
    result = _assess(evidence, lines, package)
    assert result["decision"] == "pass" and not result["alarms"]


def test_phase12_projects_an_actual_phase9_verdict_but_never_counts_a_shadow_delivery(package, fresh_database_url):
    from app.services.ranking.models import candidates
    from app.services.ranking.signals import outcome_of, utc_text
    from app.services.ranking.types import Outcome, Skip
    from app.services.rollout.canary_cusum import ranking_projection
    from ranking_fakes import ranking_settings, shadow_record
    from test_response_ledger_migrations import fresh_sessions

    factory, engine = fresh_sessions(fresh_database_url)
    try:
        settings = ranking_settings()
        run = shadow_record(factory, settings=settings)
        append = run.appended
        assert append and not append.duplicate and run.entry.delivery == "shadow"
        known = {m.adapter_id:m for m in candidates(package, settings)}
        row = outcome_of(run.entry, ledger_seq=append.seq, created_at=utc_text(START), candidates=known,
                         modules={}, corpus_version=None, package=package)
        assert isinstance(row, Outcome)
        original = ranking_projection(row, append.record_hash)
        assert original == {"kind":"outcome", "ledger_seq":append.seq, "record_hash":append.record_hash, "model":row.model, "y":row.y}
        assert ranking_projection(Skip(append.seq, "no_verification", None), append.record_hash) == {
            "kind":"skipped", "ledger_seq":append.seq, "record_hash":append.record_hash, "reason":"no_verification",
        }
        evidence, lines = _evidence(package, [0])
        evidence["ranking_rows"] = [original]
        lines[0].update(seq=append.seq, record_hash=append.record_hash, delivery=run.entry.delivery)
        assert _assess(evidence, lines, package)["verified_outcomes"] == 0
    finally:
        engine.dispose()


def test_phase12_missing_originals_are_not_a_measured_zero_and_skips_do_not_clear_the_chart(package):
    evidence, lines = _evidence(package, [])
    assert _assess(evidence, lines, package)["decision"] == "hold"
    evidence, lines = _evidence(package, [0]*5)
    row = evidence["ranking_rows"][2]
    row.pop("model")
    row.pop("y")
    row.update(kind="skipped", reason="not_generated")
    result = _assess(evidence, lines, package)
    assert result["verified_outcomes"] == 4 and result["alarms"][0]["ledger_seq"] == 5


def test_phase12_canary_alarm_fits_the_real_development_x5_interface(package, fresh_database_url):
    from app.core.config import Settings
    from app.db_models import V3Event
    from app.services.v3.contracts import CusumAlarm
    from app.services.v3.events import record_cusum_alarm
    from app.services.v3.scan import window_remaining
    from test_response_ledger_migrations import fresh_sessions

    factory, engine = fresh_sessions(fresh_database_url)
    try:
        evidence, lines = _evidence(package, [0]*4)
        alarm = _assess(evidence, lines, package)["alarms"][0]["x5_alarm"]
        seq = record_cusum_alarm(CusumAlarm.model_validate({**alarm, "source":"synthetic-test"}),
                                 settings=Settings(_env_file=None, environment="development"), package=package,
                                 session_factory=factory, now=START+timedelta(seconds=4))
        with factory() as db:
            row = db.get(V3Event, seq)
            assert row.kind == "cusum_alarm" and json.loads(row.payload)["stream"] == alarm["stream"]
            assert window_remaining(db, seq) == package.v3.x5_window_deliveries
    finally:
        engine.dispose()


def _cli(packet, monkeypatch, capsys, mode="--check-cusum"):
    from scripts import rollout_guard
    args = [mode, "--service", SERVICE, "--since", START.isoformat(), "--until", END.isoformat()]
    for prefix, side in (("canary", CANDIDATE), ("incumbent", INCUMBENT)):
        for field, value in zip(("revision", "commit", "digest"), side, strict=True):
            args += [f"--{prefix}-{field}",value]
    monkeypatch.setattr(sys, "stdin", StringIO(json.dumps(packet)))
    rc = rollout_guard.main(args)
    result = json.loads(capsys.readouterr().out)
    assert rc == int(result["decision"] != "pass") and not result["promotion_authorized"]
    return result


def test_bad_http_duplicate_cannot_erase_a_sustained_chart_alarm(package, monkeypatch, capsys):
    evidence, lines = _evidence(package, [0] * 8)
    http = _line(CANDIDATE[0], CANDIDATE[1], 9, event="http.request", status=200,
                 method="POST", route="/assistant/chat")
    packet = {"log_window": {"since": START.isoformat(), "until": END.isoformat()},
              "lines": [http, *lines, http], "canary_chart": evidence}
    result = _cli(packet, monkeypatch, capsys, "--check-canary-window")
    assert result["decision"] == "rollback" and result["stop_the_line"] is True
    assert [alarm["ledger_seq"] for alarm in result["cusum"]["alarms"]] == [4, 8]
    assert result["problems"]


def test_phase12_window_cli_independent_alarm_overrides_missing_soak_and_metrics(package, monkeypatch, capsys):
    evidence, lines = _evidence(package, [0]*4)
    packet = {"log_window":{"since":START.isoformat(), "until":END.isoformat()}, "lines":lines,
              "canary_chart":evidence, "traffic_intervals":[]}
    chart = _cli(packet, monkeypatch, capsys)
    assert chart["decision"] == "rollback" and chart["verified_outcomes"] == 4
    result = _cli(packet, monkeypatch, capsys, "--check-canary-window")
    assert result["decision"] == "rollback" and result["cusum"]["decision"] == "rollback"
    assert result["soak"]["decision"] == result["metrics"]["decision"] == "hold"


@pytest.mark.parametrize("event,sustained", [("ranking.alarm",False), ("ranking.sustained_alarm",True),
                                             ("v3.x5_event",False)])
def test_phase12_confirmed_exported_canary_alarms_survive_missing_replay(package, event, sustained, monkeypatch, capsys):
    line = _line(CANDIDATE[0], CANDIDATE[1], 3, event=event, stream="canary:"+SERVICE+":"+CANDIDATE[0])
    line["versions"]["config_package_sha256"] = package.sha256
    if event == "v3.x5_event":
        line["kind"] = "cusum_alarm"
    else:
        line.update(sustained=sustained, observations=4, statistic="4.394449154672438764")
    packet = {"log_window":{"since":START.isoformat(),"until":END.isoformat()}, "lines":[line]}
    result = _cli(packet, monkeypatch, capsys)
    assert result["decision"] == "rollback" and result["stop_the_line"] is sustained
    assert result["x5_recorded"] is (event=="v3.x5_event")
    line["stream"] = "model:unrelated"
    assert _cli(packet, monkeypatch, capsys)["decision"] == "hold"
    line["stream"] = "canary:"+SERVICE+":"+CANDIDATE[0]
    line["versions"]["commit"] = INCUMBENT[1]
    assert _cli(packet, monkeypatch, capsys)["decision"] == "hold"


@pytest.mark.parametrize("fault", ["threshold", "empty", "malformed-sustained", "wrong-package", "exclusive-end", "other-x5"])
def test_phase12_an_unconfirmed_alarm_cannot_turn_a_hold_into_a_rollback(package, fault, monkeypatch, capsys):
    line = _line(CANDIDATE[0], CANDIDATE[1], 1, event="ranking.sustained_alarm", stream=f"canary:{SERVICE}:{CANDIDATE[0]}",
                 observations=4, statistic="4.39", sustained=True)
    line["versions"]["config_package_sha256"] = package.sha256
    if fault == "threshold":
        line["statistic"] = package.ranking.block["cusum"]["h"]
    elif fault == "empty":
        line["observations"] = 0
    elif fault == "malformed-sustained":
        line["sustained"] = False
    elif fault == "wrong-package":
        line["versions"]["config_package_sha256"] = "f"*64
    elif fault == "exclusive-end":
        line["time"] = END.isoformat()
    else:
        line.update(event="v3.x5_event", kind="model_change")
    packet = {"log_window":{"since":START.isoformat(), "until":END.isoformat()}, "lines":[line]}
    result = _cli(packet, monkeypatch, capsys)
    assert result["decision"] == "hold" and not result["stop_the_line"] and not result["x5_recorded"]


def test_phase12_d29_primary_and_fallback_claims_do_not_supply_verified_outcomes(package):
    from app.gateway.claude_tutor import ANSWERING_MODELS
    for model in ("claude-tutor", *ANSWERING_MODELS):
        evidence, lines = _evidence(package, [0]*4)
        for row in evidence["ranking_rows"]:
            row["model"] = model
        contradictory = _assess(evidence, lines, package)
        assert contradictory["problems"] and contradictory["verified_outcomes"] == 0
        for line in lines:
            line["delivery"] = "legacy"
        actual = _assess(evidence, lines, package)
        assert actual["state"] == "no_verified_outcomes" and not actual["alarms"]
        assert actual["excludes_grounded_tutor_and_fallbacks"] is True


@pytest.mark.parametrize("reason", ["unparsed", "stale_version", "generator_unknown"])
def test_phase12_unresolved_phase9_skips_hold_the_delivered_chart(package, reason):
    from app.services.ranking.types import Skip
    from app.services.rollout.canary_cusum import ranking_projection
    evidence, lines = _evidence(package, [0]*5)
    index = 2
    evidence["ranking_rows"][index] = ranking_projection(Skip(index+1, reason, None), lines[index]["record_hash"])
    result = _assess(evidence, lines, package)
    assert result["decision"] == "hold" and result["problems"]
    assert result["verified_outcomes"] == 2 and not result["alarms"]
    assert result["ranking_skips"] == {reason:1}


@pytest.mark.parametrize("bad_sli", [False, True])
def test_phase12_combined_result_exposes_the_confirmed_stop_even_if_sli_measurement_fails(package, bad_sli, monkeypatch, capsys):
    evidence, lines = _evidence(package, [0]*8)
    if bad_sli:
        lines.append(_line(CANDIDATE[0], CANDIDATE[1], 9, event="v3.scan", drawn_x6="unavailable"))
    result = _cli({"log_window":{"since":START.isoformat(),"until":END.isoformat()},
                   "canary_chart":evidence, "lines":lines}, monkeypatch, capsys, "--check-canary-window")
    assert result["decision"] == "rollback" and result.get("stop_the_line") is True

@pytest.mark.parametrize("mode", ["--check-canary-window", "--check-cusum"])
@pytest.mark.parametrize("fault", ["future-current", "future-history", "repeated-incumbent"])
def test_bad_export_line_does_not_revoke_a_sustained_alarm(package, mode, fault, monkeypatch, capsys):
    from datetime import datetime
    from scripts import rollout_guard

    real_check = rollout_guard._check_window

    def check_at_window_end(packet, config, scope, *, chart_only=False):
        return real_check(packet, config, scope, chart_only=chart_only,
                          now=datetime.fromisoformat(END.isoformat()))

    monkeypatch.setattr(rollout_guard, "_check_window", check_at_window_end)
    evidence, lines = _evidence(package, [0] * 8)
    other = _line(INCUMBENT[0], INCUMBENT[1], 15, event="tutor.ledger.appended", seq=99,
                  record_hash="f" * 64, duplicate=False, delivery="delivered")
    if fault.startswith("future-"):
        other["time"] = (END + timedelta(seconds=1)).isoformat()
    if fault == "future-history":
        prior = lines.pop(0)
        prior["time"] = (START - timedelta(seconds=1)).isoformat()
        evidence["earlier_lines"] = [prior, other]
    elif fault == "repeated-incumbent":
        lines.extend([other, other])
    else:
        lines.append(other)
    packet = {"log_window": {"since": START.isoformat(), "until": END.isoformat()},
              "lines": lines, "canary_chart": evidence}
    result = _cli(packet, monkeypatch, capsys, mode)
    assert result["decision"] == "rollback" and result["stop_the_line"] is True
    chart = result["cusum"] if mode == "--check-canary-window" else result
    assert [row["ledger_seq"] for row in chart["alarms"]] == [4, 8]


@pytest.mark.parametrize("fault", ["candidate-sequence", "two-originals", "duplicate-retry"])
def test_bound_original_appends_separate_cross_revision_conflicts_and_retries(package, fault):
    evidence, lines = _evidence(package, [0] * 4)
    sequence = 1 if fault != "two-originals" else 5
    digest = "e" * 64
    incumbent = _line(INCUMBENT[0], INCUMBENT[1], sequence, event="tutor.ledger.appended", seq=sequence,
                      delivery="delivered", record_hash=digest, duplicate=fault == "duplicate-retry")
    if fault == "two-originals":
        # This conflict precedes the first candidate in the ledger, even though the receipt is inside the window.
        for row, line in zip(evidence["ranking_rows"], lines, strict=True):
            row["ledger_seq"] += 5
            line["seq"] += 5
        lines.append({**incumbent, "record_hash": "d" * 64})
    result = _assess(evidence, [incumbent, *lines], package)
    if fault == "duplicate-retry":
        assert result["decision"] == "rollback" and result["verified_outcomes"] == 4
        assert not result["problems"]
    else:
        assert result["decision"] == "hold" and result["verified_outcomes"] == 0
        assert "conflicting original appends" in result["problems"]


@pytest.mark.parametrize("offset", [timedelta(seconds=-1), timedelta(seconds=0)])
def test_ranking_projection_reports_originals_outside_creation_window(package, offset):
    evidence, lines = _evidence(package, [0] * 4)
    for row, line in zip(evidence["ranking_rows"], lines, strict=True):
        row["ledger_seq"] += 1
        line["seq"] += 1
    from datetime import datetime

    created = datetime.fromisoformat(evidence["history_since"])
    digest = "e" * 64
    other = _line(INCUMBENT[0], INCUMBENT[1], 1, event="tutor.ledger.appended", seq=1,
                  delivery="delivered", record_hash=digest, duplicate=False)
    other["time"] = (created + offset).isoformat()
    evidence["earlier_lines"].append(other)
    evidence["ranking_rows"].append({"kind": "outcome", "ledger_seq": 1, "record_hash": digest,
                                     "model": package.ranking.static_models[0], "y": 1})
    result = _assess(evidence, lines, package)
    if offset:
        assert result["decision"] == "hold" and not result["verified_outcomes"]
        assert "ranking projection has no original append in the chart history window" in result["problems"]
    else:
        assert result["decision"] == "rollback" and result["verified_outcomes"] == 4
        assert not result["problems"]


def test_replayed_identified_receipt_counts_once_in_earlier_history(package, monkeypatch, capsys):
    evidence, lines = _evidence(package, [1, 1])
    earlier = lines.pop(0)
    earlier["time"] = (START - timedelta(seconds=1)).isoformat()
    receipt = {"jsonPayload": earlier, "timestamp": earlier["time"], "logName": "fixture", "insertId": "first"}
    evidence["earlier_lines"] = [receipt, receipt.copy()]
    packet = {"log_window": {"since": START.isoformat(), "until": END.isoformat()},
              "lines": lines, "canary_chart": evidence}
    result = _cli(packet, monkeypatch, capsys)
    assert result["decision"] == "pass" and not result["problems"]
    assert result["verified_outcomes"] == 1 and result["observations_since_reset"] == 2
