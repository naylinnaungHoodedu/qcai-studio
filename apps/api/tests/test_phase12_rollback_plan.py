"""Offline rollout CLI checks through actual Windows-compatible standard input pipes."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

import test_phase12_canary_metrics as metrics
from test_phase12_rollback_freeze import _pin


ROOT = Path(__file__).resolve().parents[3]


def _pipe(tmp_path, script, args, packet):
    from scripts.phase12_harness_db import in_memory_child_environment

    env = in_memory_child_environment(os.environ)
    # -I ignores PYTHONIOENCODING. Isolate the search path without hiding the Windows pipe codec.
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    env["PYTHONIOENCODING"] = "cp1252"
    proc = subprocess.run([sys.executable, "-P", "-s", "-B", str(ROOT / "scripts" / script), *args],
                          input=packet, capture_output=True, cwd=tmp_path, env=env, timeout=60)
    assert b"Traceback" not in proc.stderr
    return proc


def _stage_input(check):
    clear = {"kind": "canary_freeze_clearance", "recorded_utc": "2020-01-01T00:00:04Z",
             "service": "qcai-api", "owner_role": "Platform Owner", "decision": "synthetic \u2014 \u03b1",
             "clears": "2020-01-01T00:00:03Z.json"}
    files = {"2020-01-01T000004Z.freeze-clearance": json.dumps(clear, ensure_ascii=False)}
    args = [check, "--records-tree", _pin(files)]
    if check == "--check":
        args.extend(["--repository", "https://github.com/example/qcai-studio"])
    else:
        args.extend(["--action", "canary", "--service", "qcai-api"])
    return args, json.dumps({"record_files": files}, ensure_ascii=False).encode()


def _guard_args():
    return ["--check-metrics", "--service", "qcai-api", "--canary-revision", metrics.CANARY,
            "--canary-commit", metrics.CANARY_COMMIT, "--canary-digest", metrics.CANDIDATE[2],
            "--incumbent-revision", metrics.INCUMBENT, "--incumbent-commit", metrics.INCUMBENT_COMMIT,
            "--incumbent-digest", metrics.PREVIOUS[2], "--since", metrics.START.isoformat(),
            "--until", metrics.END.isoformat()]


@pytest.mark.parametrize("check", ["--check", "--check-freeze"])
@pytest.mark.parametrize("prefix", [b"", b"\xef\xbb\xbf"])
def test_history_uses_utf8_bytes_even_on_a_cp1252_pipe(tmp_path, check, prefix):
    args, payload = _stage_input(check)
    proc = _pipe(tmp_path, "rollout_stage.py", args, prefix + payload)
    assert proc.returncode == 0
    result = json.loads(proc.stdout)
    assert result["problems"] == [] and result["promotion_authorized"] is False


@pytest.mark.parametrize("prefix", [b"", b"\xef\xbb\xbf"])
def test_comparison_uses_utf8_bytes_even_on_a_cp1252_pipe(tmp_path, prefix):
    from app.core.config_package import DEFAULT_PACKAGE_PATH, load_config_package

    pkg = load_config_package(DEFAULT_PACKAGE_PATH, governed=True)
    data = json.dumps(metrics._complete_fixture(pkg), ensure_ascii=False).encode()
    proc = _pipe(tmp_path, "rollout_guard.py", _guard_args(), prefix + data)
    assert proc.returncode == 0
    result = json.loads(proc.stdout)
    assert result["decision"] == "pass" and result["promotion_authorized"] is False


@pytest.mark.parametrize("script", ["rollout_guard.py", "rollout_stage.py"])
@pytest.mark.parametrize("fault", ["short", "repeat"])
def test_ambiguous_rollout_check_options_are_usage_errors(tmp_path, script, fault):
    args = _guard_args() if script == "rollout_guard.py" else _stage_input("--check-freeze")[0]
    if fault == "short":
        args[0] = args[0][:-1]
    else:
        args.extend(["--service=qcai-api"])
    proc = _pipe(tmp_path, script, args, b"{}")
    assert proc.returncode == 2 and not proc.stdout


@pytest.mark.parametrize("bad", [b'\x80', b'{"x":1,"x":2}', b'{"x":{"a":0,"a":1}}', b"NaN",
                                 b"Infinity", b"-Infinity", b"1e999", b"{}{}", b"\xff\xfe{\x00}\x00"])
def test_ambiguous_or_nonfinite_packets_are_refused(bad):
    from app.services.rollout.results import decode_packet

    with pytest.raises(ValueError):
        decode_packet(bad)


def test_the_packet_limit_counts_wire_bytes_including_bom(monkeypatch):
    from app.services.rollout import results

    packet = b'\xef\xbb\xbf{"value":"\xce\xb1"}'
    assert results.PACKET_LIMIT == 64 * 1024 * 1024
    monkeypatch.setattr(results, "PACKET_LIMIT", len(packet))
    assert results.decode_packet(packet) == {"value": "\u03b1"}
    with pytest.raises(ValueError):
        results.decode_packet(packet + b" ")


# An offline operator supplies the scope separately. HTTP, logs and the clock are synthetic.
def _plan_args(scope, manifest):
    import test_phase12_rollback_decision as d

    args = ["--decide", scope["stage"], "--service", scope["service"], "--environment", scope["environment"],
            "--repository", scope["repository"], "--records-tree", scope["records_tree"]]
    for key, value in zip(("revision", "commit", "digest"), scope["candidate"], strict=True):
        args.extend(["--candidate-" + key, value])
    if scope["service"] == d.API and manifest is not None:
        args.extend(["--incumbent-manifest", str(manifest)])
    if scope["stage"] == "canary":
        args.extend(["--since", d.utc(scope["since"]), "--until", d.utc(scope["until"])])
    return args


def _bound_api(tmp_path, *, same=False):
    import test_phase12_rollback_decision as d
    from test_rollback_by_digest import MANIFESTS

    pkg = d.load_config_package(d.DEFAULT_PACKAGE_PATH, governed=True)
    data, scope = d.full_case(pkg)
    if same:
        packet, scope = d.case(pkg, settings_only=True)
        data.update(packet)
    data["ready"]["body"]["corpus_version"] = MANIFESTS[1]["corpus_version"]
    manifest = tmp_path / "incumbent.json"
    manifest.write_text(json.dumps(MANIFESTS[1]), encoding="utf-8")
    data["record_files"] = {k: v.replace("corpus-" + "e"*16, MANIFESTS[1]["corpus_version"])
                            for k, v in data["record_files"].items()}
    scope["records_tree"] = _pin(data["record_files"])
    return data, scope, manifest


def _call_plan(monkeypatch, capsys, packet, scope, manifest, *, operator=False, extra=(), questions=None):
    import io
    import test_phase12_rollback_decision as d
    from scripts import rollout_plan

    with monkeypatch.context() as local:
        local.setattr(rollout_plan, "_now", lambda: scope["now"])
        local.setattr(rollout_plan, "_index", lambda: d.INDEX)
        local.setattr(rollout_plan, "_question_set", questions or (lambda: d.QUESTIONS))
        payload = packet if isinstance(packet, bytes) else json.dumps(packet).encode()
        local.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(payload), encoding="cp1252"))
        args = _plan_args(scope, manifest) + (["--operator-rollback"] if operator else [])
        code = rollout_plan.main(args + list(extra))
        out, err = capsys.readouterr()
    assert not err and len(out.splitlines()) == 1
    assert "private-marker" not in out
    result = json.loads(out)
    assert set(result) == {"decision", "cause", "causes", "breached", "problems", "record", "plan", "warnings",
                           "promotion_authorized"}
    assert result["promotion_authorized"] is False
    assert result["cause"] == next(iter(result["causes"]), None)
    assert code in {"promote": (0,), "hold": (1,), "rollback": (3, 4), None: (2, 5)}[result["decision"]]
    assert not result["plan"] or code == 3
    if code == 4:
        assert result["record"] is None and not any("trial record" in item for item in result["problems"])
    return code, result


def _expected_command(service, target):
    return (f"gcloud run services update-traffic {service} --to-revisions '{target}=100' "
            "--project naylinnaung --region us-central1 --quiet  # cloud write, D-05 approval")


def test_a_printed_command_is_exactly_the_expected_arguments(tmp_path, monkeypatch, capsys):
    packet, scope, manifest = _bound_api(tmp_path)
    code, result = _call_plan(monkeypatch, capsys, packet, scope, manifest, operator=True)
    assert code == 3 and result["decision"] == "rollback" and result["cause"] == "operator_decision"
    assert result["plan"] == [_expected_command("qcai-api", "qcai-api-00109-def")]
    assert result["warnings"] == ["warning: containment set only on the candidate does not hold on the incumbent"]
    assert result["record"]["incumbent"] == "qcai-api-00109-def" and result["record"]["share"] == 0


@pytest.mark.parametrize("case,expected", [("pass", 0), ("hold", 1), ("usage", 2), ("stop", 3), ("unsafe", 4),
                                          ("corrupt", 5)])
def test_each_mode_ends_with_its_documented_exit_code(tmp_path, monkeypatch, capsys, case, expected):
    data, scope, manifest = _bound_api(tmp_path)
    if case == "hold":
        del data["ready"]
    if case == "unsafe":
        manifest = tmp_path / "private-marker.json"
    if case == "corrupt":
        data = b'{"live":{"x":1,"x":2}}'
    code, result = _call_plan(monkeypatch, capsys, data, scope, manifest, operator=case in ("unsafe", "stop"),
                              extra=["--unknown-private-marker"] if case == "usage" else [])
    assert code == expected, result["problems"]
    assert result["decision"] == {0: "promote", 1: "hold", 2: None, 3: "rollback", 4: "rollback", 5: None}[code]
    assert bool(result["plan"]) == (code == 3)
    if code in (1, 2, 4, 5):
        assert result["problems"]


def test_no_plan_code_reaches_a_process_or_hides_a_write():
    import ast
    import test_cloud_write_gate as gate

    name = "rollout_plan.py"
    path = ROOT / "scripts" / name
    source = path.read_text(encoding="utf-8")
    assert name in gate.PLAN_ONLY and gate.imported_process_uses(name, source, path=path) == []
    assert any(line.startswith("gcloud run services update-traffic") for line in gate.text_write_commands(source))
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [getattr(node, "module", "") or "", *(a.name for a in node.names)]
            assert not {"scripts", "importlib", "deployment_record", "restore_drill", "deploy_by_digest"}.intersection(
                part for name in names for part in name.split("."))
    for file in (ROOT / "apps/api/app/services/rollout").rglob("*.py"):
        assert "gcloud" not in file.read_text(encoding="utf-8").lower()


def _split_case(tmp_path, service, *, same=False):
    import test_phase12_rollback_decision as d

    if service == d.API:
        return _bound_api(tmp_path, same=same)
    package = d.load_config_package(d.DEFAULT_PACKAGE_PATH, governed=True)
    data, args = d.case(package, service, settings_only=same)
    # A single API revision served during this frontend smoke.
    release = {"recorded_utc": d.utc(d.START - d.timedelta(days=1)), "record_version": 3, "kind": "deployment",
               "services": [{"service": d.API, "traffic": d._routes((7, 100)), "ready": {"commit": "7"*40}}]}
    data["record_files"]["2027-01-11T103000Z_123456_0000.json"] = json.dumps(release)
    args["records_tree"] = _pin(data["record_files"])
    data.update({k: d.MISSING for k in ("operator_statement", "main_ci", "supplied_slis", "traffic_intervals", "export")})
    data.update(smoke=d.smoke(service), ranking_rows=[], x5_closures=[])
    return data, args, None


def _write_and_replay(tmp_path, monkeypatch, capsys, data, scope, report):
    from datetime import datetime, timedelta
    from scripts import rollout_stage
    import test_phase12_stage_records as writer
    import test_phase12_rollback_freeze as freeze

    fields = report["record"]
    files = data["record_files"].copy()
    stage = json.loads(files[max(files)])["services"][0]["stage"]
    assert fields["incumbent"] == stage["incumbent"]["revision"]
    if fields["name"] != "opt-in-cohort":
        stage.pop("cohort", None)  # Admission carries the two sides forward, never a prior stage's extra fields.
    stage.update({key: value for key, value in fields.items() if key not in ("share", "incumbent")})
    stage["candidate"]["percent"] = fields["share"]
    stage["incumbent"]["percent"] = 100 - fields["share"]
    seen = writer._observation(stage, scope["now"])
    code, output, error, _ = writer._run_writer(tmp_path, monkeypatch, capsys, stage, seen)
    assert code == 0 and not error, error
    row = json.loads(output)
    path, = (tmp_path / "records").glob("*.json")
    files[path.name] = path.read_text(encoding="utf-8")
    assert json.loads(files[path.name]) == row
    entry = row["services"][0]
    assert {r["revision"]: r["image_digest"].split("@")[-1] for r in entry["traffic"]} == {
        stage[k]["revision"]: stage[k]["digest"] for k in ("candidate", "incumbent")}
    assert entry["stage"] == stage

    class AfterRecord(datetime):
        @classmethod
        def now(cls, tz=None):
            return scope["now"] + timedelta(seconds=2)

    with monkeypatch.context() as local:
        local.setattr(rollout_stage, "datetime", AfterRecord)
        assert not writer._cli_check(local, capsys, files)["problems"]
        result = freeze._cli(local, capsys, files, service=scope["service"])
        assert result["consecutive_rollbacks"] == int(fields["outcome"] == "rolled_back")
    return files


@pytest.mark.parametrize("service", ["qcai-api", "qcai-frontend"])
def test_ac_12_2_an_injected_sli_breach_yields_a_rollback_to_the_incumbent_and_a_record_naming_both_digests(
        tmp_path, monkeypatch, capsys, service):
    import test_phase12_rollback_decision as d

    data, scope, manifest = _split_case(tmp_path, service)
    new, old = d.sides(service)
    if service == d.API:
        for line in data["export"]["lines"]:
            if line["event"] == "http.request" and line["versions"]["cloud_run_revision"] == new[0]:
                line["status"] = 503
    else:
        data["smoke"]["out_of_scope"]["cited"] = 1
    code, report = _call_plan(monkeypatch, capsys, data, scope, manifest)
    assert code == 3 and report["decision"] == "rollback", report["problems"]
    assert report["cause"] == ("ot_sli_miss" if service == d.API else "smoke_failed")
    assert report["plan"] == [_expected_command(service, old[0])]
    if service == d.WEB:
        assert not any("containment" in item for item in report["warnings"])
    assert report["record"] and report["record"]["outcome"] == "rolled_back", report["problems"]
    files = _write_and_replay(tmp_path, monkeypatch, capsys, data, scope, report)
    # In the interval between a recorded rollback and observed traffic recovery the plan remains available.
    data["record_files"] = files
    scope.update(records_tree=_pin(files), now=scope["now"]+d.timedelta(seconds=3))
    code, repeat = _call_plan(monkeypatch, capsys, data, scope, manifest, operator=True)
    assert code == 3 and repeat["record"] is None and repeat["plan"] == report["plan"]
    assert "refused: trial record: invalid stage sequence" in repeat["problems"]


@pytest.mark.parametrize("service", ["qcai-api", "qcai-frontend"])
@pytest.mark.parametrize("percent", [10, 100, 0])
@pytest.mark.parametrize("same", [True, False])
def test_the_three_split_sequences_go_back_to_the_stage_records_incumbent(
        tmp_path, monkeypatch, capsys, service, percent, same):
    import test_phase12_rollback_decision as d

    data, scope, manifest = _split_case(tmp_path, service, same=same)
    rows = data["live"]["service_export"]["status"]["traffic"]
    rows[0]["percent"], rows[1]["percent"] = percent, 100-percent
    rows.append({"revisionName": rows[1]["revisionName"], "tag": "previous",
                 "url": f"https://previous---{service}-abc-uc.a.run.app"})
    code, result = _call_plan(monkeypatch, capsys, data, scope, manifest, operator=True)
    assert code == 3, result["problems"]
    assert result["plan"] == ([_expected_command(service, d.sides(service)[1][0])] if percent else [])
    if percent != 10:
        assert any(f"{percent}%" in line and "10%" in line for line in result["warnings"])


def test_an_incumbent_with_a_withdrawn_item_is_refused(tmp_path, monkeypatch, capsys):
    from scripts import rollback_by_digest
    from test_rollback_by_digest import APPROVED, MANIFESTS, _withdrawals

    data, scope, manifest = _bound_api(tmp_path)
    withdrawals = tmp_path / "withdrawals.json"
    monkeypatch.setattr(rollback_by_digest, "DEFAULT_WITHDRAWALS", withdrawals)
    for body in (None, {}, _withdrawals({"item_id": APPROVED["id"], "sha256": APPROVED["sha256"]})):
        if body is not None:
            withdrawals.write_text(json.dumps(body), encoding="utf-8")
        code, result = _call_plan(monkeypatch, capsys, data, scope, manifest, operator=True)
        assert code == 4 and result["plan"] == []
        assert result["problems"] == ["refused: the incumbent's manifest approves a withdrawn item" if body
                                      else "refused: the incumbent's manifest not established"]
    withdrawals.write_text(json.dumps(_withdrawals()), encoding="utf-8")
    manifest.write_text(json.dumps(MANIFESTS[0]), encoding="utf-8")
    code, result = _call_plan(monkeypatch, capsys, data, scope, manifest, operator=True)
    assert code == 4 and result["problems"] == ["refused: the incumbent's manifest not established"]


def test_a_frontend_plan_without_its_incumbent_names_the_full_rollback_and_no_command(tmp_path, monkeypatch, capsys):
    from scripts import rollback_by_digest, rollout_plan
    monkeypatch.setattr(rollout_plan, "_manifest", lambda *_: pytest.fail("the frontend has no API manifest"))
    for name in ("read_target_manifest", "load_withdrawals", "withdrawn_approvals", "plan"):
        monkeypatch.setattr(rollback_by_digest, name, lambda *a: pytest.fail("unexpected API manifest or planner"))
    data, scope, manifest = _split_case(tmp_path, "qcai-frontend")
    data["live"]["incumbent_export"] = {"not_measured": "absent"}
    code, report = _call_plan(monkeypatch, capsys, data, scope, manifest, operator=True)
    assert code == 4 and not report["plan"]
    assert ("refused: incumbent revision absent; a full rollback by digest is the operator's "
            "(scripts/rollback_by_digest.py); it refuses until a full release is recorded") in report["problems"]


def test_no_plan_over_the_slice_a_records_names_00068_or_older(tmp_path, monkeypatch, capsys):
    data, scope, manifest = _bound_api(tmp_path)
    directory = ROOT / "deploy/records"
    old = {name: (directory / name).read_text(encoding="utf-8") for name in (
        "2026-12-04T152711Z_084198_0000.json", "2026-12-04T161650Z_923264_0000.json")}
    assert "qcai-api-00071-tag" in old[min(old)]
    assert "qcai-api-00075-yer" in old[max(old)]
    staged = data["record_files"]
    for history in (old, old | staged):
        data["record_files"] = history
        scope["records_tree"] = _pin(history)
        code, report = _call_plan(monkeypatch, capsys, data, scope, manifest, operator=True)
        assert code == (4 if history == old else 3)
        assert report["plan"] == ([] if history == old else [_expected_command("qcai-api", "qcai-api-00109-def")])


def test_a_plan_does_not_undo_a_containment_release(tmp_path, monkeypatch, capsys):
    data, scope, manifest = _bound_api(tmp_path)
    rows = data["live"]["service_export"]["status"]["traffic"]
    rows[0]["percent"] = rows[1]["percent"] = 0
    rows.append({"revisionName": "qcai-api-00111-xyz", "percent": 100})
    code, report = _call_plan(monkeypatch, capsys, data, scope, manifest, operator=True)
    assert code == 3 and report["record"] is None and report["plan"] == []
    assert any("qcai-api-00111-xyz" in line and "deployment record" in line for line in report["warnings"])
    rows[0]["percent"], rows[2]["percent"] = 10, 90
    code, report = _call_plan(monkeypatch, capsys, data, scope, manifest, operator=True)
    assert code == 4 and report["record"] is None and report["plan"] == []
    assert "refused: a third revision serves: qcai-api-00111-xyz" in report["problems"]


def test_an_unreachable_candidate_does_not_block_the_api_plan(tmp_path, monkeypatch, capsys):
    import test_phase12_rollback_decision as d

    data, scope, manifest = _bound_api(tmp_path)
    data["health"] = {"not_measured": "unreachable"}
    d.alter_latest(data, scope, lambda s: s["candidate"].update(health=data["health"]))
    code, report = _call_plan(monkeypatch, capsys, data, scope, manifest, operator=True)
    assert code == 3 and report["plan"] == [_expected_command(d.API, d.sides()[1][0])]
    for side in ("incumbent", "candidate"):
        data, scope, manifest = _bound_api(tmp_path)
        if side == "candidate":
            data["health"] = {"not_measured": "unreachable"}
        d.alter_latest(data, scope, lambda s: s[side]["health"].pop("tutor_submission_keys"))
        code, report = _call_plan(monkeypatch, capsys, data, scope, manifest, operator=True)
        assert code == 4 and f"refused: {side} paid-request mode not recorded" in report["problems"]


def test_admission_order_freeze_and_missing_results_never_refuse_a_rollback(tmp_path, monkeypatch, capsys):
    import test_phase12_rollback_decision as d
    from test_phase12_stage_rules import attempts
    from test_phase12_stage_records import _packet
    from app.services.rollout.rollback_freeze import assess_freeze, committed_history

    data, scope, manifest = _bound_api(tmp_path)
    prior = _packet(attempts(d.load_config_package(d.DEFAULT_PACKAGE_PATH, governed=True), 2))
    assert assess_freeze(committed_history(prior, _pin(prior), scope["now"]), d.API)["frozen"]
    data["record_files"] = prior | {max(data["record_files"]): data["record_files"][max(data["record_files"])]}
    scope["records_tree"] = _pin(data["record_files"])
    for key in data.keys() - {"live", "record_files"}:
        data[key] = d.MISSING
    code, report = _call_plan(monkeypatch, capsys, data, scope, manifest, operator=True)
    assert code == 3 and report["record"] is None
    assert report["plan"] == [_expected_command(d.API, d.sides()[1][0])]


@pytest.mark.parametrize("service", ["qcai-api", "qcai-frontend"])
def test_no_plan_output_holds_a_deploy_an_execute_or_a_floating_route(tmp_path, monkeypatch, capsys, service):
    from app.services.rollout.stage_order import STAGES
    import test_phase12_rollback_decision as d

    data, scope, manifest = _split_case(tmp_path, service)
    for stage in STAGES:
        for operator in (False, True):
            code, report = _call_plan(monkeypatch, capsys, data, dict(scope, stage=stage), manifest, operator=operator)
            text = json.dumps(report)
            assert all(s not in text for s in ("gcloud run deploy", "--execute", "--to-latest", "--update-env",
                                                "--set-env", "--update-secrets", "--set-secrets", "--tag", "--set-tags"))
            if operator:
                assert code == 3 and report["plan"] == [_expected_command(service, d.sides(service)[1][0])]
            else:
                assert code in (0, 1) and not report["plan"]


def test_only_the_pinned_question_set_can_establish_a_smoke(tmp_path, monkeypatch):
    from scripts import rollout_plan
    import test_phase12_rollback_decision as d

    assert rollout_plan.SMOKE_SET == ROOT / "docs/evaluation/phase12/smoke_set_v1.json"
    assert rollout_plan.SMOKE_SHA256 == "e6af31b03ca3c89374ac5ae28cb7b8d439eb903e368b7ff451a8a777699d995a"
    path = tmp_path / "questions.json"
    monkeypatch.setattr(rollout_plan, "SMOKE_SET", path)
    assert rollout_plan._question_set() is None
    path.write_text(json.dumps(d.QUESTIONS), encoding="utf-8")
    assert rollout_plan._question_set() is None
    monkeypatch.setattr(rollout_plan, "SMOKE_SHA256", d.canonical_sha256(d.QUESTIONS))
    assert rollout_plan._question_set() == d.QUESTIONS
    path.write_text('{"x":1,"x":1}', encoding="utf-8")
    assert rollout_plan._question_set() is None


def test_the_plan_uses_bounded_utf8_bytes_even_on_a_cp1252_pipe(tmp_path):
    import test_phase12_rollback_decision as d

    files = {"2020-01-01T000004Z.freeze-clearance": '{"decision":"\u03b1\u2014","recorded_utc":"2020-01-01T00:00:04Z",'
             '"kind":"canary_freeze_clearance"}'}
    scope = dict(stage="shadow", service=d.WEB, environment="development", candidate=d.sides(d.WEB)[0],
                 repository=d.REPO, records_tree=_pin(files))
    raw = json.dumps({"record_files": files}, ensure_ascii=False).encode()
    args = _plan_args(scope, None)
    for data in (raw, b"\xef\xbb\xbf"+raw+b"\r\n"):
        proc = _pipe(tmp_path, "rollout_plan.py", args, data)
        assert proc.returncode == 1 and not proc.stderr
        answer = json.loads(proc.stdout)
        assert "refused: stage record of the candidate missing" in answer["problems"]
        assert not any("history not established" in p for p in answer["problems"])
    for data in (b'{"x":"\x80"}', b'{"x":{"a":0,"a":0}}', b'{"x":1e999}'):
        proc = _pipe(tmp_path, "rollout_plan.py", args, data)
        assert proc.returncode == 5 and not proc.stderr
        assert json.loads(proc.stdout)["decision"] is None


def test_a_closed_output_pipe_stops_the_plan_without_a_traceback(tmp_path):
    from scripts.phase12_harness_db import in_memory_child_environment
    import test_phase12_rollback_decision as d

    scope = dict(stage="shadow", service=d.WEB, environment="development", candidate=d.sides(d.WEB)[0],
                 repository=d.REPO, records_tree="1"*40)
    args = [sys.executable, "-I", "-B", str(ROOT / "scripts/rollout_plan.py"), *_plan_args(scope, None)]
    with subprocess.Popen(args, cwd=tmp_path, env=in_memory_child_environment(os.environ),
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        try:
            proc.stdout.close()
            proc.stdin.write(b"{}")
            proc.stdin.close()
            assert proc.wait(timeout=60) == 5
            assert proc.stderr.read() == b""
        finally:
            if proc.poll() is None:
                proc.kill()


def test_hostile_plan_inputs_leave_no_command_or_untrusted_text(tmp_path, monkeypatch, capsys):
    from scripts import rollout_plan

    data, scope, manifest = _bound_api(tmp_path)
    monkeypatch.setattr(rollout_plan, "_now", lambda: scope["now"])
    good = _plan_args(scope, manifest)
    for args in (good + ["--execute"], good + ["--operator-rollback"]*2, good + ["--repository=private-marker"],
                 ["--dec", *good[1:]], good[:-2], [*good[:-1], "2027-01-13T11:00:01Z"]):
        assert rollout_plan.main(args) == 2
        out, err = capsys.readouterr()
        assert not err and "private-marker" not in out and json.loads(out)["decision"] is None
    for i in range(1, len(good), 2):
        for value in ("", "private-marker\n", "x"*10000):
            args = good.copy()
            args[i] = value
            if good[i-1] == "--incumbent-manifest":
                continue  # A path is evidence, even when it does not exist.
            assert rollout_plan.main(args) == 2, good[i-1]
            out, err = capsys.readouterr()
            assert not err and "private-marker" not in out and not json.loads(out)["plan"]
    for raw in (b"", b'{"a":NaN}', b"null", b"[]", b'{"a":' + b"["*2500 + b"]"*2499 + b"}"):
        code, report = _call_plan(monkeypatch, capsys, raw, scope, manifest)
        assert code == 5 and not report["plan"]
    with monkeypatch.context() as m:
        from app.services.rollout import results
        m.setattr(results, "PACKET_LIMIT", 8)
        code, report = _call_plan(m, capsys, b"{}       ", scope, manifest)
        assert code == 5 and not report["plan"]
    data["private-marker"] = {"answer": [None, "private-marker"]}
    for operator, expected in ((False, 1), (True, 3)):
        code, report = _call_plan(monkeypatch, capsys, data, scope, manifest, operator=operator)
        assert code == expected and "refused: packet: unexpected field" in report["problems"]
    del data["private-marker"]
    for bad in (tmp_path, tmp_path / "absent", tmp_path / ("x"*300)):
        code, result = _call_plan(monkeypatch, capsys, data, scope, bad, operator=True)
        assert code == 4 and not result["plan"]
    with monkeypatch.context() as m:
        def fail(*args):
            raise RuntimeError("private-marker")
        m.setattr(rollout_plan, "_assess", fail)
        code, result = _call_plan(m, capsys, data, scope, manifest)
        assert code == 5 and not result["plan"]


def test_untrusted_manifest_links_cannot_be_used_for_a_rollback(tmp_path, monkeypatch, capsys):
    data, scope, manifest = _bound_api(tmp_path)
    # Windows may deny symlink creation. Model the metadata without resolving or opening the target.
    monkeypatch.setattr(Path, "is_symlink", lambda path: path == manifest)
    code, report = _call_plan(monkeypatch, capsys, data, scope, manifest, operator=True)
    assert code == 4 and not report["plan"]


def test_cli_exit_table_is_the_same_in_both_operator_documents():
    lines = ("Exit 0 for promote, 1 for hold, 2 for wrong arguments, 3 for rollback with a safe plan or nothing to move,",
             "4 for rollback without a safe target and 5 for unreadable or oversized input or closed output.")
    for path in ("scripts/rollout_plan.py", "docs/architecture/phase12-implementation-spec.md", "infra/cloudrun/deployment.md"):
        assert "\n".join(lines) in (ROOT / path).read_text(encoding="utf-8")


def test_workflows_have_no_cloud_write_command():
    import re
    import test_cloud_write_gate as gate

    for path in (ROOT / ".github/workflows").iterdir():
        if path.suffix not in (".yaml", ".yml") or ".env" in path.name or path.name.startswith("secret"):
            continue
        text = path.read_text(encoding="utf-8").replace("\\\n", " ")
        for line in text.splitlines():
            if re.search(r"\b(?:gcloud|gsutil)\b", line):
                assert gate.text_write_commands("command = " + repr(line)) == [], path.name


@pytest.mark.parametrize("service", ["qcai-api", "qcai-frontend"])
@pytest.mark.parametrize("final", ["split", "promoted", "rolled_back"])
def test_a_plan_after_a_second_committed_traffic_observation(tmp_path, monkeypatch, capsys, service, final):
    import test_phase12_rollback_decision as d
    import test_phase12_stage_records as writer
    from app.services.rollout import records
    from app.services.rollout.rollback_freeze import committed_history

    data, scope, manifest = _split_case(tmp_path, service)
    package = d.load_config_package(d.DEFAULT_PACKAGE_PATH, governed=True)
    files = data["record_files"]
    opened = json.loads(files[max(files)])["services"][0]["stage"]
    last = writer._example(package, service=service,
                           outcome="rolled_back" if final == "rolled_back" else "passed",
                           reason="smoke_failed" if final == "rolled_back" else "checks_passed")
    for who in writer.SIDES:
        last[who] = dict(opened[who], percent=last[who]["percent"])
    last["window"] = {"since": d.utc(d.START), "until": d.utc(d.END)}
    rows = [writer._build(package, last, writer._observation(last, d.END+d.timedelta(seconds=1)))]
    if final == "promoted":
        last = dict(last, name="production", candidate=dict(last["candidate"], percent=100),
                    incumbent=dict(last["incumbent"], percent=0))
        rows.append(writer._build(package, last, writer._observation(last, d.END+d.timedelta(seconds=2))))
        scope.update(stage="production", since=None, until=None)
    files.update(writer._packet(rows))
    scope["records_tree"] = _pin(files)
    history = committed_history(files, scope["records_tree"], scope["now"])
    assert records.check_history(history, package_for_major=lambda _: package.raw, repository=d.REPO) == 4 + len(rows)
    data["live"]["observed_utc"] = d.utc(d.NOW)
    for route, side in zip(data["live"]["service_export"]["status"]["traffic"], writer.SIDES, strict=True):
        route["percent"] = last[side]["percent"]
    code, report = _call_plan(monkeypatch, capsys, data, scope, manifest, operator=True)
    assert code == 3, report["problems"]
    assert report["plan"] == ([] if final == "rolled_back" else [_expected_command(service, d.sides(service)[1][0])])
    if final == "promoted" and service == d.WEB:
        data["live"]["incumbent_export"] = {"not_measured": "absent"}
        code, report = _call_plan(monkeypatch, capsys, data, scope, manifest, operator=True)
        assert code == 4 and not report["plan"]
        assert ("refused: incumbent revision absent; a full rollback by digest is the operator's "
                "(scripts/rollback_by_digest.py)") in report["problems"]
    if final == "rolled_back":
        assert report["record"] is None


@pytest.mark.parametrize("outcome", ["held", "passed"])
def test_the_writer_can_use_a_printed_hold_or_pass(tmp_path, monkeypatch, capsys, outcome):
    data, scope, manifest = _bound_api(tmp_path)
    if outcome == "held":
        data["main_ci"]["latest_run"]["conclusion"] = "failure"
    code, report = _call_plan(monkeypatch, capsys, data, scope, manifest)
    assert code == int(outcome == "held") and report["record"]["outcome"] == outcome
    assert _write_and_replay(tmp_path, monkeypatch, capsys, data, scope, report)


@pytest.mark.parametrize("offset,share,code", [(-1, 0, 4), (0, 0, 4), (1, 0, 3), (-60, 10, 3)])
def test_zero_share_must_postdate_the_recorded_split(tmp_path, monkeypatch, capsys, offset, share, code):
    from datetime import timedelta
    import test_phase12_rollback_decision as d

    data, scope, manifest = _bound_api(tmp_path)
    files = data["record_files"]
    latest = json.loads(files.pop(max(files)))
    split = scope["now"] - timedelta(minutes=20)
    latest["recorded_utc"] = d.utc(split)
    files[d.utc(split).replace(":", "")+".json"] = json.dumps(latest)
    scope["records_tree"] = _pin(files)
    data["live"]["observed_utc"] = d.utc(split+timedelta(seconds=offset))
    rows = data["live"]["service_export"]["status"]["traffic"]
    rows[0]["percent"], rows[1]["percent"] = share, 100-share
    actual, result = _call_plan(monkeypatch, capsys, data, scope, manifest, operator=True)
    assert actual == code and result["decision"] == "rollback"
    assert result["plan"] == ([_expected_command(d.API, d.sides()[1][0])] if share else [])
    assert ("refused: live traffic not established" in result["problems"]) is (code == 4)
    if not share:
        scope["records_tree"] = "0"*40
        actual, result = _call_plan(monkeypatch, capsys, data, scope, manifest, operator=True)
        assert actual == 3 and not result["plan"]


@pytest.mark.parametrize("service", ["qcai-api", "qcai-frontend"])
@pytest.mark.parametrize("side,field", [("incumbent", "name"), ("incumbent", "digest"), ("incumbent", "registry"),
                                         ("candidate", "digest"), ("candidate", "registry")])
def test_a_different_image_or_revision_refuses_before_the_command(
        tmp_path, monkeypatch, capsys, service, side, field):
    data, scope, manifest = _split_case(tmp_path, service)
    image = data["live"][side+"_export"]
    if field == "name":
        image["metadata"]["name"] = service+"-00444-def"
    elif field == "digest":
        image["status"]["imageDigest"] = image["status"]["imageDigest"].split("@")[0]+"@sha256:"+"f"*64
    else:
        image["status"]["imageDigest"] = "other.example/repo/"+service+"@"+image["status"]["imageDigest"].split("@")[1]
    code, result = _call_plan(monkeypatch, capsys, data, scope, manifest, operator=True)
    expected = "refused: stage record of the candidate invalid" if side == "candidate" else "refused: incumbent revision absent"
    if service == "qcai-frontend" and side == "incumbent":
        expected += "; a full rollback by digest is the operator's (scripts/rollback_by_digest.py); it refuses until a full release is recorded"
    assert code == 4 and result["decision"] == "rollback"
    assert expected in result["problems"] and all("trial record" not in p for p in result["problems"])


def test_no_trial_runs_for_a_rejected_target(tmp_path, monkeypatch, capsys):
    from app.services.rollout import decision

    data, scope, manifest = _bound_api(tmp_path)
    monkeypatch.setattr(decision, "_trial", lambda *a, **kw: pytest.fail("unsafe target reached record construction"))
    for change, expected in (("manifest", "the incumbent's manifest not established"),
                             ("no_stage", "stage record of the candidate missing"),
                             ("tree", "deployment history not established; use the by-name rollback of the runbook")):
        if change == "no_stage":
            data["record_files"] = {"2027-01-01T000000Z.json": json.dumps(
                {"kind": "deployment", "recorded_utc": "2027-01-01T00:00:00Z", "services": []})}
            scope["records_tree"] = _pin(data["record_files"])
        if change == "tree":
            scope["records_tree"] = "0"*40
        code, result = _call_plan(monkeypatch, capsys, data, scope, tmp_path/"absent.json", operator=True)
        assert code == 4 and "refused: "+expected in result["problems"]
        assert not any("trial record" in p for p in result["problems"])
        if change == "manifest":
            assert result["problems"] == ["refused: the incumbent's manifest not established"]


def _before_split(step, *, environment="development", earlier=None):
    import test_phase12_rollback_decision as d
    from test_phase12_stage_records import _packet

    package = d.load_config_package(d.DEFAULT_PACKAGE_PATH, governed=True)
    data, scope = d.full_case(package, step=step)
    scope["environment"] = environment
    data["health"]["body"]["environment"] = environment
    data["operator_statement"]["environment"] = data["smoke"]["environment"] = environment
    if earlier is None:
        earlier = {"shadow": 0, "internal": 1, "opt-in-cohort": 2}[step]
    rows = d.release_rows(package, split=False)[:earlier]
    for row in rows:
        row["services"][0]["stage"]["environment"] = environment
    files = _packet(rows)
    if not files:
        previous = {"kind": "deployment", "record_version": 3, "recorded_utc": "2027-01-01T00:00:00Z",
                    "services": [{"service": d.API, "traffic": [{"percent": 100, "revision": d.sides()[1][0]}]}]}
        files["2027-01-01T000000Z_000001_0000.json"] = json.dumps(previous)
    data.update(record_files=files, traffic_intervals=d.MISSING, supplied_slis=d.MISSING)
    scope["records_tree"] = _pin(files)
    return data, scope


def test_first_shadow_can_pass_without_pretending_to_have_a_stage_record(monkeypatch, capsys):
    data, scope = _before_split("shadow")
    code, report = _call_plan(monkeypatch, capsys, data, scope, None)
    assert code == 0 and report["decision"] == "promote" and report["record"] is None
    assert report["warnings"] == [
        "warning: no stage record of the candidate; write the first shadow record by the runbook"]
    assert report["problems"] == []
    files = data["record_files"]
    files[max(files)] = files[max(files)].replace('"record_version": 3', '"record_version": 45')
    scope["records_tree"] = _pin(files)
    code, report = _call_plan(monkeypatch, capsys, data, scope, None)
    assert code == 1 and "refused: deployment history inconsistent" in report["problems"]
    data, scope = _before_split("internal", earlier=0)
    code, report = _call_plan(monkeypatch, capsys, data, scope, None)
    assert code == 1 and "refused: stage record of the candidate missing" in report["problems"]


def test_dev_opt_in_is_judged_from_current_evidence_and_passes_both_readers(tmp_path, monkeypatch, capsys):
    data, scope = _before_split("opt-in-cohort")
    code, report = _call_plan(monkeypatch, capsys, data, scope, None,
                              extra=["--cohort-setting", "on", "--cohort-fixture", "opted-in"])
    assert code == 0 and report["decision"] == "promote", report["problems"]
    assert report["record"]["cohort"] == {"setting": "on", "fixture": "opted-in", "product_opt_in": True,
                                           "disposition": "eligible", "reason": "synthetic product opt-in"}
    assert _write_and_replay(tmp_path, monkeypatch, capsys, data, scope, report)


@pytest.mark.parametrize("environment,options,reason", [
    ("development", [], "cohort disabled"),
    ("development", ["--cohort-setting", "off", "--cohort-fixture", "opted-in"], "cohort disabled"),
    ("development", ["--cohort-setting", "on", "--cohort-fixture", "declined"], "no synthetic product opt-in"),
    ("staging", ["--cohort-setting", "on", "--cohort-fixture", "opted-in"], "H10, D-27"),
])
def test_a_held_cohort_never_reuses_an_old_opt_in(monkeypatch, capsys, environment, options, reason):
    data, scope = _before_split("opt-in-cohort", environment=environment)
    code, report = _call_plan(monkeypatch, capsys, data, scope, None, extra=options)
    assert code == 1 and report["causes"] == ["evidence_missing"] and report["record"] is None
    assert report["problems"] == ["refused: cohort held: "+reason]


def test_cohort_options_and_window_bounds_are_exclusive_to_their_stages(monkeypatch, capsys):
    data, scope = _before_split("internal")
    for name, value in (("--cohort-setting", "off"), ("--cohort-fixture", "declined"),
                        ("--since", "2027-01-12T10:30:00Z"), ("--until", "2027-01-13T10:30:00Z")):
        code, report = _call_plan(monkeypatch, capsys, data, scope, None, extra=[name, value])
        assert code == 2 and report["decision"] is None
    data, scope = _before_split("opt-in-cohort")
    for key in ("--cohort-setting", "--cohort-fixture"):
        code, report = _call_plan(monkeypatch, capsys, data, scope, None, extra=[key, "private-marker"])
        assert code == 2 and not report["plan"]


def test_the_manifest_is_optional_evidence_only_for_api_rollback(tmp_path, monkeypatch, capsys):
    import test_phase12_rollback_decision as d

    data, scope, _ = _bound_api(tmp_path)
    code, report = _call_plan(monkeypatch, capsys, data, scope, None)
    assert code == 0 and not report["problems"]
    code, report = _call_plan(monkeypatch, capsys, data, scope, None, operator=True)
    assert code == 4 and report["problems"] == ["refused: the incumbent's manifest not established"]
    data["live"] = d.MISSING
    code, report = _call_plan(monkeypatch, capsys, data, scope, None, operator=True)
    assert code == 4 and "refused: live traffic not established" in report["problems"]
    assert "refused: the incumbent's manifest not established" not in report["problems"]
    data, scope, _ = _split_case(tmp_path, d.WEB)
    code, report = _call_plan(monkeypatch, capsys, data, scope, None, extra=["--incumbent-manifest", "private-marker"])
    assert code == 2 and report["decision"] is None


def test_a_repeated_stage_explains_why_the_trial_was_refused(monkeypatch, capsys):
    data, scope = _before_split("internal", earlier=2)
    code, report = _call_plan(monkeypatch, capsys, data, scope, None)
    assert code == 1 and report["record"] is None
    assert "refused: trial record: invalid stage sequence" in report["problems"]


def test_trial_diagnostics_never_include_unknown_exception_text(tmp_path, monkeypatch, capsys):
    from app.services.rollout import decision
    from app.services.rollout.stage_order import OrderRefused

    data, scope, manifest = _bound_api(tmp_path)
    for exc, expected in ((OrderRefused("invalid stage time"), "refused: trial record: invalid stage time"),
                          (ValueError("private-marker"), "refused: trial record inconsistent with stage evidence or history")):
        def reject(*a, **kw):
            raise exc
        monkeypatch.setattr(decision, "_trial", reject)
        code, report = _call_plan(monkeypatch, capsys, data, scope, manifest)
        assert code == 1 and report["record"] is None and report["problems"] == [expected]


def test_decision_uses_the_real_tracked_index_for_its_statement(tmp_path, monkeypatch, capsys):
    import io
    import test_phase12_rollback_decision as d
    from scripts import rollout_plan

    expected = (ROOT / "docs/operations/incidents/INDEX.md").read_text(encoding="utf-8")
    assert rollout_plan.INCIDENTS == ROOT / "docs/operations/incidents/INDEX.md"
    assert rollout_plan._index() == expected
    data, scope, manifest = _bound_api(tmp_path)
    data["operator_statement"]["index_sha256"] = d.sha256(expected.encode()).hexdigest()
    monkeypatch.setattr(rollout_plan, "_now", lambda: scope["now"])
    monkeypatch.setattr(rollout_plan, "_question_set", lambda: d.QUESTIONS)
    for change in (False, True):
        if change:
            digest = data["operator_statement"]["index_sha256"]
            data["operator_statement"]["index_sha256"] = ("a" if digest[0] != "a" else "b") + digest[1:]
        monkeypatch.setattr(sys, "stdin", io.BytesIO(json.dumps(data).encode()))
        code = rollout_plan.main(_plan_args(scope, manifest))
        out, err = capsys.readouterr()
        report = json.loads(out)
        assert not err and code in (0, 1)
        assert ("refused: operator_statement: other_candidate: index_sha256" in report["problems"]) is change
        assert all("missing: index" not in msg and "malformed: index" not in msg for msg in report["problems"])


def test_real_smoke_set_is_loadable_once_the_smoke_slice_lands():
    from scripts import rollout_plan

    assert rollout_plan._question_set() is not None


def test_wrong_package_policy_or_a_junction_prevents_a_bound_rollback(tmp_path, monkeypatch, capsys):
    from scripts import rollout_plan

    data, scope, manifest = _bound_api(tmp_path)
    real = rollout_plan.load_config_package
    flags = []

    def capture(path, *, governed):
        flags.append(governed)
        return real(path, governed=governed)

    monkeypatch.setattr(rollout_plan, "load_config_package", capture)
    code, result = _call_plan(monkeypatch, capsys, data, scope, manifest, operator=True)
    assert code == 3 and flags == [True]
    monkeypatch.setattr(Path, "is_junction", lambda path: path == manifest)
    code, report = _call_plan(monkeypatch, capsys, data, scope, manifest, operator=True)
    assert code == 4 and report["problems"] == ["refused: the incumbent's manifest not established"]


def test_operational_stop_beats_a_held_cohort_and_uses_no_historical_opt_in(monkeypatch, capsys):
    data, scope = _before_split("opt-in-cohort", earlier=3)
    data["main_ci"]["candidate_run"]["conclusion"] = "failure"
    code, report = _call_plan(monkeypatch, capsys, data, scope, None)
    assert code == 3 and report["cause"] == "stop_the_line" and not report["plan"]
    assert "refused: cohort held: cohort disabled" in report["problems"]
    assert report["record"]["cohort"] == {"setting": "off", "fixture": None, "product_opt_in": False,
                                           "disposition": "held", "reason": "cohort disabled"}


def _site_api_record(packet, scope, after, **entry):
    """Add an API record at a distance from the end of the website's smoke."""
    import test_phase12_rollback_decision as d

    when = d.datetime.fromisoformat(packet["smoke"]["finished_utc"]) + after
    release = {"recorded_utc": d.utc(when), "record_version": 3, "kind": "deployment",
               "services": [{"service": d.API, "traffic": d._routes((7, 100)), **entry}]}
    packet["record_files"][when.strftime("%Y-%m-%dT%H%M%SZ_123456_0000.json")] = json.dumps(release)
    scope["records_tree"] = _pin(packet["record_files"])


@pytest.mark.parametrize("split", [True, False])
def test_a_failed_site_smoke_must_be_against_the_current_single_api_release(tmp_path, monkeypatch, capsys, split):
    import test_phase12_rollback_decision as d

    packet, scope, manifest = _split_case(tmp_path, d.WEB)
    package = d.load_config_package(d.DEFAULT_PACKAGE_PATH, governed=True)
    comparison, _ = d.full_case(package)
    # Keep endpoint and deployment evidence specific to the site. Supply the remaining reports for it.
    evidence = json.loads(json.dumps(comparison).replace(d.API, d.WEB))
    for name in ("operator_statement", "main_ci", "supplied_slis", "traffic_intervals", "export"):
        packet[name] = evidence[name]
    packet["smoke"]["out_of_scope"].update(abstained=9, cited=1)
    code, result = _call_plan(monkeypatch, capsys, packet, scope, manifest)
    assert code == 3 and result["decision"] == "rollback" and "smoke_failed" in result["causes"]
    traffic = d._routes((8, 10), (7, 90)) if split else d._routes((8, 100))
    # One second after the smoke, so the API moved after it.
    _site_api_record(packet, scope, d.timedelta(seconds=1), traffic=traffic, ready={"commit": "8"*40})
    code, result = _call_plan(monkeypatch, capsys, packet, scope, manifest)
    assert code == 1 and result["decision"] == "hold" and "smoke_failed" not in result["causes"]
    assert "refused: smoke: other_candidate: api_commit" in result["problems"]
    if not split:
        packet["smoke"]["api_commit"] = "8"*40
        code, result = _call_plan(monkeypatch, capsys, packet, scope, manifest)
        assert code == 3 and "smoke_failed" in result["causes"]


@pytest.mark.parametrize("gap", ["health", "unavailable", "unreachable"])
def test_a_failed_api_smoke_still_rolls_back_when_the_candidate_stops_answering(tmp_path, monkeypatch, capsys, gap):
    import test_phase12_rollback_decision as d

    def lose(packet):
        if gap == "health":
            packet["health"] = d.MISSING
        elif gap == "unavailable":
            packet["health"].update(http_status=503, body={"status": "error"})
        else:
            packet.update(health=d.MISSING, ready=d.MISSING)

    packet, scope, manifest = _bound_api(tmp_path)
    passed = json.loads(json.dumps(packet))
    assert _call_plan(monkeypatch, capsys, passed, scope, manifest)[0] == 0
    lose(passed)
    code, result = _call_plan(monkeypatch, capsys, passed, scope, manifest)
    assert code == 1 and result["causes"] == ["evidence_missing"] and not result["plan"]
    assert "refused: smoke: missing: tutor_mode" in result["problems"]

    packet["smoke"]["out_of_scope"]["cited"] = 1
    code, known = _call_plan(monkeypatch, capsys, packet, scope, manifest)
    assert code == 3 and known["cause"] == "smoke_failed"
    lose(packet)
    code, result = _call_plan(monkeypatch, capsys, packet, scope, manifest)
    assert code == 3 and result["causes"] == ["smoke_failed", "evidence_missing"] and result["plan"] == known["plan"]
    assert result["record"]["outcome"] == "rolled_back"
    assert result["record"]["stop_basis"] == [{"trigger": "smoke_failed", "basis": "result"}]
    # The cause survives, but it does not weaken the checks of the target.
    code, result = _call_plan(monkeypatch, capsys, packet, scope, tmp_path / "missing.json")
    assert code == 4 and result["cause"] == "smoke_failed" and not result["plan"]
    packet["smoke"]["candidate"]["digest"] = "sha256:" + "9"*64
    code, result = _call_plan(monkeypatch, capsys, packet, scope, manifest)
    assert code == 1 and "smoke_failed" not in result["causes"] and not result["plan"]
    assert "refused: smoke: other_candidate: candidate.digest" in result["problems"]


@pytest.mark.parametrize("gap", ["absent", "no_commit", "gap_in_commit"])
def test_a_failed_site_smoke_survives_an_unknown_api_release(tmp_path, monkeypatch, capsys, gap):
    import test_phase12_rollback_decision as d

    packet, scope, manifest = _split_case(tmp_path, d.WEB)
    name = "2027-01-11T103000Z_123456_0000.json"
    if gap == "absent":
        del packet["record_files"][name]
    else:
        release = json.loads(packet["record_files"][name])
        release["services"][0]["ready"] = {} if gap == "no_commit" else {"commit": d.MISSING}
        packet["record_files"][name] = json.dumps(release)
    scope["records_tree"] = _pin(packet["record_files"])
    code, result = _call_plan(monkeypatch, capsys, packet, scope, manifest)
    assert code == 1 and "refused: smoke: missing: api_commit" in result["problems"]
    packet["smoke"]["out_of_scope"]["cited"] = 1
    code, result = _call_plan(monkeypatch, capsys, packet, scope, manifest)
    assert code == 3 and result["cause"] == "smoke_failed" and len(result["plan"]) == 1


@pytest.mark.parametrize("split", [True, False])
@pytest.mark.parametrize("before", [0, 1, 300, 7200])  # The same second, during the smoke and before it.
def test_an_api_record_not_later_than_the_site_smoke_does_not_disprove_its_failure(
        tmp_path, monkeypatch, capsys, before, split):
    import test_phase12_rollback_decision as d

    packet, scope, manifest = _split_case(tmp_path, d.WEB)
    code, result = _call_plan(monkeypatch, capsys, packet, scope, manifest)
    assert not any("refused: smoke" in problem for problem in result["problems"])
    traffic = d._routes((8, 10), (7, 90)) if split else d._routes((8, 100))
    _site_api_record(packet, scope, -d.timedelta(seconds=before), traffic=traffic, ready={"commit": "8"*40})
    code, result = _call_plan(monkeypatch, capsys, packet, scope, manifest)
    assert code == 1 and "refused: smoke: missing: api_commit" in result["problems"]
    packet["smoke"]["out_of_scope"]["cited"] = 1
    code, result = _call_plan(monkeypatch, capsys, packet, scope, manifest)
    assert code == 3 and result["cause"] == "smoke_failed" and len(result["plan"]) == 1


def test_an_api_record_of_another_environment_does_not_disprove_a_failed_site_smoke(tmp_path, monkeypatch, capsys):
    import test_phase12_rollback_decision as d

    packet, scope, manifest = _split_case(tmp_path, d.WEB)
    packet["smoke"]["out_of_scope"]["cited"] = 1
    _site_api_record(packet, scope, d.timedelta(seconds=1), health={"commit": "8"*40, "environment": "production"})
    code, result = _call_plan(monkeypatch, capsys, packet, scope, manifest)
    assert code == 3 and result["cause"] == "smoke_failed" and len(result["plan"]) == 1
    _site_api_record(packet, scope, d.timedelta(seconds=1), health={"commit": "8"*40, "environment": "development"})
    code, result = _call_plan(monkeypatch, capsys, packet, scope, manifest)
    assert code == 1 and "refused: smoke: other_candidate: api_commit" in result["problems"] and not result["plan"]


def test_a_failed_shadow_smoke_survives_an_unknown_package(tmp_path, monkeypatch, capsys):
    import test_phase12_rollback_decision as d

    packet, scope, manifest = _bound_api(tmp_path)
    scope.update(stage="shadow", since=None, until=None)
    packet["record_files"] = {}
    scope["records_tree"] = _pin({})
    shares = packet["live"]["service_export"]["status"]["traffic"]
    shares[0]["percent"], shares[1]["percent"] = 0, 100
    packet["ready"] = d.MISSING
    packet["smoke"]["stage"] = "shadow"
    code, result = _call_plan(monkeypatch, capsys, packet, scope, manifest)
    assert code == 1 and "refused: smoke: missing: config_package_sha256" in result["problems"]
    packet["smoke"]["out_of_scope"]["cited"] = 1
    code, result = _call_plan(monkeypatch, capsys, packet, scope, manifest)
    assert code == 3 and result["cause"] == "smoke_failed" and not result["plan"]


@pytest.mark.parametrize("damage", ["zeros", "older_package"])
def test_a_failed_api_smoke_survives_a_damaged_package_pin(tmp_path, monkeypatch, capsys, damage):
    """An invalid stage record leaves the package unknown. It does not show that the package differs."""
    import test_phase12_rollback_decision as d

    packet, scope, manifest = _bound_api(tmp_path)
    newest = max(name for name, text in packet["record_files"].items()
                 if '"stage"' in text and scope["candidate"][0] in text)
    record = json.loads(packet["record_files"][newest])
    old = d.load_config_package(d.DEFAULT_PACKAGE_PATH.parent / "v10.json", governed=True)
    record["services"][0]["stage"]["comparison_package"].update(
        {"sha256": "0" * 64} if damage == "zeros" else {"version": old.package_version, "sha256": old.sha256})
    packet["record_files"][newest] = json.dumps(record)
    scope["records_tree"] = _pin(packet["record_files"])
    code, result = _call_plan(monkeypatch, capsys, packet, scope, manifest)
    assert code == 1 and "refused: smoke: missing: config_package_sha256" in result["problems"]
    packet["smoke"]["out_of_scope"]["cited"] = 1
    code, result = _call_plan(monkeypatch, capsys, packet, scope, manifest)
    assert code == 4 and result["cause"] == "smoke_failed" and not result["plan"]


@pytest.mark.parametrize("service", ["qcai-api", "qcai-frontend"])
@pytest.mark.parametrize("fault", ["absent", "changed", "unreadable"])
def test_a_failed_smoke_survives_an_unreadable_question_set(tmp_path, monkeypatch, capsys, service, fault):
    from scripts import rollout_plan
    import test_phase12_rollback_decision as d

    packet, scope, manifest = _split_case(tmp_path, service)
    path = tmp_path / "questions.json"
    if fault != "absent":
        path.write_text('{"out_of_scope":[1],"in_scope":[1]}' if fault == "changed" else "{", encoding="utf-8")
    monkeypatch.setattr(rollout_plan, "SMOKE_SET", path)
    monkeypatch.setattr(rollout_plan, "SMOKE_SHA256", d.canonical_sha256(d.QUESTIONS))
    gap = {"questions": rollout_plan._question_set}
    missing = "refused: smoke: missing: question_set"
    code, result = _call_plan(monkeypatch, capsys, packet, scope, manifest, **gap)
    assert code == 1 and result["decision"] == "hold" and missing in result["problems"] and not result["plan"]
    packet["smoke"]["out_of_scope"]["cited"] = 1
    known = _call_plan(monkeypatch, capsys, packet, scope, manifest)
    assert known[0] == 3 and known[1]["cause"] == "smoke_failed" and len(known[1]["plan"]) == 1
    assert _call_plan(monkeypatch, capsys, packet, scope, manifest, **gap) == known
    packet["smoke"]["question_set_sha256"] = "b"*64
    code, result = _call_plan(monkeypatch, capsys, packet, scope, manifest, **gap)
    assert code == 1 and "smoke_failed" not in result["causes"] and not result["plan"]
    assert "refused: smoke: other_candidate: question_set_sha256" in result["problems"]


def test_operator_after_passed_canary_writes_a_rollback_without_replacing_the_window(tmp_path, monkeypatch, capsys):
    import test_phase12_rollback_decision as d

    data, scope, manifest = _bound_api(tmp_path)
    package = d.load_config_package(d.DEFAULT_PACKAGE_PATH, governed=True)
    passed, _ = d.passed_case(package)
    files = passed["record_files"]
    name = max(files)
    data["record_files"][name] = files[name].replace("corpus-" + "e"*16, data["ready"]["body"]["corpus_version"])
    scope["records_tree"] = _pin(data["record_files"])
    data["live"]["observed_utc"] = d.utc(d.NOW)
    since = d.START + d.timedelta(minutes=10)
    scope["since"] = since
    data["traffic_intervals"][0]["since"] = data["supplied_slis"]["since"] = d.utc(since)
    for row in data["export"]["lines"][1:]:
        row["time"] = d.utc(d.datetime.fromisoformat(row["time"]) + d.timedelta(minutes=10))
    code, result = _call_plan(monkeypatch, capsys, data, scope, manifest, operator=True)
    assert code == 3 and result["decision"] == "rollback" and result["cause"] == "operator_decision"
    assert result["plan"] == [_expected_command(d.API, d.sides()[1][0])]
    record = result["record"]
    assert "refused: export: observation window not established" not in result["problems"]
    assert "refused: export: inconsistent observations" not in result["problems"]
    assert record and record["name"] == "production" and record["outcome"] == "rolled_back"
    assert record["share"] == 0 and record["reason"] == "operator_decision"
    for key in ("window", "answer_requests", "timely_answer_requests"):
        assert record[key] == {"not_measured": "not_established"}
    _write_and_replay(tmp_path, monkeypatch, capsys, data, scope, result)


@pytest.mark.parametrize("alter,problem", [
    ("other_service", "live traffic not established"),
    ("unknown_incumbent", "incumbent revision absent"),
    ("multiple", "stage record of the candidate missing"),
])
def test_a_foreign_service_or_a_broken_record_cannot_select_a_target(tmp_path, monkeypatch, capsys, alter, problem):
    import test_phase12_rollback_decision as d

    data, scope, manifest = _bound_api(tmp_path)
    if alter == "other_service":
        data["live"] = d.live(d.WEB)
    else:
        files = data["record_files"]
        name = max(files)
        latest = json.loads(files[name])
        if alter == "unknown_incumbent":
            latest["services"][0]["stage"]["incumbent"]["revision"] = "invalid"
        else:
            latest["services"].append({"service": d.WEB})
        files[name] = json.dumps(latest)
        scope["records_tree"] = _pin(files)
    code, result = _call_plan(monkeypatch, capsys, data, scope, manifest, operator=True)
    assert code == 4 and result["decision"] == "rollback"
    assert "refused: " + problem in result["problems"]


@pytest.mark.parametrize("offset", [0, 1])
def test_plan_observation_end_may_be_now_but_never_in_the_future(tmp_path, monkeypatch, capsys, offset):
    import test_phase12_rollback_decision as d

    data, scope, manifest = _bound_api(tmp_path)
    d.age_window(data, scope, d.NOW + d.timedelta(seconds=offset))
    scope["now"] = d.NOW
    code, report = _call_plan(monkeypatch, capsys, data, scope, manifest)
    assert code == (2 if offset else 0)
    assert report["problems"] == (["refused: arguments: --since and --until out of order or future"] if offset else [])


def test_the_api_containment_warning_does_not_describe_a_site_rollback(tmp_path, monkeypatch, capsys):
    data, scope, manifest = _split_case(tmp_path, "qcai-frontend")
    code, report = _call_plan(monkeypatch, capsys, data, scope, manifest, operator=True)
    assert code == 3 and report["plan"]
    assert not any("containment" in warning for warning in report["warnings"])


def test_the_printer_suppresses_a_revision_name_even_if_it_survives_a_refusal(tmp_path, monkeypatch, capsys):
    from dataclasses import replace
    from scripts import rollout_plan
    import test_phase12_rollback_decision as d

    data, scope, _ = _bound_api(tmp_path)
    assess = rollout_plan.decide

    def with_stale_target(*args, **kwargs):
        result = assess(*args, **kwargs)
        assert result.target.code == 4 and result.target.revision is None
        result.target = replace(result.target, revision=d.sides()[1][0])
        return result

    monkeypatch.setattr(rollout_plan, "decide", with_stale_target)
    code, report = _call_plan(monkeypatch, capsys, data, scope, None, operator=True)
    assert code == 4 and report["decision"] == "rollback"
    assert report["problems"] == ["refused: the incumbent's manifest not established"]
    assert not report["plan"] and report["record"] is None


def _damage_measurement_side(data, side, fault):
    import test_phase12_rollback_decision as d

    lines = data["export"]["lines"]
    revision = data["supplied_slis"][side]["revision"]
    if fault == "text":
        lines.append({"timestamp": d.utc(d.START), "resource": {"labels": {"revision_name": revision}},
                      "textPayload": "private-marker"})
    elif fault in ("missing", "foreign"):
        versions = {"cloud_run_revision": revision}
        if fault == "foreign":
            versions["commit"] = "9"*40
        lines.append({"time": d.utc(d.START), "event": "other", "versions": versions})
    elif fault == "no_lines":
        lines[:] = [row for row in lines if row["versions"]["cloud_run_revision"] != revision or row["event"] == "startup"]
    elif fault == "startup_only":
        lines[:] = lines[:1]
    elif fault == "absent":
        data["export"] = d.MISSING
    else:
        assert fault == "none"


@pytest.mark.parametrize("fault", ["none", "absent", "missing", "foreign", "text", "no_lines", "startup_only"])
def test_a_bound_outside_miss_survives_a_partly_established_candidate(tmp_path, monkeypatch, capsys, fault):
    import test_phase12_rollback_decision as d

    data, scope, manifest = _bound_api(tmp_path)
    data["supplied_slis"]["rows"]["correct-abstention"]["candidate"]["value"] = "0/1"
    _damage_measurement_side(data, "candidate", fault)
    code, result = _call_plan(monkeypatch, capsys, data, scope, manifest)
    assert code == 3 and result["decision"] == "rollback"
    assert result["cause"] == "ot_sli_miss" and result["breached"] == {"ot_sli_miss": ["correct-abstention"]}
    assert ("evidence_missing" in result["causes"]) is (fault != "none")
    assert result["plan"] == [_expected_command(d.API, d.sides()[1][0])]
    assert result["record"]["slis"]["correct-abstention"] == {"candidate": "0/1", "incumbent": "19/20"}
    if fault not in ("none", "absent"):
        assert "refused: service levels not fully measured" in result["problems"]
    if fault == "missing":
        assert result["record"]["slis"]["api-availability"] == {
            "candidate": {"not_measured": "not_established"}, "incumbent": "1/1"}
        _write_and_replay(tmp_path, monkeypatch, capsys, data, scope, result)


@pytest.mark.parametrize("name,value,cause", [
    ("frontend-ready-availability", "0/1", "ot_sli_miss"),
    ("correct-abstention", "0/1", "ot_sli_miss"),
    ("panel-availability", "0/1", "ot_sli_miss"),
    ("escalation-share", "11/100", "hold_sli_miss"),
    ("residual-error", "1/1", "evidence_missing"),
])
def test_all_bound_outside_rows_survive_an_unattributed_candidate_line(tmp_path, monkeypatch, capsys, name, value, cause):
    data, scope, manifest = _bound_api(tmp_path)
    data["supplied_slis"]["rows"][name]["candidate"]["value"] = value
    _damage_measurement_side(data, "candidate", "text")
    code, report = _call_plan(monkeypatch, capsys, data, scope, manifest)
    assert code == (3 if cause == "ot_sli_miss" else 1)
    assert report["cause"] == cause and "evidence_missing" in report["causes"]
    assert report["breached"] == ({} if cause == "evidence_missing" else {cause: [name]})
    for metric, pair in data["supplied_slis"]["rows"].items():
        assert report["record"]["slis"][metric] == {side: item["value"] for side, item in pair.items()}


@pytest.mark.parametrize("fault", ["missing", "no_lines"])
@pytest.mark.parametrize("native_miss", [False, True])
def test_unestablished_incumbent_does_not_turn_a_shared_miss_into_a_command(
        tmp_path, monkeypatch, capsys, fault, native_miss):
    data, scope, manifest = _bound_api(tmp_path)
    for side in ("candidate", "incumbent"):
        data["supplied_slis"]["rows"]["correct-abstention"][side]["value"] = "0/1"
    _damage_measurement_side(data, "incumbent", fault)
    if native_miss:
        data["export"]["lines"][1]["status"] = data["export"]["lines"][2]["status"] = 500
    code, report = _call_plan(monkeypatch, capsys, data, scope, manifest)
    assert "evidence_missing" in report["causes"] and "shared_ot_miss" in report["causes"]
    assert "refused: service levels not fully measured" in report["problems"]
    expected = {"shared_ot_miss": ["correct-abstention"]}
    if native_miss:
        expected["ot_sli_miss"] = ["api-availability"]
        assert code == 3 and report["cause"] == "ot_sli_miss" and len(report["plan"]) == 1
    else:
        assert code == 1 and report["cause"] == "shared_ot_miss" and not report["plan"]
        assert report["record"]["outcome"] == "held"
    assert report["breached"] == expected
    assert report["record"]["slis"]["api-availability"] == {
        "candidate": "100/101" if native_miss else "1/1", "incumbent": {"not_measured": "not_established"}}
    if fault == "no_lines" and not native_miss:
        _write_and_replay(tmp_path, monkeypatch, capsys, data, scope, report)


@pytest.mark.parametrize("side", ["candidate", "incumbent"])
def test_text_only_site_export_still_counts_the_supplied_readiness_miss(tmp_path, monkeypatch, capsys, side):
    import test_phase12_rollback_decision as d

    data, scope, manifest = _split_case(tmp_path, d.WEB)
    data["supplied_slis"] = json.loads(json.dumps(d.supplied()).replace(d.API, d.WEB))
    data["supplied_slis"]["rows"]["frontend-ready-availability"]["candidate"]["value"] = "0/1"
    data["export"] = {"since": d.utc(d.START - d.timedelta(hours=2)), "until": d.utc(d.END), "lines": []}
    _damage_measurement_side(data, side, "text")
    code, report = _call_plan(monkeypatch, capsys, data, scope, manifest)
    assert code == 3 and report["decision"] == "rollback" and "evidence_missing" in report["causes"]
    assert report["breached"] == {"ot_sli_miss": ["frontend-ready-availability"]}
    assert report["plan"] == [_expected_command(d.WEB, d.sides(d.WEB)[1][0])]


@pytest.mark.parametrize("damage", ["empty", "severity", "column", "trailing", "date"])
@pytest.mark.parametrize("trigger", ["candidate", "none", "invalid", "foreign"])
def test_damaged_index_cannot_hide_a_valid_stop_or_authorize_a_malformed_one(
        tmp_path, monkeypatch, capsys, damage, trigger):
    import test_phase12_rollback_decision as d

    data, scope, manifest = _bound_api(tmp_path)
    report = data["operator_statement"]
    stop = {"trigger": "secret_in_logs", "attribution": "candidate", "incident": "INC-2027-01-12"}
    if trigger != "none":
        report["triggers"].append(stop)
    if trigger == "invalid":
        report["triggers"].append(dict(stop, incident="private-marker"))
    if trigger == "foreign":
        report["candidate"] = d.identity(d.sides()[1])
    valid = d.INDEX + d.incident("2027-01-12")
    damaged = {"empty": "", "severity": valid.replace("SEV-1", "SEV-3"),
               "column": valid.replace("synthetic", "a | b"), "trailing": valid + "incomplete\n",
               "date": valid.replace("2027-01-12", "2027-02-31")}[damage]
    monkeypatch.setattr(d, "INDEX", damaged)
    parsed = d.read_statement(report, damaged)
    assert not {"privacy", "open_sev1", "covers"}.intersection(parsed.values)
    code, result = _call_plan(monkeypatch, capsys, data, scope, manifest)
    if trigger in ("candidate", "none"):
        assert "refused: operator_statement: malformed: index" in result["problems"]
    if trigger == "candidate":
        assert code == 3 and result["cause"] == "stop_the_line" and len(result["plan"]) == 1
        assert result["record"]["stop_basis"] == [{"trigger": "secret_in_logs", "basis": "statement"}]
    else:
        assert code == 1 and result["decision"] == "hold" and not result["plan"]
        assert "stop_the_line" not in result["causes"]


@pytest.mark.parametrize("conflict", ["commit", "digest", "both", "different_revision"])
def test_first_shadow_consults_the_committed_revision_identity(monkeypatch, capsys, conflict):
    import test_phase12_rollback_decision as d
    import test_phase12_stage_records as t
    from test_phase12_stage_rules import rename
    from app.services.rollout.stage_order import assess_stage_order

    data, scope = _before_split("shadow")
    package = d.load_config_package(d.DEFAULT_PACKAGE_PATH, governed=True)
    stage = t._example(package, "shadow")
    new, old = d.sides()
    revision = new[0] if conflict != "different_revision" else d.API + "-00050-abc"
    rename(stage["candidate"], new[1] if conflict == "digest" else "6"*40,
           new[2] if conflict == "commit" else "sha256:"+"7"*64, revision)
    rename(stage["incumbent"], old[1], old[2], old[0])
    row = t._build(package, stage, t._observation(stage, d.OPENED))
    data["record_files"] = t._packet([row])
    scope["records_tree"] = _pin(data["record_files"])
    order = assess_stage_order([row], service=d.API, environment="development", **d.identity(new))
    code, report = _call_plan(monkeypatch, capsys, data, scope, None)
    assert report["record"] is None and report["plan"] == []
    if conflict == "different_revision":
        assert code == 0 and report["decision"] == "promote" and report["problems"] == []
    else:
        assert "candidate revision has conflicting identity" in order["problems"]
        assert code == 1 and report["decision"] == "hold"
        assert "refused: candidate revision has conflicting identity" in report["problems"]


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("distinct", [False, True])
def test_conflicting_copy_from_another_revision_cannot_confirm_a_stop(tmp_path, monkeypatch, capsys, reverse, distinct):
    import test_phase12_rollback_decision as d

    data, scope, manifest = _bound_api(tmp_path)
    package = d.load_config_package(d.DEFAULT_PACKAGE_PATH, governed=True)
    copies = []
    for i, side in enumerate(d.sides()):
        payload = d.log(package, side, d.START, "gateway.stopped", origin="instance", reason="secret_in_logs")
        copies.append({"jsonPayload": payload, "timestamp": payload["time"], "logName": "test",
                       "insertId": str(i) if distinct else "same"})
    data["export"]["lines"].extend(reversed(copies) if reverse else copies)
    code, report = _call_plan(monkeypatch, capsys, data, scope, manifest)
    if distinct:
        assert code == 3 and report["cause"] == "stop_the_line" and len(report["plan"]) == 1
    else:
        assert code == 1 and report["decision"] == "hold" and not report["plan"]
        assert "refused: export: conflicting event export identity" in report["problems"]


def test_an_earlier_zero_snapshot_suffices_when_the_newest_record_is_also_zero(monkeypatch, capsys):
    import test_phase12_rollback_decision as d

    data, scope = _before_split("internal")
    files = data["record_files"]
    latest = json.loads(files.pop(max(files)))
    stamp = d.NOW - d.timedelta(minutes=10)
    latest["recorded_utc"] = d.utc(stamp)
    files[d.utc(stamp).replace(":", "") + ".json"] = json.dumps(latest)
    scope["records_tree"] = _pin(files)
    data["live"]["observed_utc"] = d.utc(stamp - d.timedelta(minutes=1))
    code, report = _call_plan(monkeypatch, capsys, data, scope, None, operator=True)
    assert code == 3 and report["decision"] == "rollback" and report["plan"] == []
    assert "refused: live traffic not established" not in report["problems"]


def _extra_requests(data, side, count, *, method="GET", route="/search", status=200, latency=20):
    import test_phase12_rollback_decision as d

    lines = data["export"]["lines"]
    stamp = d.START + d.timedelta(seconds=len(lines))
    for i in range(count):
        lines.append({
            "time": d.utc(stamp + d.timedelta(seconds=i)),
            "versions": dict(lines[0]["versions"], commit=side[1], cloud_run_revision=side[0]),
            "event": "http.request", "method": method, "route": route, "status": status, "latency_ms": latency,
        })


@pytest.mark.parametrize("index,method,route,status", [
    (0, "PROPFIND", "unmatched", 404), (1, "PROPFIND", "unmatched", 404),
    (0, "PROPFIND", "/search", 405), (0, "REPORT", "/tutor/turns", 405),
])
def test_real_extension_requests_do_not_hold_a_clean_canary(tmp_path, monkeypatch, capsys, index, method, route, status):
    import test_phase12_rollback_decision as d

    data, scope, manifest = _bound_api(tmp_path)
    _extra_requests(data, d.sides()[index], 1, method=method, route=route, status=status)
    code, result = _call_plan(monkeypatch, capsys, data, scope, manifest)
    assert code == 0 and result["decision"] == "promote"
    assert result["record"]["answer_requests"] == 200 and not result["problems"]


@pytest.mark.parametrize("extra", [False, True])
def test_an_incumbent_propfind_cannot_turn_a_shared_miss_into_a_rollback(tmp_path, monkeypatch, capsys, extra):
    import test_phase12_rollback_decision as d

    data, scope, manifest = _bound_api(tmp_path)
    new, old = d.sides()
    _extra_requests(data, new, 30, latency=9000)
    # Each revision already has one fast search. One slow search in 19 is a p95 miss.
    _extra_requests(data, old, 17)
    _extra_requests(data, old, 1, latency=9000)
    if extra:
        _extra_requests(data, old, 1, method="PROPFIND", status=405)
    code, result = _call_plan(monkeypatch, capsys, data, scope, manifest)
    assert code == 1 and result["decision"] == "hold" and not result["plan"]
    assert result["causes"] == ["shared_ot_miss"]
    assert result["breached"] == {"shared_ot_miss": ["latency-p95-search"]}
    assert result["record"]["slis"]["latency-p95-search"] == {"candidate": "9000/1", "incumbent": "9000/1"}


@pytest.mark.parametrize("case", ["candidate", "shared", "success"])
def test_missing_methods_preserve_observed_server_errors(tmp_path, monkeypatch, capsys, case):
    import test_phase12_rollback_decision as d

    data, scope, manifest = _bound_api(tmp_path)
    new, old = d.sides()
    if case == "shared":
        _extra_requests(data, new, 60, status=500)
        _extra_requests(data, old, 60, method=None, status=500)
    elif case == "candidate":
        _extra_requests(data, new, 60, method=None, status=500)
    else:
        _extra_requests(data, new, 1, method=None)
    code, result = _call_plan(monkeypatch, capsys, data, scope, manifest)
    assert "evidence_missing" in result["causes"]
    assert code == (3 if case == "candidate" else 1)
    assert result["plan"] == ([_expected_command(d.API, old[0])] if case == "candidate" else [])
    if case == "success":
        assert result["decision"] == "hold" and not result["breached"]
    else:
        cause = "shared_ot_miss" if case == "shared" else "ot_sli_miss"
        assert result["breached"] == {cause: ["api-availability"]}


@pytest.mark.parametrize("metric", ["v3-queue-age", "latency-p95-search", "verification-completion"])
@pytest.mark.parametrize("damaged", [False, True])
def test_extreme_numbers_never_hide_a_confirmed_miss(tmp_path, monkeypatch, capsys, metric, damaged):
    import test_phase12_rollback_decision as d

    data, scope, manifest = _bound_api(tmp_path)
    lines = data["export"]["lines"]
    side = d.sides()[0]
    if metric == "v3-queue-age":
        for age in ([259201, 10**70] if damaged else [259201]):
            lines.append(dict(next(row for row in lines if row["event"] == "v3.status"),
                              queue={"open": 1, "age_p90_s": age}))
    elif metric == "latency-p95-search":
        _extra_requests(data, side, 30, latency=9000)
        if damaged:
            _extra_requests(data, side, 3, latency=10**70)
    else:
        run = next(row for row in lines if row["event"] == "tutor.v2.run")
        lines.append(dict(run, completed=False))
        if damaged:
            for seconds in (1, 2):
                lines.append(dict(run, time=d.utc(d.START + d.timedelta(seconds=seconds)), cost_units=9*10**4299))
    code, result = _call_plan(monkeypatch, capsys, data, scope, manifest)
    if metric == "v3-queue-age":
        assert code == 1 and result["decision"] == "hold" and not result["plan"]
        assert result["breached"] == {"shared_ot_miss": [metric]}
        assert result["causes"] == ["shared_ot_miss"]
        return
    assert code == 3 and result["decision"] == "rollback"
    assert result["plan"] == [_expected_command(d.API, d.sides()[1][0])]
    cause = "eg_sli_miss" if metric == "verification-completion" else "ot_sli_miss"
    assert result["breached"] == {cause: [metric]}
    assert ("evidence_missing" in result["causes"]) is (damaged and metric == "verification-completion")
    assert "refused: service level report malformed" not in result["problems"]


@pytest.mark.parametrize("case", [
    "commit", "digest", "both", "earlier", "same_identity", "other_name", "other_environment",
])
def test_first_shadow_checks_incumbent_identities_in_the_same_scope(monkeypatch, capsys, case):
    import test_phase12_rollback_decision as d
    import test_phase12_stage_records as t
    from test_phase12_stage_rules import rename

    data, scope = _before_split("shadow")
    package = d.load_config_package(d.DEFAULT_PACKAGE_PATH, governed=True)
    new, old = d.sides()
    stage = t._example(package, "shadow")
    rename(stage["candidate"], old[1], old[2], old[0])
    rename(stage["incumbent"], new[1] if case in ("digest", "same_identity") else "6"*40,
           new[2] if case in ("commit", "same_identity") else "sha256:"+"7"*64,
           new[0] if case != "other_name" else d.API+"-00022-old")
    if case == "other_environment":
        stage["environment"] = "staging"
    rows = [t._build(package, stage, t._observation(stage, d.OPENED))]
    if case == "earlier":
        later = t._example(package, "shadow")
        rename(later["candidate"], "8"*40, "sha256:"+"9"*64, d.API + "-00023-new")
        rename(later["incumbent"], old[1], old[2], old[0])
        rows.append(t._build(package, later, t._observation(later, d.OPENED + d.timedelta(seconds=1))))
    data["record_files"] = t._packet(rows)
    scope["records_tree"] = _pin(data["record_files"])
    code, result = _call_plan(monkeypatch, capsys, data, scope, None)
    assert not result["plan"] and result["record"] is None
    if case in ("commit", "digest", "both", "earlier"):
        assert code == 1 and result["decision"] == "hold"
        assert "refused: candidate revision has conflicting identity" in result["problems"]
    else:
        assert code == 0 and result["decision"] == "promote" and not result["problems"]
