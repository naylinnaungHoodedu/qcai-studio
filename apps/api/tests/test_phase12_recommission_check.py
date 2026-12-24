"""Offline operator evidence for PD-262. All histories are synthetic or shipped fixture records."""

from copy import deepcopy
from dataclasses import replace
import io
import json
from pathlib import Path
import sys

import pytest

from app.services.rollout import recommission_gate as gate
from scripts import rollout_plan as ladder
import test_phase12_admission as evidence
import test_phase12_recommission_gate as checks


ROOT = Path(__file__).resolve().parents[3]
PLAN = ["--plan", "--environment", "development", "--from-package", "10", "--to-package", "11",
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
        args[4] = "11"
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
    monkeypatch.setattr(ladder, "_package", {10: old, 11: new}.get)
    code, plan = _command(monkeypatch, capsys, PLAN)
    assert code == 1 and plan["blocked"] == ["refused: DI-409"]
    assert plan["changes"] == ["package", "model"]
    assert [item["adapter_id"] for item in plan["models"]] == [checks.DELTA]
    assert plan["models"][0]["how"] == PAID and "workers.ranking" not in json.dumps(plan)
    assert all(_steps(plan)[step] == "needed" for step in (*gate.MODEL_STEPS, "models"))
    monkeypatch.setattr(ladder, "_package", {10: old, 11: checks._size(new, 50)}.get)
    assert _command(monkeypatch, capsys, PLAN)[0] == 0


def test_only_a_needed_golden_run_must_cover_the_candidate_gate(monkeypatch, capsys):
    args = PLAN.copy()
    args[-1] = "p1-floor"
    code, plan = _command(monkeypatch, capsys, args)
    assert code == 1 and plan["changes"] == ["package", "gate"]
    assert plan["blocked"] == ["refused: recommission: no_verdict: golden_run.retrieval_gate"]
    args[4], args[-3] = "11", "p1-floor"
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


@pytest.mark.parametrize("fault", ["ok", "other_pair", "other_environment", "wrong_type", "refused", "omitted"])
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
    package = options["package_for_major"](11)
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
        log = _history(_inputs(case[2]["package_for_major"](11), skip=checks.STATIC))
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
