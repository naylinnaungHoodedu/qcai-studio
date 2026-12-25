"""Canary decisions use the Phase 11 report, exact objectives and revision-bound evidence."""

from copy import deepcopy
from datetime import timedelta
from fractions import Fraction
from io import StringIO
import json
import sys

import pytest

from test_slo_report import START, CANARY, CANARY_COMMIT, INCUMBENT, INCUMBENT_COMMIT, SR, _requests


END = START + timedelta(days=1)
CANDIDATE = (CANARY, CANARY_COMMIT, "sha256:" + "a" * 64)
PREVIOUS = (INCUMBENT, INCUMBENT_COMMIT, "sha256:" + "b" * 64)


@pytest.fixture(scope="module")
def package():
    from app.core.config_package import DEFAULT_PACKAGE_PATH, load_config_package
    return load_config_package(DEFAULT_PACKAGE_PATH, governed=True)


def _report(package, *, errors=0, old_errors=0):
    lines = _requests(CANARY, CANARY_COMMIT, ok=400-errors, server_errors=errors)
    lines += _requests(INCUMBENT, INCUMBENT_COMMIT, ok=400-old_errors, server_errors=old_errors)
    lines += [{"time": START.isoformat(), "event": "v3.status", "queue": {"age_p90_s": 30}},
              {"time": START.isoformat(), "event": "v3.scan", "drawn_x6": 1, "deliveries": 20}]
    return SR.report(lines, package, since=START, until=END, canary=CANARY, incumbent=INCUMBENT)


def _assess(package, report):
    from app.services.rollout.triggers import compare_slos
    from scripts.rollout_guard import native_count_fields
    return compare_slos(report, package, service="qcai-api", candidate=CANDIDATE, incumbent=PREVIOUS,
                        since=START, until=END, native_count_fields=native_count_fields(package))


def _missing_sides(name):
    return {side: [name] for side in ("canary", "incumbent")} if name in ("v3-queue-age", "audit-coverage") else {"canary": [name]}


def _row(report, side, metric):
    name = "unknown" if metric in ("v3-queue-age", "audit-coverage") else report["comparison"][side]["revision"]
    return next(row["slis"][metric] for row in report["revisions"] if row["revision"] == name)


def _complete_fixture(package):
    # Supply synthetic observations for rows the real exporter cannot measure from application logs.
    report = _report(package)
    for revision in report["revisions"]:
        for entry in package.operations.slo:
            row = revision["slis"][entry.id]
            target = entry.objective["target"]
            if isinstance(target, dict):
                value = Fraction(target["numerator"], target["denominator"])
            else:
                value = Fraction(target or 0)
            counts = row.get("counts")
            if counts is None:
                counts = {"observations": 400}
                row["observation_source"] = dict(entry.source)
            else:
                sizes = {"eligible": value.denominator, "attempted": value.denominator,
                         "passed_v1": value.denominator, "deliveries": value.denominator,
                         "requests": 400, "status_lines": 1, "verified_answers": 1, "appended": value.numerator,
                         "good": value.numerator, "server_errors": value.denominator-value.numerator,
                         "answers": value.numerator, "completed": value.numerator, "drawn_x6": value.numerator,
                         "misses": 0, "append_failed": value.denominator-value.numerator, "over_objective": 0, "cost_units": "0"}
                counts = {key: sizes[key] for key in counts}
            row.update(computed=True, counts=counts, value=f"{value.numerator}/{value.denominator}",
                       meets=None if target is None else True)
    return report


def test_phase12_real_report_rolls_back_a_candidate_only_ot_miss_even_amid_missing_evidence(package):
    result = _assess(package, _report(package, errors=40))
    assert result["decision"] == "rollback" and result["rollback_slis"] == ["api-availability"]
    assert result["not_reported"] and result["promotion_authorized"] is False


def test_phase12_shared_ot_miss_holds_but_one_evidence_gate_miss_overrides_it(package):
    report = _report(package, errors=40, old_errors=40)
    assert _assess(package, report)["shared_ot_misses"] == ["api-availability"]
    assert _assess(package, report)["decision"] == "hold"
    for side in ("canary", "incumbent"):
        _row(report, side, "citation-resolution").update(meets=False, value="0/1", counts={"misses": 1})
    result = _assess(package, report)
    assert result["decision"] == "rollback" and result["rollback_slis"] == ["citation-resolution"]


def test_phase12_successful_metrics_condition_requires_both_sides_and_all_catalogue_rows(package):
    report = _complete_fixture(package)
    result = _assess(package, report)
    assert result["decision"] == "pass" and result["promotion_authorized"] is False
    assert not result["not_reported"]
    for entry in package.operations.slo:
        for side in ("canary", "incumbent"):
            copy = deepcopy(report)
            _row(copy, side, entry.id)["computed"] = False
            held = _assess(package, copy)
            assert held["decision"] == "hold" and entry.id in held["not_reported"][side], (entry.id, side)


@pytest.mark.parametrize("case", ["side-absent", "ambiguous-commit", "crossed-revision", "duplicate-revision",
                                  "empty-lines", "false-line-count", "wrong-window", "unbounded-window", "wrong-package"])
def test_phase12_unbound_reports_cannot_greenlight_a_candidate(package, case):
    report = _complete_fixture(package)
    side = report["comparison"]["incumbent"]
    if case == "side-absent":
        side["present"] = False
    elif case == "ambiguous-commit":
        side["commits"] += ["9"*40]
    elif case == "crossed-revision":
        side["revision"] = CANARY
    elif case == "duplicate-revision":
        report["revisions"].append(deepcopy(report["revisions"][0]))
    elif case == "empty-lines":
        side["lines"] = 0
    elif case == "false-line-count":
        side["lines"] = True
    elif case == "wrong-window":
        report["window"]["since"] = (START + timedelta(hours=1)).isoformat()
    elif case == "unbounded-window":
        report["window"]["until"] = None
    else:
        report["package_sha256"] = "0"*64
    assert _assess(package, report)["decision"] == "hold"


@pytest.mark.parametrize("changes", [
    {"computed": 1}, {"meets": 1}, {"meets": None}, {"value": None}, {"value": "2/1"},
    {"value": "1/0"}, {"value": "0/1", "meets": True}, {"counts": {"eligible": 0}},
    {"value": "1/1", "counts": {"eligible": 401, "good": 401, "server_errors": 0}},
    {"objective": {"comparator": ">=", "target": 0}}, {"package_window": {"scope": "another"}},
])
def test_phase12_missing_or_inconsistent_measurement_is_unreported(package, changes):
    report = _complete_fixture(package)
    _row(report, "canary", "api-availability").update(changes)
    result = _assess(package, report)
    assert result["decision"] == "hold" and "api-availability" in result["not_reported"]["canary"]


def test_phase12_real_zero_line_citation_and_aggregate_exit_flags_never_establish_pass(package):
    report = _report(package)
    report["comparison"]["incumbent"].update(present=False, lines=0, commits=[])
    assert _assess(package, report)["decision"] == "hold"
    # An empty flagged list cannot override the actual objective of a populated candidate.
    report = _report(package, errors=40)
    report["comparison"]["canary"]["flagged"] = []
    assert _assess(package, report)["decision"] == "rollback"


def test_phase12_report_and_plan_classes_observe_their_distinct_rules(package):
    report = _complete_fixture(package)
    _row(report, "canary", "escalation-share").update(value="11/100", meets=False)
    held = _assess(package, report)
    assert held["decision"] == "hold" and held["hold_slis"] == ["escalation-share"]
    _row(report, "canary", "privacy-incidents").update(value="1/1", meets=False)
    assert _assess(package, report)["rollback_slis"] == ["privacy-incidents"]


def test_phase12_unmeasured_incumbent_is_no_shared_breach_exception(package):
    report = _report(package, errors=40)
    report["comparison"]["incumbent"]["present"] = False
    result = _assess(package, report)
    assert result["decision"] == "rollback" and "api-availability" in result["rollback_slis"]
    assert result["measurements"]["api-availability"] == {"canary":"9/10", "incumbent":None}


def test_phase12_two_revision_line_counts_cannot_exceed_the_report_total(package):
    report = _complete_fixture(package)
    report["window"]["lines"] = 400  # each revision reports 400
    assert _assess(package, report)["decision"] == "hold"


def test_phase12_citation_counts_cannot_stand_in_for_ledger_coverage(package):
    report = _complete_fixture(package)
    _row(report, "canary", "provenance")["counts"] = {"misses": 0}
    result = _assess(package, report)
    assert result["decision"] == "hold" and "provenance" in result["not_reported"]["canary"]


def test_phase12_supplemental_measurement_requires_its_declared_source(package):
    report = _complete_fixture(package)
    _row(report, "canary", "frontend-ready-availability")["observation_source"] = {"kind": "log"}
    result = _assess(package, report)
    assert result["decision"] == "hold" and "frontend-ready-availability" in result["not_reported"]["canary"]


def test_phase12_cli_returns_the_report_outcome_without_emitting_a_traffic_plan(package, monkeypatch, capsys):
    from scripts import rollout_guard
    args = ["--check-metrics", "--service", "qcai-api", "--canary-revision", CANARY, "--canary-commit", CANARY_COMMIT,
            "--canary-digest", CANDIDATE[2], "--incumbent-revision", INCUMBENT, "--incumbent-commit", INCUMBENT_COMMIT,
            "--incumbent-digest", PREVIOUS[2], "--since", START.isoformat(), "--until", END.isoformat()]
    for report, decision, rc in ((_complete_fixture(package), "pass", 0), (_report(package), "hold", 1),
                                 (_report(package, errors=40), "rollback", 1)):
        monkeypatch.setattr(sys, "stdin", StringIO(json.dumps(report)))
        assert rollout_guard.main(args) == rc
        out = json.loads(capsys.readouterr().out)
        assert out["decision"] == decision and out["promotion_authorized"] is False


def test_phase12_canary_guard_imports_no_process_capability_and_refuses_ambiguous_json(monkeypatch, capsys):
    from pathlib import Path
    from scripts import rollout_guard
    from test_cloud_write_gate import imported_process_uses

    path = Path(rollout_guard.__file__)
    assert imported_process_uses(path.name, path.read_text(encoding="utf-8"), path=path) == []
    monkeypatch.setattr(sys, "stdin", StringIO('{"revisions":[],"revisions":[]}'))
    args = ["--check-metrics", "--service", "qcai-api", "--canary-revision", CANARY, "--canary-commit", CANARY_COMMIT,
            "--canary-digest", CANDIDATE[2], "--incumbent-revision", INCUMBENT, "--incumbent-commit", INCUMBENT_COMMIT,
            "--incumbent-digest", PREVIOUS[2], "--since", START.isoformat(), "--until", END.isoformat()]
    assert rollout_guard.main(args) == 1
    assert json.loads(capsys.readouterr().out)["decision"] == "hold"


def test_complete_native_reports_retain_the_pre_d58_bytes():
    from hashlib import sha256
    from app.core.config_package import DEFAULT_PACKAGE_PATH, load_config_package
    from test_slo_report import _line

    # Frozen on 0da63afa with the then-shipped v11. Include both shapes and every computed row.
    package = load_config_package(DEFAULT_PACKAGE_PATH.with_name("v11.json"), governed=True)
    lines = _requests(CANARY, CANARY_COMMIT, ok=3, server_errors=1, not_found=1)
    for row in (
        dict(event="http.request", method="PROPFIND", route="unmatched", status=404, latency_ms=20),
        dict(event="http.request", method="PROPFIND", route="/search", status=405, latency_ms=20),
        dict(event="http.request", method="REPORT", route="/tutor/turns", status=405, latency_ms=20),
        dict(event="http.request", method="GET", route="/search", status=200, latency_ms=501.125),
        dict(event="http.request", method="POST", route="/qa/ask", status=200, latency_ms=42),
        dict(event="tutor.v2.run", passed_v1=False, completed=False, cost_units=0, panel_mode=None),
        dict(event="tutor.v2.run", passed_v1=True, completed=True, cost_units=7, alignment=None),
        dict(event="tutor.v2.run", passed_v1=True, completed=False, cost_units=1),
        dict(event="tutor.ledger.attempted", decision="abstain"),
        dict(event="tutor.ledger.attempted", decision="answer"),
        dict(event="citations.unresolved_on_read"),
        dict(event="tutor.ledger.appended", delivery="legacy"),
        dict(event="tutor.ledger.append_failed", delivery="legacy"),
        dict(event="tutor.ledger.appended", delivery="delivered"),
        dict(event="tutor.ledger.appended", delivery="shadow"),
        dict(event="v3.status", queue={"open": 0, "age_p90_s": None}),
        dict(event="v3.status", queue={"open": 4, "age_p90_s": 271000}),
        dict(event="v3.scan", drawn_x6=1, deliveries=20),
        dict(event="v3.scan", drawn_x6=0, deliveries=0),
    ):
        lines.append({"jsonPayload": _line(CANARY, CANARY_COMMIT, len(lines), **row)})
    lines.extend(_requests(INCUMBENT, INCUMBENT_COMMIT, ok=4))
    report = SR.report(lines, package, since=START, until=END, canary=CANARY, incumbent=INCUMBENT)
    wire = json.dumps(report, sort_keys=True, indent=2).encode()
    assert sha256(wire).hexdigest() == "d16046f6416c7fddb47d973a3471c18c7905f8bd60c07f5dee928fdd712d5819"


def _native_row(package, name, events):
    entry = next(row for row in package.operations.slo if row.id == name)
    return SR.compute_sli(entry, [{"payload": payload} for payload in events], Fraction(14))


def _unknown_native(row, count=1):
    assert row["counts"]["unreadable"] == count
    assert row["computed"] and row["meets"] is None and row["value"] is None
    assert not row["flagged"] and "burn_rate" not in row and "page_burn" not in row


def _request(**changes):
    return dict(event="http.request", status=200, method="GET", route="/health", latency_ms=20) | changes


@pytest.mark.parametrize("name,damaged,near,miss,best,counts", [
    ("api-availability", _request(status=None), [_request()]*198 + [_request(status=500)],
     [_request()]*197 + [_request(status=500)], "198/199", {"eligible": 199, "good": 198, "server_errors": 1}),
    ("answer-rate", dict(event="tutor.ledger.attempted", decision=None),
     [dict(event="tutor.ledger.attempted", decision="abstain")],
     [dict(event="tutor.ledger.attempted", decision="abstain")]*2, "1/3", {"attempted": 3, "answers": 1}),
    ("verification-completion", dict(event="tutor.v2.run", passed_v1=True, completed=None),
     [dict(event="tutor.v2.run", passed_v1=True, completed=True)],
     [dict(event="tutor.v2.run", passed_v1=True, completed=False)], "1/2", {"passed_v1": 2, "completed": 1, "misses": 1}),
    ("provenance", dict(event="tutor.ledger.append_failed", delivery=[]),
     [dict(event="tutor.ledger.appended", delivery="legacy")],
     [dict(event="tutor.ledger.append_failed", delivery="legacy")], "1/2", {"appended": 1, "append_failed": 1}),
    ("v3-queue-age", dict(event="v3.status", queue={"open": 1, "age_p90_s": None}),
     [dict(event="v3.status", queue={"age_p90_s": 259200})],
     [dict(event="v3.status", queue={"age_p90_s": 259201})], "259201/1", {"status_lines": 1}),
])
def test_one_unknown_cannot_create_or_mask_a_confirmed_native_miss(package, name, damaged, near, miss, best, counts):
    _unknown_native(_native_row(package, name, [damaged]))
    _unknown_native(_native_row(package, name, [*near, damaged]))
    result = _native_row(package, name, [damaged, *miss])
    assert result["value"] == best and result["counts"] == dict(counts, unreadable=1)
    assert result["meets"] is False and result["flagged"]
    report = _complete_fixture(package)
    _row(report, "canary", name).update(result)
    decision = _assess(package, report)
    if name == "v3-queue-age":
        assert decision["decision"] == "hold" and decision["shared_ot_misses"] == [name]
    else:
        assert decision["decision"] == "rollback" and decision["rollback_slis"] == [name]


@pytest.mark.parametrize("kind,method,route,limit", [
    ("read", "GET", "unmatched", 800), ("search", "GET", "/search", 500),
    ("answer", "POST", "/assistant/chat", 6000),
])
def test_latency_best_case_keeps_unknowns_in_the_rank_but_out_of_the_excess_count(package, kind, method, route, limit):
    name = "latency-p95-" + kind
    gap = _request(method=method, route=route, latency_ms=None)
    fast, slow = dict(gap, latency_ms=limit), dict(gap, latency_ms=limit+1)
    _unknown_native(_native_row(package, name, [gap]))
    _unknown_native(_native_row(package, name, [fast]*18 + [slow, gap]))
    miss = _native_row(package, name, [fast]*17 + [slow, gap])
    assert miss["counts"] == {"requests": 19, "over_objective": 1, "unreadable": 1}
    assert miss["value"] == f"{limit+1}/1" and miss["meets"] is False
    assert miss["burn_rate"] == "20/19" and miss["flagged"] and not miss["page_burn"]
    report = _complete_fixture(package)
    _row(report, "canary", name).update(miss)
    assert _assess(package, report)["rollback_slis"] == [name]


@pytest.mark.parametrize("change,affected", [
    ({"method": None, "route": None}, {"read", "search", "answer"}),
    ({"method": []}, {"search"}),
    ({"method": "invalid", "route": "/assistant/chat"}, {"read", "answer"}),
    ({"route": {}}, {"read", "search"}),
    ({"route": ""}, {"read", "search"}),
    ({"route": "search"}, {"read", "search"}),
    ({"route": "NaN"}, {"read", "search"}),
    ({"route": None, "method": "POST"}, {"answer"}),
    ({"route": "/health", "status": "200"}, {"read"}),
    ({"status": False}, {"search"}),
    ({"status": []}, {"search"}),
    ({"method": "POST", "route": "/qa/ask", "status": 600}, {"answer"}),
])
def test_ambiguous_http_membership_covers_only_possible_latency_classes(package, change, affected):
    event = _request(route="/search") | change
    for kind in ("read", "search", "answer"):
        row = _native_row(package, "latency-p95-" + kind, [event])
        if kind in affected:
            _unknown_native(row)
            _unknown_native(_native_row(package, "latency-p95-" + kind, [_request()]*400 + [event]))
        else:
            assert row["counts"] == {"requests": 0, "over_objective": 0}
    if "status" in change:
        _unknown_native(_native_row(package, "api-availability", [event]))


@pytest.mark.parametrize("field,value", [
    ("status", -1), ("status", 99), ("status", 600), ("status", 200.0), ("status", True),
    ("latency_ms", "12.5"), ("latency_ms", -1), ("latency_ms", False),
    ("latency_ms", float("nan")), ("latency_ms", float("inf")), ("latency_ms", []),
    ("latency_ms", "1e5"),
])
def test_only_http_numbers_of_the_emitted_type_and_range_measure_latency(package, field, value):
    bad = _request(**{field: value})
    missing = _request()
    del missing[field]
    for event in (bad, missing):
        _unknown_native(_native_row(package, "latency-p95-read", [event]))
        if field == "status":
            _unknown_native(_native_row(package, "api-availability", [event]))


@pytest.mark.parametrize("metric,payload", [
    ("answer-rate", dict(event="tutor.ledger.attempted")),
    ("answer-rate", dict(event="tutor.ledger.attempted", decision="unknown")),
    ("verification-completion", dict(event="tutor.v2.run", completed=True)),
    ("verification-completion", dict(event="tutor.v2.run", passed_v1=0, completed=False)),
    ("verification-completion", dict(event="tutor.v2.run", passed_v1=True, completed=0)),
    ("provenance", dict(event="tutor.ledger.appended", delivery="unknown")),
    ("provenance", dict(event="tutor.ledger.append_failed")),
    ("v3-queue-age", dict(event="v3.status", queue=True)),
    ("v3-queue-age", dict(event="v3.status", queue={"open": False, "age_p90_s": None})),
    ("v3-queue-age", dict(event="v3.status", queue={"open": 0})),
    ("v3-queue-age", dict(event="v3.status", queue={"age_p90_s": "30"})),
    ("v3-queue-age", dict(event="v3.status", queue={"age_p90_s": -1})),
])
def test_wrong_typed_native_fields_do_not_raise_or_become_zero(package, metric, payload):
    _unknown_native(_native_row(package, metric, [payload, payload]), count=2)


@pytest.mark.parametrize("change", [
    {"deliveries": None}, {"deliveries": -5}, {"drawn_x6": 21}, {"drawn_x6": []},
    {"drawn_x6": 0.5}, {"drawn_x6": False}, {"deliveries": "20"}, {"deliveries": {}},
])
def test_coverage_requires_both_counts_on_every_scan(package, change):
    scan = dict(event="v3.scan", drawn_x6=1, deliveries=20)
    for others in ([], [scan], [dict(scan, drawn_x6=0)]):
        _unknown_native(_native_row(package, "audit-coverage", others + [scan | change]))


@pytest.mark.parametrize("change", [
    {"cost_units": None}, {"cost_units": "7"}, {"cost_units": -1}, {"cost_units": True},
    {"cost_units": 1.5}, {"completed": []}, {"completed": None},
])
def test_a_missing_cost_or_completion_cannot_become_a_reported_average(package, change):
    good = dict(event="tutor.v2.run", completed=True, passed_v1=True, cost_units=3)
    for other in ([], [good]):
        _unknown_native(_native_row(package, "cost-per-verified-answer", other + [good | change]))


def test_empty_queue_unrun_panel_and_nonlegacy_deliveries_are_not_corrupt_samples(package):
    empty = dict(event="v3.status", queue={"open": 0, "age_p90_s": None})
    sample = _native_row(package, "v3-queue-age", [empty, empty])
    assert sample["counts"] == {"status_lines": 2} and sample["value"] == "0/1" and sample["meets"] is True
    assert _native_row(package, "v3-queue-age", [empty, dict(empty, queue={"age_p90_s": 9})])["counts"] == {"status_lines": 1}
    assert _native_row(package, "v3-queue-age", [empty, dict(empty, queue={"age_p90_s": 0})])["value"] == "0/1"
    assert _native_row(package, "verification-completion", [])["value"] is None
    skipped = dict(event="tutor.v2.run", passed_v1=False, completed=False, alignment=None, panel_mode=None)
    assert _native_row(package, "verification-completion", [skipped])["counts"] == {"passed_v1": 0, "completed": 0, "misses": 0}
    assert _native_row(package, "cost-per-verified-answer", [skipped])["counts"] == {"verified_answers": 0, "cost_units": "0"}
    others = [dict(event="tutor.ledger.append_failed", delivery=label) for label in ("delivered", "shadow")]
    assert _native_row(package, "provenance", others)["counts"] == {"appended": 0, "append_failed": 0}
    cited = _native_row(package, "citation-resolution", [dict(event="citations.unresolved_on_read")])
    assert cited["counts"] == {"misses": 1} and cited["meets"] is False


@pytest.mark.parametrize("gap", [0, -1, True, 1.5, "1", None, [], {}, 401])
def test_an_unreadable_count_must_be_a_positive_bounded_integer(package, gap):
    report = _report(package, errors=40)
    row = _row(report, "canary", "api-availability")
    row["counts"]["unreadable"] = gap
    result = _assess(package, report)
    assert "api-availability" in result["not_reported"]["canary"] and not result["rollback_slis"]


@pytest.mark.parametrize("name", [
    "api-availability", "latency-p95-read", "latency-p95-search", "latency-p95-answer",
    "answer-rate", "verification-completion", "provenance", "v3-queue-age",
    "citation-resolution", "audit-coverage", "cost-per-verified-answer", "frontend-ready-availability",
])
def test_a_native_gap_is_never_a_pass_or_an_outside_observation(package, name):
    report = _complete_fixture(package)
    row = _row(report, "canary", name)
    row["counts"]["unreadable"] = 1
    result = _assess(package, report)
    assert result["decision"] == "hold" and result["not_reported"] == _missing_sides(name)


@pytest.mark.parametrize("name,value,counts,change", [
    ("api-availability", "1/3", {"eligible": 3, "good": 1, "server_errors": 2}, {"unreadable": 2}),
    ("answer-rate", "1/3", {"attempted": 3, "answers": 1}, {"unreadable": 2}),
    ("verification-completion", "1/2", {"passed_v1": 2, "completed": 1, "misses": 1}, {"unreadable": 2}),
    ("provenance", "1/2", {"appended": 1, "append_failed": 1}, {"unreadable": 2}),
    ("v3-queue-age", "259201/1", {"status_lines": 1}, {"unreadable": 400}),
    ("latency-p95-read", "801/1", {"requests": 20, "over_objective": 2}, {"over_objective": 1}),
    ("latency-p95-search", "501/1", {"requests": 20, "over_objective": 2}, {"over_objective": 20}),
    ("latency-p95-answer", "6001/1", {"requests": 20, "over_objective": 2}, {"unreadable": 19}),
])
def test_only_feasible_best_case_counts_can_confirm_a_miss(package, name, value, counts, change):
    report = _complete_fixture(package)
    row = _row(report, "canary", name)
    row.update(value=value, meets=False, counts=dict(counts, unreadable=1))
    key = "shared_ot_misses" if name == "v3-queue-age" else "rollback_slis"
    assert _assess(package, report)[key] == [name]
    for altered in (change, {"unexpected": 1}):
        row["counts"] = dict(counts, unreadable=1) | altered
        result = _assess(package, report)
        assert result["decision"] == "hold" and result["not_reported"] == _missing_sides(name)


def test_a_partial_queue_measurement_cannot_report_fractional_seconds(package):
    report = _complete_fixture(package)
    row = _row(report, "canary", "v3-queue-age")
    row.update(value="518401/2", meets=False, counts={"status_lines": 1, "unreadable": 1})
    decision = _assess(package, report)
    assert decision["decision"] == "hold" and decision["not_reported"] == _missing_sides("v3-queue-age")
    row["value"] = "259201/1"
    shared = _assess(package, report)
    assert shared["decision"] == "hold" and shared["shared_ot_misses"] == ["v3-queue-age"]


@pytest.mark.parametrize("name,value,counts", [
    ("citation-resolution", "0/1", {"misses": 1}),
    ("audit-coverage", "0/1", {"drawn_x6": 0, "deliveries": 20}),
    ("frontend-ready-availability", "1/2", {"observations": 2}),
])
def test_an_unsupported_gap_cannot_confirm_even_a_miss(package, name, value, counts):
    report = _complete_fixture(package)
    row = _row(report, "canary", name)
    row.update(value=value, meets=False, counts=dict(counts, unreadable=1))
    result = _assess(package, report)
    assert result["decision"] == "hold" and result["not_reported"] == _missing_sides(name)


@pytest.mark.parametrize("bad", [[], {"bad": True}, 4, True])
def test_broken_export_metadata_cannot_throw_or_bind_to_a_release(package, bad):
    from test_slo_report import _line

    known = _line(CANARY, CANARY_COMMIT, 0, **_request())
    malformed = dict(known, resource=bad)
    malformed["versions"] = {"cloud_run_revision": bad, "commit": bad}
    second = dict(malformed, resource={"labels": bad})
    result = SR.report([known, malformed, second], package, since=START, until=END, canary=CANARY, incumbent=INCUMBENT)
    assert result["comparison"]["canary"]["lines"] == 1
    assert {row["revision"] for row in result["revisions"]} == {CANARY, "unknown"}


@pytest.mark.parametrize("field", ["revision", "time", "commit", "identity"])
def test_unattributed_http_gaps_cannot_enter_a_denominator(package, field):
    from scripts import rollout_guard
    from test_slo_report import _line

    line = _line(CANARY, CANARY_COMMIT, 0, **_request(status=[]))
    if field == "time":
        del line["time"]
    elif field == "identity":
        line.update(logName="synthetic", insertId=[])
    else:
        line["versions"]["cloud_run_revision" if field == "revision" else field] = None
    with pytest.raises(ValueError):
        rollout_guard._export_lines([line], START, END, END)


def test_partial_http_export_preserves_confirmed_metrics_in_the_combined_guard(package):
    from scripts import rollout_guard
    from test_slo_report import _line

    lines = _requests(CANARY, CANARY_COMMIT, ok=197, server_errors=1)
    lines.append(_line(CANARY, CANARY_COMMIT, 198, **_request(status="500")))
    lines += _requests(INCUMBENT, INCUMBENT_COMMIT, ok=200)
    packet = {"log_window": {"since": START.isoformat(), "until": END.isoformat()}, "lines": lines}
    result = rollout_guard._check_window(packet, package, dict(service="qcai-api", candidate=CANDIDATE,
                                         incumbent=PREVIOUS, since=START, until=END), now=END)
    assert result["decision"] == "rollback"
    assert result["metrics"]["rollback_slis"] == ["api-availability"]
    assert result["metrics"]["measurements"]["api-availability"]["canary"] == "198/199"
    assert "latency-p95-read" in result["metrics"]["not_reported"]["canary"]


@pytest.mark.parametrize("method", [
    "PROPFIND", "REPORT", "MKCOL", "PURGE", "SEARCH", "QUERY", "M-SEARCH", "A", "A"*32,
])
def test_extension_methods_are_readable_but_do_not_enter_get_or_post_percentiles(package, method):
    event = _request(method=method, route="/assistant/chat", status=405)
    for kind in ("read", "search", "answer"):
        row = _native_row(package, "latency-p95-" + kind, [event])
        assert row["counts"] == {"requests": 0, "over_objective": 0}
    assert _native_row(package, "api-availability", [event])["counts"] == {
        "eligible": 0, "good": 0, "server_errors": 0}


@pytest.mark.parametrize("method", [None, "", "get", "GET\n", "-GET", "GET2", "A"*33, []])
def test_a_bad_method_cannot_change_the_availability_of_a_known_response(package, method):
    line = _request(method=method, status=500)
    _unknown_native(_native_row(package, "latency-p95-read", [line]))
    row = _native_row(package, "api-availability", [line])
    assert row["value"] == "0/1" and row["meets"] is False
    assert row["counts"] == {"eligible": 1, "good": 0, "server_errors": 1}
    success = _native_row(package, "api-availability", [dict(line, status=200)])
    assert success["value"] == "1/1" and success["meets"] is True


@pytest.mark.parametrize("amount", [10**15, float(10**15), 10**15+1, float(10**15+1), 10**70, 1e70])
def test_native_number_limit_includes_the_boundary_for_integer_and_float_latency(package, amount):
    row = _native_row(package, "latency-p95-read", [_request(latency_ms=amount)])
    if amount == 10**15:
        assert row["value"] == "1000000000000000/1" and row["meets"] is False
    else:
        _unknown_native(row)
    if type(amount) is int:
        age = _native_row(package, "v3-queue-age", [dict(event="v3.status", queue={"open": 1, "age_p90_s": amount})])
        if amount == 10**15:
            assert age["value"] == "1000000000000000/1"
        else:
            _unknown_native(age)


@pytest.mark.parametrize("shared", [False, True])
def test_guard_commands_keep_known_errors_and_chart_alarms_with_damaged_methods(package, monkeypatch, capsys, shared):
    from test_phase12_canary_cusum import CANDIDATE as new, INCUMBENT as old, START, END, _cli, _evidence
    from test_slo_report import _line

    chart, lines = _evidence(package, [0]*8)
    for side in (new, old):
        failed = side == new or shared
        event = _request(method=None if failed else "GET", status=500 if failed else 200)
        lines += [_line(*side[:2], i, **event) for i in range(20, 80)]
        lines.append(_line(*side[:2], 81, **_request(method="PROPFIND", route="unmatched", status=404)))
    report = SR.report(lines, package, since=START, until=END, canary=new[0], incumbent=old[0])
    packet = {"log_window": {"since": START.isoformat(), "until": END.isoformat()},
              "lines": lines, "canary_chart": chart}
    metrics = _cli(report, monkeypatch, capsys, "--check-metrics")
    assert metrics["decision"] == ("hold" if shared else "rollback")
    window = _cli(packet, monkeypatch, capsys, "--check-canary-window")
    for row in (metrics, window["metrics"]):
        assert row["rollback_slis"] == ([] if shared else ["api-availability"])
        assert row["shared_ot_misses"] == (["api-availability"] if shared else [])
        assert "latency-p95-read" in row["not_reported"]["canary"]
    assert window["decision"] == "rollback" and window["stop_the_line"] is True
    alarm = _cli(packet, monkeypatch, capsys, "--check-cusum")
    assert alarm["decision"] == "rollback" and alarm["verified_outcomes"] == 8 and alarm["stop_the_line"] is True


def test_plan_i_the_guard_compares_both_revisions_on_the_package_catalogue(package, monkeypatch, capsys):
    """Supply an additional external indicator in memory to catch fixed or one-sided inventories."""
    from app.core.config_package import canonical_sha256, parse_config_package
    from app.core.phase12_settings import rollout_policy
    from scripts import rollout_guard

    raw = deepcopy(package.raw)
    entries = raw["operations"]["slo"]["entries"]
    source = next(e for e in entries if e["source"]["kind"] == "uptime_check" and e["class"] == "OT")
    extra = "synthetic-uptime"
    entries.insert(0, dict(source, id=extra))
    raw["rollout"] = rollout_policy(entries)
    candidate = parse_config_package(raw, path=package.path, sha256=canonical_sha256(raw), hash_verified=False)
    monkeypatch.setattr(rollout_guard, "load_config_package", lambda *args, **kwargs: candidate)
    args = ["--check-metrics", "--service", "qcai-api", "--canary-revision", CANARY, "--canary-commit", CANARY_COMMIT,
            "--canary-digest", CANDIDATE[2], "--incumbent-revision", INCUMBENT, "--incumbent-commit", INCUMBENT_COMMIT,
            "--incumbent-digest", PREVIOUS[2], "--since", START.isoformat(), "--until", END.isoformat()]

    def compare(report, decision):
        monkeypatch.setattr(sys, "stdin", StringIO(json.dumps(report)))
        status = rollout_guard.main(args)
        result = json.loads(capsys.readouterr().out)
        assert status == int(decision != "pass") and result["decision"] == decision
        assert result["promotion_authorized"] is False
        return result

    complete = _complete_fixture(candidate)
    report = compare(complete, "pass")
    expected = {e["id"]: {side: _row(complete, side, e["id"])["value"] for side in ("canary", "incumbent")}
                for e in entries}
    assert report["measurements"] == expected
    for side in ("incumbent", "canary"):
        incomplete = deepcopy(complete)
        _row(incomplete, side, extra)["computed"] = False
        assert compare(incomplete, "hold")["not_reported"] == {side: [extra]}
    _row(complete, "incumbent", extra).update(value="0/1", meets=False)
    incumbent_only = compare(complete, "pass")
    assert incumbent_only["measurements"][extra] == {**expected[extra], "incumbent": "0/1"}
    _row(complete, "canary", extra).update(value="0/1", meets=False)
    assert compare(complete, "hold")["shared_ot_misses"] == [extra]
    _row(complete, "incumbent", extra).update(value="1/1", meets=True)
    breach = compare(complete, "rollback")
    assert breach["measurements"][extra] == {"canary": "0/1", "incumbent": "1/1"}
    assert breach["rollback_slis"] == [extra]
