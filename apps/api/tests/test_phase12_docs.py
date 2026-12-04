"""Phase 12 entry, acceptance coverage and evidence attribution."""

import ast
import json
import re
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
