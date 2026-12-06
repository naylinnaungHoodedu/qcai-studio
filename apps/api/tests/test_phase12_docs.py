"""Phase 12 entry, acceptance coverage and evidence attribution."""

import ast
import hashlib
import json
import re
import subprocess
from pathlib import Path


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
OVERRIDE_PATH = "apps/api/tests/test_configuration_overrides.py"
ENTRY_OVERRIDE_BLOB = "0cb14e5077abb60db6a36c2cfc1bdeaf8640004e"
ENTRY_OVERRIDE_AST = "361dbd68e93c61ebdb12183ab5cbe3f11410bb032152466e72eb7eea75a5694a"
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
    recorded = re.findall(r"`(apps/api/tests/test_phase12_\w+\.py)`", spec)
    rows = _table(strategy, "| Test module | Coverage |")
    actual = [path.strip("`") for path, _ in rows if path.startswith("`apps/api/tests/test_phase12_")]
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


def test_phase12_event_fields_are_documented_in_spec_section_10():
    from app.core.log_events import EVENTS, SECURITY_EVENT_TYPES

    runtime = ast.parse((ROOT / "apps/api/app/main.py").read_bytes())
    function = next(node for node in runtime.body if isinstance(node, ast.FunctionDef)
                    and node.name == "_record_configuration_overrides")
    names = {node.elts[0].value for node in ast.walk(function) if isinstance(node, ast.Tuple)
             and len(node.elts) == 2 and isinstance(node.elts[0], ast.Constant)}
    phase12_keys = {name for name in names if name.startswith(("rollout_", "retrieval_kill_switch_"))}
    assert phase12_keys and phase12_keys <= SECURITY_EVENT_TYPES["config.override"]
    assert "reason" in EVENTS["retrieval.decision"]
    spec = SPEC.read_text(encoding="utf-8").split("## 10. ", 1)[1].split("\n## ", 1)[0]
    assert all(f"`{key}`" in spec for key in phase12_keys)
    for event in ("config.override", "retrieval.decision", "citations.unresolved_on_read", "tutor.ledger.appended",
                  "ranking.alarm", "ranking.sustained_alarm", "v3.x5_event"):
        assert f"`{event}`" in spec


def test_phase12_inherited_override_edits_equal_both_trace_tables():
    spec = SPEC.read_text(encoding="utf-8")
    strategy = STRATEGY.read_text(encoding="utf-8").split(STRATEGY_HEADING, 1)[1]
    trace = _table(spec, TRACE_HEADER)
    assert trace == _table(strategy, TRACE_HEADER)
    recorded = {(path.strip("`"), name.strip("`")) for path, name, _ in trace}
    current = ast.parse((ROOT / OVERRIDE_PATH).read_bytes())
    entry = subprocess.run(["git", "cat-file", "blob", ENTRY_OVERRIDE_BLOB], cwd=ROOT, capture_output=True, check=False)
    if entry.returncode == 0:
        from test_phase8_docs import _test_source_symbols

        before = _test_source_symbols(OVERRIDE_PATH, entry.stdout.decode("utf-8"))
        after = _test_source_symbols(OVERRIDE_PATH, (ROOT / OVERRIDE_PATH).read_text(encoding="utf-8"))
        assert recorded == {(OVERRIDE_PATH, key) for key in before.keys() | after.keys() if before.get(key) != after.get(key)}
    # Shallow checkouts may lack the old blob. Removing only the permitted keys
    # must reproduce the pinned entry AST, including unaffected declarations.
    changed = set()
    keys = {"REFUSED_RELAXATIONS": {"rollout_controller_plan", "rollout_cohort_on", "rollout_smoke_on",
                                    "rollout_audit_on", "rollout_refresh_on"},
            "SETTING_RELAXATIONS": {"retrieval_kill_switch_abstain_only"}}
    for node in current.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1 or not isinstance(node.targets[0], ast.Name):
            continue
        name = node.targets[0].id
        if name not in keys:
            continue
        present = [(k, value) for k, value in zip(node.value.keys, node.value.values, strict=True)
                   if k.value not in keys[name]]
        assert len(present) == len(node.value.keys) - len(keys[name])
        node.value.keys, node.value.values = map(list, zip(*present, strict=True))
        changed.add((OVERRIDE_PATH, name))
    assert changed == recorded
    assert hashlib.sha256(ast.dump(current).encode()).hexdigest() == ENTRY_OVERRIDE_AST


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
    assert "before DI-198 is on main and the version-4 writer has landed" in algorithms
    runbook = (ROOT / "infra/cloudrun/deployment.md").read_text(encoding="utf-8").split("\n## Phase 12", 1)[1]
    assert "before DI-198 and the version-4 writer land" in runbook
