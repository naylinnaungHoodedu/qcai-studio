"""Canary stop decisions from registered runtime events, replayed offline."""

from datetime import timedelta

import pytest

from test_phase12_canary_cusum import CANDIDATE, END, INCUMBENT, START, _cli, package


def _line(package, event, *, side=CANDIDATE, at=None):
    return {
        "time": (at or START).isoformat(),
        "versions": {"cloud_run_revision": side[0], "commit": side[1], "config_package_sha256": package.sha256},
        **event,
    }


def _packet(*lines):
    return {"log_window": {"since": START.isoformat(), "until": END.isoformat()}, "lines": list(lines)}


def _assess(packet, monkeypatch, capsys):
    return _cli(packet, monkeypatch, capsys, "--check-canary-window")


@pytest.mark.parametrize(("event", "trigger"), [
    ({"event": "citations.unresolved_on_read"}, "unresolvable_citation"),
    ({"event_type": "config.override", "details": {"corpus_governance_disabled": True}}, "corpus_governance_override"),
])
def test_a_registered_candidate_event_stops_the_line_even_with_unreported_metrics(package, event, trigger, monkeypatch, capsys):
    result = _assess(_packet(_line(package, event)), monkeypatch, capsys)
    assert result["decision"] == "rollback" and result["stop_the_line"] is True
    assert result["stop_events"]["counts"][trigger] == 1
    assert result["metrics"]["not_reported"]["incumbent"]


@pytest.mark.parametrize("change", ["incumbent", "at_end", "egress_opt_in", "withheld_citation"])
def test_an_unrelated_event_does_not_stop_the_candidate(package, change, monkeypatch, capsys):
    line = _line(package, {"event": "citations.unresolved_on_read"})
    if change == "incumbent":
        line = _line(package, {"event": "citations.unresolved_on_read"}, side=INCUMBENT)
    elif change == "at_end":
        line["time"] = END.isoformat()
    elif change == "egress_opt_in":
        line = _line(package, {"event_type": "config.override", "details": {"model_egress_opt_in": True}})
    else:
        line.update(event="citations.delivered", dropped_unresolved=1)
    result = _assess(_packet(line), monkeypatch, capsys)
    assert result["stop_the_line"] is False
    assert not any(result["stop_events"]["counts"].values())


@pytest.mark.parametrize("change", ["commit", "package", "missing_time", "unknown_revision", "invalid_override"])
def test_unattributed_events_hold_the_stop_check_without_confirming_a_stop(package, change, monkeypatch, capsys):
    line = _line(package, {"event": "citations.unresolved_on_read"})
    if change == "commit":
        line["versions"]["commit"] = INCUMBENT[1]
    elif change == "package":
        line["versions"]["config_package_sha256"] = "f" * 64
    elif change == "missing_time":
        del line["time"]
    elif change == "unknown_revision":
        del line["versions"]["cloud_run_revision"]
    else:
        del line["event"]
        line.update(event_type="config.override", details={"corpus_governance_disabled": "true"})
    result = _assess(_packet(line), monkeypatch, capsys)
    assert result["stop_events"]["decision"] == "hold" and result["stop_events"]["problems"]
    assert result["stop_the_line"] is False


def test_a_confirmed_stop_survives_report_failure_and_malformed_second_event(package, monkeypatch, capsys):
    from scripts import rollout_guard

    def unavailable(*args, **kwargs):
        raise ValueError("synthetic failure")

    monkeypatch.setattr(rollout_guard.slo_report, "report", unavailable)
    first = _line(package, {"event": "citations.unresolved_on_read"}, at=START + timedelta(seconds=1))
    second = _line(package, {"event_type": "config.override", "recorded": False})
    result = _assess(_packet(first, second), monkeypatch, capsys)
    assert result["decision"] == "rollback" and result["stop_the_line"] is True
    assert result["stop_events"]["counts"]["unresolvable_citation"] == 1
    assert result["stop_events"]["problems"]

def test_repeated_cloud_log_delivery_counts_one_stop_event(package, monkeypatch, capsys):
    body = _line(package, {"event": "citations.unresolved_on_read"})
    entry = {"insertId": "fixture-receipt", "logName": "fixture", "timestamp": body["time"],
             "resource": {"labels": {"revision_name": CANDIDATE[0]}}, "jsonPayload": body}
    result = _assess(_packet(entry, entry), monkeypatch, capsys)
    assert result["decision"] == "rollback" and result["stop_the_line"] is True
    assert result["stop_events"]["counts"]["unresolvable_citation"] == 1


@pytest.mark.parametrize("fault", ["string-status", "ambiguous-repeat"])
def test_bad_http_lines_cannot_erase_a_confirmed_citation_stop(package, fault, monkeypatch, capsys):
    signal = _line(package, {"event": "citations.unresolved_on_read"})
    http = _line(package, {"event": "http.request", "method": "POST", "route": "/assistant/chat",
                           "status": "200" if fault == "string-status" else 200})
    packet = _packet(signal, http) if fault == "string-status" else _packet(http, signal, http)
    result = _assess(packet, monkeypatch, capsys)
    assert result["decision"] == "rollback" and result["stop_the_line"] is True
    assert result["stop_events"]["counts"]["unresolvable_citation"] == 1
    if fault == "string-status":
        assert "api-availability" in result["metrics"]["not_reported"]["canary"]
    else:
        assert result["problems"] == ["incomplete or malformed observation window"]

@pytest.mark.parametrize("fault", ["future-incumbent", "repeat-incumbent", "repeat-candidate", "mixed-citation"])
def test_stop_export_keeps_one_confirmed_citation_despite_another_bad_line(package, fault, monkeypatch, capsys):
    citation = _line(package, {"event": "citations.unresolved_on_read"})
    if fault == "mixed-citation":
        lines = [citation, {"insertId": "citation-copy", "logName": "fixture",
                            "timestamp": citation["time"], "jsonPayload": citation}]
    else:
        other = _line(package, {"event_type": "config.override", "details": {"rollout_smoke_on": True}},
                      side=CANDIDATE if fault == "repeat-candidate" else INCUMBENT,
                      at=END + timedelta(days=365) if fault == "future-incumbent" else START)
        lines = [citation, other] if fault == "future-incumbent" else [citation, other, other]
    result = _assess(_packet(*lines), monkeypatch, capsys)
    assert result["decision"] == "rollback" and result["stop_the_line"] is True
    assert result["stop_events"]["counts"]["unresolvable_citation"] == 1
    if fault in ("future-incumbent", "repeat-incumbent"):
        assert result["stop_events"]["problems"] == []


@pytest.mark.parametrize("independent", [False, True])
def test_conflicting_export_identity_never_confirms_a_citation_stop(package, independent, monkeypatch, capsys):
    citation = _line(package, {"event": "citations.unresolved_on_read"})
    override = _line(package, {"event_type": "config.override", "details": {"rollout_smoke_on": True}})
    delivery = {"insertId": "conflict", "logName": "fixture", "timestamp": citation["time"]}
    lines = [{**delivery, "jsonPayload": payload} for payload in (citation, override, citation)]
    if independent:
        lines.append(_line(package, {"event": "citations.unresolved_on_read"}, at=START + timedelta(seconds=1)))
    result = _assess(_packet(*lines), monkeypatch, capsys)
    stops = result["stop_events"]
    assert stops["counts"]["unresolvable_citation"] == int(independent)
    assert stops["stop_the_line"] is independent
    assert stops["decision"] == ("rollback" if independent else "hold")
    assert stops["problems"] == ["conflicting event export identity"]


# Literal rows of the registered event filters, including the two V1 guard formats.
STOP_CASES = (
    ({"event": "citations.unresolved_on_read"}, "unresolvable_citation"),
    ({"event_type": "config.override", "details": {"corpus_governance_disabled": True}}, "corpus_governance_override"),
    ({"event": "startup", "governance_enforced": False}, "corpus_governance_override"),
    ({"event": "tutor.v1.run", "final": "deliver", "hard_fail": True}, "delivered_v1_hard_failure"),
    ({"event": "tutor.v1.legacy_guard_withheld", "check_id": "V1.1", "reason_code": "claude_unresolvable"},
     "delivered_v1_hard_failure"),
    ({"event": "tutor.v1.legacy_guard_withheld", "check_id": "V1.2", "reason_code": "claude_not_cited"},
     "delivered_v1_hard_failure"),
    ({"event": "tutor.v1.legacy_guard_withheld", "check_id": "V1.2"}, "delivered_v1_hard_failure"),
    ({"event": "gateway.stopped", "origin": "instance", "reason": "payload_violation"}, "learner_state_in_prompt"),
    ({"event": "gateway.stopped", "origin": "instance", "reason": "secret_in_logs"}, "secret_in_logs"),
)


@pytest.mark.parametrize("payload,trigger", STOP_CASES)
@pytest.mark.parametrize("broken", [False, True])
def test_each_registered_stop_survives_a_broken_measurement_export(package, payload, trigger, broken, monkeypatch, capsys):
    signal = _line(package, payload)
    lines = [{"jsonPayload": signal, "timestamp": signal["time"]}]
    if broken:
        # An attributed unreadable status is now measured per row. Force the fallback with no timestamp.
        lines.insert(0, {"event": "http.request", "status": "200"})
    answer = _assess(_packet(*lines), monkeypatch, capsys)
    assert answer["decision"] == "rollback" and answer["stop_the_line"] is True
    counts = answer["stop_events"]["counts"]
    assert counts[trigger] == 1 and sum(counts.values()) == 1


@pytest.mark.parametrize("reason", ["payload_violation", "secret_in_logs"])
@pytest.mark.parametrize("origin", ["shared", None, "unexpected"])
def test_an_uncertain_gateway_origin_can_only_hold(package, reason, origin, monkeypatch, capsys):
    event = {"event": "gateway.stopped", "reason": reason}
    if origin is not None:
        event["origin"] = origin
    answer = _assess(_packet(_line(package, event)), monkeypatch, capsys)
    assert answer["stop_events"]["decision"] == "hold"
    assert not answer["stop_the_line"] and not any(answer["stop_events"]["counts"].values())


@pytest.mark.parametrize("payload,decision", [
    ({"event": "gateway.stopped", "origin": "instance", "reason": "budget_breach"}, "pass"),
    ({"event_type": "gateway.stopped", "details": {"reason": "secret_in_logs"}}, "pass"),
    ({"event": "gateway.stopped", "origin": "instance", "reason": "private-marker"}, "hold"),
    ({"event": "tutor.v1.legacy_guard_withheld", "check_id": "V1.7"}, "pass"),
    ({"event": "tutor.v1.legacy_guard_withheld", "check_id": "other"}, "hold"),
    ({"event": "tutor.v1.run", "hard_fail": True, "final": "abstain"}, "pass"),
    ({"event": "tutor.v1.run", "hard_fail": False, "final": "deliver"}, "pass"),
    ({"event": "tutor.v1.run", "hard_fail": 1, "final": "deliver"}, "hold"),
    ({"event": "startup", "governance_enforced": True}, "pass"),
    ({"event": "startup", "governance_enforced": 0}, "hold"),
    ({"event": "startup"}, "hold"),
    ({"event": "ranking.sustained_alarm", "stream": "model:elsewhere"}, "hold"),
])
def test_an_ignored_or_ambiguous_signal_never_confirms_a_stop(package, payload, decision, monkeypatch, capsys):
    result = _assess(_packet(_line(package, payload)), monkeypatch, capsys)
    assert not result["stop_the_line"]
    assert result["stop_events"]["decision"] == decision and "private-marker" not in str(result)


@pytest.mark.parametrize("event,kind", STOP_CASES)
def test_confirmations_cover_the_export_but_uncertainty_only_holds_the_current_window(package, event, kind):
    from app.services.rollout.stop_events import assess_stop_events
    from scripts.slo_report import normalise

    def decision(line):
        return assess_stop_events([normalise(line)], package, service="qcai-api", candidate=CANDIDATE,
                                  since=START-timedelta(hours=1), until=END, hold_since=START)

    at = START - timedelta(seconds=1)
    good = _line(package, event, at=at)
    assert decision(good)["counts"][kind] == 1
    assert decision(_line(package, event, at=END))["decision"] == "pass"
    assert decision(_line(package, event, side=INCUMBENT))["decision"] == "pass"
    for field in ("config_package_sha256", "cloud_run_revision", "commit"):
        bad = _line(package, event, at=at)
        del bad["versions"][field]
        assert decision(bad)["decision"] == "pass"
        bad["time"] = START.isoformat()
        assert decision(bad)["decision"] == "hold"
    del good["time"]
    assert decision(good)["decision"] == "hold"


def test_no_silence_without_an_attributed_candidate_startup(package):
    from app.services.rollout.stop_events import assess_stop_events
    from scripts.slo_report import normalise

    def assess(*lines):
        return assess_stop_events([normalise(line) for line in lines], package, service="qcai-api", candidate=CANDIDATE,
                                  since=START, until=END, require_startup=True)

    event = {"event": "startup", "governance_enforced": True}
    assert assess()["decision"] == "hold"
    assert assess(_line(package, event, side=INCUMBENT))["decision"] == "hold"
    bad = _line(package, event)
    del bad["versions"]["config_package_sha256"]
    assert assess(bad)["decision"] == "hold"
    assert assess(_line(package, event))["decision"] == "pass"
    assert assess(_line(package, STOP_CASES[-1][0]))["decision"] == "rollback"


def test_stop_reader_agrees_with_the_registered_alert_filters():
    import json
    from pathlib import Path

    from app.services.rollout.stop_events import is_stop_event

    path = Path(__file__).resolve().parents[3] / "infra/monitoring/alerts/events.json"
    filters = {c["filter"] for alert in json.loads(path.read_text(encoding="utf-8"))["alerts"]
               for c in alert["conditions"] if c.get("kind") == "log_match"}
    assert {
        'jsonPayload.event="startup" AND jsonPayload.governance_enforced=false',
        'jsonPayload.event_type="config.override" AND jsonPayload.details.corpus_governance_disabled:*',
        'jsonPayload.event="tutor.v1.run" AND jsonPayload.final="deliver" AND jsonPayload.hard_fail=true',
        'jsonPayload.event="tutor.v1.legacy_guard_withheld" AND jsonPayload.check_id=("V1.1" OR "V1.2")',
        'jsonPayload.event="gateway.stopped" AND jsonPayload.reason="payload_violation"',
        'jsonPayload.event="gateway.stopped" AND jsonPayload.reason="secret_in_logs"',
        'jsonPayload.event="ranking.sustained_alarm"',
    } <= filters
    assert all(is_stop_event(event) for event, _ in STOP_CASES)
    assert not is_stop_event({"event_type": "gateway.stopped"})


@pytest.mark.parametrize("field", ["revision", "commit", "config_package_sha256"])
def test_contradictory_startup_versions_do_not_establish_a_stop_or_a_clean_start(package, field):
    from app.services.rollout.stop_events import assess_stop_events
    from scripts.slo_report import normalise

    for enabled in (True, False):
        line = _line(package, {"event": "startup", "governance_enforced": enabled, field: "other"})
        result = assess_stop_events([normalise(line)], package, service="qcai-api", candidate=CANDIDATE,
                                    since=START, until=END, require_startup=True)
        assert result["decision"] == "hold" and not result["stop_the_line"]


def test_a_bare_stop_with_a_non_object_wrapper_matches_the_reporter_in_both_paths(package, monkeypatch, capsys):
    line = _line(package, {"event": "gateway.stopped", "reason": "secret_in_logs",
                           "origin": "instance", "jsonPayload": None})
    for packet in (_packet(line), _packet(line, {"event": "http.request", "status": False})):
        result = _assess(packet, monkeypatch, capsys)
        assert result["decision"] == "rollback" and result["stop_events"]["counts"]["secret_in_logs"] == 1


@pytest.mark.parametrize("last", ["matching", "different", "unconfirmed"])
def test_duplicate_delivery_keeps_exactly_one_unanimous_stop(package, last, monkeypatch, capsys):
    one = _line(package, {"event": "citations.unresolved_on_read"})
    another = dict(one, detail="second")
    final = dict(one, detail="third")
    if last == "different":
        final.update(event="gateway.stopped", origin="instance", reason="payload_violation")
    if last == "unconfirmed":
        final["versions"] = dict(one["versions"], commit="c"*40)
    delivery = {"insertId": "conflict", "logName": "fixture", "timestamp": one["time"]}
    rows = [dict(delivery, jsonPayload=value) for value in (one, another, final, one)]
    result = _assess(_packet(*rows), monkeypatch, capsys)
    stops = result["stop_events"]
    assert sum(stops["counts"].values()) == int(last == "matching")
    assert stops["counts"]["unresolvable_citation"] == int(last == "matching")
    assert stops["problems"] == ["conflicting event export identity"]
    assert result["decision"] == ("rollback" if last == "matching" else "hold")


@pytest.mark.parametrize("mode", ["--check-canary-window", "--check-cusum"])
@pytest.mark.parametrize("distinct", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
def test_shared_receipt_identity_precedes_revision_filtering(package, monkeypatch, capsys, mode, distinct, reverse):
    copies = []
    for i, side in enumerate((CANDIDATE, INCUMBENT)):
        signal = ({"event": "ranking.alarm", "stream": "canary:qcai-api:" + CANDIDATE[0],
                   "sustained": False, "observations": 4, "statistic": "4.394449154672438764"}
                  if mode == "--check-cusum" else
                  {"event": "gateway.stopped", "origin": "instance", "reason": "secret_in_logs"})
        line = _line(package, signal, side=side)
        copies.append({"jsonPayload": line, "timestamp": line["time"], "logName": "test",
                       "insertId": str(i) if distinct else "same"})
    if reverse:
        copies.reverse()
    answer = _cli(_packet(*copies), monkeypatch, capsys, mode)
    assert answer["decision"] == ("rollback" if distinct else "hold")
    if mode == "--check-cusum":
        assert answer["alarm_observed"] is distinct
        problems = answer["problems"]
    else:
        assert answer["stop_events"]["counts"]["secret_in_logs"] == int(distinct)
        problems = answer["stop_events"]["problems"]
    assert ("conflicting event export identity" in problems) is not distinct
