"""W12-02. The package describes executable policy and keeps earlier releases readable."""

from copy import deepcopy
from datetime import timedelta
import json

import pytest

from app.core import config_package as packages, phase12_settings as policy
from app.services.rollout import records, rollback_freeze


@pytest.fixture(scope="module")
def predecessor():
    return packages.load_config_package(packages.DEFAULT_PACKAGE_PATH.with_name("v11.json"), governed=True)


@pytest.fixture
def draft(predecessor):
    raw = deepcopy(predecessor.raw)
    flags = raw["flag_policy"]
    flags.update(phase12_exit_passed=False, phase12_exit_evidence=None, authority=flags["authority"] + " PD-250 DI-400")
    raw["rollout"] = policy.rollout_policy(raw["operations"]["slo"]["entries"])
    return raw


def _check(raw, newest=True):
    return policy.check_phase12_package(raw, newest=newest)


def test_policy_is_provisional_and_preserves_order(draft):
    assert _check(draft) is _check(draft, False) is None
    block = draft["rollout"]
    assert block["version"] == "rollout-v1" and block["provisional"] is True and block["status"] == "provisional"
    assert "PD-250" in block["authority"] and "DI-402" in block["authority"]
    assert [(s["name"], s["candidate_percent"]) for s in block["stages"]] == list(records.STAGE_PERCENT.items())
    assert block["canary"] == {"percent": 10, "soak": {
        "minimum_seconds": 86400, "minimum_answer_requests": 200, "sample_deadline_seconds": 604800}}
    assert block["freeze_protected_stages"] == list(rollback_freeze.PROTECTED_STAGES)
    assert block["freeze_after_rollbacks"] == 2
    assert block["kill_switches"] == {k: list(v.safe_values) for k, v in policy.KILL_SWITCHES.items()}
    triggers = block["triggers"]
    for key in ("rollback_order", "hold_order", "external_stops"):
        assert triggers[key] == list(getattr(records, key.upper()))
    assert triggers["stop_the_line"] == sorted({name for name, _ in records.STOP_SOURCES["stop_the_line"]})
    assert len(triggers["stop_the_line"]) == 9


def _variants(node):
    """Delete and extend every container and replace every leaf, including equal values of other types."""
    if isinstance(node, dict):
        yield {**node, "unexpected": "marker"}
        for key, value in node.items():
            yield {k: v for k, v in node.items() if k != key}
            for changed in _variants(value):
                yield {**node, key: changed}
    elif isinstance(node, list):
        yield [*node, "marker"]
        for i, value in enumerate(node):
            yield node[:i] + node[i + 1:]
            for changed in _variants(value):
                yield node[:i] + [changed] + node[i + 1:]
    else:
        yield None
        if type(node) is int:
            yield node + 1
            yield float(node)
            yield bool(node)
        elif type(node) is bool:
            yield not node
            yield int(node)
        else:
            yield "marker"


def test_newest_refuses_every_single_edit(draft):
    for block in _variants(draft["rollout"]):
        problem = _check({**draft, "rollout": block})
        assert isinstance(problem, str) and problem and "marker" not in problem


@pytest.mark.parametrize("newest", (True, False))
def test_flag_policy_and_bad_containers_never_raise(draft, newest):
    def refused(raw):
        problem = _check(raw, newest)
        assert isinstance(problem, str) and problem and "marker" not in problem

    for value in (None, "marker", [], 1, {}):
        refused(value)
        for key in ("flag_policy", "rollout", "operations"):
            refused({**draft, key: value})
    for key in ("rollout", "flag_policy", "operations"):
        refused({k: v for k, v in draft.items() if k != key})
    flags = draft["flag_policy"]
    for key in ("authority", "phase12_exit_passed", "phase12_exit_evidence"):
        refused({**draft, "flag_policy": {k: v for k, v in flags.items() if k != key}})
    for passed, evidence in ((True, None), (True, "  "), (True, 1), (False, "marker"),
                             (False, ""), (False, 0), ("true", None), (1, None)):
        refused({**draft, "flag_policy": dict(flags, phase12_exit_passed=passed, phase12_exit_evidence=evidence)})
    for authority in (None, "PD-2500", "marker"):
        refused({**draft, "flag_policy": dict(flags, authority=authority)})
    flags.update(phase12_exit_passed=True, phase12_exit_evidence="synthetic")
    assert _check(draft, newest) is None


def test_older_valid_variation_and_invalid_shapes(draft):
    block = draft["rollout"]
    block["stages"][-2]["candidate_percent"] = block["canary"]["percent"] = 20
    assert _check(draft, False) is None and _check(draft)
    for path, value in [
        ("extra", 1), ("version", "rollout-v2"), ("status", "final"), ("provisional", 1),
        ("authority", "PD-2500"), ("stages", []), ("stages.0.name", "internal"),
        ("stages.0.candidate_percent", -1), ("stages.0.candidate_percent", True),
        ("stages.0.candidate_percent", 1), ("stages.4.candidate_percent", 99),
        ("stages.3.name", "missing"), ("stages.3.extra", None), ("canary.percent", 10),
        ("canary.percent", 20.0), ("canary.soak.minimum_seconds", 604801),
        ("canary.soak.minimum_answer_requests", 0), ("canary.soak.extra", 0),
        ("freeze_after_rollbacks", True), ("freeze_protected_stages", ["missing"]),
        ("kill_switches", {}), ("kill_switches.TUTOR_CLAUDE_MODE", [" "]),
        ("triggers.rollback_order", ["a", "a"]), ("triggers.external_stops", []),
        ("triggers.stop_the_line", ["", "b"]), ("triggers.slis.hold", ["audit-coverage"]),
        ("triggers.slis.report_only", [{}]), ("triggers.slis.extra", []), ("cusum.values", "a"),
        ("refresh.distinct_people", 1), ("refresh.approvals", True), ("refresh.rights_reviewer", ""),
        ("audit.draw", "other"), ("audit.maximum_review_rounds", -1), ("audit.period", None),
        ("freeze_after_rollbacks", 2.5), ("stages", None), ("stages.0.name", []), ("stages.0.name", 5),
        ("triggers.slis.hold", None), ("refresh.citation_export_max_age_seconds", 0),
        ("refresh.distinct_roles", 1), ("refresh.dual_id_until", None), ("audit.covers", None),
    ]:
        case = deepcopy(block)
        keys = path.split(".")
        target = case
        for key in keys[:-1]:
            target = target[int(key) if key.isdigit() else key]
        target[keys[-1]] = value
        assert _check({**draft, "rollout": case}, False), path
    for percent in (0, 100):
        block["stages"][-2]["candidate_percent"] = block["canary"]["percent"] = percent
        assert _check(draft, False)


def test_shipped_pointers_resolve_to_the_original_sections():
    raw = packages.load_config_package(packages.DEFAULT_PACKAGE_PATH, governed=True).raw
    block = raw["rollout"]
    for pointer, section, key in (
        (block["cusum"]["values"], "ranking", "cusum"),
        (block["audit"]["draw"], "v3", "draw"),
    ):
        assert pointer == f"/{section}/{key}"
        target = raw
        for token in pointer.split("/")[1:]:
            target = target[token]
        assert target is raw[section][key] and target


def test_older_canary_share_must_match_its_own_stage(draft):
    block = draft["rollout"]
    cohort = next(stage for stage in block["stages"] if stage["name"] == "opt-in-cohort")
    cohort["candidate_percent"] = 5
    assert _check(draft, newest=False) is None
    block["canary"]["percent"] = 5
    assert _check(draft, newest=False)


def test_older_minimum_soak_can_equal_the_deadline(draft):
    soak = draft["rollout"]["canary"]["soak"]
    soak["minimum_seconds"] = soak["sample_deadline_seconds"]
    assert _check(draft, newest=False) is None


def test_newest_reports_malformed_policy_input_without_raising(draft):
    draft["operations"]["slo"]["entries"][0]["objective"] = None
    assert _check(draft, newest=True) == "Invalid rollout policy inputs"


def test_groups_cover_the_packages_own_catalogue(draft):
    entries = draft["operations"]["slo"]["entries"]
    final = entries.pop()
    assert _check(draft, False) and _check(draft)
    entries.extend([final, {**final, "id": "extra"}])
    assert _check(draft, False) and _check(draft)
    draft["rollout"]["triggers"]["slis"]["rollback_unless_shared"].append("extra")
    assert _check(draft, False) is _check(draft) is None


@pytest.mark.parametrize("name,value", [
    ("STAGE_PERCENT", {**records.STAGE_PERCENT, "canary": 20}),
    ("MINIMUM_SOAK", timedelta(hours=12)), ("MINIMUM_ANSWER_REQUESTS", 199),
    ("SAMPLE_DEADLINE", timedelta(days=8)), ("FREEZE_AFTER", 3),
])
def test_only_latest_is_bound_to_current_policy(monkeypatch, draft, name, value):
    monkeypatch.setattr(rollback_freeze if name == "FREEZE_AFTER" else records, name, value)
    assert _check(draft, False) is None
    assert _check(draft)


def _miss(row, entry):
    target = entry.objective["target"]
    if entry.objective["comparator"] == ">=":
        value = 0
    elif isinstance(target, int):
        value = target + 1
    else:
        value = int(entry.objective["comparator"] == "<=")
    counts = row["counts"]
    for numerator in ("good", "completed", "appended", "answers", "drawn_x6"):
        if numerator in counts:
            counts[numerator] = 0
    for denominator, complement in (("eligible", "server_errors"), ("passed_v1", "misses")):
        if denominator in counts:
            counts[complement] = counts[denominator]
    if "append_failed" in counts:
        counts["append_failed"] = 1
    if set(counts) == {"misses"}:
        counts["misses"] = 1
    if "over_objective" in counts:
        counts["over_objective"] = counts["requests"]
    row.update(value=f"{value}/1", meets=False)


def test_groups_agree_with_executable_decisions(draft, predecessor):
    import test_phase12_canary_metrics as metrics

    groups = draft["rollout"]["triggers"]["slis"]
    assert {k: len(v) for k, v in groups.items()} == {
        "rollback": 4, "rollback_unless_shared": 9, "hold": 1, "report_only": 3}
    entries = predecessor.operations.slo
    for ids in groups.values():
        assert ids == [e.id for e in entries if e.id in ids]
    complete = metrics._complete_fixture(predecessor)
    assert metrics._assess(predecessor, complete)["decision"] == "pass"
    for entry in entries:
        metric = entry.id
        report = deepcopy(complete)
        row = metrics._row(report, "canary", metric)
        if entry.objective["comparator"] == "report_only":
            assert metric in groups["report_only"]
            for change in ({"computed": False}, {"computed": True, "meets": False}):
                row.update(change)
                result = metrics._assess(predecessor, report)
                assert result["decision"] == "hold" and result["not_reported"] == {"canary": [metric]}
            continue
        _miss(row, entry)
        result = metrics._assess(predecessor, report)
        assert not result["not_reported"] and not result["problems"], metric
        if metric == "v3-queue-age":
            assert metric in groups["rollback_unless_shared"]
            assert result["decision"] == "hold" and result["shared_ot_misses"] == [metric]
            assert not result["rollback_slis"] and not result["hold_slis"]
            continue
        rollback = metric in groups["rollback"] + groups["rollback_unless_shared"]
        hold = metric in groups["hold"]
        assert result["rollback_slis"] == ([metric] if rollback else [])
        assert result["hold_slis"] == ([metric] if hold else [])
        assert result["shared_ot_misses"] == []
        assert result["decision"] == ("rollback" if rollback else "hold" if hold else "pass")
        if metric in groups["rollback_unless_shared"]:
            _miss(metrics._row(report, "incumbent", metric), entry)
            result = metrics._assess(predecessor, report)
            assert result["decision"] == "hold" and result["shared_ot_misses"] == [metric]
            assert not (result["rollback_slis"] or result["hold_slis"] or result["not_reported"])


def test_refresh_and_audit_match_the_offline_tools(draft):
    import test_phase12_corpus_refresh as cases
    from scripts import corpus_refresh, x6_quarterly_audit

    refresh = draft["rollout"]["refresh"]
    assert refresh["rights_reviewer"] == corpus_refresh.REVIEWER
    assert refresh["citation_export_max_age_seconds"] == corpus_refresh.EXPORT_AGE.total_seconds()
    packet = cases.evidence(cases.OLD, cases.NEW)
    assert refresh["approvals"] == len(packet["approvals"]) == 2
    status, result = corpus_refresh.record(cases.OLD, cases.NEW, cases.REGISTER_HEAD.encode(), packet,
                                           environment="development", now=cases.NOW)
    assert status == 0 and refresh["dual_id_until"] == result["dual_id_window"]["until"]
    for change in (lambda p: p["approvals"].pop(), cases._third):
        assert "two_approvals_needed" in cases.judged(change)
    for field, flag in (("person", "distinct_people"), ("role", "distinct_roles")):
        assert refresh[flag] is True
        for peer in ("preparer", "approver"):
            def repeat(p):
                other = p["preparer"] if peer == "preparer" else p["approvals"][0]
                p["approvals"][1][field] = other[field]
            assert f"same_{field}_twice" in cases.judged(repeat)
    assert draft["rollout"]["audit"]["maximum_review_rounds"] == x6_quarterly_audit.MAX_ROUNDS


def _expected_fields(main):
    fields = {"phase12_exit_passed": False}
    for name in ("controller", "cohort", "smoke", "audit", "refresh"):
        key = "rollout_" + name
        fields[key] = fields[key + "_setting"] = getattr(main.settings, key)
    return fields


def test_startup_ready_and_both_refusals_agree(monkeypatch, caplog, predecessor):
    import logging
    from types import SimpleNamespace
    from fastapi.testclient import TestClient
    from app import main
    from app.core.log_events import EVENTS

    def unavailable():
        raise RuntimeError("synthetic database failure")

    monkeypatch.setattr(main.settings, "rollout_cohort", "on")
    expected = _expected_fields(main)
    assert len(expected) == 11 and expected.keys() <= EVENTS["startup"]
    assert main._phase12_fields(predecessor) == expected
    lifted = SimpleNamespace(raw={"flag_policy": {"phase12_exit_passed": True}})
    assert main._phase12_fields(lifted) == dict(expected, phase12_exit_passed=True)
    with caplog.at_level(logging.INFO, logger="qcai.api"), TestClient(main.app) as client:
        startup, = [getattr(r, main.FIELDS) for r in caplog.records if getattr(r, main.FIELDS, {}).get("event") == "startup"]
        ready = client.get("/ready")
        with monkeypatch.context() as m:
            m.setattr(main.get_course_store(), "lessons", [])
            building = client.get("/ready")
        with monkeypatch.context() as m:
            m.setattr(main, "SessionLocal", unavailable)
            degraded = client.get("/ready")
    assert [r.status_code for r in (ready, building, degraded)] == [200, 503, 503]
    assert [r.json()["status"] for r in (ready, building, degraded)] == ["ready", "building", "degraded"]
    for body in (startup, ready.json(), building.json(), degraded.json()):
        assert {k: v for k, v in body.items() if k.startswith(("rollout_", "phase12_"))} == expected
        assert not ({k.lower() for k in body} & {k.lower() for k in policy.KILL_SWITCHES})
        assert "abstain_only" not in json.dumps(body) and "pre_verified_only" not in json.dumps(body)


def test_readiness_extension_preserves_decisions_and_admission():
    from app import main
    import test_phase12_admission as evidence
    import test_phase12_rollback_decision as verdict

    package = evidence._package()
    fields = main._phase12_fields(package)
    data, scope = verdict.full_case(package)
    before = verdict.assess(data, scope, package)
    data["ready"]["body"].update(fields)
    after = verdict.assess(data, scope, package)
    assert before.decision == after.decision == "promote"
    assert before.causes == after.causes and before.problems == after.problems == []

    pair, scope = evidence._pair()
    before = evidence._admit(pair, scope)
    for side in ("ready", "incumbent_ready"):
        pair[side]["body"].update(fields)
    after = evidence._admit(pair, scope)
    assert before.decision == after.decision == "admitted"
    assert before.failed_conditions == after.failed_conditions == []
    assert not before.problems and not after.problems


def _parse(raw):
    return packages.parse_config_package(raw, path=packages.DEFAULT_PACKAGE_PATH,
                                         sha256=packages.canonical_sha256(raw), hash_verified=True)


def test_kept_v12_has_its_own_policy_when_v13_is_current(monkeypatch):
    original = json.loads(packages.DEFAULT_PACKAGE_PATH.read_bytes())
    assert original["schema_version"] == packages.ROLLOUT_SCHEMA_VERSION == 12
    newer = dict(original, schema_version=13, package_version="13.0.0")
    monkeypatch.setattr(packages, "LATEST_SCHEMA_VERSION", 13)
    monkeypatch.setattr(records, "STAGE_PERCENT", {**records.STAGE_PERCENT, "canary": 20})
    assert _parse(original).schema_version == 12
    with pytest.raises(packages.ConfigPackageError, match="rollout policy"):
        _parse(newer)
    newer["rollout"] = policy.rollout_policy(newer["operations"]["slo"]["entries"])
    assert _parse(newer).schema_version == 13
    broken = deepcopy(original)
    broken["rollout"]["canary"]["percent"] = True
    with pytest.raises(packages.ConfigPackageError):
        _parse(broken)


def test_loader_refusals_never_echo_package_values():
    raw = json.loads(packages.DEFAULT_PACKAGE_PATH.read_bytes())
    assert raw["schema_version"] == 12
    cases = [
        (raw, "rollout", "marker"), (raw["flag_policy"], "phase12_exit_passed", "marker"),
        (raw["flag_policy"], "phase12_exit_evidence", "marker"),
        (raw["rollout"], "version", "marker"), (raw["rollout"]["canary"], "percent", "marker"),
        (raw["rollout"]["triggers"], "slis", "marker"), (raw["rollout"], "kill_switches", ["marker"]),
        (raw["rollout"]["refresh"], "approvals", "marker"), (raw["rollout"]["audit"], "draw", "marker"),
        (raw["rollout"]["refresh"], "rights_reviewer", "marker"),
    ]
    for parent, name, value in cases:
        previous, parent[name] = parent[name], value
        with pytest.raises(packages.ConfigPackageError) as caught:
            _parse(raw)
        assert "marker" not in str(caught.value)
        parent[name] = previous
    assert _parse(raw).hash_verified


def test_governed_load_in_a_fresh_process_is_offline_and_lightweight(tmp_path):
    from pathlib import Path
    import subprocess
    import sys

    program = """
import os
import sys
os.environ["DATABASE_URL"] = "sqlite:///:memory:"
sys.path.insert(0, sys.argv[1])
from sqlalchemy import event
from sqlalchemy.engine import Engine
def refuse(*args):
    raise AssertionError("unexpected SQL")
event.listen(Engine, "before_cursor_execute", refuse)
def guard(name, args):
    if name in {"sqlite3.connect", "socket.connect"}:
        raise AssertionError("unexpected connection")
sys.addaudithook(guard)
from app.core.config_package import DEFAULT_PACKAGE_PATH, load_config_package
package = load_config_package(DEFAULT_PACKAGE_PATH, governed=True)
assert package.schema_version == 12 and package.hash_verified
for name in ("results", "decision", "admission", "recommission_gate"):
    assert "app.services.rollout." + name not in sys.modules
assert not any(name.split(".")[0] == "scripts" for name in sys.modules)
"""
    result = subprocess.run([sys.executable, "-I", "-B", "-c", program, str(Path(__file__).resolve().parents[1])],
                            cwd=tmp_path, capture_output=True, timeout=60)
    assert result.returncode == 0


def test_governed_default_keeps_active_rollout_outside_development_closed():
    from app.core.config import Settings
    from pydantic import ValidationError

    shipped = packages.load_config_package(packages.DEFAULT_PACKAGE_PATH, governed=True)
    assert shipped.hash_verified and shipped.is_default_path
    assert shipped.raw["flag_policy"]["phase12_exit_passed"] is False
    for environment in ("test", "research", "staging", "production"):
        with pytest.raises(ValidationError, match="phase12_exit_passed is false"):
            Settings(_env_file=None, environment=environment, rollout_controller="plan")
