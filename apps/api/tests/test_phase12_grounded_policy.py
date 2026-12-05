"""D-29 permits a grounded stage or smoke only within its recorded financial and evidence limits."""

from datetime import date
from io import StringIO
import json
import sys

import pytest

import test_deployment_pipeline as phase11
from test_phase12_stage_build import _packet


DAY = date(2026, 12, 4)
REVISION = "qcai-api-00001-new"


def _grounded_packet():
    packet = _packet("qcai-api")
    packet["health"]["body"]["claude_tutor"] = "grounded"
    packet["recorded_tutor_modes"] = []
    packet["tutor_policy"] = {
        "owner_decision": "P2-12-D-29",
        "limits": {"revision": REVISION, "daily_micro_usd": 7_000_000, "principal_daily_turns": 30},
        "budget_day": {"registry": "claude-tutor", "day": DAY.isoformat(), "spent": 6_000_000},
        "scope": {"models": "claude_tutor_and_fallbacks", "excluded_from": ["recommissioning", "CUSUM", "X6"],
                  "no_claude_evidence_for": ["AC-12-4", "AC-12-5"]},
    }
    return packet


def _policy(packet):
    from app.services.rollout.tutor_policy import assess_tutor_policy

    return assess_tutor_policy(packet, revision=REVISION, utc_day=DAY)


def test_phase12_d29_accepts_grounded_within_the_cap_and_records_the_evidence_limits():
    packet = _grounded_packet()
    packet["tutor_policy"]["budget_day"]["spent"] = 7_000_000
    result = _policy(packet)
    assert result["mode"] == "grounded" and result["problems"] == []
    assert result["excluded_from"] == ["recommissioning", "CUSUM", "X6"]
    assert result["no_claude_evidence_for"] == ["AC-12-4", "AC-12-5"]
    assert result["claude_answer_verification"] == "unverified"


def test_phase12_d29_reads_the_api_health_contract_and_the_modes_in_stage_records():
    packet = _grounded_packet()
    del packet["health"]["body"]["claude_tutor"]
    del packet["tutor_policy"]
    assert _policy(packet) == {"mode": "off", "problems": []}
    packet["recorded_tutor_modes"] = ["grounded", "off"]
    historical = _policy(packet)
    assert historical["mode"] == "grounded" and historical["problems"]
    packet["tutor_policy"] = _grounded_packet()["tutor_policy"]
    assert _policy(packet)["problems"] == []


@pytest.mark.parametrize("path,value", [
    (("owner_decision",), "D-05"), (("owner_decision",), None),
    (("limits","revision"), "qcai-api-00002-old"), (("limits","daily_micro_usd"), 7_000_001),
    (("limits","daily_micro_usd"), True), (("limits","principal_daily_turns"), 31),
    (("limits","principal_daily_turns"), False), (("budget_day","registry"), "another"),
    (("budget_day","day"), "2026-12-03"), (("budget_day","spent"), None),
    (("budget_day","spent"), -1), (("budget_day","spent"), 7_000_001), (("budget_day","spent"), True),
    (("scope","models"), "primary_only"), (("scope","excluded_from"), ["CUSUM", "X6"]),
    (("scope","excluded_from"), ["recommissioning", "X6"]), (("scope","excluded_from"), ["recommissioning", "CUSUM"]),
    (("scope","no_claude_evidence_for"), ["AC-12-4"]), (("scope","no_claude_evidence_for"), ["AC-12-5"]),
])
def test_phase12_d29_refuses_missing_authority_bounds_and_incomplete_scope(path, value):
    packet = _grounded_packet()
    field = packet["tutor_policy"]
    for name in path[:-1]:
        field = field[name]
    field[path[-1]] = value
    assert _policy(packet)["problems"]


@pytest.mark.parametrize("where", ["health", "records"])
def test_phase12_unknown_tutor_mode_cannot_be_interpreted_as_off(where):
    packet = _grounded_packet()
    if where == "health":
        packet["health"]["body"]["claude_tutor"] = None
    else:
        packet["recorded_tutor_modes"] = ["unknown"]
    assert _policy(packet)["problems"]


def test_phase12_stricter_operating_limits_apply_to_the_actual_day_charge():
    packet = _grounded_packet()
    packet["tutor_policy"]["limits"].update(daily_micro_usd=3_000_000, principal_daily_turns=10)
    packet["tutor_policy"]["budget_day"]["spent"] = 3_000_000
    assert not _policy(packet)["problems"]
    packet["tutor_policy"]["budget_day"]["spent"] += 1
    assert _policy(packet)["problems"]


def test_phase12_grounded_policy_counts_an_outstanding_reservation_on_its_original_day(fresh_database_url, monkeypatch):
    from sqlalchemy import create_engine, select
    from app.db_models import GatewayBudgetDay
    from app.gateway import controls

    engine = create_engine(fresh_database_url)
    table = GatewayBudgetDay.__table__
    dates = [DAY]
    budget = controls.DatabaseBudget("claude-tutor", 7_000_000, today=lambda: dates[0])
    packet = _grounded_packet()
    packet["tutor_policy"]["limits"]["daily_micro_usd"] = 4_000_000
    try:
        table.create(engine)
        # Restore the shared engine before pytest runs its gateway cleanup fixtures.
        with monkeypatch.context() as reservation_patch:
            reservation_patch.setattr(controls, "_engine", lambda: engine)
            charge = budget.reserve_charge(5_000_000)
            assert charge is not None

            def exported_row():
                with engine.connect() as connection:
                    row = connection.execute(select(table.c.registry, table.c.day, table.c.spent)
                                             .where(table.c.registry == charge.registry, table.c.day == charge.day.isoformat())).one()
                    return dict(row._mapping)
            packet["tutor_policy"]["budget_day"] = exported_row()
            assert _policy(packet)["problems"] and packet["tutor_policy"]["budget_day"]["spent"] == 5_000_000
            dates[0] = DAY.replace(day=5)
            budget.release(2_000_000, charge)
            packet["tutor_policy"]["budget_day"] = exported_row()
            assert packet["tutor_policy"]["budget_day"]["spent"] == 3_000_000
            assert not _policy(packet)["problems"]
    finally:
        engine.dispose()


def test_phase12_grounded_cli_binds_the_policy_to_the_correct_tag_and_utc_day(monkeypatch, capsys):
    from scripts import rollout_stage

    args = ["--check-tutor-policy", "--utc-day", DAY.isoformat(), "--service", "qcai-api", "--revision", REVISION,
            "--commit", phase11.COMMIT, "--digest", phase11.DIGEST, "--repository", phase11.REPOSITORY]
    for change in ("none", "earlier-day", "crossed-health", "over-cap", "records-omitted"):
        packet = _grounded_packet()
        if change == "earlier-day":
            packet["tutor_policy"]["budget_day"]["day"] = "2026-12-03"
        elif change == "crossed-health":
            packet["health"]["url"] = packet["ready"]["url"]
        elif change == "over-cap":
            packet["tutor_policy"]["budget_day"]["spent"] = 7_000_001
        elif change == "records-omitted":
            del packet["recorded_tutor_modes"]
        monkeypatch.setattr(sys, "stdin", StringIO(json.dumps(packet)))
        assert rollout_stage.main(args) == (0 if change == "none" else 1)
        out = json.loads(capsys.readouterr().out)
        assert out["promotion_authorized"] is False
        assert out["conditions"][-1] == "grounded_tutor_policy"
