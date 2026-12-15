"""Phase 12 entry, acceptance coverage and evidence attribution."""

import ast
import hashlib
import json
import re
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[3]
SPEC = ROOT / "docs/architecture/phase12-implementation-spec.md"
STRATEGY = ROOT / "docs/testing/test-strategy.md"
STRATEGY_HEADING = "## Phase 12 acceptance map (plan Phase 12 J and K)"
MAP_HEADER = "| Item | Mechanism | Required observation | Mutation to detect | Deferred evidence |"
PLAN_ITEMS = (
    "AC-12-1", "AC-12-2", "AC-12-3", "AC-12-4", "AC-12-5", "AC-12-6",
    "J-shadow", "J-soak", "J-smoke", "J-drills", "G", "H", "I", "L", "D5",
)
HAND_BACK_FIELDS = (
    "Branch", "Package", "Shared files edited", "Verification", "AC map", "Mechanism vs deferred",
    "PD and DI rows", "Cloud surface", "Settings", "Records", "CI steps", "Preventive rules",
    "Rules that no longer fit", "Stopped items", "Exit", "Review status",
)
TRACE_HEADER = "| Test module | Declaration | Reason |"
INHERITED = ROOT / "docs/evaluation/phase12/inherited_contract_v1.json"
INTEGRATION_BASE = "b90f981898876a36f9a61c18e06126f922a21a08"
# Phase 12's own registry names (section 10). The override keys of the rollout flags derive from PHASE12_FLAGS.
PHASE12_EVENTS: frozenset[str] = frozenset()
PROTECTIVE_OVERRIDE_KEYS = frozenset({"retrieval_kill_switch_abstain_only"})
NARRATIVE = re.compile(
    r"\b(?:corrected|superseded|revised|renamed|replaced|removed|marked|added|until|since) in "
    r"(?:Phase \d+ )?(?:spec )?18\.\d|\b(?:until|since) (?:Phase \d+ )?(?:spec )?18\.\d"
    r"|first wording|spec-time|kept as history|\bthis (?:said|(?:comment|docstring|row|line|bullet|listing) said)\b"
    r"|^\s*History:", re.IGNORECASE | re.MULTILINE,
)


def _table(text: str, header: str) -> list[list[str]]:
    lines = text.splitlines()
    assert lines.count(header) == 1
    index = lines.index(header)
    assert re.fullmatch(r"\|(?:[-:]+\|)+", lines[index + 1])
    rows = []
    for line in lines[index + 2:]:
        if not line.startswith("|"):
            break
        cells = [cell.strip() for cell in re.split(r"(?<!\\)\|", line)[1:-1]]
        assert len(cells) == header.count("|") - 1 and all(cells), line
        rows.append(cells)
    return rows


def test_phase12_entry_spec_has_all_sections_and_one_review_register():
    spec = SPEC.read_text(encoding="utf-8")
    assert re.findall(r"^## (\d+)\.", spec, re.MULTILINE) == [str(i) for i in range(19)]
    review = spec.split("## 18. Review history\n", 1)[1]
    assert not re.search(r"^#+ ", review, re.MULTILINE)
    rows = _table(review, "| Round | Commit | Findings fixed (one line each, with their tests) |")
    assert rows[0][0] == "Spec (pre-code)"
    assert len({r[0] for r in rows}) == len(rows)
    shared = _table(spec, "| Row | File or boundary | Permitted change and integration rule |")
    assert [r[0] for r in shared] == list(map(str, range(1, 32)))


def test_phase12_entry_sli_inventory_matches_the_shipped_operations_contract():
    package = json.loads((ROOT / "apps/api/app/config_package/v11.json").read_bytes())
    spec = SPEC.read_text(encoding="utf-8")
    actual = _table(spec, "| Phase 11 SLI ID | Class | Export window | Unit |")
    expected = [
        [f"`{entry['id']}`", entry["class"],
         ", ".join(f"{key}={value}" for key, value in entry["window"].items()), entry["objective"]["unit"]]
        for entry in package["operations"]["slo"]["entries"]
    ]
    assert actual == expected
    assert len({r[0] for r in actual}) == len(actual)


def test_phase12_acceptance_map_matches_strategy_and_identifies_deferred_evidence():
    spec = SPEC.read_text(encoding="utf-8")
    strategy = STRATEGY.read_text(encoding="utf-8")
    assert strategy.count(STRATEGY_HEADING) == 1
    phase = strategy.split(STRATEGY_HEADING, 1)[1].split("\n## ", 1)[0]
    obligations = _table(spec, MAP_HEADER)
    assert obligations == _table(phase, MAP_HEADER)
    assert tuple(row[0] for row in obligations) == PLAN_ITEMS
    assert phase.count("**Exit gate.**") == 1
    gate = phase.split("**Exit gate.**", 1)[1].splitlines()[0]
    assert "DI-400" in gate and "`phase12_exit_passed` false" in gate
    deferred = {row[0] for row in _table(spec, "| # | Item | Who | State |")}
    for item, _, observation, mutation, evidence in obligations:
        refs = set(re.findall(r"DI-\d+", evidence))
        assert refs and refs <= deferred, item
        assert observation != mutation, item
    inherited_header = "| Criterion | Inherited test under `apps/api/tests/` | Scope at entry |"
    inherited = _table(spec, inherited_header)
    assert inherited == _table(phase, inherited_header)
    assert tuple(row[0] for row in inherited) == PLAN_ITEMS[:6]
    for criterion, reference, _ in inherited:
        match = re.fullmatch(r"`(test_\w+\.py)::(test_\w+)`", reference)
        assert match, criterion
        source = Path(__file__).with_name(match[1]).read_bytes()
        names = {node.name for node in ast.parse(source).body if isinstance(node, ast.FunctionDef)}
        assert match[2] in names, criterion


def test_phase12_defaults_and_deferred_items_have_distinct_contiguous_ids():
    spec = SPEC.read_text(encoding="utf-8")
    defaults = _table(spec, "| # | Decision | Plan text | Default applied | Where |")
    assert 17 <= len(defaults) <= 50
    assert [r[0] for r in defaults] == [f"PD-{n}" for n in range(250, 250 + len(defaults))]
    decisions = _table(spec, "| # | Item | Who | State |")
    assert 20 <= len(decisions) <= 100
    assert [r[0] for r in decisions] == [f"DI-{n}" for n in range(400, 400 + len(decisions))]
    register = spec.split("### 16.2 Deferred items\n", 1)[1].split("\n## ", 1)[0]
    assert re.findall(r"^\| (DI-\d+) \|", register, re.MULTILINE) == [r[0] for r in decisions]
    by_id = {row[0]: row for row in decisions}
    for row in decisions:
        assert row[3] in {"Open", "Deferred", "Handed over", "Stopped", "Closed"}
        if row[3] == "Closed":
            assert re.search(r"Closed \d{4}-\d{2}-\d{2} (?:by|because|after|with) .+", row[1])
        else:
            assert "Blocked by:" in row[1], row[0]
    assert by_id["DI-400"][3] == "Open"
    for word in ("CUSUM", "X6", "AC-12-4", "AC-12-5"):
        assert word in by_id["DI-409"][1], word


def test_phase12_handback_requires_all_fields_in_order():
    section = SPEC.read_text(encoding="utf-8").split("### 17.2 Hand-back fields\n", 1)[1].split("\n## ", 1)[0]
    fields = re.findall(r"^- \*\*([^*]+)\.\*\* \S.+$", section, re.MULTILINE)
    assert tuple(fields) == HAND_BACK_FIELDS


def test_phase12_entry_keeps_production_acceptance_open():
    spec = SPEC.read_text(encoding="utf-8")
    phase = STRATEGY.read_text(encoding="utf-8").split(STRATEGY_HEADING, 1)[1].split("\n## ", 1)[0]
    assert "The Phase 12 exit remains open under DI-400" in spec
    assert "Steady state when AC-12-1 to AC-12-6 pass for two release cycles." in spec
    claim = re.compile(r"(?:AC-12-[1-6]|Phase 12 exit)\s+(?:has\s+)?passed\b|phase12_exit_passed[`\x22\s]*[:=]\s*true\b", re.I)
    for text in (spec, phase):
        assert not claim.search(text)
    assert "Grounded AI response" in spec and "P2-12-D-42" in spec


def test_phase12_spec_and_strategy_name_every_test_module():
    spec = SPEC.read_text(encoding="utf-8").split("### 13.2 Test modules\n", 1)[1].split("\n### ", 1)[0]
    strategy = STRATEGY.read_text(encoding="utf-8").split(STRATEGY_HEADING, 1)[1]
    expected = {path.relative_to(ROOT).as_posix() for path in (ROOT / "apps/api/tests").glob("test_phase12_*.py")}
    expected.add("apps/api/tests/rollout_fakes.py")
    recorded = re.findall(r"`(apps/api/tests/(?:test_phase12_\w+|rollout_fakes)\.py)`", spec)
    rows = _table(strategy, "| Test module | Coverage |")
    actual = [path.strip("`") for path, _ in rows]
    assert set(recorded) == set(actual) == expected
    assert len(recorded) == len(actual) == len(expected)
    assert all(len(description) >= 100 for _, description in rows)


def test_phase12_canary_defaults_match_their_numbered_spec_rows():
    from app.services.rollout.rollback_freeze import FREEZE_AFTER
    from app.services.rollout.stage_order import STAGE_PERCENT
    from app.services.rollout.triggers import MINIMUM_ANSWER_REQUESTS, MINIMUM_SOAK, SAMPLE_DEADLINE

    defaults = {row[0]: row[3] for row in _table(SPEC.read_text(encoding="utf-8"),
                                                "| # | Decision | Plan text | Default applied | Where |")}
    assert defaults["PD-254"].startswith(f"{STAGE_PERCENT['canary']}% to the canary revision")
    soak = defaults["PD-255"]
    assert f"at least {MINIMUM_SOAK.total_seconds() / 3600:g} h" in soak
    assert f"at least {MINIMUM_ANSWER_REQUESTS} canary requests" in soak
    assert f"within {SAMPLE_DEADLINE.days} days" in soak
    assert defaults["PD-258"].startswith(f"{FREEZE_AFTER}, counted per service")


def _phase12_override_keys():
    from app.core.phase12_settings import PHASE12_FLAGS

    flags = {f"{name}_{value}" for name, (values, _) in PHASE12_FLAGS.items() for value in values if value != "off"}
    return flags | PROTECTIVE_OVERRIDE_KEYS


def test_phase12_event_fields_are_documented_in_spec_section_10():
    from app.core.log_events import EVENTS, SECURITY_EVENT_TYPES
    from scripts.rollout_guard import CHART_EVENTS, STOP_EVENT, STOP_EVENT_TYPE

    registered_keys = SECURITY_EVENT_TYPES["config.override"]
    registered_events = EVENTS.keys() | SECURITY_EVENT_TYPES.keys()
    phase12_keys = _phase12_override_keys()
    assert phase12_keys <= registered_keys and PHASE12_EVENTS <= registered_events
    # An override key cannot authorize an event of the same name, or vice versa.
    for registered, declared in ((registered_keys, phase12_keys), (registered_events, PHASE12_EVENTS)):
        rollout = {name for name in registered if name.startswith("rollout")}
        assert rollout <= declared, rollout - declared
    assert "reason" in EVENTS["retrieval.decision"]
    section = SPEC.read_text(encoding="utf-8").split("## 10. ", 1)[1].split("\n## ", 1)[0]
    consumed = {*CHART_EVENTS, STOP_EVENT, STOP_EVENT_TYPE, "retrieval.decision"}
    assert all(f"`{name}`" in section for name in phase12_keys | PHASE12_EVENTS | consumed)


@pytest.mark.parametrize("kind", ["registered event", "override detail", "undocumented flag", "unregistered key"])
def test_phase12_documentation_guard_catches_an_undeclared_or_undocumented_rollout_name(monkeypatch, kind):
    from app.core import phase12_settings
    from app.core.log_events import EVENTS, SECURITY_EVENT_TYPES

    overrides = SECURITY_EVENT_TYPES["config.override"]
    if kind == "registered event":
        monkeypatch.setitem(EVENTS, "rollout.synthetic_name", frozenset())
    elif kind == "override detail":
        monkeypatch.setitem(SECURITY_EVENT_TYPES, "config.override", overrides | {"rollout_synthetic_on"})
    elif kind == "undocumented flag":
        # Declared and registered, but section 10 does not name it.
        monkeypatch.setitem(phase12_settings.PHASE12_FLAGS, "rollout_synthetic", (("off", "on"), "off"))
        monkeypatch.setitem(SECURITY_EVENT_TYPES, "config.override", overrides | {"rollout_synthetic_on"})
    else:
        # Section 10 names `retrieval_kill_switch`, but no override records it.
        keys = PROTECTIVE_OVERRIDE_KEYS | {"retrieval_kill_switch"}
        monkeypatch.setitem(_phase12_override_keys.__globals__, "PROTECTIVE_OVERRIDE_KEYS", keys)
    with pytest.raises(AssertionError):
        test_phase12_event_fields_are_documented_in_spec_section_10()


def test_phase12_a_declared_override_does_not_authorize_a_rollout_event(monkeypatch):
    from app.core.log_events import EVENTS

    assert "rollout_smoke_on" in _phase12_override_keys()
    monkeypatch.setitem(EVENTS, "rollout_smoke_on", frozenset())
    with pytest.raises(AssertionError):
        test_phase12_event_fields_are_documented_in_spec_section_10()


@pytest.mark.parametrize("kind", ["registered event", "override detail"])
def test_phase12_documentation_guard_leaves_later_main_track_names_to_main(monkeypatch, kind):
    from app.core.log_events import EVENTS, SECURITY_EVENT_TYPES

    if kind == "registered event":
        monkeypatch.setitem(EVENTS, "main_track.synthetic_name", frozenset())
    else:
        overrides = SECURITY_EVENT_TYPES["config.override"]
        monkeypatch.setitem(SECURITY_EVENT_TYPES, "config.override", overrides | {"main_track_synthetic_on"})
    test_phase12_event_fields_are_documented_in_spec_section_10()


def _inherited_test_changes(contract):
    from scripts.refresh_test_baseline import module_path
    from test_phase8_docs import _test_source_symbols

    changed = set()
    for key, digest in contract["module_digests"].items():
        path = module_path(ROOT, key)
        # A module removed after the base has no declarations, so each base declaration needs its deletion trace.
        current = _test_source_symbols(key, path.read_text(encoding="utf-8")) if path.exists() else {}
        original = contract["traced_originals"].get(key, {})
        # Reconstruct the original declaration map. A traced addition had no base fingerprint.
        restored = current.copy()
        for name, fingerprint in original.items():
            if fingerprint is None:
                restored.pop(name, None)
            else:
                restored[name] = fingerprint
        actual = hashlib.sha256(json.dumps(restored, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        assert actual == digest, f"untraced inherited test edits in {key}"
        changed.update((path.relative_to(ROOT).as_posix(), name)
                       for name, fingerprint in original.items() if current.get(name) != fingerprint)
    return changed


def _base_blobs(base, paths):
    queries = "".join(f"{base}:{path}\n" for path in paths)
    raw = subprocess.check_output(["git", "cat-file", "--batch"], input=queries.encode(), cwd=ROOT)
    result = {}
    offset = 0
    for path in paths:
        end = raw.index(b"\n", offset)
        oid, kind, size = raw[offset:end].split()
        assert kind == b"blob", path
        offset = end + 1
        result[path] = (oid.decode(), raw[offset:offset + int(size)])
        offset += int(size) + 1
    assert offset == len(raw)
    return result


def _contract_from_base(base, trace):
    from scripts.refresh_test_baseline import module_path
    from test_phase8_docs import _test_source_symbols

    baseline_path = "apps/api/tests/data/phase8_shared_baseline_v1.json"
    baseline_blob, baseline_data = _base_blobs(base, [baseline_path])[baseline_path]
    pinned = json.loads(baseline_data)
    modules = sorted((pinned["test_symbols"].keys() | pinned["main_test_symbols"].keys()) - set(pinned["removed_on_main"]))
    paths = [module_path(ROOT, key).relative_to(ROOT).as_posix() for key in modules]
    event_path = "apps/api/app/core/log_events.py"
    sources = _base_blobs(base, [*paths, event_path])
    digests, originals = {}, {}
    traced = {(path.strip("`"), name.strip("`")) for path, name, _ in trace}
    for key, path in zip(modules, paths, strict=True):
        source = sources[path][1].decode("utf-8").replace("\r\n", "\n")
        symbols = _test_source_symbols(key, source)
        digests[key] = hashlib.sha256(json.dumps(symbols, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        prior = {name: symbols.get(name) for row_path, name in traced if row_path == path}
        if prior:
            originals[key] = prior

    tables = {node.target.id: node.value for node in ast.parse(sources[event_path][1]).body
              if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)}
    event_names = sorted({key.value for table in ("EVENTS", "SECURITY_EVENT_TYPES") for key in tables[table].keys})
    security = tables["SECURITY_EVENT_TYPES"]
    override = next(value for key, value in zip(security.keys, security.values, strict=True) if key.value == "config.override")
    return {"base": base, "baseline_blob": baseline_blob, "module_digests": digests, "traced_originals": originals,
            "event_names": event_names, "override_keys": sorted(ast.literal_eval(override.args[0]))}


def test_phase12_inherited_test_edits_equal_both_trace_tables():
    contract = json.loads(INHERITED.read_bytes())
    assert contract["base"] == INTEGRATION_BASE
    spec = SPEC.read_text(encoding="utf-8")
    strategy = STRATEGY.read_text(encoding="utf-8").split(STRATEGY_HEADING, 1)[1]
    trace = _table(spec, TRACE_HEADER)
    assert trace == _table(strategy, TRACE_HEADER)
    rows = [(path.strip("`"), name.strip("`")) for path, name, _ in trace]
    assert len(rows) == len(set(rows)), "a declaration has more than one trace row"
    assert set(rows) == _inherited_test_changes(contract)
    base = subprocess.run(["git", "cat-file", "-e", INTEGRATION_BASE + "^{commit}"], cwd=ROOT, capture_output=True)
    if base.returncode == 0:
        assert _contract_from_base(INTEGRATION_BASE, trace) == contract
    else:
        assert subprocess.check_output(["git", "rev-parse", "--is-shallow-repository"], cwd=ROOT).strip() == b"true"


def test_phase12_trace_tables_refuse_a_duplicated_row(monkeypatch):
    read_text = Path.read_text

    def duplicated(path, *args, **kwargs):
        text = read_text(path, *args, **kwargs)
        if path in (SPEC, STRATEGY):
            lines = text.splitlines(keepends=True)
            row = lines.index(TRACE_HEADER + "\n") + 2
            lines.insert(row, lines[row])
            text = "".join(lines)
        return text

    monkeypatch.setattr(Path, "read_text", duplicated)
    with pytest.raises(AssertionError, match="more than one trace row"):
        test_phase12_inherited_test_edits_equal_both_trace_tables()


def test_phase12_inherited_guard_detects_an_edit_outside_the_override_module(monkeypatch):
    import test_phase8_docs

    source_symbols = test_phase8_docs._test_source_symbols

    def changed_symbols(key, source):
        symbols = source_symbols(key, source)
        if key == "test_tutor_warmup.py":
            name = next(iter(symbols))
            symbols[name] = "0" * 64
        return symbols

    monkeypatch.setattr(test_phase8_docs, "_test_source_symbols", changed_symbols)
    with pytest.raises(AssertionError, match="untraced inherited test edits in test_tutor_warmup.py"):
        test_phase12_inherited_test_edits_equal_both_trace_tables()


def test_phase12_authoritative_text_states_current_behavior():
    paths = (SPEC, ROOT / "infra/cloudrun/deployment.md", ROOT / "infra/cloudrun/observability.md")
    for path in paths:
        text = path.read_text(encoding="utf-8")
        if path != SPEC:
            text = text.split("\n## Phase 12", 1)[1]
        assert not NARRATIVE.search(text), path.name
    assert not NARRATIVE.search(STRATEGY.read_text(encoding="utf-8").split(STRATEGY_HEADING, 1)[1])


def test_slice_12_1_keeps_the_version_3_writer_and_defers_stage_records():
    writer = ast.parse((ROOT / "scripts/deployment_record.py").read_bytes())
    version = [node.value.value for node in writer.body if isinstance(node, ast.Assign)
               and any(isinstance(target, ast.Name) and target.id == "RECORD_VERSION" for target in node.targets)]
    assert version == [3]
    spec = SPEC.read_text(encoding="utf-8")
    state = spec.split("**Implementation state.**", 1)[1].split("\n\n", 1)[0]
    assert "`RECORD_VERSION` at 3" in state and "writes nothing under `deploy/records/`" in state
    algorithms = spec.split("## 4. Algorithms\n", 1)[1].split("\n## ", 1)[0]
    runbook = (ROOT / "infra/cloudrun/deployment.md").read_text(encoding="utf-8").split("\n## Phase 12", 1)[1]
    for text in (algorithms, runbook):
        assert "DI-198" in text and "before the version-4 writer lands" in text
        assert "clearing record of its own" in text and "version-3 split record" in text
        assert "not a Phase 12 stage record" in text
        assert "No split, canary, stage or clearing record" not in text


def test_phase12_runbook_append_preserves_the_11a_heading_adjacency():
    deployment = (ROOT / "infra/cloudrun/deployment.md").read_text(encoding="utf-8")
    headings = re.findall(r"(?m)^## .+$", deployment)
    operations = "## Phase 11 operations core (slice 11-A): defaults, refusals, start-up and rollback"
    recovery = "## Phase 11: disaster recovery and the migrations in the image (slice 11-A)"
    index = headings.index(operations)
    assert headings.count(operations) == headings.count(recovery) == 1
    assert headings[index + 1] == recovery
    assert headings[-1] == "## Phase 12: progressive rollout"


def test_phase12_protective_override_runbook_keeps_containment_on():
    key = "retrieval_kill_switch_abstain_only"
    runbook = (ROOT / "infra/cloudrun/runbooks/config-override.md").read_text(encoding="utf-8")
    section = runbook.split("## Mitigate\n", 1)[1].split("\n## ", 1)[0]
    assert f"`{key}`" in section and "Keep containment active" in section
    assert "incident lead" in section
    observability = (ROOT / "infra/cloudrun/observability.md").read_text(encoding="utf-8").split("\n## Phase 12", 1)[1]
    assert "`config-override`" in observability and "incident lead" in observability


def test_phase12_retrieval_responses_and_ledger_keep_the_inherited_reason():
    text = SPEC.read_text(encoding="utf-8")
    retrieval = text.split("## 9. ", 1)[1].split("\n## ", 1)[0]
    monitoring = text.split("## 10. ", 1)[1].split("\n## ", 1)[0]
    assert "`no_match`" in retrieval and "`retrieval_kill_switch`" in retrieval
    assert "Shadow and ledger rows retain `no_match`" in monitoring
    assert "`config.override` identifies the active setting" in monitoring


def test_phase12_review_evidence_is_dated_and_names_the_reviewed_commits():
    text = SPEC.read_text(encoding="utf-8")
    verification = text.split("### 17.1 ", 1)[1].split("\n### ", 1)[0]
    assert re.search(r"2026-12-0[56].*a9cf202.*bb4cb0b", verification)
    assert "47666659144" in verification and "failed" in verification
    history = _table(text.split("## 18. Review history\n", 1)[1],
                     "| Round | Commit | Findings fixed (one line each, with their tests) |")
    original = next(row for row in history if row[0] == "Slice 12-1 lead review")
    assert all(commit in original[1] for commit in ("37e70b3", "a9cf202", "bb4cb0b"))
    work = text.split("## 7. ", 1)[1].split("\n## ", 1)[0]
    for key in ("W12-05,", "W12-07 "):
        row = next(line for line in work.splitlines() if line.startswith(f"| {key}"))
        assert "§0.1" in row


def test_slice_12_1_tracks_the_stage_record_and_11d_reader_dependencies():
    rows = {row[0]: row for row in _table(SPEC.read_text(encoding="utf-8"), "| # | Item | Who | State |")}
    assert rows["DI-422"][3] == "Deferred" and "P2-12-D-44" in rows["DI-422"][1]
    assert rows["DI-424"][3] == "Closed" and "37bbffc" in rows["DI-424"][1]
    assert all(term in rows["DI-424"][1] for term in ("DI-198", "stage-record PR"))


def test_inherited_contract_cannot_add_an_event_to_the_integration_base(monkeypatch):
    readable = subprocess.run(["git", "cat-file", "-e", INTEGRATION_BASE + "^{commit}"], cwd=ROOT, capture_output=True)
    if readable.returncode:
        pytest.skip("integration base absent in shallow checkout")
    read_bytes = Path.read_bytes
    contract = json.loads(read_bytes(INHERITED))
    contract["event_names"].append("example.base_registration")

    def modified(path):
        return json.dumps(contract).encode() if path == INHERITED else read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", modified)
    with pytest.raises(AssertionError):
        test_phase12_inherited_test_edits_equal_both_trace_tables()


def test_slice_12_1_records_recheck_totals_and_merge_procedure():
    text = SPEC.read_text(encoding="utf-8")
    verification = text.split("### 17.1 ", 1)[1].split("### 17.2 ", 1)[0]
    assert all(term in verification for term in ("6867", "6228", "47696484289", "7cc3a1b"))
    history = _table(text.split("## 18. Review history", 1)[1],
                     "| Round | Commit | Findings fixed (one line each, with their tests) |")
    recheck = next(row for row in history if row[0] == "Slice 12-1 lead recheck")
    assert all(term in recheck[1] for term in ("3cefe22", "7cc3a1b"))
    identified = next(row for row in history if row[0] == "Slice 12-1 recheck of identified deliveries")
    assert "`6885bac`" in identified[1]
    latest_commits = set(re.findall(r"\b[0-9a-f]{7,40}\b", history[-1][1]))
    evidenced_commits = set(re.findall(r"\b[0-9a-f]{7,40}\b", verification))
    assert latest_commits and latest_commits <= evidenced_commits, latest_commits - evidenced_commits

    run = next((p for p in verification.split("\n\n") if "48700275520" in p), "")
    assert all(term in run for term in ("2026-12-10", "6885bac", "6872", "6233", "6232", "orjson",
                                        "check_supply_chain_pins.py --check", "check_supply_chain_pins.py --prove",
                                        "requirements.lock", "check_sbom.py"))
    trace = text.split("\n### 13.3 ", 1)[1].split("\n### ", 1)[0]
    assert "For each main merge, set `INTEGRATION_BASE` to the main commit being merged" in trace
    assert "regenerate the contract with `_contract_from_base` using the §13.3 trace" in trace
    assert "Run the per-declaration baseline helper for the Phase 12 additions and changes" in trace
    assert "After slice 12-1 merges" in trace and "keep the integration base fixed" in trace
    assert "both trace tables" in trace and "JSON null" in trace
    assert "A removed inherited module traces each of its base declarations as deleted" in trace
    assert "the comparison refuses an obsolete or duplicated row" in trace
    assert "A later main-track event or `config.override` key needs no Phase 12 change" in trace
    hosted = next((p for p in verification.split("\n\n") if "49414050988" in p), "")
    assert all(term in hosted for term in ("a09ab4bd", "5590cff", "7290", "6648", "check_supply_chain_pins.py --check",
                                           "check_supply_chain_pins.py --prove", "requirements.lock", "check_sbom.py",
                                           "audit-exceptions.json"))


def test_phase12_documents_replay_identity():
    text = SPEC.read_text(encoding="utf-8")
    scripts = text.split("\n## 12. ", 1)[1].split("\n## ", 1)[0]
    assert all(term in scripts for term in (
        "identical contents counts once", "earlier chart history and the soak window",
        "conflicting contents contributes no stop or chart evidence of its own",
        "Independent confirmed events remain usable", "incumbent stop event is excluded",
    ))


def test_phase12_di421_distinguishes_the_base_from_earlier_frontend_images():
    spec = SPEC.read_text(encoding="utf-8")
    requirements = spec.split("\n## 2. ", 1)[1].split("\n## ", 1)[0]
    row = next(line for line in STRATEGY.read_text(encoding="utf-8").splitlines()
               if line.startswith("| ") and "apps/api/tests/test_phase12_stage_build.py" in line)
    for text in (requirements, row):
        assert all(part in text for part in ("`/health`", "since DI-421", "/ready`", "GIT_SHA", "pre-DI-421", "commit"))
    assert "since AC-1-7" in requirements
    evidence = spec.split("\n### 13.5 ", 1)[1].split("\n## ", 1)[0]
    assert "pre-DI-421 frontend readiness body" in evidence and "has no `commit`" in evidence
    items = {item[0]: item for item in _table(spec, "| # | Item | Who | State |")}
    assert items["DI-421"][3] == "Closed" and "b90f981" in items["DI-421"][1]
    assert "pre-DI-421" in items["DI-421"][1]


def test_phase12_reviewed_main_edits_do_not_hide_a_second_change(monkeypatch):
    """A later PR may trace a new check without masking a change to its neighbour."""
    import test_phase8_docs

    key = "test_synthetic_probe.py"
    path = "apps/api/tests/" + key
    symbols = test_phase8_docs._test_source_symbols
    extra = "test_additional_probe_check"

    def blobs(base, paths):
        # The synthetic history exercises both full and shallow CI checkouts.
        if paths == ["apps/api/tests/data/phase8_shared_baseline_v1.json"]:
            data = {"test_symbols": {key: {}}, "main_test_symbols": {}, "removed_on_main": []}
            return {paths[0]: ("0" * 40, json.dumps(data).encode())}
        events = "apps/api/app/core/log_events.py"
        return {path: ("1" * 40, b"def existing(): pass\n"), events: ("2" * 40, (ROOT / events).read_bytes())}

    trace = [(path, name, "reviewed declaration") for name in ("existing", extra)]
    with monkeypatch.context() as patch:
        patch.setitem(_contract_from_base.__globals__, "_base_blobs", blobs)
        contract = _contract_from_base(INTEGRATION_BASE, trace)
    assert contract["traced_originals"][key][extra] is None
    for edited in ("def existing(): return 1\n", ""):
        candidate = edited + f"def {extra}(): pass\n"
        monkeypatch.setattr(test_phase8_docs, "_test_source_symbols", lambda k, _: symbols(k, candidate))
        assert _inherited_test_changes(contract) == {(path, "existing"), (path, extra)}
        candidate += "def unrelated(): pass\n"
        with pytest.raises(AssertionError, match="untraced inherited test edits"):
            _inherited_test_changes(contract)
    # A declaration back at its base state is not a change, so its remaining trace row no longer matches.
    candidate = f"def existing(): pass\ndef {extra}(): pass\n"
    monkeypatch.setattr(test_phase8_docs, "_test_source_symbols", lambda k, _: symbols(k, candidate))
    assert _inherited_test_changes(contract) == {(path, extra)}


def test_phase12_removed_inherited_module_needs_a_deletion_trace_per_declaration(monkeypatch):
    """A later main-track PR may remove an inherited module; each base declaration then traces its deletion."""
    key = "test_phase12_synthetic_removed_module.py"
    path = "apps/api/tests/" + key
    assert not (ROOT / path).exists()

    def blobs(base, paths):
        if paths == ["apps/api/tests/data/phase8_shared_baseline_v1.json"]:
            data = {"test_symbols": {key: {}}, "main_test_symbols": {}, "removed_on_main": []}
            return {paths[0]: ("0" * 40, json.dumps(data).encode())}
        events = "apps/api/app/core/log_events.py"
        source = b"def first(): pass\ndef second(): pass\n"
        return {path: ("1" * 40, source), events: ("2" * 40, (ROOT / events).read_bytes())}

    for traced, complete in (((), False), (("first",), False), (("first", "second"), True)):
        with monkeypatch.context() as patch:
            patch.setitem(_contract_from_base.__globals__, "_base_blobs", blobs)
            contract = _contract_from_base(INTEGRATION_BASE, [(path, name, "removed") for name in traced])
        if complete:
            assert _inherited_test_changes(contract) == {(path, "first"), (path, "second")}
        else:
            with pytest.raises(AssertionError, match="untraced inherited test edits"):
                _inherited_test_changes(contract)
