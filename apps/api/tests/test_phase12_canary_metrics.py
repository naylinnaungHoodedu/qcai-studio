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
    return SR.report(lines, package, since=START, until=END, canary=CANARY, incumbent=INCUMBENT)


def _assess(package, report):
    from app.services.rollout.triggers import compare_slos
    from scripts.rollout_guard import native_count_fields
    return compare_slos(report, package, service="qcai-api", candidate=CANDIDATE, incumbent=PREVIOUS,
                        since=START, until=END, native_count_fields=native_count_fields(package))


def _row(report, side, metric):
    name = report["comparison"][side]["revision"]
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
