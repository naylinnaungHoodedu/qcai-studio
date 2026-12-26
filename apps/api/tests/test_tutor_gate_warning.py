"""Operator-only gate warnings. No change to readiness, provider calls or billing."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import logging
import threading

import pytest
from fastapi.testclient import TestClient

from app import main
from app.core.log_events import EVENTS
from app.core.structured_logging import FIELDS
from app.gateway import claude_tutor as tutor, tutor_warmup
from app.services import provider_attempts
from test_claude_tutor import FakeAnthropicClient, GROUNDED, MemoryBudget, MemoryTurns, OPEN, Secrets, call


EVENT = "claude_tutor.gate_closed"
REASONS = ("no_key", "adapter_disabled", "egress_not_opted_in")
MARKER = "synthetic-private-marker"


@pytest.fixture(autouse=True)
def isolated_gate(monkeypatch):
    monkeypatch.setattr(tutor, "_observed_gate_reason", None, raising=False)
    monkeypatch.setattr(provider_attempts, "_cutover_observed", False)


def _blocked(reason):
    flags = {"model_egress_providers": [tutor.PROVIDER], "model_gateway_disabled_adapters": []}
    if reason == "adapter_disabled":
        flags["model_gateway_disabled_adapters"] = [tutor.ADAPTER_ID]
    if reason == "egress_not_opted_in":
        flags["model_egress_providers"] = []
    return OPEN.model_copy(update=flags)


def _warnings(caplog):
    found = []
    for record in caplog.records:
        fields = getattr(record, FIELDS, {}) or {}
        if fields.get("event") == EVENT:
            assert record.levelno == logging.WARNING
            assert fields.keys() == {"event", "reason"} and fields["reason"] in REASONS
            assert not record.args
            for forbidden in (MARKER, tutor.SECRET_REF, tutor.ADAPTER_ID, GROUNDED.model, "TUTOR_CLAUDE_"):
                assert forbidden not in record.getMessage() + str(fields)
            found.append(fields["reason"])
    return found


@pytest.mark.parametrize("reason", REASONS)
def test_lifespan_reports_the_closed_gate_once_and_polls_and_turns_never_repeat_it(monkeypatch, caplog, reason):
    settings = _blocked(reason)
    now = datetime(2030, 1, 1, tzinfo=UTC)
    monkeypatch.setattr(tutor, "get_claude_tutor_settings", lambda: GROUNDED)
    monkeypatch.setattr(tutor, "_utc_now", lambda: now)
    report = tutor_warmup.report_gate
    monkeypatch.setattr(tutor_warmup, "report_gate", lambda _: report(settings, secrets=Secrets({})))
    fake = FakeAnthropicClient()
    with TestClient(main.app) as client:
        assert _warnings(caplog) == [reason]
        for _ in range(3):
            assert client.get("/health").json()["claude_tutor"] == "grounded"
            ready = client.get("/ready")
            assert ready.status_code == 200 and ready.json()["status"] == "ready"
            assert call(fake, settings=settings, secrets=Secrets({}), question=MARKER) is None
    assert fake.calls == [] and _warnings(caplog) == [reason]
    assert EVENTS[EVENT] == frozenset({"reason"})


@pytest.mark.parametrize("reason", REASONS)
def test_protected_dispatch_settings_still_report_the_gate(monkeypatch, caplog, reason):
    monkeypatch.setattr(provider_attempts, "_cutover_observed", True)
    settings = _blocked(reason).model_copy(update={
        "tutor_provider_attempts_enabled": True,
        "tutor_provider_attempts_cutover": datetime(2026, 12, 4, tzinfo=UTC),
    })
    assert tutor.observed_closed_reason(settings, GROUNDED, secrets=Secrets({})) == reason
    assert _warnings(caplog) == [reason]
    monkeypatch.setattr(tutor, "_observed_gate_reason", None)
    caplog.clear()
    tutor_warmup.report_gate(settings, GROUNDED, secrets=Secrets({}))
    assert _warnings(caplog) == [reason]


def test_a_stored_cutover_without_its_settings_keeps_startup_quiet(monkeypatch, caplog):
    monkeypatch.setattr(tutor, "get_claude_tutor_settings", lambda: GROUNDED)
    monkeypatch.setattr(tutor, "_utc_now", lambda: datetime(2030, 1, 1, tzinfo=UTC))
    report = tutor_warmup.report_gate
    monkeypatch.setattr(tutor_warmup, "report_gate", lambda _: report(OPEN, secrets=Secrets({})))
    monkeypatch.setattr(provider_attempts, "stored_cutover", lambda db: datetime(2026, 12, 4, tzinfo=UTC))
    with TestClient(main.app) as client:
        assert provider_attempts.cutover_observed()
        assert client.get("/health").json()["tutor_submission_keys"] == "replay-only"
    assert _warnings(caplog) == []


def test_only_changes_and_recurrence_after_recovery_emit_warnings(caplog):
    fake = FakeAnthropicClient()
    for reason in (*REASONS, "no_key"):
        for _ in range(2):
            assert call(fake, settings=_blocked(reason), secrets=Secrets({}), question=MARKER) is None
    # A healthy check with no evidence makes no call but clears the last observed failure.
    assert call(fake, passages=[]) is None
    assert call(fake, secrets=Secrets({})) is None
    assert _warnings(caplog) == [*REASONS, "no_key", "no_key"]
    assert fake.calls == []


def test_concurrent_first_observations_emit_one_warning(caplog):
    barrier = threading.Barrier(12)
    fake = FakeAnthropicClient()

    def ask(_):
        barrier.wait(timeout=10)
        return call(fake, secrets=Secrets({}), question=MARKER)

    with ThreadPoolExecutor(max_workers=12) as pool:
        assert list(pool.map(ask, range(12))) == [None] * 12
    assert _warnings(caplog) == ["no_key"] and fake.calls == []


@pytest.mark.parametrize("reason", ["off", "expired", "gateway", "retrieval", "daily", "principal",
                                    "replay", "protected", "observed"])
def test_intended_states_are_quiet(caplog, monkeypatch, reason):
    fake = FakeAnthropicClient()
    options = {
        "off": {"claude": GROUNDED.model_copy(update={"mode": "off"})},
        "expired": {"now": GROUNDED.expires_at},
        "gateway": {"settings": OPEN.model_copy(update={"model_gateway_kill_switch": "all"})},
        "retrieval": {"settings": OPEN.model_copy(update={"retrieval_kill_switch": "abstain_only"})},
        "daily": {"budget": MemoryBudget(units=0)},
        "principal": {"turns": MemoryTurns(limit=0)},
        "replay": {"settings": OPEN.model_copy(update={"tutor_provider_attempts_cutover": datetime.now(UTC)})},
        "protected": {"settings": OPEN.model_copy(update={"tutor_provider_attempts_enabled": True})},
        "observed": {},
    }[reason]
    if reason == "observed":
        monkeypatch.setattr(provider_attempts, "_cutover_observed", True)
    if reason not in ("daily", "principal"):
        options["secrets"] = Secrets({})
    if reason not in ("daily", "principal", "protected"):
        policy = options.get("claude", GROUNDED)
        if reason == "expired":
            policy = GROUNDED.model_copy(update={"expires_at": datetime.now(UTC) - timedelta(days=1)})
        assert tutor_warmup.start(options.get("settings", OPEN), policy, secrets=Secrets({})) is None
        tutor_warmup.report_gate(options.get("settings", OPEN), policy, secrets=Secrets({}))
    assert call(fake, **options) is None
    assert _warnings(caplog) == [] and fake.calls == []


@pytest.mark.parametrize("close_at", [2, 3])
def test_gate_change_after_the_reservation_is_reported_without_spending(monkeypatch, caplog, close_at):
    original, checks = tutor.closed_reason, []

    def changing(*args, **kwargs):
        checks.append(1)
        if len(checks) >= close_at:
            return "egress_not_opted_in"
        return original(*args, **kwargs)

    monkeypatch.setattr(tutor, "closed_reason", changing)
    fake, budget, turns = FakeAnthropicClient(), MemoryBudget(), MemoryTurns()
    assert call(fake, budget=budget, turns=turns) is None
    assert fake.calls == [] and budget.spent == 0 and not any(turns.counts.values())
    assert _warnings(caplog) == ["egress_not_opted_in"]


def test_pure_gate_queries_do_not_emit_an_operator_warning(caplog):
    assert tutor.closed_reason(OPEN, GROUNDED, secrets=Secrets({})) == "no_key"
    assert not tutor.is_enabled(OPEN, GROUNDED, secrets=Secrets({}))
    assert _warnings(caplog) == []


def test_unknown_reasons_are_never_forwarded_and_a_log_failure_keeps_the_gate_closed(monkeypatch, caplog):
    with monkeypatch.context() as patch:
        patch.setattr(tutor, "closed_reason", lambda *args, **kw: MARKER)
        assert tutor.observed_closed_reason(OPEN, GROUNDED, secrets=Secrets({})) == MARKER
    assert _warnings(caplog) == [] and MARKER not in caplog.text
    attempts = []

    def failed_log(*args, **kwargs):
        attempts.append(1)
        raise RuntimeError("log unavailable")

    monkeypatch.setattr(tutor.LOGGER, "warning", failed_log)
    assert tutor.observed_closed_reason(OPEN, GROUNDED, secrets=Secrets({})) == "no_key"
    assert attempts == [1]


@pytest.mark.parametrize("reason", REASONS)
def test_gate_counter_matches_the_actual_warning_and_only_the_three_reasons(caplog, reason):
    import json
    from pathlib import Path

    from app.core.structured_logging import JsonLineFormatter
    from scripts import monitoring_config as monitor

    assert set(REASONS) == set(tutor._REPAIRABLE_GATES)
    assert tutor.observed_closed_reason(_blocked(reason), GROUNDED, now=datetime(2030, 1, 1, tzinfo=UTC),
                                        secrets=Secrets({})) == reason
    assert _warnings(caplog) == [reason]
    row, = [r for r in caplog.records if getattr(r, FIELDS, {}).get("event") == EVENT]
    payload = json.loads(JsonLineFormatter().format(row))
    assert payload["event"] == EVENT and payload["reason"] == reason
    metrics = monitor.read_definitions(Path(__file__).resolve().parents[3])["event_metrics"]
    gate, = [metric for metric in metrics if EVENT in metric["filter"]]
    assert gate["id"] == "claude-tutor-gate-closed"
    choices = " OR ".join(json.dumps(r) for r in REASONS)
    assert gate["filter"] == f'jsonPayload.event="{EVENT}" AND jsonPayload.reason=({choices})'
