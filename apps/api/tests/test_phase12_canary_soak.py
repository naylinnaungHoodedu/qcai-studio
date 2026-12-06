"""PD-255 is a time and volume condition on one uninterrupted 10/90 split."""

from datetime import timedelta
from io import StringIO
import json
import sys

import pytest

from app.services.rollout.stages import IMAGE_REGISTRY
from test_phase12_canary_metrics import CANDIDATE, PREVIOUS
from test_slo_report import START, SR, _line


def _interval(start, end):
    return {"service": "qcai-api", "since": start.isoformat(), "until": end.isoformat(),
            "candidate": dict(zip(("revision", "commit", "digest"), CANDIDATE, strict=True)),
            "incumbent": dict(zip(("revision", "commit", "digest"), PREVIOUS, strict=True)),
            "traffic": [{"revision": side[0], "image_digest": f"{IMAGE_REGISTRY}/qcai-api@{side[2]}",
                         "latest_revision": False, "percent": pct} for side, pct in ((CANDIDATE, 10), (PREVIOUS, 90))]}


def _request(index, *, side=CANDIDATE, at=None, method="POST", route="/assistant/chat"):
    line = _line(side[0], side[1], index, event="http.request", method=method, route=route, status=200, latency_ms=50)
    if at is not None:
        line["time"] = at.isoformat()
    return line


def _assess(lines, *, end=None, intervals=None, now=None):
    from app.services.rollout.triggers import assess_soak
    end = end or START + timedelta(days=1)
    return assess_soak([SR.normalise(line) for line in lines], intervals if intervals is not None else [_interval(START, end)],
                       answer_routes=SR.ANSWER_ROUTES, service="qcai-api", candidate=CANDIDATE, incumbent=PREVIOUS,
                       since=START, until=end, now=now or end)


def test_future_window_cannot_supply_the_minimum_soak_duration():
    from app.core.config_package import DEFAULT_PACKAGE_PATH, load_config_package
    from scripts.rollout_guard import _check_window

    end = START + timedelta(hours=24)
    now = START + timedelta(hours=2)
    lines = [_request(i) for i in range(200)]
    result = _assess(lines, end=end, now=now)
    assert result["decision"] == "hold" and result["answer_requests"] is None
    packet = {"log_window": {"since": START.isoformat(), "until": end.isoformat()}, "lines": lines,
              "traffic_intervals": [_interval(START, end)]}
    scope = dict(service="qcai-api", candidate=CANDIDATE, incumbent=PREVIOUS, since=START, until=end)
    checked = _check_window(packet, load_config_package(DEFAULT_PACKAGE_PATH, governed=True), scope, now=now)
    assert checked["decision"] == "hold" and checked["problems"]
    assert checked.get("soak", {}).get("answer_requests") is None


def test_future_http_observation_is_rejected_in_a_completed_window():
    end = START + timedelta(hours=24)
    lines = [_request(i) for i in range(200)] + [_request(201, at=end + timedelta(seconds=1))]
    assert _assess(lines, end=end)["decision"] == "hold"


@pytest.mark.parametrize("hours,requests,decision", [(23, 200, "hold"), (24, 199, "hold"), (24, 200, "pass"),
                                                    (167, 199, "hold"), (168, 199, "rollback"), (168, 200, "pass")])
def test_phase12_soak_boundaries_use_both_minima_and_the_seven_day_deadline(hours, requests, decision):
    result = _assess([_request(i) for i in range(requests)], end=START + timedelta(hours=hours))
    assert result["decision"] == decision and result["timely_answer_requests"] == requests
    assert result["promotion_authorized"] is False


def test_phase12_soak_counts_answer_http_requests_once_on_the_candidate():
    lines = [_request(i, route=SR.ANSWER_ROUTES[i % len(SR.ANSWER_ROUTES)]) for i in range(199)]
    lines += [_request(400, side=PREVIOUS), _request(401, method="GET"), _request(402, route="/other"),
              _request(0, at=START - timedelta(seconds=1)), _request(0, at=START + timedelta(days=1))]
    lines.append(_line(CANDIDATE[0], CANDIDATE[1], 404, event="tutor.ledger.attempted", decision="answer"))
    result = _assess(lines)
    assert result["decision"] == "hold" and result["timely_answer_requests"] == 199
    # The request still counts if its latency measurement is absent.
    last = _request(405)
    del last["latency_ms"]
    assert _assess([*lines, last])["decision"] == "pass"


def test_phase12_late_requests_cannot_rescue_an_inconclusive_canary():
    deadline = START + timedelta(days=7)
    lines = [_request(i) for i in range(199)] + [_request(0, at=deadline), _request(0, at=deadline+timedelta(hours=1))]
    result = _assess(lines, end=deadline+timedelta(days=1))
    assert result["decision"] == "rollback" and result["timely_answer_requests"] == 199
    assert result["answer_requests"] == 201


def test_phase12_observed_http_with_no_answer_requests_is_a_measured_zero_at_the_deadline():
    result = _assess([_request(0, method="GET", route="/lessons")], end=START+timedelta(days=7))
    assert result["decision"] == "rollback" and result["timely_answer_requests"] == 0


@pytest.mark.parametrize("change", ["gap", "overlap", "wrong-digest", "crossed-commit", "wrong-service",
                                   "reordered", "wrong-percent", "unobserved-start", "empty"])
def test_phase12_soak_cannot_add_together_discontinuous_or_crossed_intervals(change):
    middle, end = START + timedelta(hours=12), START + timedelta(hours=24)
    intervals = [_interval(START, middle), _interval(middle, end)]
    lines = [_request(i) for i in range(200)]
    assert _assess(lines, intervals=intervals)["decision"] == "pass"
    if change in ("gap", "overlap"):
        intervals[1]["since"] = (middle + timedelta(seconds=1 if change == "gap" else -1)).isoformat()
    elif change == "wrong-digest":
        intervals[1]["traffic"][0]["image_digest"] = intervals[1]["traffic"][1]["image_digest"]
    elif change == "crossed-commit":
        intervals[0]["candidate"]["commit"] = PREVIOUS[1]
    elif change == "wrong-service":
        intervals[1]["service"] = "qcai-frontend"
    elif change == "reordered":
        intervals.reverse()
    elif change == "wrong-percent":
        intervals[1]["traffic"][0]["percent"], intervals[1]["traffic"][1]["percent"] = 11, 89
    elif change == "unobserved-start":
        intervals.pop(0)
    else:
        intervals.clear()
    assert _assess(lines, intervals=intervals)["decision"] == "hold"


@pytest.mark.parametrize("case", ["no-lines", "mixed-commit", "missing-time", "missing-route", "no-http", "unattributed"])
def test_phase12_unknown_canary_volume_is_not_treated_as_a_measured_zero(case):
    lines = [] if case == "no-lines" else [_request(0)]
    if case == "mixed-commit":
        lines[0]["versions"]["commit"] = PREVIOUS[1]
    elif case == "missing-time":
        del lines[0]["time"]
    elif case == "missing-route":
        del lines[0]["route"]
    elif case == "no-http":
        lines[0]["event"] = "tutor.ledger.appended"
    elif case == "unattributed":
        extra = _request(5)
        del extra["versions"]["cloud_run_revision"]
        lines.append(extra)
    result = _assess(lines, end=START+timedelta(days=7))
    assert result["decision"] == "hold" and result["timely_answer_requests"] is None


def test_phase12_normal_guard_cli_generates_the_report_and_counts_the_same_export(monkeypatch, capsys):
    from scripts import rollout_guard
    end = START + timedelta(days=1)
    packet = {"log_window": {"since": START.isoformat(), "until": end.isoformat()},
              "lines": [_request(i) for i in range(200)] + [_request(0, side=PREVIOUS)],
              "traffic_intervals": [_interval(START, end)]}
    args = ["--check-canary-window", "--service", "qcai-api", "--since", START.isoformat(), "--until", end.isoformat()]
    for prefix, side in (("canary", CANDIDATE), ("incumbent", PREVIOUS)):
        for field, value in zip(("revision", "commit", "digest"), side, strict=True):
            args += [f"--{prefix}-{field}", value]
    for errors in (0, 20):
        for line in packet["lines"][:errors]:
            line["status"] = 500
        monkeypatch.setattr(sys, "stdin", StringIO(json.dumps(packet)))
        assert rollout_guard.main(args) == 1
        result = json.loads(capsys.readouterr().out)
        assert result["soak"]["decision"] == "pass" and result["soak"]["answer_requests"] == 200
        assert result["decision"] == ("rollback" if errors else "hold")
        assert result["promotion_authorized"] is False


def test_phase12_duplicate_cloud_entry_does_not_supply_the_two_hundredth_answer():
    from scripts.rollout_guard import _check_window
    from app.core.config_package import DEFAULT_PACKAGE_PATH, load_config_package
    package = load_config_package(DEFAULT_PACKAGE_PATH, governed=True)
    end = START + timedelta(days=1)
    scope = dict(service="qcai-api", candidate=CANDIDATE, incumbent=PREVIOUS, since=START, until=end)
    lines = [{"insertId": str(i), "logName": "synthetic", "timestamp": _request(i)["time"], "jsonPayload": _request(i)}
             for i in range(199)]
    packet = {"log_window": {"since": START.isoformat(), "until": end.isoformat()},
              "lines": [*lines, lines[-1], _request(0, side=PREVIOUS)], "traffic_intervals": [_interval(START, end)]}
    result = _check_window(packet, package, scope)
    assert result["soak"]["timely_answer_requests"] == 199
    packet["lines"][-2] = {**lines[-1], "jsonPayload": {**lines[-1]["jsonPayload"], "status": 500}}
    assert _check_window(packet, package, scope)["problems"]
    packet["lines"] = [_request(0), _request(0)]
    assert _check_window(packet, package, scope)["problems"]


@pytest.mark.parametrize("change", ["mixed-replay", "equivalent-utc", "distinct-ids", "outside-window"])
def test_phase12_log_envelopes_preserve_the_identity_and_window_of_a_receipt(change):
    from app.core.config_package import DEFAULT_PACKAGE_PATH, load_config_package
    from scripts.rollout_guard import _check_window

    end = START + timedelta(days=1)
    scope = dict(service="qcai-api", candidate=CANDIDATE, incumbent=PREVIOUS, since=START, until=end)
    raw = _request(198)
    cloud = {"logName": "synthetic", "insertId": "record", "timestamp": raw["time"], "jsonPayload": raw}
    lines = [_request(i) for i in range(198)] + [cloud, _request(0, side=PREVIOUS)]
    if change == "mixed-replay":
        lines.append(raw)
    elif change == "equivalent-utc":
        lines.append({**cloud, "timestamp": cloud["timestamp"].replace("+00:00", "Z")})
    elif change == "distinct-ids":
        lines.append({**cloud, "insertId": "separate-record"})
    else:
        outside = _request(99, at=end)
        del outside["status"]
        lines.extend([outside, outside])
    packet = {"log_window": {"since": START.isoformat(), "until": end.isoformat()},
              "lines": lines, "traffic_intervals": [_interval(START, end)]}
    result = _check_window(packet, load_config_package(DEFAULT_PACKAGE_PATH, governed=True), scope)
    if change == "mixed-replay":
        assert result["decision"] == "hold" and result["problems"]
    else:
        assert "soak" in result, result
        assert result["soak"]["timely_answer_requests"] == (200 if change == "distinct-ids" else 199)
