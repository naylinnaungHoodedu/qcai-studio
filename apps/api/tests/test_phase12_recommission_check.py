"""Offline operator evidence for PD-262. All histories are synthetic or shipped fixture records."""

from copy import deepcopy
from dataclasses import replace
import io
import json
import os
from pathlib import Path
import sys

import pytest

from app.services.rollout import recommission_gate as gate
from scripts import rollout_plan as ladder
import test_phase12_admission as evidence
import test_phase12_recommission_gate as checks


ROOT = Path(__file__).resolve().parents[3]
PLAN = ["--plan", "--environment", "development", "--from-package", "10", "--to-package", str(evidence.MAJOR),
        "--from-gate", "bm25f-v1", "--to-gate", "bm25f-v1"]
PAID = "owner decision: paid provider run (D-07, D-12)"


def _command(monkeypatch, capsys, arguments, packet=None, *, now=evidence.NOW):
    from scripts import recommission_check as cli

    with monkeypatch.context() as patch:
        patch.setattr(cli, "_now", lambda: now)
        raw = packet if isinstance(packet, bytes) else json.dumps(packet).encode()
        patch.setattr(sys, "stdin", None if packet is None else io.TextIOWrapper(io.BytesIO(raw), encoding="cp1252"))
        code = cli.main(arguments)
        out, err = capsys.readouterr()
    assert not err and out.count("\n") == 1 and "private-marker" not in out
    value = json.loads(out)
    assert value["promotion_authorized"] is False
    return code, value


def _steps(plan):
    return {step["step"]: step["state"] for step in plan["steps"]}


@pytest.mark.parametrize("same", [True, False])
def test_plan_uses_the_pinned_major_and_flags_uncompared_inputs(monkeypatch, capsys, same):
    args = PLAN.copy()
    if same:
        args[4] = str(evidence.MAJOR)
    code, plan = _command(monkeypatch, capsys, args)
    assert code == 0 and plan["report"] == "qcai-recommission-plan" and plan["format_version"] == 1
    assert plan["changes"] == ([] if same else ["package"])
    assert plan["models"] == [] and plan["blocked"] == []
    assert plan["from"] == {"config_package_version": args[4] + ".0.0",
                            "config_package_sha256": ladder._package(int(args[4])).sha256}
    assert plan["to"]["config_package_sha256"] == evidence.VERSION
    steps = _steps(plan)
    assert set(steps) == {"golden_run", "models", *gate.STEPS}
    assert steps["corpus_release"] == "not_compared"
    assert {k for k, v in steps.items() if v == "needed"} == (set() if same else {"golden_run", *checks.ROWS})
    for hint in ("threshold", "manifest", "fixtures", "production"):
        assert any(hint in warning for warning in plan["warnings"])


def test_plan_reports_only_real_blockers_and_does_not_offer_a_paid_command(monkeypatch, capsys):
    package = evidence._package()
    old = replace(package, sha256="7"*64, package_version="10.0.0")
    new = checks._member(package, model_version="next", provider="paid")
    monkeypatch.setattr(ladder, "_package", {10: old, evidence.MAJOR: new}.get)
    code, plan = _command(monkeypatch, capsys, PLAN)
    assert code == 1 and plan["blocked"] == ["refused: DI-409"]
    assert plan["changes"] == ["package", "model"]
    assert [item["adapter_id"] for item in plan["models"]] == [checks.DELTA]
    assert plan["models"][0]["how"] == PAID and "workers.ranking" not in json.dumps(plan)
    assert all(_steps(plan)[step] == "needed" for step in (*gate.MODEL_STEPS, "models"))
    monkeypatch.setattr(ladder, "_package", {10: old, evidence.MAJOR: checks._size(new, 50)}.get)
    assert _command(monkeypatch, capsys, PLAN)[0] == 0


def test_only_a_needed_golden_run_must_cover_the_candidate_gate(monkeypatch, capsys):
    args = PLAN.copy()
    args[-1] = "p1-floor"
    code, plan = _command(monkeypatch, capsys, args)
    assert code == 1 and plan["changes"] == ["package", "gate"]
    assert plan["blocked"] == ["refused: recommission: no_verdict: golden_run.retrieval_gate"]
    args[4], args[-3] = str(evidence.MAJOR), "p1-floor"
    assert _command(monkeypatch, capsys, args)[0] == 0
    args[-1] = "bm25f-v1"
    assert _command(monkeypatch, capsys, args)[0] == 0


def test_plan_compares_governed_manifest_hashes_and_refuses_an_unavailable_refresh(tmp_path, monkeypatch, capsys):
    from test_rollback_by_digest import MANIFESTS

    values = deepcopy(MANIFESTS[1])
    old, new = tmp_path / "old.json", tmp_path / "new.json"
    old.write_text(json.dumps(values), encoding="utf-8")
    args = [*PLAN, "--from-manifest", str(old), "--to-manifest", str(new)]
    assert _command(monkeypatch, capsys, args)[0] == 1
    new.write_text(json.dumps(values, indent=2), encoding="utf-8")
    assert _steps(_command(monkeypatch, capsys, args)[1])["corpus_release"] == "no_change"
    values["items"][0]["licence"] = "updated"
    new.write_text(json.dumps(values), encoding="utf-8")
    code, plan = _command(monkeypatch, capsys, args)
    assert code == 0 and "corpus" in plan["changes"] and _steps(plan)["corpus_release"] == "needed"
    args[2] = "production"
    code, plan = _command(monkeypatch, capsys, args)
    assert code == 1 and plan["blocked"] == ["refused: recommission: no_verdict: steps.corpus_release"]


@pytest.mark.parametrize("extra", [
    ["--report"], ["--from-gate=bm25f-v1"], ["--environ", "private-marker"], ["--from-manifest", "one"],
    ["--to-manifest", "one"], ["--unknown=private-marker"], ["--ranking-log", "private-marker"],
    ["--from-manifest", "private/private-marker", "--to-manifest", "public.json"],
])
def test_bad_or_ambiguous_plan_input_is_never_echoed(monkeypatch, capsys, extra):
    code, result = _command(monkeypatch, capsys, PLAN + extra)
    assert code == 2 and result["problems"] and result.get("recommission") is None


def _args(scope, tmp_path):
    revision, commit, digest = scope["candidate"]
    return ["--report", "--service", "qcai-api", "--environment", scope["environment"],
            "--candidate-revision", revision, "--candidate-commit", commit, "--candidate-digest", digest,
            "--repository", scope["repository"], "--records-tree", scope["records_tree"],
            "--incumbent-manifest", str(tmp_path/"public.json")]


def _setup(monkeypatch, tmp_path, stage="internal", *, model=False, package=None):
    package = package or evidence._package()
    data, scope, options = checks._release(package, stage, model=model)
    if not model:
        data["ready"]["body"].update(ranking_mode="off", ranking_setting="off")
    data["recommission"] = {"ignore_this": "private-marker"}
    monkeypatch.setattr(ladder, "_package", options["package_for_major"])
    monkeypatch.setattr(ladder, "recommission_files", lambda *args: (options["files"], None))
    run = ladder._committed_golden()
    run["commit"] = scope["candidate"][1]
    run["created_at"] = "2027-01-13T08:30:00+00:00"
    path = tmp_path / "fresh.json"
    path.write_text(json.dumps(run), encoding="utf-8")
    args = _args(scope, tmp_path) + ["--golden-run", str(path)]
    return data, scope, options, args, path, run


def _submit(monkeypatch, capsys, data, scope, options, args):
    code, value = _command(monkeypatch, capsys, args, data, now=scope["now"])
    assert set(value) == {"promotion_authorized", "recommission", "problems", "warnings", "section_15"}
    assert value["recommission"] is not None
    submitted = data | {"recommission": value["recommission"]}
    decision = evidence._admit(submitted, scope, **options)
    assert (code == 0) == ("recommission" not in decision.failed_conditions), (value["problems"], decision.problems)
    return code, value, decision


@pytest.mark.parametrize("stage", checks.STAGES)
def test_report_remeasures_the_pair_and_the_emitted_json_round_trips_by_stage(tmp_path, monkeypatch, capsys, stage):
    data, scope, options, args, _, run = _setup(monkeypatch, tmp_path, stage)
    code, value, decision = _submit(monkeypatch, capsys, data, scope, options, args)
    assert code == 0 and not value["problems"] and decision.decision == "admitted", value["problems"]
    report = value["recommission"]
    assert report["golden_run"]["record_sha256"] == checks.canonical_sha256(run)
    assert report["golden_run"]["citations"] == report["golden_run"]["citations_resolved"] == 47
    assert report["capped_models"] == {"not_measured": "ranking_off"}
    assert report["models"] == [] and report["claude_tutor"] == "off"
    assert all(isinstance(report["steps"][name], str) for name in checks.ROWS)


@pytest.mark.parametrize("fault", ["old", "dirty", "outcome", "input", "pin", "missing", "invalid", "unmet"])
def test_golden_run_distinguishes_another_commit_from_drift_and_true_failure(tmp_path, monkeypatch, capsys, fault):
    data, scope, options, args, path, run = _setup(monkeypatch, tmp_path)
    if fault == "old":
        run = ladder._committed_golden()
    if fault == "dirty":
        run["commit"] += "-dirty"
    if fault == "outcome":
        run["outcomes"][0]["met"] = False
    if fault == "input":
        run["inputs"]["sha256"] = "1"*64
    if fault == "pin":
        run["pins"]["config_package"]["version"] = "10.0.0"
    if fault == "unmet":
        run.update(result="unmet", problems=["private-marker"])
        run["outcomes"][2]["met"] = False
    path.write_text(json.dumps(run), encoding="utf-8")
    if fault == "missing":
        args = args[:-2]
    if fault == "invalid":
        path.write_bytes(b'{"duplicate":1,"duplicate":2}')
    code, value, _ = _submit(monkeypatch, capsys, data, scope, options, args)
    assert code == 1
    golden = value["recommission"]["golden_run"]
    if fault == "old":
        assert "refused: recommission: other_candidate: golden_run.commit" in value["problems"]
    elif fault == "unmet":
        assert golden["unmet"] == 1 and "refused: recommission: failed: golden_run.unmet" in value["problems"]
    else:
        assert golden == checks.MISSING
        if fault in ("input", "outcome"):
            assert "golden_run: drift" in value["problems"]


@pytest.mark.parametrize("fault", ["ready", "incumbent_ready", "health", "ranking_mode", "retrieval_gate", "threshold_version"])
def test_absent_tag_or_mode_returns_no_pair(tmp_path, monkeypatch, capsys, fault):
    data, scope, _, args, _, _ = _setup(monkeypatch, tmp_path)
    if fault in data:
        del data[fault]
    else:
        del data["ready"]["body"][fault]
    code, value = _command(monkeypatch, capsys, args, data, now=scope["now"])
    assert code == 1 and value["problems"] and value["recommission"] is None


def test_the_report_excludes_claude_without_waiving_d29(tmp_path, monkeypatch, capsys):
    data, scope, options, args, _, _ = _setup(monkeypatch, tmp_path)
    data["health"]["body"]["claude_tutor"] = "grounded"
    code, value, admission = _submit(monkeypatch, capsys, data, scope, options, args)
    assert code == 0 and value["recommission"]["claude_tutor"] == "not_covered"
    assert gate.TUTOR_WARNING in value["warnings"] and gate.TUTOR_WARNING in admission.warnings
    assert admission.decision == "refused" and any("tutor" in text for text in admission.problems)


@pytest.mark.parametrize("fault", ["ok", "other_pair", "other_environment", "wrong_type", "refused", "omitted", "problems"])
def test_refresh_requires_the_whole_checked_development_record_for_this_pair(tmp_path, monkeypatch, capsys, fault):
    data, scope, options, args, _, _ = _setup(monkeypatch, tmp_path)
    proof = options["files"]
    files = options["files"] = replace(proof, candidate=(proof.candidate[0], "8"*64))

    def side(value):
        return {"corpus_version": value[0], "manifest_sha256": value[1], "items": 10}

    record = {"report": "qcai-corpus-refresh", "format_version": 1, "environment": "development",
              "from": side(files.incumbent), "to": side(files.candidate), "state": "valid", "problems": []}
    if fault == "other_pair":
        record["from"]["manifest_sha256"] = "f"*64
    if fault == "other_environment":
        record["environment"] = "preview"
    if fault == "wrong_type":
        record["report"] = "qcai-corpus-refresh-packet"
    if fault == "refused":
        record["state"] = "refused"
    if fault == "problems":
        record["problems"] = ["private-marker"]
    path = tmp_path / "refresh.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    if fault != "omitted":
        args += ["--refresh-record", str(path)]
    code, value, _ = _submit(monkeypatch, capsys, data, scope, options, args)
    assert code == int(fault != "ok")
    expected = checks.canonical_sha256(record) if fault == "ok" else checks.MISSING
    assert value["recommission"]["steps"]["corpus_release"] == expected


def _inputs(package, *, skip=None):
    events = [("config", dict(package_version=package.package_version, package_sha256=package.sha256,
                              parameters_sha256=package.ranking.parameters_sha256, parameters=package.ranking.block))]
    for model in gate.generators(package, "development"):
        if model.adapter_id != skip:
            events.append(("model_seen", {"model": model.as_dict()}))
    return events


def _history(inputs):
    """Make the same input and derived chain that load_log exports, without a database."""
    from app.services.ranking import controller, replay, state, vocabulary

    current = state.empty_state()
    rows = []

    def emit(kind, fields):
        body = state.canonical(fields).decode("utf-8")
        prev = rows[-1]["sha256"] if rows else vocabulary.GENESIS
        rows.append(dict(seq=len(rows)+1, kind=kind, payload=body, prev_sha256=prev,
                         sha256=replay.chain_sha256(prev, kind, body)))

    for kind, payload in inputs:
        emit(kind, payload)
        if kind in vocabulary.INPUT_KINDS:
            event = dict(seq=rows[-1]["seq"], kind=kind, payload=payload)
            for extra, fields in controller.apply_in_place(current, event):
                emit(extra, fields)
    stored = state.canonical(current).decode("utf-8")
    assert replay.compare(rows, stored).ok
    return {"report": "qcai-ranking-log", "format_version": 1, "environment": "development",
            "exported_utc": evidence._ago(0), "events": rows, "stored_state": stored}


def _log_case(tmp_path, monkeypatch):
    data, scope, options, args, _, _ = _setup(monkeypatch, tmp_path, model=True)
    package = options["package_for_major"](evidence.MAJOR)
    generator = gate.identities(package, "development")[checks.DELTA]
    inputs = _inputs(options["package_for_major"](10))
    change = ("model_change", dict(adapter_id=checks.DELTA, from_version="previous",
                                   to_version=generator.version, source="registry"))
    proof = ("recommission_pass", dict(adapter_id=checks.DELTA, version=generator.version, generated=40,
                                      clean=40, failed=0, run_sha256="4"*64))
    path = tmp_path / "ranking.json"
    args += ["--ranking-log", str(path)]
    return (data, scope, options, args), path, inputs, change, proof


def _logged(monkeypatch, capsys, case, path, log):
    path.write_text(json.dumps(log), encoding="utf-8")
    code, value, _ = _submit(monkeypatch, capsys, *case)
    assert code == 1 and "refused: DI-409" in value["problems"]
    assert "stored_state" not in json.dumps(value) and "payload" not in json.dumps(value)
    report = value["recommission"]
    return report["models"][0], report["capped_models"], value["problems"]


@pytest.mark.parametrize("fault", ["fresh", "day", "null_state", "null_hash", "chain", "cut_head", "cut_tail",
                                    "duplicate_seq", "reordered", "empty", "unseen", "old_version", "stop",
                                    "cleared", "expired", "future", "environment", "unexpected", "row_shape",
                                    "wrong_state", "wrong_parameters", "noncanonical", "not_object", "bad_digest"])
def test_only_complete_replayable_exports_can_measure_caps_and_passes(tmp_path, monkeypatch, capsys, fault):
    case, path, inputs, change, proof = _log_case(tmp_path, monkeypatch)
    log = _history([*inputs, change, proof])
    rows = log["events"]
    if fault == "null_state":
        log["stored_state"] = None
    elif fault == "null_hash":
        rows[-1]["sha256"] = None
    elif fault == "chain":
        rows[-1]["prev_sha256"] = "7"*64
    elif fault == "cut_head":
        rows.pop(0)
    elif fault == "cut_tail":
        rows.pop()
    elif fault == "duplicate_seq":
        rows[1]["seq"] = rows[0]["seq"]
    elif fault == "reordered":
        rows.reverse()
    elif fault == "empty":
        log = _history([])
    elif fault == "unseen":
        log = _history(_inputs(case[2]["package_for_major"](evidence.MAJOR), skip=checks.STATIC))
    elif fault == "old_version":
        log = _history(inputs)
    elif fault in ("stop", "cleared"):
        controls = [("stop", {"reason": "private-marker"})]
        if fault == "cleared":
            controls.append(("clear_stop", {"cause": "fixed_data"}))
        log = _history([*inputs, change, proof, *controls])
    elif fault in ("expired", "day", "future"):
        log["exported_utc"] = evidence._ago({"day": 86400, "expired": 86401, "future": -1}[fault])
    elif fault == "environment":
        log["environment"] = "production"
    elif fault == "unexpected":
        log["private-marker"] = True
    elif fault == "row_shape":
        rows[0]["extra"] = "private-marker"
    elif fault == "wrong_state":
        log["stored_state"] = "{}"
    elif fault == "wrong_parameters":
        log = _history([*inputs, change, proof, _inputs(checks._size(evidence._package(), 49))[0]])
    elif fault == "noncanonical":
        from app.services.ranking.replay import chain_sha256

        row = rows[-1]
        row["payload"] += " "
        row["sha256"] = chain_sha256(row["prev_sha256"], row["kind"], row["payload"])
    elif fault == "not_object":
        log = ["private-marker"]
    elif fault == "bad_digest":
        log = _history([*inputs, change, (proof[0], proof[1] | {"run_sha256": "private-marker"})])
    model, capped, problems = _logged(monkeypatch, capsys, case, path, log)
    if fault in ("fresh", "day", "cleared"):
        assert capped == 0 and problems == ["refused: DI-409"]
        assert model["generated"] == 40 and model["failed"] == model["skipped"] == 0
        assert model["run_sha256"] == "4"*64 and model["recommission_pass_sha256"] == rows[-1]["sha256"]
    else:
        assert all(model[f] == checks.MISSING for f in ("generated", "failed", "skipped", "run_sha256",
                                                       "recommission_pass_sha256"))
        if fault != "bad_digest":
            assert capped == checks.MISSING


@pytest.mark.parametrize("fault", ["capped", "older_version", "later_change", "changed_back", "newer_fail",
                                    "newer_pass", "off", "incomplete_pass", "faulty_pass", "removed"])
def test_latest_matching_verdict_after_version_change_is_required(tmp_path, monkeypatch, capsys, fault):
    case, path, inputs, change, proof = _log_case(tmp_path, monkeypatch)
    events = [*inputs, change, proof]
    if fault == "capped":
        events.pop()
    elif fault == "older_version":
        events[-1] = (proof[0], proof[1] | {"version": "previous"})
    elif fault in ("later_change", "changed_back"):
        events.append((change[0], change[1] | {"from_version": proof[1]["version"], "to_version": "previous"}))
        if fault == "changed_back":
            events.append(change)
    elif fault in ("newer_fail", "newer_pass"):
        events.append(("recommission_fail", proof[1] | {"failed": 1, "clean": 39}))
        if fault == "newer_pass":
            events.append((proof[0], proof[1] | {"run_sha256": "9"*64}))
    elif fault == "off":
        case[0]["ready"]["body"].update(ranking_mode="off", ranking_setting="off")
    elif fault == "incomplete_pass":
        events[-1] = (proof[0], proof[1] | {"generated": 39, "clean": 39})
    elif fault == "faulty_pass":
        events[-1] = (proof[0], proof[1] | {"failed": 1, "clean": 39})
    elif fault == "removed":
        former = deepcopy(inputs[-1][1]["model"])
        former.update(adapter_id="removed", model_version="previous")
        events += [("model_seen", {"model": former}), (change[0], change[1] | {"adapter_id": "removed"})]
    log = _history(events)
    model, capped, problems = _logged(monkeypatch, capsys, case, path, log)
    if fault in ("removed", "newer_pass"):
        assert capped == 0 and problems == ["refused: DI-409"]
        assert model["run_sha256"] == ("9"*64 if fault == "newer_pass" else "4"*64)
    elif fault in ("incomplete_pass", "faulty_pass"):
        field = "skipped" if fault == "incomplete_pass" else "failed"
        assert model[field] == 1 and f"refused: recommission: failed: models.{field}" in problems
    else:
        assert model["generated"] == checks.MISSING
        if fault == "later_change":
            assert capped == checks.MISSING
        elif fault == "off":
            assert capped == {"not_measured": "ranking_off"}
        else:
            assert capped == (0 if fault == "newer_fail" else 1)


@pytest.mark.parametrize("raw", [b"[]", b'{"private-marker":0,"private-marker":1}', b'{"i":NaN}', b"\xff"])
def test_invalid_packets_return_one_fixed_error(monkeypatch, capsys, tmp_path, raw):
    _, scope = evidence._pair("internal")
    code, result = _command(monkeypatch, capsys, _args(scope, tmp_path), raw)
    assert code == 5 and result["recommission"] is None and result["problems"]


def test_stream_and_argument_failures_never_authorize_or_leak(monkeypatch, capsys, tmp_path):
    from scripts import recommission_check as cli

    class Broken:
        def write(self, _):
            raise BrokenPipeError

    _, scope = evidence._pair("internal")
    args = _args(scope, tmp_path)
    for key in ("--service", "--records-tree", "--environment", "--candidate-commit", "--repository"):
        altered = args.copy()
        altered[altered.index(key) + 1] = "private-marker"
        assert _command(monkeypatch, capsys, altered)[0] == 2
    with monkeypatch.context() as patch:
        patch.setattr(cli.results, "PACKET_LIMIT", 32)
        assert _command(monkeypatch, capsys, args, b'{"private-marker":1}'+b" "*13)[0] == 5
    for out in (Broken(), None):
        with monkeypatch.context() as patch:
            patch.setattr(sys, "stdout", out)
            assert cli.main(PLAN) == 5


def test_report_ignores_supplied_claims_and_cannot_convert_an_absent_step_to_a_pass(monkeypatch, capsys, tmp_path):
    data, scope, options, args, _, _ = _setup(monkeypatch, tmp_path)
    data.pop("recommission")
    assert _submit(monkeypatch, capsys, data, scope, options, args)[0] == 0
    data["main_ci"]["candidate_run"]["conclusion"] = "failure"
    code, result, _ = _submit(monkeypatch, capsys, data, scope, options, args)
    assert code == 1 and all(result["recommission"]["steps"][row] == checks.MISSING for row in checks.ROWS)
    assert all(any("steps." + row in message for message in result["problems"]) for row in checks.ROWS)


def test_no_change_round_trip_needs_neither_file_nor_previous_report(tmp_path, monkeypatch, capsys):
    data, scope = evidence._pair("internal")
    options = dict(files=evidence._files())
    monkeypatch.setattr(ladder, "recommission_files", lambda *args: (options["files"], None))
    expected = data.pop("recommission")
    code, value, decision = _submit(monkeypatch, capsys, data, scope, options, _args(scope, tmp_path))
    assert code == 0 and decision.decision == "admitted"
    assert value["recommission"] == expected | {"checked_utc": scope["now"].strftime("%Y-%m-%dT%H:%M:%SZ")}


def test_unusable_ranking_inputs_never_conceal_an_unmet_model_or_gate(tmp_path, monkeypatch, capsys):
    case, path, inputs, change, proof = _log_case(tmp_path, monkeypatch)
    report = _history([*inputs, change, (proof[0], proof[1] | {"clean": 0})])
    model, _, _ = _logged(monkeypatch, capsys, case, path, report)
    assert model["generated"] == checks.MISSING
    case[0]["ready"]["body"]["model_gateway"] = "on"
    model, count, problems = _logged(monkeypatch, capsys, case, path, _history([*inputs, change, proof]))
    assert model["generated"] == 40 and count == 0
    assert "refused: recommission: no_verdict: steps.pin_behind_flag" in problems


def test_a_later_result_for_another_version_is_not_this_versions_latest_verdict(tmp_path, monkeypatch, capsys):
    case, path, inputs, change, proof = _log_case(tmp_path, monkeypatch)
    unrelated = ("recommission_fail", proof[1] | dict(version="previous", failed=1, clean=39))
    model, count, problems = _logged(monkeypatch, capsys, case, path, _history([*inputs, change, proof, unrelated]))
    assert count == 0 and problems == ["refused: DI-409"] and model["generated"] == 40


def test_standalone_plan_and_report_accept_a_real_utf8_pipe(tmp_path):
    from test_phase12_rollback_plan import _pipe

    proc = _pipe(tmp_path, "recommission_check.py", PLAN, b"")
    assert proc.returncode == 0 and not proc.stderr and not json.loads(proc.stdout)["promotion_authorized"]
    _, scope = evidence._pair("internal")
    packet = b"\xef\xbb\xbf" + json.dumps({"recommission": "private-marker \u03bc"}, ensure_ascii=False).encode()
    proc = _pipe(tmp_path, "recommission_check.py", _args(scope, tmp_path), packet)
    assert proc.returncode == 1 and not proc.stderr and b"private-marker" not in proc.stdout
    assert json.loads(proc.stdout)["recommission"] is None


def test_offline_check_has_no_cloud_word_or_process_import_even_transitively():
    import test_cloud_write_gate as guard

    path = ROOT / "scripts/recommission_check.py"
    source = path.read_text(encoding="utf-8")
    assert not any(name in source for name in ("gcloud", "gsutil", "importlib", "from scripts.", "import scripts."))
    assert not guard.imported_process_uses(path.name, source, path=path)
    assert guard.imported_process_uses(path.name, source + "\nimport run_golden_set\n", path=path)


def _observe_change(factory, old, candidate):
    from decimal import Decimal
    from sqlalchemy import select
    from app.db_models import V3Draw
    from app.services.ranking.selection import ensure_models, live_rating
    from app.services.ranking.state import params_of
    from app.services.v3.scan import open_windows, run_scan
    from ranking_fakes import FIXED_NOW, commission_candidate, commission_static, ranking_settings, scan, stored_state
    from v3_fakes import append_all, synthetic_deliveries

    settings = ranking_settings(_env_file=None)
    commission_static(factory, settings=settings, package=old)
    commission_candidate(factory, checks.DELTA, settings=settings, package=old, clean=200)
    before = stored_state(factory)["models"][checks.DELTA]["prior"]
    scan(factory, settings=settings, package=candidate)
    changed = stored_state(factory)
    current = changed["models"][checks.DELTA]
    assert current["capped"]
    for factor in ("alpha", "beta"):
        assert Decimal(current["prior"][factor]) == Decimal(before[factor]) * Decimal("0.3")
    context = "unscoped|explanation|2"
    params = params_of(changed)
    ensure_models(changed, params, context)
    assert live_rating(changed, params, context, checks.DELTA) == "C"
    with factory() as db:
        assert any(remaining > 0 for _, remaining in open_windows(db))
    append_all(factory, synthetic_deliveries(1))
    run_scan(settings=settings, package=candidate, session_factory=factory, now=FIXED_NOW)
    with factory() as db:
        draw = db.execute(select(V3Draw)).scalars().one()
        assert (draw.rate_numerator, draw.rate_denominator, draw.x5_active) == (1, 5, True)


def _fifty(monkeypatch, path, run):
    """Extend only the in-memory fixture. No extra real queries or shipped golden items exist."""
    for index in range(40, 50):
        run["outcomes"].append(dict(run["outcomes"][0], id=f"synthetic-{index}"))
    run["pins"]["golden_set"]["items"] = 50
    monkeypatch.setattr(ladder, "_committed_golden", lambda: deepcopy(run))
    path.write_text(json.dumps(run), encoding="utf-8")


def test_ac_12_4_a_simulated_model_version_change_blocks_promotion_of_every_stage_until_the_recommission_passes(
        tmp_path, monkeypatch, capsys):
    from app.services.ranking.replay import load_log
    from app.services.ranking.scan import append_inputs
    from ranking_fakes import FIXED_NOW, ranking_settings
    from v2_fakes import fresh_gateway
    from v3_fakes import fresh_v3_sessions
    import test_phase12_ladder_plan as plans

    candidate = checks._size(evidence._package(), 50)
    old = checks._release(candidate, "internal")[2]["package_for_major"](10)
    version = gate.identities(candidate, "development")[checks.DELTA].version
    with fresh_v3_sessions() as (factory, _):
        _observe_change(factory, old, candidate)
        with factory() as db:
            capped = load_log(db)
            payload = dict(adapter_id=checks.DELTA, version=version, clean=50, failed=0,
                           generated=50, run_sha256="6"*64)
            append_inputs(db, [("recommission_pass", payload)], package=candidate, now=FIXED_NOW,
                          settings=ranking_settings(_env_file=None), gateway=fresh_gateway())
            db.commit()
        with factory() as db:
            clear = load_log(db)

    for stage in checks.STAGES:
        with monkeypatch.context() as patch:
            data, scope, _, args, path, run = _setup(patch, tmp_path, stage, model=True, package=candidate)
            _fifty(patch, path, run)
            ranking = tmp_path / "log.json"
            args += ["--ranking-log", str(ranking)]
            patch.setattr(ladder, "_rollback_observation", lambda _: ("corpus-"+"e"*16, False))
            for expected, (events, state) in ((1, capped), (0, clear)):
                log = dict(report="qcai-ranking-log", format_version=1, environment="development",
                           exported_utc=scope["now"].strftime("%Y-%m-%dT%H:%M:%SZ"), events=events, stored_state=state)
                ranking.write_text(json.dumps(log), encoding="utf-8")
                code, value = _command(patch, capsys, args, data, now=scope["now"])
                report = data["recommission"] = value["recommission"]
                assert report["capped_models"] == expected and code == expected, value["problems"]
                if not expected:
                    complete = report["models"][0]
                    assert complete["generated"] == 50 and complete["run_sha256"] == "6"*64
                rc, verdict = plans._command(patch, capsys, plans._args(scope, stage), data,
                                             now=scope["now"], manifest=True)
                assert rc == expected, verdict["problems"]
                if expected:
                    assert "refused: recommission: failed: capped_models" in verdict["problems"]
                    assert not verdict["plan"] and not verdict["record"]
                else:
                    assert verdict["decision"] == "admitted"
                    report["capped_models"] = 1
                    rc, denied = plans._command(patch, capsys, plans._args(scope, stage), data,
                                                now=scope["now"], manifest=True)
                    assert rc == 1 and "refused: recommission: failed: capped_models" in denied["problems"]


@pytest.mark.parametrize("change", ["package", "model", "corpus", "gate"])
def test_decide_and_rollback_never_read_or_require_external_recommission_evidence(
        tmp_path, monkeypatch, capsys, change):
    from app.services.rollout import admission, results
    from test_phase12_rollback_freeze import _pin
    from test_phase12_rollback_plan import _bound_api, _plan_args, _expected_command
    import test_phase12_rollback_decision as cases

    data, scope, manifest = _bound_api(tmp_path)
    current = evidence._package()
    previous = replace(current, package_version="10.0.0", sha256="7"*64)
    if change == "model":
        previous = checks._member(previous, model_version="previous")
    monkeypatch.setattr(ladder, "_package", {10: previous, evidence.MAJOR: current}.get)
    for name, text in data["record_files"].items():
        record = json.loads(text)
        for service in record["services"]:
            if "stage" not in service:
                continue
            for target in (service, *[service["stage"][side] for side in ("candidate", "incumbent")]):
                ready = target.get("ready", {})
                if ready.get("revision") == evidence.OLD[0] and change in ("package", "model"):
                    ready.update(config_package_sha256=previous.sha256, config_package_version=previous.package_version)
                if ready.get("revision") == evidence.NEW[0] and change == "corpus":
                    ready.update(corpus_version="corpus-"+"2"*16)
        data["record_files"][name] = json.dumps(record)
    scope["records_tree"] = _pin(data["record_files"])
    if change == "corpus":
        data["ready"]["body"]["corpus_version"] = "corpus-"+"2"*16
    if change == "gate":
        data["ready"]["body"].update(retrieval_gate="p1-floor", threshold_version="replacement")

    def forbidden(*args, **kwargs):
        pytest.fail("the path back consulted a forward gate")

    for module, name in ((gate, "bind"), (admission, "measure_pair"), (results, "read_recommission"),
                         (ladder, "recommission_files"), (ladder, "_committed_golden")):
        monkeypatch.setattr(module, name, forbidden)
    monkeypatch.setattr(ladder, "_now", lambda: scope["now"])
    monkeypatch.setattr(ladder, "_index", lambda: cases.INDEX)
    monkeypatch.setattr(ladder, "_question_set", lambda: cases.QUESTIONS)
    monkeypatch.chdir(tmp_path)

    def decide(packet, operator):
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(packet)))
        rc = ladder.main(_plan_args(scope, manifest) + (["--operator-rollback"] if operator else []))
        raw = capsys.readouterr()
        assert not raw.err
        return rc, raw.out.encode()

    before = [decide(data, flag) for flag in (False, True)]
    (tmp_path / "recommission.json").write_text('{"bad":"private-marker"}', encoding="utf-8")
    assert [decide(data, flag) for flag in (False, True)] == before
    code, rendering = before[1]
    result = json.loads(rendering)
    assert code == 3 and result["plan"] == [_expected_command(cases.API, evidence.OLD[0])]
    code, extra = decide(data | dict(recommission={"bad": "private-marker"}), False)
    assert code == 1 and "refused: packet: unexpected field" in json.loads(extra)["problems"]


def test_five_thousand_seeded_reports_agree_with_the_admission_reader(monkeypatch, tmp_path):
    """Vary evidence before the builder runs. Only replace file reads and the fixed synthetic package lookup."""
    import random
    from scripts import recommission_check as cli

    rng = random.Random(125016)
    candidate = checks._size(evidence._package(), 50)
    monkeypatch.setattr(evidence, "_package", lambda: candidate)
    data, scope, options, argv, path, run = _setup(monkeypatch, tmp_path, model=True, package=candidate)
    _fifty(monkeypatch, path, run)
    cli_args = cli._arguments(argv + ["--ranking-log", str(tmp_path/"log.json"),
                                     "--refresh-record", str(tmp_path/"refresh.json")])
    old = options["package_for_major"](10)
    changed = old
    unchanged = replace(candidate, package_version=old.package_version, sha256=old.sha256)
    inputs = _inputs(old)
    version = gate.identities(candidate, "development")[checks.DELTA].version
    change = ("model_change", dict(adapter_id=checks.DELTA, from_version="previous",
                                   to_version=version, source="registry"))
    passed = ("recommission_pass", dict(adapter_id=checks.DELTA, version=version, generated=50,
                                       clean=50, failed=0, run_sha256="3"*64))
    logs = [_history([*inputs, change, passed]), _history([*inputs, change]),
            _history([*inputs, change, passed, ("recommission_fail", passed[1])]), None]
    base_files = options["files"]
    changed_files = replace(base_files, candidate=(base_files.candidate[0], "7"*64))
    refresh = {"report": "qcai-corpus-refresh", "format_version": 1, "environment": "development",
               "from": dict(zip(("corpus_version", "manifest_sha256"), changed_files.incumbent)),
               "to": dict(zip(("corpus_version", "manifest_sha256"), changed_files.candidate)),
               "state": "valid", "problems": []}
    runs = [run, run | {"commit": "5"*40}, run | {"inputs": {}}, None]
    bad_ci = deepcopy(data["main_ci"])
    bad_ci["candidate_run"]["conclusion"] = "failure"
    valid_ci = data["main_ci"]
    packages = {evidence.MAJOR: candidate, 10: old}
    monkeypatch.setattr(ladder, "_package", packages.get)
    monkeypatch.setattr(ladder, "_read_packet", lambda: data)
    supplied = {}
    monkeypatch.setattr(cli, "_input", lambda name, package: supplied.get(name))
    totals = {0: 0, 1: 0}
    for _ in range(5000):
        packages[10] = rng.choice([changed, unchanged])
        options["files"] = rng.choice([changed_files, base_files])
        ready = data["ready"]["body"]
        ranking = rng.choice(["shadow", "shadow", "off", "on"])
        ready.update(ranking_mode=ranking, ranking_setting=ranking, model_gateway=rng.choice(["off", "shadow", "on"]),
                     retrieval_gate=rng.choice(["bm25f-v1", "bm25f-v1", "p1-floor"]),
                     threshold_version=rng.choice(["next", evidence.BINDING[-1]]))
        data["health"]["body"]["claude_tutor"] = rng.choice(["off", "grounded"])
        data["main_ci"] = rng.choice([valid_ci, valid_ci, bad_ci])
        supplied[cli_args.golden_run] = rng.choice(runs)
        supplied[cli_args.ranking_log] = rng.choice(logs)
        supplied[cli_args.refresh_record] = rng.choice([refresh, None])
        code, value = cli._report(cli_args, scope["now"])
        totals[code] += 1
        assert value["recommission"] is not None
        submitted = data | {"recommission": json.loads(json.dumps(value["recommission"]))}
        answer = evidence._admit(submitted, scope, files=options["files"], package_for_major=packages.get)
        assert ("recommission" in answer.failed_conditions) == bool(code)
        refusals = [p for p in answer.problems if p.startswith("refused: recommission:")]
        assert all(p in value["problems"] for p in refusals)
        assert (gate.TUTOR_WARNING in value["warnings"]) == (gate.TUTOR_WARNING in answer.warnings)
    assert sum(totals.values()) == 5000 and min(totals.values()) > 10


def test_plan_d5_recommission_check_names_every_section_15_row_and_reruns_the_repository_rows(monkeypatch, capsys):
    import ast
    import re

    spec = (ROOT / "docs/architecture/phase12-implementation-spec.md").read_text(encoding="utf-8")
    section = spec.split("\n## 1. ", 1)[1].split("\n## 2. ", 1)[0]
    quote = re.findall(r"^\| ([A-Z]+-\d+) \| ([A-Z/]+(?:; H2b RC)?) \| (.+?) \| (\d+(?:,\d+)?) \|$",
                       section, re.MULTILINE)
    ids = [row[0] for row in quote]
    assert len(ids) == len(set(ids)) == 19
    assert tuple(ids) == gate.SECTION_15
    assert all(len(threshold) >= 24 for _, _, threshold, _ in quote)
    code, plan = _command(monkeypatch, capsys, PLAN)
    rows = plan["section_15"]
    assert code == 0 and len(rows) == 20
    assert [row["row"] for row in rows] == [name for key in ids for name in ([key]*2 if key == "HR-3" else [key])]
    assert {row["form"] for row in rows if row["row"] == "HR-3"} == {"study", "deployment"}
    assert [row["row"] for row in rows if row.get("form") == "deployment"] == ["F-3", "HR-3"]
    assert set(gate.ROW_FILES) == set(gate.ROW_TESTS) == set(checks.ROWS)
    workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    job = workflow.split("\n  api-and-evaluation:", 1)[1].split("\n  api-image-boundary-scan:", 1)[0]
    assert 'python -m pytest -q -rs -m "not release_artifacts" apps/api/tests evaluation/tests' in job
    for row in rows:
        name = row["row"]
        if name not in checks.ROWS:
            assert row["entry"] == "deferred" and row["by"] == ["DI-409"]
            continue
        assert row["entry"] == "re-run"
        steps = set(gate.ROW_TESTS[name])
        assert len(steps) == {"F-1": 1, "F-2": 4, "V-1": 2, "V-3": 1}[name]
        instructions = set(steps)
        for file in gate.ROW_FILES[name]:
            path = ROOT / file
            assert path.is_file()
            if file.startswith("scripts/"):
                command = "python " + file + " --check"
                assert command in job
                instructions.add("golden_run.citations_resolved" if name == "V-1" else command)
            else:
                assert file.startswith("apps/api/tests/")
                tests = {node.name for node in ast.parse(path.read_text(encoding="utf-8")).body
                         if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
                assert steps <= tests
                if name == "F-2":
                    assert steps == {test for test in tests if test.startswith("test_ac_3_1_")}
        assert set(row["by"]) == instructions


def test_operator_instructions_distinguish_fixture_checks_from_blocked_live_evidence():
    spec = (ROOT / "docs/architecture/phase12-implementation-spec.md").read_text(encoding="utf-8")
    book = (ROOT / "infra/cloudrun/deployment.md").read_text(encoding="utf-8")
    for text in (spec, book):
        section = text.split("### Re-commissioning check (W12-10, W12-11)", 1)[1].split("\n##", 1)[0]
        for name in ("recommission_check.py", "--plan", "--report", "--golden-run", "--refresh-record",
                     "--ranking-log", "qcai-ranking-log", "--incumbent-manifest", "DI-409", "DI-410", "DI-419",
                     "DI-428", "24 hours", "bm25f-v1", "p1-floor", "D-29", "promotion_authorized", "ranking_off"):
            assert name in section
        assert "recommission gate missing" not in text and "Only unchanged evidence qualifies" not in text
    assert "candidate's worker last" in book
    assert "scripts/export_ranking_log.py --environment" in section and "--output" in section
    assert "copies stored text verbatim" in section


@pytest.mark.parametrize("history", ["different-id", "same-id", "new-version", "different-id-first", "same-id-first"])
def test_a_reintroduced_adapter_cannot_reuse_another_models_pass(tmp_path, monkeypatch, capsys, history):
    package = checks._size(checks._member(evidence._package(), model_id="replacement"), 50)
    data, scope, options, args, path, run = _setup(monkeypatch, tmp_path, model=True, package=package)
    _fifty(monkeypatch, path, run)
    old = checks._member(options["package_for_major"](10), remove=True)
    options["package_for_major"] = {10: old, evidence.MAJOR: package}.get
    monkeypatch.setattr(ladder, "_package", options["package_for_major"])
    generator = gate.identities(package, "development")[checks.DELTA]
    other = checks._member(package, model_id="previous-model")
    initial = package if history.startswith("same-id") else other
    if history == "new-version":
        initial = checks._member(initial, model_version="previous")
    events = _inputs(initial)
    if history.endswith("-first"):  # Replay keeps the first sighting, so a repeated one must not rename the model.
        events += _inputs(other if initial is package else package)
    if history == "new-version":
        events.append(("model_change", dict(adapter_id=checks.DELTA, from_version="previous",
                                            to_version=generator.version, source="registry")))
    events.append(("recommission_pass", dict(adapter_id=checks.DELTA, version=generator.version, generated=50,
                                             clean=50, failed=0, run_sha256="9"*64)))
    log = tmp_path / "history.json"
    log.write_text(json.dumps(_history(events)), encoding="utf-8")
    rc, result, answer = _submit(monkeypatch, capsys, data, scope, options, args + ["--ranking-log", str(log)])
    model, = result["recommission"]["models"]
    assert model["adapter_id"] == checks.DELTA and model["from_version"] == "none"
    if history.startswith("different-id"):
        assert rc == 1 and answer.decision == "refused"
        assert result["problems"] == ["refused: recommission: no_verdict: models.recommission_pass_sha256"]
        assert all(model[name] == checks.MISSING for name in ("generated", "failed", "skipped", "run_sha256",
                                                              "recommission_pass_sha256"))
    else:
        assert rc == 0 and answer.decision == "admitted" and model["generated"] == 50


def test_ambiguous_registry_refuses_planning_reporting_and_admission(tmp_path, monkeypatch, capsys):
    data, scope, options, args, _, _ = _setup(monkeypatch, tmp_path)
    masked = checks._member(options["package_for_major"](evidence.MAJOR), "fake-beta-v1", adapter_id=checks.STATIC)
    lookup = {10: options["package_for_major"](10), evidence.MAJOR: masked}.get
    monkeypatch.setattr(ladder, "_package", lookup)
    problem = "refused: recommission: missing: models"
    rc, plan = _command(monkeypatch, capsys, PLAN)
    assert rc == 1 and problem in plan["blocked"]
    rc, result = _command(monkeypatch, capsys, args, data, now=scope["now"])
    assert rc == 1 and result["recommission"] is None and problem in result["problems"]
    control = checks._release(evidence._package(), "internal", model=False)[0]["recommission"]
    answer = evidence._admit(data | {"recommission": control}, scope, files=options["files"], package_for_major=lookup)
    assert answer.decision == "refused" and problem in answer.problems


def _manifest_pair(tmp_path, monkeypatch, *, checkout="checkout", licence_edit=False):
    from app.core.withdrawals import EMPTY_FILE_TEXT
    from test_rollback_by_digest import MANIFESTS
    from test_phase12_rollback_freeze import _pin

    data, scope = evidence._pair("canary")
    source, candidate = deepcopy(MANIFESTS[1]), deepcopy(MANIFESTS[1])
    if licence_edit:
        source["items"][0]["license"] = "synthetic earlier licence"
    version = source["corpus_version"]
    for name in ("ready", "incumbent_ready"):
        data[name]["body"]["corpus_version"] = version
    data["record_files"] = {name: raw.replace("corpus-"+"e"*16, version) for name, raw in data["record_files"].items()}
    scope["records_tree"] = _pin(data["record_files"])
    root = tmp_path / checkout
    manifest = root / "corpus/public/manifest.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps(candidate, indent=2), encoding="utf-8")
    old = tmp_path / "public.json"
    old.write_text(json.dumps(source, separators=(",", ":")), encoding="utf-8")
    register = tmp_path / "withdrawals.json"
    register.write_text(EMPTY_FILE_TEXT, encoding="utf-8")
    rows, golden = ladder._row_hashes(), ladder._committed_golden()
    monkeypatch.setattr(ladder, "ROOT", root)
    monkeypatch.setattr(ladder, "CANDIDATE_MANIFEST", manifest)
    monkeypatch.setattr(ladder, "_row_hashes", lambda: rows)
    monkeypatch.setattr(ladder, "_committed_golden", lambda: golden)
    monkeypatch.setattr(ladder.rollback_by_digest, "DEFAULT_WITHDRAWALS", register)
    return data, scope, old, register, (version, checks.canonical_sha256(source)), (version, checks.canonical_sha256(candidate))


@pytest.mark.parametrize("checkout", ["private", "evaluation", "lqs", "ordinary"])
@pytest.mark.parametrize("changed", [False, True])
def test_the_two_commands_bind_their_own_side_even_for_a_licence_only_edit(
        tmp_path, monkeypatch, capsys, checkout, changed):
    import test_phase12_ladder_plan as plans

    data, scope, old, _, incumbent, candidate = _manifest_pair(
        tmp_path, monkeypatch, checkout=checkout, licence_edit=changed)
    bind, observed = gate.bind, []

    def measure(**kwargs):
        files = kwargs["files"]
        observed.append((files.incumbent, files.candidate))
        return bind(**kwargs)

    monkeypatch.setattr(gate, "bind", measure)
    args = _args(scope, tmp_path)
    assert old.read_bytes() != ladder.CANDIDATE_MANIFEST.read_bytes()
    if changed:
        run = deepcopy(ladder._committed_golden())
        run["commit"] = scope["candidate"][1]
        golden, refresh = tmp_path / "fresh.json", tmp_path / "refresh.json"
        golden.write_text(json.dumps(run), encoding="utf-8")
        record = {"report": "qcai-corpus-refresh", "format_version": 1, "environment": "development",
                  "state": "valid", "problems": [],
                  "from": dict(zip(("corpus_version", "manifest_sha256"), incumbent)),
                  "to": dict(zip(("corpus_version", "manifest_sha256"), candidate))}
        refresh.write_text(json.dumps(record), encoding="utf-8")
        args += ["--golden-run", str(golden), "--refresh-record", str(refresh)]
    rc, result = _command(monkeypatch, capsys, args, data, now=scope["now"])
    assert rc == 0, result["problems"]
    report = data["recommission"] = result["recommission"]
    expected = checks.canonical_sha256(record) if changed else checks.UNCHANGED
    assert report["steps"]["corpus_release"] == expected
    rc, admitted = plans._command(monkeypatch, capsys, plans._args(scope, "canary", old), data, manifest=old)
    assert rc == 0, admitted["problems"]
    assert observed == [(incumbent, candidate)] * 2
    if changed:
        report["steps"]["corpus_release"] = checks.UNCHANGED
        rc, refused = plans._command(monkeypatch, capsys, plans._args(scope, "canary", old), data, manifest=old)
        assert rc == 1 and "refused: recommission: no_verdict: steps.corpus_release" in refused["problems"]


@pytest.mark.parametrize("fault", ["outside", "symlink", "missing"])
def test_checkout_manifest_must_be_regular_and_inside_root(tmp_path, monkeypatch, fault):
    data, _, old, _, incumbent, _ = _manifest_pair(tmp_path, monkeypatch)
    path = ladder.CANDIDATE_MANIFEST
    if fault == "outside":
        monkeypatch.setattr(ladder, "CANDIDATE_MANIFEST", old)
    elif fault == "symlink":
        original = Path.is_symlink
        monkeypatch.setattr(Path, "is_symlink", lambda p: p == path or original(p))
    else:
        monkeypatch.setattr(ladder, "CANDIDATE_MANIFEST", path.with_name("absent.json"))
    files, _ = ladder.recommission_files(old, evidence._package(), None)
    assert files.incumbent == incumbent and files.candidate is None


@pytest.mark.parametrize("status", ["clear", "withdrawn", "missing"])
def test_admitting_a_split_checks_the_actual_withdrawal_list(tmp_path, monkeypatch, capsys, status):
    import test_phase12_ladder_plan as plans
    from test_rollback_by_digest import APPROVED, _withdrawals

    data, scope, old, register, _, _ = _manifest_pair(tmp_path, monkeypatch)
    if status == "withdrawn":
        register.write_text(json.dumps(_withdrawals({"item_id": APPROVED["id"]})), encoding="utf-8")
    if status == "missing":
        monkeypatch.setattr(ladder.rollback_by_digest, "DEFAULT_WITHDRAWALS", tmp_path/"missing.json")
    report = data["recommission"]
    for name in ("candidate", "incumbent"):
        report[name]["corpus_version"] = data["ready"]["body"]["corpus_version"]
    code, result = plans._command(monkeypatch, capsys, plans._args(scope, "canary", old), data, manifest=old)
    if status == "clear":
        assert code == 0 and result["plan"], result["problems"]
    else:
        reason = ("refused: the incumbent's manifest approves a withdrawn item" if status == "withdrawn"
                  else "refused: the incumbent's manifest not established")
        assert code == 1 and reason in result["problems"] and not result["plan"]


@pytest.mark.parametrize("part", ["golden_run", "refresh_record", "ranking_log"])
@pytest.mark.parametrize("kind", [
    "parent", "secret", "licensed", "evaluation/fixtures/seeded_faults_v1.json", "lqs/manifest.jsonl",
    "docs/evaluation/phase10/synthetic_run_record_v1.json", "corpus/private/private-marker.json", "resolved",
])
def test_evidence_paths_are_refused_by_part_before_any_read(tmp_path, monkeypatch, capsys, part, kind):
    data, scope, options, args, _, _ = _setup(monkeypatch, tmp_path, model=part == "ranking_log")
    if part == "refresh_record":
        proof = options["files"]
        options["files"] = replace(proof, candidate=(proof.candidate[0], "8"*64))
    if part == "golden_run":
        args = args[:-2]
    path = {"parent": tmp_path/"sub"/".."/"private-marker.json",
            "secret": tmp_path/".env.private-marker", "licensed": tmp_path/"private-marker.pdf",
            "resolved": tmp_path/"alias.json"}.get(kind, ROOT / kind)
    if kind == "resolved":
        resolve = Path.resolve
        monkeypatch.setattr(Path, "resolve", lambda p, *a, **kw: ROOT/"evaluation"/"alias.json"
                            if p == path else resolve(p, *a, **kw))
    # No file is created. Pretend the synthetic name is a regular file to detect a dropped guard.
    regular, opened = ladder._regular, Path.open

    def block_read(p, *a, **kw):
        if p == path or p == path.resolve():
            pytest.fail("attempted to open a refused path")
        return opened(p, *a, **kw)

    monkeypatch.setattr(ladder, "_regular", lambda p: p == path or regular(p))
    monkeypatch.setattr(Path, "open", block_read)
    rc, response = _command(monkeypatch, capsys, args + ["--"+part.replace("_", "-"), str(path)], data, now=scope["now"])
    assert rc == 1 and part + ": path refused" in response["problems"]


@pytest.mark.parametrize("fault", ["unmet", "pass", "zero", "one", "created_at", "no_commit"])
def test_a_broken_golden_record_cannot_bypass_input_drift(tmp_path, monkeypatch, capsys, fault):
    data, scope, options, args, path, run = _setup(monkeypatch, tmp_path)
    if fault == "unmet":
        run.update(result="unmet", problems=["private-marker"])
        run["inputs"]["sha256"] = "7"*64
    elif fault == "pass":
        run["citation_resolution"]["resolved"] -= 1
    elif fault in ("zero", "one"):
        run.update(result="unmet", problems=["private-marker"])
        run["outcomes"][0]["met"] = int(fault == "one")
        run["outcomes"][1]["met"] = False
    elif fault == "created_at":
        run["created_at"] = "private-marker"
    else:
        monkeypatch.setattr(ladder, "_committed_golden", lambda: None)
    if fault == "pass":
        # Isolate the consistency check even if the checked-in comparison has the same bad counts.
        monkeypatch.setattr(ladder, "_committed_golden", lambda: deepcopy(run))
    path.write_text(json.dumps(run), encoding="utf-8")
    code, value, _ = _submit(monkeypatch, capsys, data, scope, options, args)
    assert code == 1 and value["recommission"]["golden_run"] == checks.MISSING
    assert "refused: recommission: no_verdict: golden_run" in value["problems"]


def test_gateway_absent_from_readiness_cannot_prove_a_safe_pin(tmp_path, monkeypatch, capsys):
    case, path, inputs, change, proof = _log_case(tmp_path, monkeypatch)
    del case[0]["ready"]["body"]["model_gateway"]
    _, _, problems = _logged(monkeypatch, capsys, case, path, _history([*inputs, change, proof]))
    assert "refused: recommission: no_verdict: steps.pin_behind_flag" in problems


def test_plan_blocks_a_verifier_even_with_the_full_target(monkeypatch, capsys):
    old = checks._size(evidence._package(), 50)
    new = checks._member(old, "fake-beta-v1", model_version="verify-next")
    monkeypatch.setattr(ladder, "_package", {10: replace(old, package_version="10.0.0", sha256="8"*64), evidence.MAJOR: new}.get)
    code, plan = _command(monkeypatch, capsys, PLAN)
    assert code == 1 and plan["blocked"] == ["refused: recommission: no_verdict: models.recommission_pass_sha256"]
    assert plan["models"][0]["adapter_id"] == "fake-beta-v1"
    assert "workers.ranking" not in json.dumps(plan)
    assert plan["models"][0]["how"] == "no attributable ranking pass possible for this identity"


def test_both_active_caps_are_counted(tmp_path, monkeypatch, capsys):
    case, path, inputs, change, _ = _log_case(tmp_path, monkeypatch)
    version = gate.identities(case[2]["package_for_major"](evidence.MAJOR), "development")[checks.STATIC].version
    for kind, payload in inputs:
        if kind == "model_seen" and payload["model"]["adapter_id"] == checks.STATIC:
            payload["model"]["model_version"] = "old-static"
    second = ("model_change", dict(adapter_id=checks.STATIC, from_version="old-static",
                                   to_version=version, source="package"))
    _, capped, problems = _logged(monkeypatch, capsys, case, path, _history([*inputs, change, second]))
    assert capped == 2 and "refused: recommission: failed: capped_models" in problems


def test_a_short_set_still_blocks_a_null_report(tmp_path, monkeypatch, capsys):
    data, scope, _, args, _, _ = _setup(monkeypatch, tmp_path, model=True)
    del data["ready"]["body"]["ranking_mode"]
    code, value = _command(monkeypatch, capsys, args, data, now=scope["now"])
    assert code == 1 and value["recommission"] is None and "refused: DI-409" in value["problems"]


def test_plan_rejects_unknown_gates_and_warns_even_for_unchanged_ranking(monkeypatch, capsys):
    unknown = [*PLAN[:-1], "private-marker"]
    assert _command(monkeypatch, capsys, unknown)[0] == 2
    args = PLAN.copy()
    args[4] = str(evidence.MAJOR)
    code, value = _command(monkeypatch, capsys, args)
    assert code == 0 and not value["changes"]
    assert "warning: enabled ranking requires --ranking-log for every pair to measure capped_models" in value["warnings"]


def test_recommission_runbook_and_spec_state_the_evidence_limits():
    spec = (ROOT / "docs/architecture/phase12-implementation-spec.md").read_text(encoding="utf-8")
    book = (ROOT / "infra/cloudrun/deployment.md").read_text(encoding="utf-8")
    section = book.split("### Re-commissioning check (W12-10, W12-11)", 1)[1].split("\n##", 1)[0]
    assert "Run in Git Bash" in section and section.count("```bash\n") == 2 and "< packet.json" in section
    for term in ("--from-manifest", "--to-manifest", "`..`", "secret-like", "licensed", "path refused",
                 "every pair", "Phase 9", "Operations"):
        assert term in section
    assert "a new `model_id` needs a version text that this adapter never had" in spec
    rule = spec.split("**PD-262 at admission.**", 1)[1].split("\n## 5.", 1)[0]
    assert "golden run alone" not in rule
    for term in ("F-1", "F-2", "V-1", "V-3", "`generate`", "`from_version`", "`model_seen`", "`model_change`"):
        assert term in rule


def test_research_path_checks_both_spellings_but_accepts_external_private_evidence(tmp_path, monkeypatch):
    from scripts import recommission_check as cli

    package = evidence._package()
    outside = tmp_path / "private" / "log.json"
    outside.parent.mkdir()
    outside.write_bytes(b'{"ok":true}')
    assert cli._input(outside, package) == {"ok": True}
    assert cli._input(ROOT/"docs/evaluation/phase7/golden_run_v1.json", package)
    given = ROOT / "evaluation".upper() / "alias.json"
    resolve = Path.resolve
    monkeypatch.setattr(Path, "resolve", lambda p, *a, **kw: outside if p == given else resolve(p, *a, **kw))
    with pytest.raises(cli._PathRefused):
        cli._input(given, package)


@pytest.mark.skipif(os.name != "nt", reason="Windows extended-length names")
def test_windows_extended_checkout_names_are_still_research_paths(monkeypatch):
    extended = "\\\\?\\" + str(ROOT)
    assert ladder.research_path(Path(extended) / "evaluation" / "alias.json")
    assert not ladder.research_path(Path(extended) / "docs" / "evaluation" / "phase7" / "golden_run_v1.json")
    # Lexical UNC names only. No resolution on the network.
    with monkeypatch.context() as change:
        change.setattr(Path, "resolve", lambda self: self)
        change.setattr(ladder, "ROOT", Path("//fixture.invalid/share/checkout"))
        unc = Path("//?/UNC/fixture.invalid/share/checkout")
        assert ladder.research_path(unc/"lqs"/"x")
        assert not ladder.research_path(unc/"docs"/"evaluation"/"phase7"/"x")
