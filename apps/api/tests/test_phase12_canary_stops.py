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
    assert result["stop_events"]["counts"]["unresolvable_citation"] == 1 and result["problems"]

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
