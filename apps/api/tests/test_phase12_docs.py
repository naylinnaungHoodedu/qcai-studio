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
MAP_HEADER = "| Item | Mechanism | Required observation | Mutation to detect | Deferred evidence | Regression tests |"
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
# Registered event and override names with these prefixes are reserved for Phase 12.
PHASE12_PREFIXES = ("rollout", "retrieval_kill_switch")
# The declaration of the single trace row that records a removed inherited module.
REMOVED = "*"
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
    assert [r[0] for r in shared] == list(map(str, range(1, 33)))


def test_phase12_entry_sli_inventory_matches_the_shipped_operations_contract():
    from app.core.config_package import DEFAULT_PACKAGE_PATH

    package = json.loads(DEFAULT_PACKAGE_PATH.read_bytes())
    spec = SPEC.read_text(encoding="utf-8")
    actual = _table(spec, "| Phase 11 SLI ID | Class | Export window | Unit |")
    expected = [
        [f"`{entry['id']}`", entry["class"],
         ", ".join(f"{key}={value}" for key, value in entry["window"].items()), entry["objective"]["unit"]]
        for entry in package["operations"]["slo"]["entries"]
    ]
    assert actual == expected
    assert len({r[0] for r in actual}) == len(actual)


# Require a specific regression per obligation even if both documents lose the same row or swap links.
PRIMARY_REGRESSION = {
    "AC-12-1": "test_phase12_shadow_sweep.py::test_ac_12_1_every_shadow_mode_and_stage_combination_delivers_no_shadow_output",
    "AC-12-2": "test_phase12_rollback_plan.py::test_ac_12_2_an_injected_sli_breach_yields_a_rollback_to_the_incumbent_and_a_record_naming_both_digests",
    "AC-12-3": "test_phase12_settings.py::test_ac_12_3_protective_values_survive_settings_resolution_in_every_environment",
    "AC-12-4": "test_phase12_recommission_check.py::test_ac_12_4_a_simulated_model_version_change_blocks_promotion_of_every_stage_until_the_recommission_passes",
    "AC-12-5": "test_phase12_x6_audit.py::test_ac_12_5_the_quarterly_report_covers_every_x6_drawn_delivery_in_the_quarter",
    "AC-12-6": "test_phase12_corpus_refresh.py::test_ac_12_6_a_replaced_or_discarded_binding_is_found",
    "J-shadow": "test_phase12_shadow_sweep.py::test_plan_j_shadow_stage_records_exist_and_no_learner_body_changes",
    "J-soak": "test_phase12_canary_soak.py::test_phase12_soak_boundaries_use_both_minima_and_the_seven_day_deadline",
    "J-smoke": "test_phase12_post_release_smoke.py::test_plan_j_post_release_smoke_out_of_scope_queries_abstain",
    "J-drills": "test_phase12_rollout_drill.py::test_every_field_and_outcome_is_checked_independently",
    "G": "test_phase12_schema_window.py::test_phase12_a_contraction_or_unclassified_statement_anywhere_in_the_window_refuses_canary",
    "H": "test_phase12_cohort.py::test_phase12_only_the_enabled_development_opt_in_fixture_is_eligible",
    "I": "test_phase12_canary_metrics.py::test_plan_i_the_guard_compares_both_revisions_on_the_package_catalogue",
    "L": "test_phase12_rollback_freeze.py::test_plan_l_two_consecutive_canary_rollbacks_freeze_new_canaries_until_cleared",
    "D5": "test_phase12_recommission_check.py::test_plan_d5_recommission_check_names_every_section_15_row_and_reruns_the_repository_rows",
}


def _check_regressions(rows):
    assert tuple(PRIMARY_REGRESSION) == PLAN_ITEMS
    required_paths = {
        "AC-12-3": (
            "test_phase12_retrieval.py::test_ac_12_3_the_contained_answer_routes_abstain_with_no_spans",
            "test_phase12_retrieval.py::test_ac_12_3_the_retrieval_switch_stops_the_claude_tutor",
            "test_phase12_kill_switches.py::test_ac_12_3_each_provider_switch_stops_the_claude_tutor_call_and_delivers_containment",
        ),
        "AC-12-2": (
            "test_phase12_rollback_decision.py::test_api_paid_modes_and_manifest_are_independent_refusals",
        ),
        "J-shadow": (
            "test_phase12_shadow_sweep.py::test_ac_12_1_every_shadow_mode_and_stage_combination_delivers_no_shadow_output",
        ),
        "J-smoke": (
            "test_phase12_post_release_smoke.py::test_phase12_smoke_exit_code_follows_the_counts",
        ),
        "H": (
            "test_phase12_research_boundary.py::test_root_build_context_omits_research_and_keeps_the_runtime_inputs",
            "test_phase12_recommission_check.py::test_evidence_paths_are_refused_by_part_before_any_read",
        ),
        "L": (
            "test_phase12_rollback_freeze.py::test_freeze_is_per_service_and_latched_until_a_clearance",
            "test_phase12_admission.py::test_a_freeze_is_per_service_and_only_blocks_canary_or_production",
        ),
        "D5": (
            "test_phase12_recommission_gate.py::test_reproducible_steps_must_match_candidate_and_green_files",
        ),
    }
    declared = {}
    for item, *_, cell in rows:
        ids = cell.split("<br>")
        assert len(ids) == len(set(ids)), item
        assert f"`apps/api/tests/{PRIMARY_REGRESSION[item]}`" in ids, item
        for required in required_paths.get(item, ()):
            assert f"`apps/api/tests/{required}`" in ids, item
        for node_id in ids:
            match = re.fullmatch(r"`apps/api/tests/(test_phase12_\w+\.py)::(test_\w+)`", node_id)
            assert match, node_id
            file, name = match.groups()
            if file not in declared:
                path = Path(__file__).with_name(file)
                assert path.is_file(), file
                declared[file] = [node.name for node in ast.parse(path.read_bytes()).body
                                  if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
            assert declared[file].count(name) == 1, node_id


@pytest.mark.parametrize("damage", ["swap", "duplicate", "invented", "missing"])
def test_phase12_a_matching_pair_of_maps_cannot_hide_bad_test_references(damage):
    rows = _table(SPEC.read_text(encoding="utf-8"), MAP_HEADER)
    _check_regressions(rows)
    if damage == "swap":
        rows[0][-1], rows[1][-1] = rows[1][-1], rows[0][-1]
    elif damage == "duplicate":
        rows[0][-1] += "<br>" + rows[0][-1].split("<br>")[0]
    elif damage == "invented":
        rows[0][-1] += "<br>`apps/api/tests/test_phase12_docs.py::test_nonexistent_guard`"
    else:
        rows[-1][-1] = ""
    with pytest.raises(AssertionError):
        _check_regressions(rows)


@pytest.mark.parametrize("omission", [
    "settings-only", "the_contained_answer_routes_abstain_with_no_spans",
    "the_retrieval_switch_stops_the_claude_tutor",
    "each_provider_switch_stops_the_claude_tutor_call_and_delivers_containment",
])
def test_phase12_ac_12_3_map_requires_behavior_on_each_delivery_path(omission):
    rows = _table(SPEC.read_text(encoding="utf-8"), MAP_HEADER)
    _check_regressions(rows)
    row = next(row for row in rows if row[0] == "AC-12-3")
    original = row[-1].split("<br>")
    if omission == "settings-only":
        retained = [node for node in original if "test_phase12_settings.py::" in node]
    else:
        retained = [node for node in original if not node.endswith(f"::test_ac_12_3_{omission}`")]
        assert len(retained) == len(original) - 1
    assert retained and len(retained) < len(original)
    row[-1] = "<br>".join(retained)
    with pytest.raises(AssertionError, match="AC-12-3"):
        _check_regressions(rows)


def test_phase12_acceptance_map_matches_strategy_and_identifies_deferred_evidence():
    spec = SPEC.read_text(encoding="utf-8")
    strategy = STRATEGY.read_text(encoding="utf-8")
    assert strategy.count(STRATEGY_HEADING) == 1
    phase = strategy.split(STRATEGY_HEADING, 1)[1].split("\n## ", 1)[0]
    section = spec.split("### 13.1 Acceptance and plan-item map\n", 1)[1].split("\n### ", 1)[0]
    obligations = _table(section, MAP_HEADER)
    assert obligations == _table(phase, MAP_HEADER)
    assert tuple(row[0] for row in obligations) == PLAN_ITEMS
    assert phase.count("**Exit gate.**") == 1
    gate = phase.split("**Exit gate.**", 1)[1].splitlines()[0]
    assert "DI-400" in gate and "`phase12_exit_passed` false" in gate
    deferred = {row[0] for row in _table(spec, "| # | Item | Who | State |")}
    _check_regressions(obligations)
    for item, _, observation, mutation, evidence, _ in obligations:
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
    from app.services.rollout.stop_events import STOP_EVENTS, STOP_EVENT_TYPE
    from scripts.rollout_guard import CHART_EVENTS

    inherited = json.loads(INHERITED.read_bytes())
    registered_keys = SECURITY_EVENT_TYPES["config.override"]
    registered_events = EVENTS.keys() | SECURITY_EVENT_TYPES.keys()
    phase12_keys = _phase12_override_keys()
    assert phase12_keys <= registered_keys and PHASE12_EVENTS <= registered_events, "a Phase 12 name is not registered"
    base = (phase12_keys & set(inherited["override_keys"])) | (PHASE12_EVENTS & set(inherited["event_names"]))
    assert not base, f"{sorted(base)} were registered at the integration base"
    # An override key cannot authorize an event of the same name, or vice versa.
    # Other names registered after the base belong to main and need no Phase 12 change.
    for registered, declared in ((registered_keys, phase12_keys), (registered_events, PHASE12_EVENTS)):
        reserved = {name for name in registered if name.startswith(PHASE12_PREFIXES)} - declared
        assert not reserved, (f"{sorted(reserved)}: names beginning with {' or '.join(PHASE12_PREFIXES)} are reserved "
                              "for Phase 12; declare them in this module and name them in spec section 10, or rename them")
    assert "reason" in EVENTS["retrieval.decision"]
    section = SPEC.read_text(encoding="utf-8").split("## 10. ", 1)[1].split("\n## ", 1)[0]
    consumed = {*CHART_EVENTS, *STOP_EVENTS, STOP_EVENT_TYPE, "retrieval.decision"}
    missing = sorted(name for name in phase12_keys | PHASE12_EVENTS | consumed if f"`{name}`" not in section)
    assert not missing, f"spec section 10 does not name {missing}"


@pytest.mark.parametrize("kind,message", [
    ("registered event", "reserved for Phase 12"), ("override detail", "reserved for Phase 12"),
    ("protective value", "reserved for Phase 12"), ("undocumented flag", "spec section 10 does not name"),
    ("unregistered key", "is not registered"), ("unregistered event", "is not registered"),
    ("undocumented event", "spec section 10 does not name"), ("base name", "registered at the integration base"),
    ("base key", "registered at the integration base"), ("event as key", "reserved for Phase 12"),
    ("security event", "reserved for Phase 12"), ("prefix boundary", "reserved for Phase 12"),
    ("bare rollout prefix", "reserved for Phase 12"), ("bare kill-switch event", "reserved for Phase 12"),
    ("bare kill-switch key", "reserved for Phase 12"),
])
def test_phase12_documentation_guard_catches_an_undeclared_or_undocumented_phase12_name(monkeypatch, kind, message):
    from app.core import phase12_settings
    from app.core.log_events import EVENTS, SECURITY_EVENT_TYPES

    overrides = SECURITY_EVENT_TYPES["config.override"]
    names = _phase12_override_keys.__globals__
    if kind == "registered event":
        monkeypatch.setitem(EVENTS, "rollout.synthetic_name", frozenset())
    elif kind == "override detail":
        monkeypatch.setitem(SECURITY_EVENT_TYPES, "config.override", overrides | {"rollout_synthetic_on"})
    elif kind == "protective value":
        keys = overrides | {"retrieval_kill_switch_pre_verified_only"}
        monkeypatch.setitem(SECURITY_EVENT_TYPES, "config.override", keys)
    elif kind == "undocumented flag":
        # Declared and registered, but section 10 does not name it.
        monkeypatch.setitem(phase12_settings.PHASE12_FLAGS, "rollout_synthetic", (("off", "on"), "off"))
        monkeypatch.setitem(SECURITY_EVENT_TYPES, "config.override", overrides | {"rollout_synthetic_on"})
    elif kind == "unregistered key":
        # Section 10 names `retrieval_kill_switch`, but no override records it.
        monkeypatch.setitem(names, "PROTECTIVE_OVERRIDE_KEYS", PROTECTIVE_OVERRIDE_KEYS | {"retrieval_kill_switch"})
    elif kind == "unregistered event":
        monkeypatch.setitem(names, "PHASE12_EVENTS", frozenset({"retrieval_kill_switch"}))
    elif kind == "undocumented event":
        monkeypatch.setitem(names, "PHASE12_EVENTS", frozenset({"stage.synthetic_event"}))
        monkeypatch.setitem(EVENTS, "stage.synthetic_event", frozenset())
    elif kind == "base name":
        # A registered base event that section 10 names cannot become a Phase 12 name.
        monkeypatch.setitem(names, "PHASE12_EVENTS", frozenset({"ranking.alarm"}))
    elif kind == "base key":
        monkeypatch.setitem(names, "PROTECTIVE_OVERRIDE_KEYS", PROTECTIVE_OVERRIDE_KEYS | {"semantic_retrieval_enabled"})
    elif kind == "event as key":
        # A declared Phase 12 event cannot authorize an override key of the same name.
        monkeypatch.setitem(names, "PHASE12_EVENTS", frozenset({"rollout_synthetic_on"}))
        monkeypatch.setitem(EVENTS, "rollout_synthetic_on", frozenset())
        monkeypatch.setitem(SECURITY_EVENT_TYPES, "config.override", overrides | {"rollout_synthetic_on"})
    elif kind == "security event":
        monkeypatch.setitem(SECURITY_EVENT_TYPES, "rollout.synthetic_security", frozenset())
    elif kind == "prefix boundary":
        monkeypatch.setitem(EVENTS, "retrieval_kill_switch.synthetic", frozenset())
    elif kind == "bare rollout prefix":
        monkeypatch.setitem(EVENTS, "rolloutsynthetic", frozenset())
    elif kind == "bare kill-switch event":
        monkeypatch.setitem(EVENTS, "retrieval_kill_switch", frozenset())
    else:
        monkeypatch.setitem(SECURITY_EVENT_TYPES, "config.override", overrides | {"retrieval_kill_switchsynthetic"})
    with pytest.raises(AssertionError, match=message):
        test_phase12_event_fields_are_documented_in_spec_section_10()


# The chart and stop events the offline guard (scripts/rollout_guard.py) consumes, and retrieval.decision, which keeps its
# reason field (spec section 13.3); spec section 10 names each.
CONSUMED_EVENTS = ("citations.unresolved_on_read", "config.override", "ranking.alarm", "ranking.sustained_alarm",
                   "retrieval.decision", "tutor.ledger.appended", "v3.x5_event", "startup", "gateway.stopped",
                   "tutor.v1.run", "tutor.v1.legacy_guard_withheld")


@pytest.mark.parametrize("name", CONSUMED_EVENTS)
def test_phase12_section_10_must_name_each_consumed_event_and_the_decision_event(monkeypatch, name):
    from app.services.rollout.stop_events import STOP_EVENTS, STOP_EVENT_TYPE
    from scripts.rollout_guard import CHART_EVENTS

    assert set(CONSUMED_EVENTS) == {*CHART_EVENTS, *STOP_EVENTS, STOP_EVENT_TYPE, "retrieval.decision"}
    read_text = Path.read_text

    def unnamed(path, *args, **kwargs):
        text = read_text(path, *args, **kwargs)
        return text.replace(f"`{name}`", name) if path == SPEC else text

    monkeypatch.setattr(Path, "read_text", unnamed)
    with pytest.raises(AssertionError, match=re.escape(f"spec section 10 does not name {[name]}")):
        test_phase12_event_fields_are_documented_in_spec_section_10()


def test_phase12_a_declared_override_does_not_authorize_a_rollout_event(monkeypatch):
    from app.core.log_events import EVENTS

    assert "rollout_smoke_on" in _phase12_override_keys()
    monkeypatch.setitem(EVENTS, "rollout_smoke_on", frozenset())
    with pytest.raises(AssertionError, match="reserved for Phase 12"):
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


def _module_source(path):
    """The module's source, or None once a later PR has removed the module."""
    return path.read_text(encoding="utf-8") if path.exists() else None


def _inherited_test_changes(contract):
    from scripts.refresh_test_baseline import module_path
    from test_phase8_docs import _test_source_symbols

    changed = set()
    for key, digest in contract["module_digests"].items():
        path = module_path(ROOT, key)
        source = _module_source(path)
        current = {} if source is None else _test_source_symbols(key, source)
        original = contract["traced_originals"].get(key, {})
        if source is None:
            assert REMOVED in original, f"{key} was removed; trace it with one `{REMOVED}` row"
        # Reconstruct the original declaration map. A traced addition had no base fingerprint.
        restored = current.copy()
        for name, fingerprint in original.items():
            if fingerprint is None:
                restored.pop(name, None)
            else:
                restored[name] = fingerprint
        actual = hashlib.sha256(json.dumps(restored, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        assert actual == digest, f"untraced inherited test edits in {key}"
        relative = path.relative_to(ROOT).as_posix()
        if REMOVED in original:
            # The removal row's originals are every base declaration of the module.
            assert source is None, f"{key} is traced as removed but still exists"
            changed.add((relative, REMOVED))
        else:
            changed.update((relative, name) for name, fingerprint in original.items() if current.get(name) != fingerprint)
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
    from scripts.refresh_test_baseline import guard_functions, module_path

    # The guard's own fingerprint function, read from test_phase8_docs.py's source: importing that module would load the
    # application and its database settings, and the section 13.3 command must not.
    _test_source_symbols = guard_functions(ROOT)["_test_source_symbols"]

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
        names = {name for row_path, name in traced if row_path == path}
        if REMOVED in names:
            assert names == {REMOVED}, f"{path} has a removal row and declaration rows"
            prior = {**symbols, REMOVED: None}
        else:
            prior = {name: symbols.get(name) for name in names}
        if prior:
            originals[key] = prior

    tables = {node.target.id: node.value for node in ast.parse(sources[event_path][1]).body
              if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)}
    event_names = sorted({key.value for table in ("EVENTS", "SECURITY_EVENT_TYPES") for key in tables[table].keys})
    security = tables["SECURITY_EVENT_TYPES"]
    override = next(value for key, value in zip(security.keys, security.values, strict=True) if key.value == "config.override")
    return {"base": base, "baseline_blob": baseline_blob, "module_digests": digests, "traced_originals": originals,
            "event_names": event_names, "override_keys": sorted(ast.literal_eval(override.args[0]))}


def _serialized(contract):
    return (json.dumps(contract, indent=2, sort_keys=True) + "\n").encode()


def _write_contract(target=INHERITED):
    """Rewrite the inherited contract from the section 13.3 trace. It reads the base, so it needs a full clone."""
    trace = _table(SPEC.read_text(encoding="utf-8"), TRACE_HEADER)
    target.write_bytes(_serialized(_contract_from_base(INTEGRATION_BASE, trace)))


def _in_trace_order(rows):
    """Rows sorted by module path and then declaration, in code-point order (uppercase before lowercase)."""
    return rows == sorted(rows)


def test_phase12_trace_rows_sort_in_code_point_order(monkeypatch):
    assert _in_trace_order([("apps/api/tests/a.py", "ZETA"), ("apps/api/tests/a.py", "alpha")])
    assert not _in_trace_order([("apps/api/tests/a.py", "alpha"), ("apps/api/tests/a.py", "ZETA")])
    assert not _in_trace_order([("apps/api/tests/b.py", "ZETA"), ("apps/api/tests/a.py", "alpha")])
    # The guard applies this order to the trace rows.
    monkeypatch.setitem(globals(), "_in_trace_order", lambda rows: False)
    with pytest.raises(AssertionError, match="sort the trace rows"):
        test_phase12_inherited_test_edits_equal_both_trace_tables()


def test_phase12_inherited_test_edits_equal_both_trace_tables():
    import os

    from scripts.refresh_test_baseline import module_path

    contract = json.loads(INHERITED.read_bytes())
    assert contract["base"] == INTEGRATION_BASE, "the contract names another integration base"
    assert INHERITED.read_bytes() == _serialized(contract), "write the contract with _write_contract"
    spec = SPEC.read_text(encoding="utf-8")
    strategy = STRATEGY.read_text(encoding="utf-8").split(STRATEGY_HEADING, 1)[1]
    trace = _table(spec, TRACE_HEADER)
    assert trace == _table(strategy, TRACE_HEADER), "the two trace tables differ"
    rows = [(path.strip("`"), name.strip("`")) for path, name, _ in trace]
    assert len(rows) == len(set(rows)), "a declaration has more than one trace row"
    inventory = {module_path(ROOT, key).relative_to(ROOT).as_posix() for key in contract["module_digests"]}
    unknown = sorted({path for path, _ in rows} - inventory)
    assert not unknown, f"trace rows name modules outside the inherited inventory: {unknown}"
    changes = _inherited_test_changes(contract)
    assert set(rows) == changes, f"obsolete rows {sorted(set(rows) - changes)}; untraced {sorted(changes - set(rows))}"
    assert _in_trace_order(rows), "sort the trace rows by module path and then declaration"
    base = subprocess.run(["git", "cat-file", "-e", INTEGRATION_BASE + "^{commit}"], cwd=ROOT, capture_output=True)
    if base.returncode == 0:
        reconstructed = _contract_from_base(INTEGRATION_BASE, trace)
        assert reconstructed == contract, "the contract differs from its reconstruction at the integration base"
    else:
        shallow = subprocess.check_output(["git", "rev-parse", "--is-shallow-repository"], cwd=ROOT).strip()
        assert shallow == b"true" and os.environ.get("QCAI_REQUIRE_BASE_COMPARISON") != "1", (
            "the integration base is unreadable in a full clone or where the comparison is required"
        )


@pytest.mark.parametrize("kind,message", [
    ("duplicated", "more than one trace row"), ("obsolete", "obsolete rows"), ("untraced", r"untraced \[\('apps"),
    ("unknown module", "outside the inherited inventory"), ("misordered", "sort the trace rows"),
    ("misordered modules", "sort the trace rows"), ("one table", "the two trace tables differ"),
])
def test_phase12_trace_tables_refuse_duplicated_obsolete_unknown_or_misordered_rows(monkeypatch, kind, message):
    import bisect

    from scripts.refresh_test_baseline import module_path

    read_text = Path.read_text
    trace = [(path.strip("`"), name.strip("`")) for path, name, _ in _table(read_text(SPEC, encoding="utf-8"), TRACE_HEADER)]
    # The obsolete row names a declaration no row traces, in a module of the fixed inherited inventory, so a later
    # reviewed trace cannot turn this case into a duplicate.
    module = min(module_path(ROOT, key).relative_to(ROOT).as_posix()
                 for key in json.loads(INHERITED.read_bytes())["module_digests"])
    stale = "PHASE12_SYNTHETIC_STALE_TRACE"
    while (module, stale) in trace:
        stale += "_"
    added = {
        "obsolete": f"| `{module}` | `{stale}` | A synthetic row for a declaration nothing changed. |\n",
        "unknown module": "| `test_provider_attempts.py` | `test_lease` | The baseline key, not the path. |\n",
    }

    def insert_sorted(lines, row, line):
        # An added row goes where the order puts it, so the sort check never decides these cases.
        end = next(index for index in range(row, len(lines) + 1) if index == len(lines) or not lines[index].startswith("|"))
        keys = [tuple(cell.strip().strip("`") for cell in existing.split("|")[1:3]) for existing in lines[row:end]]
        lines.insert(row + bisect.bisect_right(keys, tuple(cell.strip().strip("`") for cell in line.split("|")[1:3])), line)

    def edited(path, *args, **kwargs):
        text = read_text(path, *args, **kwargs)
        if path == SPEC or (path == STRATEGY and kind != "one table"):
            lines = text.splitlines(keepends=True)
            row = lines.index(TRACE_HEADER + "\n") + 2
            if kind in ("misordered", "misordered modules"):
                # The first adjacent pair of rows of one module (the declaration order) or of two modules (the module
                # order), taken from the current trace rather than named, so a later reviewed trace that adds or moves
                # rows does not break this case. If no such pair is left, the assertion below says so.
                end = next(index for index in range(row, len(lines) + 1)
                           if index == len(lines) or not lines[index].startswith("|"))
                first = next((index for index in range(row, end - 1)
                              if (lines[index].split("|")[1] == lines[index + 1].split("|")[1]) == (kind == "misordered")),
                             None)
                assert first is not None, f"the trace has no adjacent pair of rows for the {kind} case"
                lines[first], lines[first + 1] = lines[first + 1], lines[first]
            elif kind == "untraced":
                del lines[row]
            else:
                insert_sorted(lines, row, added.get(kind, lines[row]))
            text = "".join(lines)
        return text

    monkeypatch.setattr(Path, "read_text", edited)
    with pytest.raises(AssertionError, match=message):
        test_phase12_inherited_test_edits_equal_both_trace_tables()


def test_phase12_contract_names_the_integration_base(monkeypatch):
    read_bytes = Path.read_bytes
    contract = json.loads(read_bytes(INHERITED))
    contract["base"] = "0" * 40

    def modified(path):
        return _serialized(contract) if path == INHERITED else read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", modified)
    with pytest.raises(AssertionError, match="names another integration base"):
        test_phase12_inherited_test_edits_equal_both_trace_tables()


@pytest.mark.parametrize("shallow", [b"false\n", b"true\n"])
@pytest.mark.parametrize("required", [False, True])
def test_phase12_unreadable_base_needs_a_shallow_clone(monkeypatch, shallow, required):
    if required:
        monkeypatch.setenv("QCAI_REQUIRE_BASE_COMPARISON", "1")
    else:
        monkeypatch.delenv("QCAI_REQUIRE_BASE_COMPARISON", raising=False)
    run, check_output = subprocess.run, subprocess.check_output

    def unreadable(args, *rest, **kwargs):
        if args[:3] == ["git", "cat-file", "-e"]:
            return subprocess.CompletedProcess(args, 128, b"", b"")
        return run(args, *rest, **kwargs)

    def clone_depth(args, *rest, **kwargs):
        if args[:3] == ["git", "rev-parse", "--is-shallow-repository"]:
            return shallow
        return check_output(args, *rest, **kwargs)

    monkeypatch.setattr(subprocess, "run", unreadable)
    monkeypatch.setattr(subprocess, "check_output", clone_depth)
    if shallow == b"true\n" and not required:
        test_phase12_inherited_test_edits_equal_both_trace_tables()
        return
    with pytest.raises(AssertionError, match="unreadable in a full clone or where the comparison is required"):
        test_phase12_inherited_test_edits_equal_both_trace_tables()


def test_phase12_contract_needs_the_writer_serialization(monkeypatch):
    read_bytes = Path.read_bytes
    compact = json.dumps(json.loads(read_bytes(INHERITED))).encode()

    def modified(path):
        return compact if path == INHERITED else read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", modified)
    with pytest.raises(AssertionError, match="write the contract with _write_contract"):
        test_phase12_inherited_test_edits_equal_both_trace_tables()


def _require_integration_base():
    import os

    readable = subprocess.run(["git", "cat-file", "-e", INTEGRATION_BASE + "^{commit}"], cwd=ROOT, capture_output=True)
    if readable.returncode:
        shallow = subprocess.check_output(["git", "rev-parse", "--is-shallow-repository"], cwd=ROOT, text=True)
        if shallow.strip() != "true" or os.environ.get("QCAI_REQUIRE_BASE_COMPARISON") == "1":
            pytest.fail("required Phase 12 integration base is unreadable")
        pytest.skip("integration base absent in shallow checkout")


def test_phase12_contract_writer_reproduces_the_committed_contract(tmp_path):
    import os
    import sys

    _require_integration_base()
    target = tmp_path / INHERITED.name
    # The section 13.3 command itself, in a fresh interpreter and writing to a scratch file: it reproduces the contract
    # and imports no application module, so the caller's database settings play no part.
    (documented,) = re.findall(r'run `python -c "([^"`]+)"` from the root of a full clone', SPEC.read_text(encoding="utf-8"))
    assert documented.endswith("; test_phase12_docs._write_contract()"), documented
    command = (documented.removesuffix("_write_contract()") + "_write_contract(__import__('pathlib').Path(sys.argv[1])); "
               "print(__import__('json').dumps(sorted(name for name in sys.modules if name.split('.')[0] == 'app')))")
    env = {key: value for key, value in os.environ.items() if key not in ("DATABASE_URL", "TEST_DATABASE_URL")}
    # A failing child's traceback reaches the report on every host.
    env["PYTHONIOENCODING"] = "utf-8"
    result = subprocess.run([sys.executable, "-c", command, str(target)], cwd=ROOT, env=env, capture_output=True,
                            text=True, encoding="utf-8")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout.splitlines()[-1]) == [], "the contract writer imports the application"
    assert target.read_bytes() == INHERITED.read_bytes()


def test_phase12_claims_a_test_module_only_through_its_test_files_table():
    """Row 32: a later phase owns the modules in the Test module column of its "Test module | Coverage" table, and nothing
    else it mentions (a coverage description included), so Phase 11's map check keeps every module Phase 11 added."""
    from test_phase11_operations_docs import _phase11_python_test_modules

    strategy = STRATEGY.read_text(encoding="utf-8")
    phase11 = _phase11_python_test_modules(strategy)
    traced, cited, own = ("apps/api/tests/test_phase11_supply_chain_docs.py", "apps/api/tests/test_text_splitter.py",
                          "apps/api/tests/test_phase12_settings.py")
    # A Phase 12 trace row names the first; a table row owns the third.
    assert f"| `{traced}` |" in strategy.split(STRATEGY_HEADING, 1)[1]
    assert {traced, cited} <= phase11 and own not in phase11
    heading = "### Phase 12 test files\n"
    assert strategy.count(heading) == 1
    prose = strategy.replace(heading, f"The rollout cites `{traced}` and `{cited}`.\n\n{heading}")
    row = next(line for line in strategy.splitlines(keepends=True) if line.startswith(f"| `{own}` |"))
    coverage = strategy.replace(row, row.replace(" |\n", f" It cites `{cited}`. |\n"))
    assert row in strategy and coverage != strategy
    assert _phase11_python_test_modules(prose) == phase11, "a mention in prose claims a module"
    assert _phase11_python_test_modules(coverage) == phase11, "a coverage description claims a module"
    padded = strategy.replace(row, row.replace(f"| `{own}` |", f"|  {own}  |", 1))
    assert padded != strategy and _phase11_python_test_modules(padded) == phase11, "a padded first cell without backticks claims nothing"
    assert _phase11_python_test_modules(strategy.replace(row, "")) == phase11 | {own}, "the table claims nothing"


def test_phase12_inherited_guard_detects_an_edit_outside_the_override_module(monkeypatch):
    import test_phase8_docs
    from scripts.refresh_test_baseline import module_path

    source_symbols = test_phase8_docs._test_source_symbols
    contract = json.loads(INHERITED.read_bytes())
    # The first present, untraced inherited module with declarations, so a later removal cannot break this control.
    key = next(module for module in sorted(contract["module_digests"])
               if module not in contract["traced_originals"] and module_path(ROOT, module).is_file()
               and source_symbols(module, module_path(ROOT, module).read_text(encoding="utf-8")))

    def changed_symbols(module, source):
        symbols = source_symbols(module, source)
        if module == key:
            name = next(iter(symbols))
            symbols[name] = "0" * 64
        return symbols

    monkeypatch.setattr(test_phase8_docs, "_test_source_symbols", changed_symbols)
    with pytest.raises(AssertionError, match=f"untraced inherited test edits in {re.escape(key)}"):
        test_phase12_inherited_test_edits_equal_both_trace_tables()


def test_phase12_authoritative_text_states_current_behavior():
    paths = (SPEC, ROOT / "infra/cloudrun/deployment.md", ROOT / "infra/cloudrun/observability.md")
    for path in paths:
        text = path.read_text(encoding="utf-8")
        if path != SPEC:
            text = text.split("\n## Phase 12", 1)[1]
        assert not NARRATIVE.search(text), path.name
    assert not NARRATIVE.search(STRATEGY.read_text(encoding="utf-8").split(STRATEGY_HEADING, 1)[1])


# Pin the distinction between a refusal, a split and a stage in both operator-facing paragraphs.
REFUSAL_PARAGRAPHS = {
    "spec section 4": (
        "W12-06 extends ordinary deployment records to version 4. DI-198 selects full releases separately per "
        "service. During a canary the writer records a refusal as a version-4 `refused_attempt` with the split "
        "and no `stage`. It is not a Phase 12 stage record. The readers skip a split for the affected service "
        "and never select a `refused_attempt` as a "
        "release. The digest planner can still refuse a plan. The operator commits any stage under "
        "`deploy/records/` and records a Platform Owner clearance separately in a timestamped `.freeze-clearance` "
        "file under P2-12-D-44 amendment (7)."
    ),
    "the runbook's Phase 12 section": (
        "The writer uses version 4. DI-198 selects full releases by service. During a canary the writer records "
        "a refusal as a version-4 `refused_attempt` with the split and no `stage`. It is not a Phase 12 stage "
        "record. A split never qualifies as a "
        "release of the affected service. A `refused_attempt` never qualifies as a release. The digest planner "
        "can still refuse as described under “Rollback by digest”. Only the operator commits a stage record or a "
        "separate timestamped `.freeze-clearance` for a Platform Owner decision under P2-12-D-44 amendment (7)."
    ),
}


def test_slice_12_2_pins_the_version_4_writer_and_split_history():
    writer = ast.parse((ROOT / "scripts/deployment_record.py").read_bytes())
    version = [node.value.value for node in writer.body if isinstance(node, ast.Assign)
               and any(isinstance(target, ast.Name) and target.id == "RECORD_VERSION" for target in node.targets)]
    assert version == [4]
    spec = SPEC.read_text(encoding="utf-8")
    state = spec.split("**Implementation state.**", 1)[1].split("\n\n", 1)[0]
    assert "`RECORD_VERSION` at 4" in state and "writes nothing under `deploy/records/`" in state
    algorithms = spec.split("## 4. Algorithms\n", 1)[1].split("\n## ", 1)[0]
    runbook = (ROOT / "infra/cloudrun/deployment.md").read_text(encoding="utf-8").split("\n## Phase 12", 1)[1]
    for name, text in zip(REFUSAL_PARAGRAPHS, (algorithms, runbook), strict=True):
        assert "DI-198" in text and "version 4" in text, name
        assert ".freeze-clearance" in text and "version-4 `refused_attempt` with the split" in text, name
        assert "and no `stage`. It is not a Phase 12 stage record" in text, name
        assert "No split, canary, stage or clearing record" not in text, name
        # Only the newlines around a paragraph are trimmed, so indenting it or adding trailing spaces is a change.
        paragraphs = [part.strip("\n") for part in text.split("\n\n") if "version-4 `refused_attempt` with the split" in part]
        assert len(paragraphs) == 1, f"{name}: {len(paragraphs)} paragraphs name a version-4 `refused_attempt` with the split, not one"
        assert paragraphs[0] == REFUSAL_PARAGRAPHS[name], f"{name}: the refusal-record paragraph differs from its pin"


def test_phase12_real_canary_and_contract_limits_are_explicit():
    from app.core.config import V3_QUEUE_DEFAULT_ELSEWHERE

    spec = SPEC.read_text(encoding="utf-8")
    items = {row[0]: row for row in _table(spec, "| # | Item | Who | State |")}
    policy = {r[0]: r[3] for r in _table(spec, "| # | Decision | Plan text | Default applied | Where |")}
    for ref in ("DI-400", "DI-414"):
        assert "DI-431" in items[ref][1]
    for ref in ("DI-400", "DI-406"):
        assert all(word in items[ref][1] for word in ("AC-12-5", "claude-grounded-v1", "DI-190"))
    assert V3_QUEUE_DEFAULT_ELSEWHERE == "off"
    assert items["DI-431"][3] == items["DI-432"][3] == "Open"
    for term in ("v3-queue-age", "audit-coverage", "v3.status", "v3.scan", "serving revision",
                 "empty queue", "V3_QUEUE", "W12-20", "DI-95", "environment"):
        assert term in items["DI-431"][1], term
    assert re.search(r"\bDI-41\b", items["DI-432"][1]) and "promoted" in items["DI-432"][1]
    database = spec.split("## 8. Database", 1)[1].split("## 9.", 1)[0]
    for section in (policy["PD-264"], database):
        assert all(term in section for term in ("DI-432", "contraction", "backup", "DI-415"))
    settings = spec.split("## 6. Settings", 1)[1].split("## 7.", 1)[0]
    for section in (policy["PD-250"], settings):
        assert "--cohort-setting" in section and "ROLLOUT_*" in section


def test_phase12_runbook_keeps_operational_prerequisites_before_their_steps():
    runbook = (ROOT / "infra/cloudrun/deployment.md").read_text(encoding="utf-8")
    transition = runbook.split("### Configuration package transition", 1)[1].split("\n### ", 1)[0]
    assert all(term in transition for term in ("No traffic", "bm25f-v1", "DI-24", "p1-floor", "P2-12-D-65"))
    approval = "A production read needs its own approval and a database role that can only read."
    assert approval in runbook.split("**Export the X6 audit snapshot of a quarter", 1)[1].split("\n\n", 1)[0]
    assert approval in runbook.split("2. Export the snapshot.", 1)[1].split("\n\n", 1)[0]
    schema = runbook.split("| 7 | `schema_window` |", 1)[1].splitlines()[0]
    assert all(term in schema for term in ("backup", "before the migration job", "DI-415"))
    reports = runbook.split("#### Prepare the additional reports", 1)[1].split("\n#### ", 1)[0]
    assert all(term in reports for term in ("environment", "both sides", "no deliveries"))
    before = runbook.split("#### Verify the proposed action", 1)[1].split("10/90", 1)[0]
    assert all(term in before for term in ("DI-431", "V3_QUEUE", "v3-queue-age", "audit-coverage"))
    decision = runbook.split("#### Interpret the decision and preserve evidence", 1)[1].split("\n### ", 1)[0]
    from app.services.rollout.decision import WINDOW_PROBLEMS

    assert all(decision.count(message) == 1 for message in WINDOW_PROBLEMS.values())
    assert "observation interval or sample requirement unmet" not in decision
    assert all(term in decision for term in ("traffic intervals", "request lines"))
    rule = "After `--until` only `v3.status` and `v3.scan` lines of the V3 job may stand without a revision."
    assert runbook.count(rule) == SPEC.read_text(encoding="utf-8").count(rule) == 1
    assert "--from-package 11 --to-package 12" in runbook


def test_stage_runbook_states_operator_boundaries():
    from test_phase12_stage_records import test_replay_real_committed_directory_and_synthetic_promotions as replay

    text = (ROOT / "infra/cloudrun/deployment.md").read_text(encoding="utf-8").split("### Version 4 deployment evidence", 1)[1]
    for phrase in ("#96", "incumbent whose `/ready` reports its commit", "first 12", "`-pa`", "`-t<number>`",
                   "`-r<6 hex>`", "ordinary version-4", "symbolic link or junction", "before merging",
                   replay.__name__, "comparison_package", "new clean soak", "one UTC second", "not_reported_by_service"):
        assert phrase in text, phrase
    assert "Links are refused." not in text and "Exit 0 means the supplied records are consistent." not in text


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


def test_slice_12_2_tracks_the_stage_record_and_11d_reader_dependencies():
    rows = {row[0]: row for row in _table(SPEC.read_text(encoding="utf-8"), "| # | Item | Who | State |")}
    assert rows["DI-422"][3] == "Closed" and "P2-12-D-44" in rows["DI-422"][1]
    assert rows["DI-424"][3] == "Closed" and "37bbffc" in rows["DI-424"][1]
    assert all(term in rows["DI-424"][1] for term in ("DI-198", "stage-record PR"))


def test_inherited_contract_cannot_add_an_event_to_the_integration_base(monkeypatch):
    _require_integration_base()
    read_bytes = Path.read_bytes
    contract = json.loads(read_bytes(INHERITED))
    contract["event_names"].append("example.base_registration")

    def modified(path):
        return _serialized(contract) if path == INHERITED else read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", modified)
    with pytest.raises(AssertionError, match="differs from its reconstruction"):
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
    assert f"keep the integration base fixed at `{INTEGRATION_BASE[:7]}`" in trace
    assert f"The inherited test comparison stays pinned to `{INTEGRATION_BASE}`" in trace
    opening = text.split("## 0.", 1)[0]
    assert "343c486ff0587075c4eea0e0f3a15ff96025428b" in opening and "DI-400" in opening
    assert INTEGRATION_BASE not in opening
    assert "both trace tables" in trace and "JSON null" in trace
    assert "A PR that removes an inherited module traces it with one row whose declaration is `*`" in trace
    assert "the comparison refuses an obsolete, duplicated, unknown or misordered row" in trace
    assert "The Test module column is the repository path" in trace and "in code-point order" in trace
    assert "test_phase12_docs._write_contract()" in trace and "a key the baseline helper never writes" in trace
    prefixes = " or ".join(f"`{prefix}`" for prefix in PHASE12_PREFIXES)
    assert f"needs no Phase 12 change unless its name begins with {prefixes}." in trace
    assert "a Phase 12 PR that registers an event or a protective key adds it there" in trace
    hosted = next((p for p in verification.split("\n\n") if "49414050988" in p), "")
    assert all(term in hosted for term in ("a09ab4bd", "5590cff", "7290", "6648", "check_supply_chain_pins.py --check",
                                           "check_supply_chain_pins.py --prove", "requirements.lock", "check_sbom.py",
                                           "audit-exceptions.json"))
    for run, terms in (("49435958148", ("2026-12-15", "ac903d9", "7297", "6655")),
                       ("49535103006", ("2026-12-15", "86b242b", "7327", "6684", "check_supply_chain_pins.py --check",
                                        "check_supply_chain_pins.py --prove", "requirements.lock", "check_sbom.py"))):
        paragraph = next((p for p in verification.split("\n\n") if run in p), "")
        assert all(term in paragraph for term in terms), run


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

    module = "test_phase12_synthetic_reviewed_module.py"
    path = "apps/api/tests/" + module
    assert not (ROOT / path).exists()
    symbols = test_phase8_docs._test_source_symbols
    extra = "test_additional_probe_check"
    # The module exists only in this synthetic history; the symbols below stand in for its source.
    monkeypatch.setitem(_inherited_test_changes.__globals__, "_module_source", lambda _: "")

    def blobs(base, paths):
        # The synthetic history exercises both full and shallow CI checkouts.
        if paths == ["apps/api/tests/data/phase8_shared_baseline_v1.json"]:
            data = {"test_symbols": {module: {}}, "main_test_symbols": {}, "removed_on_main": []}
            return {paths[0]: ("0" * 40, json.dumps(data).encode())}
        events = "apps/api/app/core/log_events.py"
        return {path: ("1" * 40, b"def existing(): pass\n"), events: ("2" * 40, (ROOT / events).read_bytes())}

    trace = [(path, name, "reviewed declaration") for name in ("existing", extra)]
    with monkeypatch.context() as patch:
        patch.setitem(_contract_from_base.__globals__, "_base_blobs", blobs)
        contract = _contract_from_base(INTEGRATION_BASE, trace)
    assert contract["traced_originals"][module][extra] is None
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


def test_phase12_removed_inherited_module_needs_one_removal_row(monkeypatch):
    """A later main-track PR may remove an inherited module; one `*` row then traces the removal."""
    module = "test_phase12_synthetic_removed_module.py"
    path = "apps/api/tests/" + module
    source = "def first(): pass\ndef second(): pass\n"
    assert not (ROOT / path).exists()

    def blobs(base, paths):
        if paths == ["apps/api/tests/data/phase8_shared_baseline_v1.json"]:
            data = {"test_symbols": {module: {}}, "main_test_symbols": {}, "removed_on_main": []}
            return {paths[0]: ("0" * 40, json.dumps(data).encode())}
        events = "apps/api/app/core/log_events.py"
        return {path: ("1" * 40, source.encode()), events: ("2" * 40, (ROOT / events).read_bytes())}

    def contract_for(*names):
        with monkeypatch.context() as patch:
            patch.setitem(_contract_from_base.__globals__, "_base_blobs", blobs)
            return _contract_from_base(INTEGRATION_BASE, [(path, name, "removed") for name in names])

    for names in ((), ("first",), ("first", "second")):
        with pytest.raises(AssertionError, match="was removed; trace it with one `\\*` row"):
            _inherited_test_changes(contract_for(*names))
    assert _inherited_test_changes(contract_for(REMOVED)) == {(path, REMOVED)}
    with pytest.raises(AssertionError, match="a removal row and declaration rows"):
        contract_for(REMOVED, "first")
    monkeypatch.setitem(_inherited_test_changes.__globals__, "_module_source", lambda _: source)
    with pytest.raises(AssertionError, match="traced as removed but still exists"):
        _inherited_test_changes(contract_for(REMOVED))


def test_decision_documents_keep_the_offline_and_live_boundaries():
    spec = SPEC.read_text(encoding="utf-8")
    runbook = (ROOT / "infra/cloudrun/deployment.md").read_text(encoding="utf-8").split("## Phase 12:", 1)[1]
    rows = {r[0]: r for r in _table(spec, "| # | Item | Who | State |")}
    assert rows["DI-426"][3] == "Open" and "frontend" in rows["DI-426"][1]
    assert "tutor.v1.legacy_guard_withheld" in rows["DI-427"][1]
    assert "PD-250..PD-268" in rows["DI-402"][1] and rows["DI-400"][1].count("PD-250..PD-268") == 2
    assert "DI-403" in rows["DI-400"][1] and "DI-400" in rows["DI-403"][1]
    assert {"PD-267", "PD-268"} <= {r[0] for r in _table(spec, "| # | Decision | Plan text | Default applied | Where |")}
    for text in (spec, runbook):
        assert "rollout_plan.py --decide" in text and "promotion_authorized" in text
        for field in ("incident_not_attributed", "stop_basis", "operator_statement", "supplied_slis",
                      "main_ci", "--candidate-digest", "sample_deadline"):
            assert field in text, field
        assert "PD-251" in text and "DI-426" in text
    assert "checkout whose default package matches the candidate" in runbook
    phase8 = (ROOT / "docs/architecture/phase8-implementation-spec.md").read_text(encoding="utf-8")
    assert "`PLAN_ONLY` in `test_cloud_write_gate.py`" in phase8
    assert "two registered stop signals" not in spec and "print no traffic plan in this slice" not in spec


def test_runbook_record_table_covers_the_writer_and_every_permitted_basis():
    from app.services.rollout.records import OPERATOR_SOURCES, STAGE_KEYS, STOP_SOURCES

    book = (ROOT / "infra/cloudrun/deployment.md").read_text(encoding="utf-8").split("## Phase 12:", 1)[1]
    selection, = [line for line in book.splitlines() if line.startswith("3. Supply `export`")]
    for term in ("every line of the API service", "`jsonPayload.versions` exists", "whole interval",
                 "no other filter", "null commit", "`textPayload`", "`operator_statement`",
                 "website", "no lines", "DI-426"):
        assert term in selection, term
    rows = _table(book, "| Field | Operator evidence |")
    assert {name for key, _ in rows if not key.startswith("Each ")
            for name in re.findall(r"`(\w+)`", key)} == STAGE_KEYS | {"cohort"}
    basis, = [details for key, details in rows if key == "`stop_basis`"]
    assert all(word in basis for word in ("every stage", "[]", "opening", "sorted", "once"))
    assert any("incident_not_attributed" in note for field, note in rows if "`slis`" in field)
    pairs = _table(book, "| Trigger | Basis | Record reason |")
    expected = {(trigger, source, reason) for reason, allowed in STOP_SOURCES.items()
                for trigger, source in allowed}
    expected.update((trigger, source, "operator_decision") for trigger, source in OPERATOR_SOURCES)
    assert len(pairs) == len(expected)
    assert {tuple(cell.strip("`") for cell in row) for row in pairs} == expected
    section = SPEC.read_text(encoding="utf-8").split("#### W12-06 stage records", 1)[1].split("\n## ", 1)[0]
    assert "`stop_basis`" in section and "`incident_not_attributed`" in section


def test_every_operator_stop_has_an_explicit_trigger_and_evidence_source():
    from app.services.rollout.records import STOP_SOURCES

    names = {
        "delivered V1 hard failure": {"delivered_v1_hard_failure"},
        "unresolvable citation": {"unresolvable_citation"},
        "learner state in an evidential prompt": {"learner_state_in_prompt"},
        "licensed text or secret in logs": {"licensed_text_in_logs", "secret_in_logs"},
        "privacy incident": {"privacy_incident"},
        "governance override": {"corpus_governance_override"},
        "red main": {"red_main"},
        "sustained CUSUM alarm (plan L2381-2383, a recommendation stricter than the paper)": {"sustained_cusum_alarm"},
    }
    text = (ROOT / "infra/monitoring/stop-the-line.md").read_text(encoding="utf-8")
    header, = [line for line in text.splitlines() if line.startswith("| Trigger |")]
    triggers = [row[0] for row in _table(text, header)]
    assert len(triggers) == len(names) == 8 and set(triggers) == names.keys()
    assert {trigger for label in triggers for trigger in names[label]} == {
        trigger for trigger, _ in STOP_SOURCES["stop_the_line"]}


def test_strategy_covers_current_stops_and_the_decision_evidence():
    text = STRATEGY.read_text(encoding="utf-8").split(STRATEGY_HEADING, 1)[1]
    spec = SPEC.read_text(encoding="utf-8")
    stops, = [s for s in text.splitlines() if s.startswith("| `apps/api/tests/test_phase12_canary_stops.py`")]
    for word in ("citation", "governance", "V1", "learner state", "secret", "sustained", "chart", "startup"):
        assert word in stops
    for source in (text, spec):
        row, = [s for s in source.splitlines() if s.startswith(("| `apps/api/tests/test_phase12_rollback_decision.py`",
                                                               "`apps/api/tests/test_phase12_rollback_decision.py`"))]
        for word in ("order of causes", "target", "seven-day clocks", "opening", "chart", "trial"):
            assert word in row
    phase8 = (ROOT / "docs/architecture/phase8-implementation-spec.md").read_text(encoding="utf-8")
    assert "under amendment (13), the two P2-12-D-44 version assertions" in phase8


def test_review_history_records_both_decision_rounds_and_the_verified_head():
    spec = SPEC.read_text(encoding="utf-8")
    review = spec.split("## 18. Review history", 1)[1]
    assert "Independent review is pending." not in review
    for commit in ("0917d062", "6fbfda69", "60b9020c", "d3cb4acf", "12827f76", "aea96d31", "0293d64d", "0da63afa"):
        assert f"`{commit}`" in review
    for label, count in (("P1", 16), ("P1B", 6)):
        for number in range(1, count+1):
            assert f"{label}-{number:02d}" in review
    evidence = spec.split("### 17.1 ", 1)[1].split("### 17.2 ", 1)[0]
    for value in ("0da63afa", "51584348658", "8616", "7969", "8615", "402"):
        assert value in evidence
    assert "132 single faults" in spec.split("## 13. Tests", 1)[1].split("## 14. ", 1)[0]
    assert "P2-12-D-58" in spec and "`unreadable`" in spec


@pytest.mark.parametrize("guard", ["writer", "event"])
@pytest.mark.parametrize("shallow,required,skips", [
    ("false", False, False), ("false", True, False), ("true", False, True), ("true", True, False),
])
def test_integration_guards_skip_only_an_optional_shallow_comparison(monkeypatch, tmp_path, guard, shallow, required, skips):
    if required:
        monkeypatch.setenv("QCAI_REQUIRE_BASE_COMPARISON", "1")
    else:
        monkeypatch.delenv("QCAI_REQUIRE_BASE_COMPARISON", raising=False)

    def missing(args, **kwargs):
        assert args == ["git", "cat-file", "-e", INTEGRATION_BASE + "^{commit}"]
        return subprocess.CompletedProcess(args, 128, b"", b"")

    def depth(args, **kwargs):
        assert args == ["git", "rev-parse", "--is-shallow-repository"]
        return shallow + "\n"

    monkeypatch.setattr(subprocess, "run", missing)
    monkeypatch.setattr(subprocess, "check_output", depth)
    # Capture skips as well as failures so the regression cannot itself silently skip.
    with pytest.raises((pytest.fail.Exception, pytest.skip.Exception)) as result:
        if guard == "writer":
            test_phase12_contract_writer_reproduces_the_committed_contract(tmp_path)
        else:
            test_inherited_contract_cannot_add_an_event_to_the_integration_base(monkeypatch)
    assert result.type is (pytest.skip.Exception if skips else pytest.fail.Exception)
