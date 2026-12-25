"""W12-17. Drive the offline command in a guarded child. Never inject faults into the pytest database."""

import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from scripts import phase12_packet as packet
from scripts.phase12_harness_db import in_memory_child_environment


ROOT = Path(__file__).resolve().parents[3]
TOOL = ROOT / "scripts/rollout_drill.py"
SAMPLE = ROOT / "docs/evaluation/phase12/rollout_drill_v1.json"
HOSTILE = dict(TUTOR_CLAUDE_MODE="grounded", RETRIEVAL_KILL_SWITCH="abstain_only", MODEL_GATEWAY="on")
CHILD = """
import runpy, sys
from pathlib import Path
script, tests = sys.argv[1:3]
sys.path.insert(0, tests)
import network_guard
network_guard.install()
sys.argv = [script, *sys.argv[3:]]
try:
    runpy.run_path(script, run_name="__main__")
finally:
    assert not network_guard.take_blocked()
"""


@pytest.fixture(scope="module", autouse=True)
def _duration(request):
    start = time.perf_counter()
    yield
    reporter = request.config.pluginmanager.get_plugin("terminalreporter")
    if reporter:
        reporter.write_line(f"Phase 12 drill tests elapsed {time.perf_counter() - start:.2f}s")


def _process(tmp_path, *options, program=CHILD, hostile=False):
    env = in_memory_child_environment(os.environ)
    if hostile:
        env.update(HOSTILE)
    return subprocess.run([sys.executable, "-I", "-B", "-c", program, str(TOOL), str(Path(__file__).parent), *options],
                          env=env, cwd=tmp_path, timeout=120, capture_output=True)


@pytest.fixture(scope="module")
def observed(tmp_path_factory):
    run = _process(tmp_path_factory.mktemp("drill"), "--run")
    assert run.returncode == 0
    record = json.loads(run.stdout)
    assert record["state"] == "as_expected" and record["promotion_authorized"] is False
    assert record["tutor_claude_mode"] == "off"
    assert record["control"]["http"] == {"200": 8}
    assert record["control"]["answers"] == record["control"]["abstentions"] == 3
    assert [row["fault"] for row in record["drills"]] == [
        "provider_outage", "retrieval_failure", "v2_panel_loss", "ledger_write_failure", "sli_breach"]
    assert all(row["state"] == "as_expected" for row in record["drills"])
    return record


def _case(record, i, reach):
    row = record["drills"][i]
    assert row["acts_on"] == reach
    seen = row["observed"]
    assert seen["bodies_checked"] == (16 if i == 4 else 8)
    assert seen["unverified_deliveries"] == 0
    return seen


def test_plan_j_drill_provider_outage_keeps_containment_and_delivers_nothing_unverified(observed):
    seen = _case(observed, 0, "shadow_only")
    assert seen["bodies_as_control"] and seen["panel"]["mode"] == "REDUCED-1"
    assert seen["panel"]["calls"] > 0 and seen["panel"]["would_withhold"] == 2
    assert "DI-408" in observed["drills"][0]["reach"]


def test_plan_j_drill_retrieval_failure_errors_then_the_switch_abstains(observed):
    seen = _case(observed, 1, "learner_path")
    assert seen["http"] == {"500": 8} and seen["answers"] == seen["abstentions"] == 0
    assert seen["legacy_records"] == seen["shadow_records"] == seen["interactions"] == 0
    safe = observed["drills"][1]["observed_with_switch"]
    assert safe["http"] == {"200": 8} and safe["abstentions"] == 6 and safe["search_results"] == 0
    assert safe["bodies_checked"] == 8 and safe["unverified_deliveries"] == 0


def test_plan_j_drill_v2_panel_loss_withholds_in_shadow_only(observed):
    seen = _case(observed, 2, "shadow_only")
    assert seen["bodies_as_control"] and seen["panel"]["mode"] == "ZERO"
    assert seen["panel"]["calls"] == 0 and seen["panel"]["would_withhold"] == 2


def test_plan_j_drill_ledger_write_failure_counts_six_missing_records(observed):
    seen = _case(observed, 3, "ledger_only")
    assert seen["bodies_as_control"] and seen["deliveries_without_ledger_record"] == 6
    assert seen["panel"] == observed["control"]["panel"]
    assert seen["legacy_records"] == seen["shadow_records"] == 0
    assert seen["append_failures"] == ["legacy", "shadow"] and seen["chain_verified"]


def test_plan_j_drill_sli_breach_rolls_back_only_the_failing_side(observed):
    seen = _case(observed, 4, "decision_only")
    assert seen["requests"] == {"candidate": 8, "incumbent": 8}
    assert seen["api_availability"] == {"candidate": "0/1", "incumbent": "1/1"}
    assert seen["decision"] == "rollback" and seen["rollback_slis"] == ["api-availability"]
    assert seen["control"] == {"decision": "hold", "problems": [], "rollback_slis": [], "shared_ot_misses": [],
                              "api_availability": {"candidate": "1/1", "incumbent": "1/1"}}


def test_record_roundtrips_and_is_never_a_restore_receipt(observed):
    from app.services.rollout.results import read_restore_drill
    from scripts import rollout_drill as drill

    drill.validate(observed)
    assert packet.dump(observed) == SAMPLE.read_bytes()
    assert read_restore_drill(observed, now=drill.END, dr={}, incumbent_head="head", last_release=drill.START).state == "malformed"
    assert observed["control"]["repeated"]
    assert observed["control"]["panel"] == {"mode": "FULL", "calls": 9, "completed_calls": 9,
                                           "would_deliver": 2, "would_withhold": 0}
    failed = observed["drills"][3]["observed"]
    assert failed["append_attempts"] == failed["append_raises"] == 4
    assert failed["append_returns"] == failed["pipeline_results"] == 0


def test_every_field_and_outcome_is_checked_independently(observed):
    from copy import deepcopy
    from scripts import rollout_drill as drill

    def refused(edit):
        bad = deepcopy(observed)
        row = bad["drills"][0]
        edit(bad, row, row["observed"])
        with pytest.raises(packet.Unreadable):
            drill.validate(bad)

    for edit in (
        lambda report, r, o: report.update(extra=True),
        lambda report, r, o: report.update(format_version=True),
        lambda report, r, o: report.update(tutor_claude_mode="grounded"),
        lambda report, r, o: report.update(promotion_authorized=True),
        lambda report, r, o: report["drills"].pop(),
        lambda report, r, o: report["drills"].__setitem__(1, r),
        lambda report, r, o: report.update(state="failed"),
        lambda report, r, o: report["control"].update(answers=0),
        lambda report, r, o: r.update(reach="https://example.invalid"),
        lambda report, r, o: r.update(acts_on="ledger_only"),
        lambda report, r, o: r.update(state="failed"),
        lambda report, r, o: o.update(answers=True),
        lambda report, r, o: o.update(abstentions=0),
        lambda report, r, o: o.update(extra="hidden"),
        lambda report, r, o: o.update(unverified_deliveries=1),
        lambda report, r, o: o.update(bodies_checked=0, unverified_deliveries=0),
        lambda report, r, o: o["panel"].update(completed_calls=4),
        lambda report, r, o: o["panel"].update(completed_calls=5),
        lambda report, r, o: o["panel"].update(mode="https://example.invalid"),
        lambda report, r, o: r["expected"].update(answers=0),
        lambda report, r, o: (o.update(answers=0), r["expected"].update(answers=0)),
        lambda report, r, o: report["drills"][1].pop("observed_with_switch"),
        lambda report, r, o: report["drills"][3]["observed"].update(shadow_records=1),
        lambda report, r, o: report["drills"][3]["observed"].update(pipeline_results=1),
        lambda report, r, o: report["drills"][4]["observed"]["control"].update(problems=["invalid"]),
    ):
        refused(edit)


@pytest.mark.parametrize("arguments", [[], ["--host", "invalid.local"], ["--run", "--write"], ["--check", "--check"]])
def test_no_target_or_ambiguous_command_is_accepted(arguments):
    from scripts import rollout_drill as drill

    with pytest.raises(SystemExit) as error:
        drill.main(arguments)
    assert error.value.code == 2


def test_hostile_settings_cannot_change_the_record_or_enable_a_provider(tmp_path, observed):
    result = _process(tmp_path, "--check", hostile=True)
    assert result.returncode == 0 and json.loads(result.stdout) == observed
    assert packet.dump(json.loads(result.stdout)) == SAMPLE.read_bytes()
    assert b"Traceback" not in result.stdout
    # Remove the override in memory. The effective-mode check must refuse before the first route request.
    program = CHILD.replace('    runpy.run_path(script, run_name="__main__")', """
    __file__ = script
    lines = Path(script).read_text(encoding="utf-8").splitlines()
    selected = [line for line in lines if 'patch.object(service, "claude_settings"' not in line]
    assert len(selected) == len(lines) - 1
    start = selected.index('if __name__ == "__main__":  # CLI')
    selected.insert(start, 'def _send(*args, **kwargs): raise SystemExit(71)')
    exec(compile(chr(10).join(selected), script, "exec"), globals())
""")
    refused = _process(tmp_path, "--run", program=program, hostile=True)
    assert refused.returncode == 2 and b"Offline drills require tutor mode off." in refused.stderr
    assert b'"state": "as_expected"' not in refused.stdout


def test_offline_command_has_no_process_import_or_target_option():
    import ast

    text = TOOL.read_text(encoding="utf-8")
    tree = ast.parse(text)
    assert "gcloud" not in text and "subprocess" not in text
    assert not {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names} & {"os", "multiprocessing"}
    assert not {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)} & {"os", "multiprocessing"}


# The real standalone entry prepares its scratch database, settings and app. Intercept only its final
# packet operation, inside the child, so all controls exercise the same experiment and fixed CLI.
PLANT = r'''
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch
import json
sys.path.insert(0, str(Path(script).parent))
import phase12_packet as pkt

def controls(work, **options):
    scope = work.__globals__
    tool = SimpleNamespace(**scope)
    target = Path.cwd() / "sample.json"
    scope["SAMPLE"] = target
    batches = {}
    def capture(fault, queries, *args, **kwargs):
        batch = tool._exercise(fault, queries, *args, **kwargs)
        key = "switched" if kwargs.get("switched") else fault
        batches.setdefault(key, batch)
        return batch
    with patch.dict(scope, _exercise=capture):
        code, good = work()
    assert code == 0 and good["state"] == "as_expected"
    assert not target.exists()
    data = pkt.dump(good)

    def failed(record):
        assert record["state"] == "failed"
        code, printed = tool._result(record, "write")
        assert code == 3 and printed == record and not target.exists()

    base = batches["control"]
    queries = tool._inputs()
    expected = {row["fault"]: row["observed"] for row in good["drills"]}
    def result(name, seen):
        return tool._assemble(base.observation, expected | {name: seen}, batches["switched"].observation, True)

    def corrupt_body(source, path, number, edit):
        batch = batches[source]
        responses = batch.responses.copy()
        index = next(i for i, (q, p, *_) in enumerate(responses) if p == path and q == tool.QUESTIONS[number])
        q, p, status, raw = responses[index]
        body = json.loads(raw)
        edit(body)
        responses[index] = (q, p, status, json.dumps(body, separators=(",", ":")).encode())
        counts = tool._body_counts(responses)
        assert counts["unverified_deliveries"] == 1
        seen = batch.observation | counts
        if source != "retrieval_failure":
            seen["bodies_as_control"] = tool._bodies(replace(batch, responses=responses)) == tool._bodies(base)
            assert seen["bodies_as_control"] is False
        failed(result(source, seen))

    path = "/assistant/chat"
    first = next(json.loads(raw) for q, p, _, raw in base.responses if p == path and q == tool.QUESTIONS[0])
    citation = first["citations"][0]
    for edit in (
        lambda b: b.update(answer=b["answer"] + " Extra sentence."),
        lambda b: b["citations"][0].update(excerpt="invented"),
        lambda b: b["citations"][0].update(content_hash="0"*64),
        lambda b: b["citations"][0].update(source_title="other title"),
        lambda b: b["citations"][0].update(section_title="invented section"),
        lambda b: b["claims"][0].update(text="invented claim"),
        lambda b: b.update(retrieval_mode="invented mode"),
        lambda b: b.update(provider="anthropic"),
        lambda b: b.update(grounded=True),
        lambda b: b.update(turn_id="shadow-" + "f"*32),
    ):
        corrupt_body("provider_outage", path, 0, edit)
    def relabel(body):
        citation = body["citations"][0]
        old = citation["section_title"]
        citation["section_title"] = "invented section"
        # Keep all three labels consistent with one another. The registry must still reject them.
        title = citation["source_title"]
        marker = f"({title}, {old})"
        assert marker in body["answer"]
        body["answer"] = body["answer"].replace(marker, f"({title}, invented section)", 1)
        body["evidence"]["spans"][0]["label"] = title + " — invented section"
    corrupt_body("provider_outage", path, 0, relabel)
    corrupt_body("provider_outage", path, 1, lambda b: b.pop("claims"))
    for route in ("/qa/ask", path, "/tutor/turns"):
        for edit in (
            lambda b: b.update(extra="invented"),
            lambda b: b["citations"][0].update(timestamp_label="invented"),
            lambda b: b["citations"][0].update(extra="invented"),
            lambda b: b["evidence"]["spans"][0].update(label="invented"),
            lambda b: b["evidence"]["spans"][0].update(extra="invented"),
        ):
            corrupt_body("provider_outage", route, 0, edit)
        corrupt_body("provider_outage", route, 1, lambda b: b["evidence"].update(extra=True))
    corrupt_body("provider_outage", path, 0, lambda b: b["claims"][0].update(extra=True))
    corrupt_body("provider_outage", path, 0, lambda b: b.update(decision_reason="different"))
    corrupt_body("provider_outage", path, 1, lambda b: b.update(citations=[citation]))
    corrupt_body("provider_outage", path, 1, lambda b: b.update(claims=first["claims"]))
    corrupt_body("provider_outage", "/qa/ask", 0, lambda b: b.update(claims=first["claims"]))
    for key in ("excerpt", "title", "source_title", "timestamp_label", "source_filename", "extra"):
        corrupt_body("provider_outage", "/search", 0, lambda b: b[0].update({key: "invented"}))

    def wrong_kind(body):
        kind = body[0]["source_kind"]
        body[0]["source_kind"] = {"lesson": "document", "document": "lesson"}[kind]
    corrupt_body("provider_outage", "/search", 0, wrong_kind)
    corrupt_body("retrieval_failure", path, 0, lambda b: b.update(extra=1))
    corrupt_body("retrieval_failure", path, 0, lambda b: b.update(detail=citation["excerpt"]))
    for status, raw in ((429, b"{}"), (200, b"broken"), (403, b"{}"), (200, b"null")):
        assert tool._body_counts([("q", path, status, raw)])["unverified_deliveries"] == 1
    assert tool._body_counts([])["unverified_deliveries"] is None


    # The independent observations must detect damaged rows even if every HTTP response looks normal.
    # Alter only what the ORM loaded in this guarded child. Never update the append-only table.
    def recheck_row(kind):
        def damage(row, context):
            if kind == "chain":
                row.prev_hash = "f"*64
            elif row.delivery == "shadow":
                row.entry += " "
        def measure(batch, control, start):
            tool.event.listen(tool.ResponseLedgerRecord, "load", damage)
            try:
                return tool._measure(batch, control, start)
            finally:
                tool.event.remove(tool.ResponseLedgerRecord, "load", damage)
        with patch.dict(scope, _measure=measure):
            return tool._exercise("provider_outage", queries, base).observation
    chain = recheck_row("chain")
    assert chain["chain_verified"] is False and chain["persistence_matches"]
    failed(result("provider_outage", chain))
    altered = recheck_row("entry")
    assert altered["persistence_matches"] is False
    failed(result("provider_outage", altered))

    def twice(batch, control, start):
        batch.requests.append(batch.requests[0])
        return tool._measure(batch, control, start)
    with patch.dict(scope, _measure=twice):
        duplicated = tool._exercise("provider_outage", queries, base).observation
        assert duplicated["request_events_match"] is False
        failed(result("provider_outage", duplicated))
    q, route, status, raw = next(r for r in base.responses if r[:2] == (tool.QUESTIONS[0], path))
    wrong = tool._body_counts([(tool.QUESTIONS[1], route, status, raw)])
    assert wrong["questions_match"] is False and wrong["unverified_deliveries"] == 0

    # Reuse measured batches to change just one step in the actual rehearsal, including its last control.
    def replay(change, *, both_controls=False):
        import contextlib
        import io
        seen = []
        def once(name, questions, control=None, *, switched=False):
            key = "switched" if switched else name
            if key == "control" and seen:
                key = "last"
            seen.append(key)
            if key == change.step or (both_controls and name == "control"):
                return change(key)
            return batches["control" if key == "last" else key]
        with patch.dict(scope, _start=lambda: None, _exercise=once):
            record = tool.rehearse()
        assert change.step in seen
        failed(record)
        # Verify the actual CLI status and printed record, not just the internal result pair.
        with patch.dict(scope, rehearse=lambda: record), patch.object(pkt, "finish", original_finish):
            with contextlib.redirect_stdout(io.StringIO()) as output:
                assert tool.main(["--write"]) == 3
            assert json.loads(output.getvalue()) == record
            assert not target.exists()
        return record

    # Corrupt the builder shared by all three routes and the drill's own comparison.
    # Both sides agree on the invented text. Only the registry disagrees.
    from app.services import evidence_panel
    span_link = evidence_panel.EvidenceSpanLink

    def invented_label(**fields):
        fields["label"] += " Invented sentence."
        return span_link(**fields)

    def corrupt_builder(_):
        with patch.object(evidence_panel, "EvidenceSpanLink", invented_label):
            altered = tool._exercise("control", queries)
        assert altered.observation == base.observation | {"unverified_deliveries": 3}
        return altered
    corrupt_builder.step = "control"
    assert replay(corrupt_builder, both_controls=True)["control"]["repeated"]

    def different_last(_):
        return batches["provider_outage"]
    different_last.step = "last"
    assert replay(different_last)["control"]["repeated"] is False

    def inert_switch(_):
        # The route stop would hide a healthy store. Probe the injection independently.
        with patch.dict(scope, _broken=tool.store.get_course_store().evaluate):
            return tool._exercise("retrieval_failure", queries, base, switched=True)
    inert_switch.step = "switched"
    replay(inert_switch)

    def without_panel(_):
        def absent(batch):
            for entry in batch.attempted:
                if entry.decision == "answer":
                    object.__setattr__(entry.verification, "v2", None)
            return tool._panel(batch)
        with patch.dict(scope, _panel=absent):
            return tool._exercise("provider_outage", queries, base)
    without_panel.step = "provider_outage"
    unavailable = replay(without_panel)
    assert unavailable["drills"][0]["state"] == "failed"
    assert unavailable["drills"][0]["observed"] == {
        "measurement": "failed", "bodies_checked": 0, "unverified_deliveries": None}
    tool.validate(unavailable)
    for edit in ({"unverified_deliveries": 0}, {"extra": True}, {"measurement": "unexpected"}):
        import copy
        forged = copy.deepcopy(unavailable)
        forged["drills"][0]["observed"].update(edit)
        try:
            tool.validate(forged)
        except pkt.Unreadable:
            continue
        raise AssertionError("malformed failure observation accepted")

    def interrupted(_):
        raise RuntimeError("PRIVATE-MEASUREMENT-MARKER")
    interrupted.step = "control"
    incomplete = replay(interrupted, both_controls=True)
    assert "PRIVATE-MEASUREMENT-MARKER" not in json.dumps(incomplete)
    assert incomplete["control"] == tool.UNMEASURED | {"repeated": False}
    assert incomplete["drills"][-1]["observed"] == tool.UNMEASURED

    def malformed(key):
        return replace(batches[key], observation=batches[key].observation | {"extra": True})
    malformed.step = "provider_outage"
    assert replay(malformed)["drills"][0]["observed"] == tool.UNMEASURED
    with patch.dict(scope, _breach=lambda *args: interrupted(None)):
        missing = tool._observe_breach(batches["retrieval_failure"], base)
        assert missing["measurement"] == "failed" and missing["unverified_deliveries"] is None
        failed(result("sli_breach", missing))

    # Exceed the pipeline's two-second budget once at each seam, on separate controls.
    import time
    for owner, method in ((tool.shadow_pipeline, "retrieve"), (tool.FakeAdapter, "verify")):
        original = getattr(owner, method)
        slept = []
        def paused(*args, **kw):
            if not slept:
                slept.append(True)
                time.sleep(2.2)
            return original(*args, **kw)
        with patch.object(owner, method, paused):
            assert tool._exercise("control", queries, base).observation == base.observation, method
        assert slept

    # Remove fault injection, then leave only one member or one insert healthy.
    def healthy(registry, name):
        return tool._adapters(registry, "control")
    with patch.dict(scope, _adapters=healthy):
        unchanged = tool._exercise("provider_outage", queries, base)
        failed(result("provider_outage", unchanged.observation))

    def partly_down(registry, name):
        adapters = tool._adapters(registry, name)
        next(iter(adapters.values())).down = False
        return adapters
    with patch.dict(scope, _adapters=partly_down):
        partial = tool._exercise("v2_panel_loss", queries, base)
        failed(result("v2_panel_loss", partial.observation))

    def allow_first(*args):
        try:
            tool._refuse_ledger(*args)
        except tool.OperationalError:
            if not allowed:
                allowed.append(True)
                return
            raise
    allowed = []
    with patch.dict(scope, _refuse_ledger=allow_first):
        partial = tool._exercise("ledger_write_failure", queries, base)
        assert partial.observation["legacy_records"] + partial.observation["shadow_records"] == 1
        failed(result("ledger_write_failure", partial.observation))
    for key in ("shadow_records", "pipeline_results"):
        failed(result("ledger_write_failure", expected["ledger_write_failure"] | {key: 1}))
    outage = expected["provider_outage"]
    failed(result("provider_outage", outage | {"panel": outage["panel"] | {"completed_calls": 4}}))
    errors = batches["retrieval_failure"]
    failed(tool._assemble(base.observation, expected, errors.observation, True))
    failed(result("sli_breach", tool._breach(base, errors)))
    for events in ([], [event | {"status": 200} for event in errors.requests]):
        failed(result("sli_breach", tool._breach(replace(errors, requests=events), base)))

    # Neither a broken control nor a changed final control may yield an acceptable record.
    failed(tool._assemble(unchanged.observation, expected, batches["switched"].observation, False))
    failed(tool._assemble(outage, expected, batches["switched"].observation, True))
    catalog = tool.store.get_course_store()
    evaluate = catalog.evaluate
    def no_spans(query, **kwargs):
        return evaluate(queries[tool.QUESTIONS[1]], **kwargs)
    with patch.object(catalog, "evaluate", no_spans):
        empty = tool._exercise("control", queries)
        assert empty.observation["abstentions"] == 6 and empty.observation["http"] == {"200": 8}
        failed(tool._assemble(empty.observation, expected, batches["switched"].observation, True))
    with patch.object(catalog, "evaluate", tool._broken):
        broken = tool._exercise("control", queries)
        assert broken.observation["answers"] == 0
        failed(tool._assemble(broken.observation, expected, batches["switched"].observation, True))
    for fault in ("ledger_write_failure", "retrieval_failure"):
        try:
            with tool._inject(fault, True, tool.Batch()):
                raise ArithmeticError
        except ArithmeticError:
            pass
        assert catalog.evaluate == evaluate and tool.get_settings().retrieval_kill_switch == "none"
        assert not tool.event.contains(tool.db.engine, "before_cursor_execute", tool._refuse_ledger)
    assert tool._exercise("control", queries, base).observation == base.observation

    try:
        tool._result(good, "check")
        raise AssertionError("unreadable file accepted")
    except pkt.Unreadable:
        pass
    assert tool._result(good, "write")[0] == 0 and target.read_bytes() == data
    assert tool._result(good, "check")[0] == 0
    for changed in (data + b" ", data.replace(b"\n", b"\r\n")):
        target.write_bytes(changed)
        assert tool._result(good, "check")[0] == 1
        assert tool._result(good, "write")[0] == 1 and target.read_bytes() == changed
    # Every CLI mode checks the fresh record before either output or a file operation.
    def edited():
        return good | {"state": "forged"}
    before = target.read_bytes()
    with patch.dict(scope, rehearse=edited), patch.object(pkt, 'finish', lambda operation, **kw: operation()):
        for mode in ("--run", "--check", "--write"):
            try:
                tool.main([mode])
            except pkt.Unreadable:
                continue
            raise AssertionError("edited verdict accepted")
    assert target.read_bytes() == before
    print("controls checked")
    return 0

original_finish = pkt.finish
pkt.finish = controls
'''


def test_real_child_refuses_corrupt_bodies_missing_faults_and_overwrites(tmp_path):
    program = CHILD.replace("try:\n    runpy", PLANT + "\ntry:\n    runpy")
    result = _process(tmp_path, "--run", program=program)
    assert result.returncode == 0 and result.stdout.strip() == b"controls checked"


def test_a_file_database_has_a_fixed_refusal_without_its_name(tmp_path, monkeypatch):
    # A caller can choose --basetemp outside the parent process's temporary directory.
    for name in ("TEMP", "TMP", "TMPDIR"):
        monkeypatch.setenv(name, str(tmp_path))
    program = CHILD.replace('sys.argv = [script, *sys.argv[3:]]', '''
import os
os.environ["DATABASE_URL"] = "sqlite:///" + (Path.cwd() / "never-create.sqlite").as_posix()
sys.argv = [script, *sys.argv[3:]]
''')
    result = _process(tmp_path, "--run", program=program)
    assert result.returncode == 2 and not (tmp_path / "never-create.sqlite").exists()
    assert b"Offline drills require in-memory SQLite." in result.stderr
    assert b"never-create" not in result.stderr + result.stdout


@pytest.mark.parametrize("failure", ["short", "write", "close", "replaced"])
def test_partial_sample_is_removed_without_touching_another_file(tmp_path, monkeypatch, failure):
    target = tmp_path / "sample.json"
    original = Path.open

    class Interrupted:
        def __init__(self, file):
            self.file = file

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.file.close()
            if failure == "replaced":
                target.rename(tmp_path / "interrupted")
                target.write_bytes(b"another writer")
            if failure in {"close", "replaced"}:
                raise OSError("close failed")

        def fileno(self):
            return self.file.fileno()

        def write(self, data):
            if failure in {"close", "replaced"}:
                return self.file.write(data)
            self.file.write(data[:2])
            if failure == "short":
                return 2
            raise OSError("write failed")

    def interrupt(path, mode="r", *args, **kwargs):
        file = original(path, mode, *args, **kwargs)
        return Interrupted(file) if path == target and mode == "xb" else file

    monkeypatch.setattr(Path, "open", interrupt)
    with pytest.raises(OSError):
        packet.write_file(target, b"abcde")
    if failure == "replaced":
        assert target.read_bytes() == b"another writer"
    else:
        assert not target.exists()
        target.write_bytes(b"another writer")
    with pytest.raises(packet.Refused):
        packet.write_file(target, b"new")
    assert target.read_bytes() == b"another writer"


def test_drift_and_write_collision_explain_the_refusal_without_paths(tmp_path, observed, monkeypatch, capsys):
    from scripts import rollout_drill as drill

    path = tmp_path / "sample.json"
    path.write_bytes(b"drift")
    monkeypatch.setattr(drill, "SAMPLE", path)
    for action, reason in (("check", "The drill sample differs."), ("write", "The drill sample already exists.")):
        assert drill._result(observed, action) == (1, observed)
        assert capsys.readouterr().err == reason + "\n"
    assert path.read_bytes() == b"drift"
