"""Phase 11 spend caps, windows and shared provider limits (plan Phase 11 task 9, L1765 "provider caps, shared rate
limits"; AC-11-8 "Spend at cap refuses calls and alerts", L1788; design E22a, c, d, f; PD-82).

Two gateways built by build_gateway over one database are two API instances: they spend from one registry-day row,
one row per provider day and registry month (gateway_budget_windows) and one provider call count
(gateway:<registry>:<provider> in the rate-limit counters), so the cap, its alert and the limit hold however many
instances run. The cap refuses calls (an eligibility drop, or a reservation that stops the gateway with
budget_breach), and gateway.budget_exhausted is logged exactly once per registry and window across instances, never
silently; a zero budget or window is configuration and logs nothing. These tests run on SQLite and on both PostgreSQL
drivers (TEST_DATABASE_URL). They prove the repository mechanism of AC-11-8 in CI only: no real provider has a
non-zero cap (A-15, hold H9), and no alert policy is created (D-05).
"""

from __future__ import annotations

import dataclasses
from datetime import date
import json
import logging
from pathlib import Path

import httpx
import pytest

from app.core.config import Settings
from app.core.config_package import get_config_package
from app.gateway.adapters import FakeAdapter
from v2_fakes import FakeSecretStore, fake_spec

REPO_ROOT = Path(__file__).resolve().parents[3]
PACKAGE = get_config_package(Settings())
PAID = "test-provider"


class Today:
    def __init__(self, value: date = date(2026, 11, 28)) -> None:
        self.value = value

    def __call__(self) -> date:
        return self.value


def _package(*, daily: int = 100, provider_daily: dict | None = None, monthly: int | None = 1000, rates: dict | None = None,
             drop: tuple[str, ...] = ()):
    """The shipped package with the development registry's caps replaced (a package object built without the loader).
    drop names a map whose development entry for the fake provider (or, for monthly_units, the registry) is removed."""
    gateway = PACKAGE.gateway
    provider_map = {name: dict(values) for name, values in gateway.provider_daily_units.items()}
    provider_map["development"] = dict(provider_daily if provider_daily is not None else {"fake": 1000, PAID: 1000, "openai-embeddings": 1000})
    monthly_map = dict(gateway.monthly_units)
    monthly_map["development"] = monthly
    rate_map = {name: dict(values) for name, values in gateway.provider_calls_per_minute.items()}
    rate_map["development"] = dict(rates if rates is not None else {"fake": 1000, PAID: 1000, "openai-embeddings": 1000})
    if "provider_daily_units" in drop:
        provider_map["development"].pop("fake")
    if "monthly_units" in drop:
        monthly_map.pop("development")
    if "provider_calls_per_minute" in drop:
        rate_map["development"].pop("fake")
    daily_map = {**gateway.daily_units, "development": daily}
    replaced = dataclasses.replace(gateway, daily_units=daily_map, provider_daily_units=provider_map, monthly_units=monthly_map,
                                   provider_calls_per_minute=rate_map)
    return dataclasses.replace(PACKAGE, gateway=replaced)


def _instances(package, count: int = 2, *, settings: Settings | None = None, today: Today | None = None):
    from app.gateway.gateway import build_gateway

    built = [build_gateway(settings or Settings(model_egress_providers=[PAID]), package) for _ in range(count)]
    for gateway in built:
        if today is not None:
            gateway.budget.today = today
    return built


def _members():
    """A fake member, and a member of a second provider (PAID) served by a wired fake: two providers, no network."""
    fake = fake_spec("fake-alpha")
    paid = fake_spec("test-family", provider=PAID)
    return fake, paid


def _wire(gateways, *specs):
    for gateway in gateways:
        for spec in specs:
            served = spec if spec.provider == "fake" else fake_spec(spec.family, adapter_id=spec.adapter_id)
            gateway._adapters[spec.adapter_id] = FakeAdapter(served)


def _claim_item():
    from app.gateway.contracts import VerdictInstructions, VerdictRequest, VerdictSpan
    from app.services.v2_panel.rules import verifier_prompt_hash

    return VerdictRequest(claim_text="A claim.", span=VerdictSpan(span_id="span-" + "a" * 64, text="A claim."),
                          instructions=VerdictInstructions(prompt_hash=verifier_prompt_hash(), tool_contract_version="mcp-tools-v1"))


@pytest.fixture
def no_policy(monkeypatch):
    from app.gateway import policy

    monkeypatch.setattr(policy.PayloadPolicy, "check", lambda self, request, context: None)


def _events(caplog, name: str) -> list[dict]:
    return [record.json_fields for record in caplog.records if getattr(record, "json_fields", {}).get("event") == name]


def _day_spent(registry: str = "development") -> int:
    from sqlalchemy import func, select

    from app.core.db import SessionLocal
    from app.db_models import GatewayBudgetDay

    with SessionLocal() as db:
        return int(db.scalar(select(func.coalesce(func.sum(GatewayBudgetDay.spent), 0)).where(GatewayBudgetDay.registry == registry)))


def _window_rows() -> dict[tuple[str, str], tuple[int, bool]]:
    from sqlalchemy import select

    from app.core.db import SessionLocal
    from app.db_models import GatewayBudgetWindow

    with SessionLocal() as db:
        return {(row.scope, row.window_key): (row.spent, bool(row.exhausted)) for row in db.scalars(select(GatewayBudgetWindow))}


def test_cap_refuses_and_logs_exactly_one_budget_exhausted_across_two_instances(caplog, no_policy):
    from app.gateway.gateway import GatewayRefused

    caplog.set_level(logging.INFO, logger="qcai.gateway")
    first, second = _instances(_package(daily=3))
    fake, _ = _members()
    _wire((first, second), fake)
    first.verify(fake, _claim_item(), context=None)
    second.verify(fake, _claim_item(), context=None)
    first.verify(fake, _claim_item(), context=None)
    assert _events(caplog, "gateway.budget_exhausted") == []
    # The day's 3 units are spent: every eligibility check on either instance drops the member, and the first one alone
    # logs the cap (the exhausted flag, shared through the database).
    for _ in range(3):
        assert first.eligible([fake], settings=Settings()) == [] and second.eligible([fake], settings=Settings()) == []
    assert first.ineligible_reason(fake, settings=Settings()) == second.ineligible_reason(fake, settings=Settings()) == "budget"
    assert _events(caplog, "gateway.budget_exhausted") == [
        {"event": "gateway.budget_exhausted", "registry": "development", "window": "day", "provider": None, "units": 3, "spent": 3}]
    # A call past the cap is refused (the reservation crosses the day: the durable budget_breach stop) and logs no
    # second exhausted line.
    with pytest.raises(GatewayRefused):
        second.verify(fake, _claim_item(), context=None)
    assert len(_events(caplog, "gateway.budget_exhausted")) == 1 and _day_spent() == 3


def test_zero_budget_logs_nothing(caplog, no_policy):
    from app.gateway.gateway import GatewayRefused, GatewayStopped
    from v2_fakes import fresh_gateway

    caplog.set_level(logging.INFO, logger="qcai.gateway")
    fake, paid = _members()
    settings = Settings(model_egress_providers=[PAID])
    # A registry day of 0 (every budget outside development while A-15 is open), a provider day of 0, a month of 0 and
    # a per-process budget of 0: every member is ineligible, silently.
    cases = [_package(daily=0), _package(provider_daily={"fake": 0, PAID: 0, "openai-embeddings": 0}), _package(monthly=0)]
    for package in cases:
        (gateway,) = _instances(package, 1)
        _wire((gateway,), fake, paid)
        assert gateway.eligible([fake, paid], settings=settings) == []
    assert fresh_gateway(0).eligible([fake], settings=settings) == []
    # A call under a zero window is refused before anything is sent or spent, and the gateway stays open.
    (gateway,) = _instances(_package(monthly=0), 1)
    _wire((gateway,), fake)
    with pytest.raises(GatewayRefused) as excinfo:
        gateway.verify(fake, _claim_item(), context=None)
    assert not isinstance(excinfo.value, GatewayStopped) and gateway.state == "open"
    assert gateway._adapters[fake.adapter_id].calls == 0 and _day_spent() == 0
    assert _events(caplog, "gateway.budget_exhausted") == [] and _events(caplog, "gateway.budget_alert") == []
    assert _events(caplog, "gateway.stopped") == []


def test_day_rollover_resets_the_window(caplog, no_policy):
    caplog.set_level(logging.INFO, logger="qcai.gateway")
    today = Today()
    first, second = _instances(_package(provider_daily={"fake": 2, PAID: 1000, "openai-embeddings": 1000}), today=today)
    fake, _ = _members()
    _wire((first, second), fake)
    first.verify(fake, _claim_item(), context=None)
    second.verify(fake, _claim_item(), context=None)
    assert first.ineligible_reason(fake, settings=Settings()) == second.ineligible_reason(fake, settings=Settings()) == "budget"
    assert [line["window"] for line in _events(caplog, "gateway.budget_exhausted")] == ["provider_day"]
    # The next UTC day is a new window, open again, and its own cap alerts once more.
    today.value = date(2026, 11, 29)
    assert first.eligible([fake], settings=Settings()) == [fake] and second.eligible([fake], settings=Settings()) == [fake]
    second.verify(fake, _claim_item(), context=None)
    first.verify(fake, _claim_item(), context=None)
    assert first.ineligible_reason(fake, settings=Settings()) == "budget"
    lines = _events(caplog, "gateway.budget_exhausted")
    assert [(line["window"], line["provider"], line["units"], line["spent"]) for line in lines] == [("provider_day", "fake", 2, 2)] * 2
    rows = _window_rows()
    assert rows[("provider:fake", "2026-11-28")] == (2, True) and rows[("provider:fake", "2026-11-29")] == (2, True)
    assert rows[("registry", "2026-11")] == (4, False)


def test_breach_stop_persists_across_instances(no_policy):
    from app.gateway.controls import DatabaseStopStore, stop_rows
    from app.gateway.gateway import GatewayStopped

    today = Today()
    package = _package(daily=2)
    first, second = _instances(package, today=today)
    fake, _ = _members()
    _wire((first, second), fake)
    first.verify(fake, _claim_item(), context=None)
    first.verify(fake, _claim_item(), context=None)
    # A call that crosses the cap (no eligibility check first, as a race would) stops the gateway durably.
    with pytest.raises(GatewayStopped):
        second.verify(fake, _claim_item(), context=None)
    assert second.stop_reason == "budget_breach"
    first.refresh()
    assert (first.state, first.stop_reason) == ("stopped", "budget_breach")
    (later,) = _instances(package, 1, today=today)
    assert later.state == "stopped" and [row["reason"] for row in stop_rows()] == ["budget_breach"]
    # A new UTC day does not clear it: only an operator does, and only processes started afterwards open.
    today.value = date(2026, 11, 29)
    (next_day,) = _instances(package, 1, today=today)
    assert next_day.state == "stopped" and later.eligible([fake], settings=Settings()) == []
    assert DatabaseStopStore("development").clear() == "budget_breach"
    (cleared,) = _instances(package, 1, today=today)
    assert cleared.state == "open" and later.state == "stopped" and first.state == "stopped"


def test_provider_window_refuses_one_provider_while_another_spends(caplog, no_policy):
    caplog.set_level(logging.INFO, logger="qcai.gateway")
    settings = Settings(model_egress_providers=[PAID])
    first, second = _instances(_package(provider_daily={"fake": 2, PAID: 1000, "openai-embeddings": 1000}))
    fake, paid = _members()
    _wire((first, second), fake, paid)
    first.verify(fake, _claim_item(), context=None)
    second.verify(fake, _claim_item(), context=None)
    assert first.eligible([fake, paid], settings=settings) == [paid] and second.eligible([fake, paid], settings=settings) == [paid]
    for _ in range(3):
        second.verify(paid, _claim_item(), context=None)
    assert first.state == second.state == "open"
    rows = _window_rows()
    day = first.budget.today().isoformat()
    assert rows[("provider:fake", day)] == (2, True) and rows[(f"provider:{PAID}", day)] == (3, False) and _day_spent() == 5
    assert [(line["window"], line["provider"]) for line in _events(caplog, "gateway.budget_exhausted")] == [("provider_day", "fake")]


def test_monthly_window_refuses(caplog, no_policy):
    caplog.set_level(logging.INFO, logger="qcai.gateway")
    today = Today(date(2026, 11, 28))
    first, second = _instances(_package(monthly=3), today=today)
    fake, _ = _members()
    _wire((first, second), fake)
    first.verify(fake, _claim_item(), context=None)
    first.verify(fake, _claim_item(), context=None)
    today.value = date(2026, 11, 29)  # a new day, the same month: the day is fresh, the month is not
    second.verify(fake, _claim_item(), context=None)
    # The new day holds 99 of its 100 units, but the month bounds every spend of the registry.
    assert first.budget.snapshot()["spent_today"] == 1 and first.budget.remaining() == first.budget_remaining("fake") == 0
    assert first.ineligible_reason(fake, settings=Settings()) == second.ineligible_reason(fake, settings=Settings()) == "budget"
    today.value = date(2026, 11, 30)
    assert second.eligible([fake], settings=Settings()) == []
    assert [(line["window"], line["provider"], line["units"], line["spent"]) for line in _events(caplog, "gateway.budget_exhausted")] == [
        ("month", None, 3, 3)]
    today.value = date(2026, 12, 1)  # the next month opens
    assert first.eligible([fake], settings=Settings()) == [fake]


def test_refused_window_spends_no_registry_day_units(no_policy):
    from app.gateway.gateway import GatewayStopped

    (gateway,) = _instances(_package(daily=10, provider_daily={"fake": 1, PAID: 1000, "openai-embeddings": 1000}), 1)
    fake, _ = _members()
    _wire((gateway,), fake)
    budget = gateway.budget
    assert budget.reserve(1, provider="fake") is True
    assert budget.reserve(1, provider="fake") is False  # the provider day cannot cover it: no window is spent
    assert _day_spent() == 1 and _window_rows()[("registry", budget.today().strftime("%Y-%m"))] == (1, False)
    with pytest.raises(GatewayStopped):
        gateway.verify(fake, _claim_item(), context=None)
    assert _day_spent() == 1 and budget.snapshot()["spent_today"] == 1
    assert _window_rows()[("registry", budget.today().strftime("%Y-%m"))] == (1, False)


def test_shared_provider_rate_limit_returns_rate_limited_without_a_stop(caplog, no_policy):
    from app.gateway.controls import stop_rows
    from app.gateway.gateway import GatewayRefused, GatewayStopped

    caplog.set_level(logging.INFO, logger="qcai.gateway")
    first, second = _instances(_package(rates={"fake": 2, PAID: 1000, "openai-embeddings": 1000}))
    fake, _ = _members()
    _wire((first, second), fake)
    first.verify(fake, _claim_item(), context=None)
    second.verify(fake, _claim_item(), context=None)
    # Two calls this minute across the two instances spend the provider's shared rate.
    assert first.ineligible_reason(fake, settings=Settings()) == second.ineligible_reason(fake, settings=Settings()) == "rate_limited"
    with pytest.raises(GatewayRefused) as excinfo:
        first.verify(fake, _claim_item(), context=None)
    assert not isinstance(excinfo.value, GatewayStopped)
    assert first.state == second.state == "open" and stop_rows() == []
    assert first._adapters[fake.adapter_id].calls == 1 and _day_spent() == 2  # the refused call sent and spent nothing
    lines = _events(caplog, "gateway.rate_limited")
    assert lines and all(line == {"event": "gateway.rate_limited", "registry": "development", "provider": "fake"} for line in lines)
    assert _events(caplog, "gateway.stopped") == []


def test_provider_rate_limit_is_shared_even_with_memory_storage(no_policy):
    from app.core.rate_limit_storage import DatabaseStorage

    # RATE_LIMIT_STORAGE=memory keeps the HTTP limits per process (development only; refused elsewhere without the
    # override): the provider limit still uses the database store, so two instances share it.
    settings = Settings(rate_limit_storage="memory")
    first, second = _instances(_package(rates={"fake": 1, PAID: 1000, "openai-embeddings": 1000}), settings=settings)
    assert all(type(gateway.rate_limit.storage) is DatabaseStorage for gateway in (first, second))
    fake, _ = _members()
    _wire((first, second), fake)
    first.verify(fake, _claim_item(), context=None)
    assert second.ineligible_reason(fake, settings=settings) == "rate_limited"
    assert first.ineligible_reason(fake, settings=settings) == "rate_limited"


def test_rate_limit_store_error_returns_rate_limit_unavailable_with_no_spend(caplog, monkeypatch, no_policy):
    from sqlalchemy.exc import OperationalError

    from app.core.rate_limit_storage import DatabaseStorage
    from app.gateway.controls import stop_rows
    from app.gateway.gateway import GatewayRefused, GatewayStopped
    from app.gateway.metrics import GATEWAY_METRICS

    def down(*args, **kwargs):
        raise OperationalError("SELECT rate_limit_counters", {}, Exception("database unavailable"))

    caplog.set_level(logging.INFO, logger="qcai.gateway")
    GATEWAY_METRICS.reset()
    (gateway,) = _instances(_package(), 1)
    fake, _ = _members()
    _wire((gateway,), fake)
    monkeypatch.setattr(DatabaseStorage, "get", down)
    monkeypatch.setattr(DatabaseStorage, "incr", down)
    assert gateway.eligible([fake], settings=Settings()) == []
    assert gateway.ineligible_reason(fake, settings=Settings()) == "rate_limit_unavailable"
    assert GATEWAY_METRICS.snapshot()["ineligible"] == {"rate_limit_unavailable": 1}
    with pytest.raises(GatewayRefused) as excinfo:
        gateway.verify(fake, _claim_item(), context=None)
    assert not isinstance(excinfo.value, GatewayStopped) and gateway.state == "open" and stop_rows() == []
    assert gateway._adapters[fake.adapter_id].calls == 0 and _day_spent() == 0 and _window_rows() == {}
    assert len(_events(caplog, "gateway.rate_limit_unavailable")) == 3
    assert all(line == {"event": "gateway.rate_limit_unavailable", "registry": "development", "provider": "fake"}
               for line in _events(caplog, "gateway.rate_limit_unavailable"))
    assert GATEWAY_METRICS.snapshot()["calls"] == {f"{fake.adapter_id}:refused": 1}


def _http_member(gateway, seen: list):
    """A PAID member served by HttpJsonAdapter over httpx.MockTransport (no network) on this gateway: its first attempt
    is answered 503 (a retryable status) and every later one 200, and caps.max_retries allows one retry."""
    from app.gateway.adapters import HttpJsonAdapter

    spec = fake_spec("test-family", provider=PAID, endpoint="https://verifier.invalid/v1", auth_header="x-api-key",
                     secret_ref="TEST_PROVIDER_KEY", max_retries=1)
    ok = {"output": {"verdict": "SUPPORTED", "ehmf_type": None, "span_id": "span-" + "a" * 64}, "usage": {"cost_units": 1}}

    def handler(http_request: httpx.Request) -> httpx.Response:
        seen.append(http_request)
        return httpx.Response(503) if len(seen) == 1 else httpx.Response(200, json=ok)

    gateway._adapters[spec.adapter_id] = HttpJsonAdapter(spec, secret_store=FakeSecretStore({"TEST_PROVIDER_KEY": "test-key-0123456789"}),
                                                         transport=httpx.MockTransport(handler), sleep=lambda seconds: None)
    return spec


@pytest.mark.parametrize("fault", [None, "store"])
def test_a_retry_takes_the_shared_call_rate_and_a_refused_retry_is_refused_without_a_stop(fault, caplog, monkeypatch, no_policy):
    from sqlalchemy.exc import OperationalError

    from app.core.rate_limit_storage import DatabaseStorage
    from app.gateway.controls import stop_rows
    from app.gateway.gateway import GatewayRefused, GatewayStopped

    # Design E22d: every attempt an adapter sends, a retry included, takes one call of the provider's shared rate before
    # it is sent. A retry the rate refuses (rate_limited) or cannot read (rate_limit_unavailable) is not sent, and the
    # call is refused (GatewayRefused): never the budget_breach stop a budget-refused retry gives, never a silent bypass.
    caplog.set_level(logging.INFO, logger="qcai.gateway")
    settings = Settings(model_egress_providers=[PAID])
    first, second = _instances(_package(rates={"fake": 1000, PAID: 1 if fault is None else 1000, "openai-embeddings": 1000}),
                               settings=settings)
    seen: list = []
    spec = _http_member(first, seen)
    _http_member(second, [])
    if fault == "store":
        real_incr = DatabaseStorage.incr
        taken = []

        def incr_then_down(self, *args, **kwargs):
            taken.append(1)
            if len(taken) > 1:  # the first attempt's call is taken; the retry's store write fails
                raise OperationalError("UPDATE rate_limit_counters", {}, Exception("database unavailable"))
            return real_incr(self, *args, **kwargs)

        monkeypatch.setattr(DatabaseStorage, "incr", incr_then_down)
    assert first.eligible([spec], settings=settings) == [spec]
    with pytest.raises(GatewayRefused) as excinfo:
        first.verify(spec, _claim_item(), context=None)
    expected = "rate_limited" if fault is None else "rate_limit_unavailable"
    assert not isinstance(excinfo.value, GatewayStopped) and expected in str(excinfo.value)
    # The retry was not sent: the transport saw the first attempt alone, and only its units are spent.
    assert len(seen) == 1 and _day_spent() == spec.cost_units_per_call
    assert first.state == second.state == "open" and first.stop_reason is None and stop_rows() == []
    assert _events(caplog, "gateway.stopped") == [] and _events(caplog, "gateway.budget_exhausted") == []
    calls = [(line["outcome"], line["cost_units"]) for line in _events(caplog, "gateway.call")]
    assert calls == [("error", spec.cost_units_per_call)]
    assert _events(caplog, f"gateway.{expected}") == [{"event": f"gateway.{expected}", "registry": "development", "provider": PAID}]
    if fault is None:
        # The rate is shared: the first instance's one call this minute spends it for the second instance too.
        assert second.ineligible_reason(spec, settings=settings) == "rate_limited"


def _embedding_reply(http_request: httpx.Request) -> httpx.Response:
    inputs = json.loads(http_request.content)["input"]
    return httpx.Response(200, json={"data": [{"index": index, "embedding": [0.5, float(index)]} for index in range(len(inputs))]})


def _embedder(gateway, seen: list):
    from app.gateway.embeddings import EMBEDDINGS_SECRET_REF, OpenAIEmbeddingAdapter
    from app.gateway.registry import EmbeddingCaps, EmbeddingSpec
    from app.services.store import get_course_store

    spec = EmbeddingSpec(provider="openai-embeddings", secret_ref="OPENAI_API_KEY", model_id="text-embedding-3-small",
                         model_version="2024-01-25", caps=EmbeddingCaps(max_items=256, max_input_chars=8000, timeout_ms=10000, max_retries=0),
                         cost_units_per_item=2)
    return OpenAIEmbeddingAdapter(spec, store=get_course_store(), secret_store=FakeSecretStore({EMBEDDINGS_SECRET_REF: "k" * 24}),
                                  gateway=gateway, transport=httpx.MockTransport(lambda request: seen.append(request) or _embedding_reply(request)),
                                  sleep=lambda seconds: None)


def _documents(count: int) -> list[str]:
    from app.gateway.policy import PolicyContext, _span_problem
    from app.services.span_resolver import SpanResolver
    from app.services.store import get_course_store

    store = get_course_store()
    context = PolicyContext(store=store, corpus_registry=SpanResolver(store).registry)
    texts = [entry.excerpt for entry in store.chunks if _span_problem(entry.span_id, context) is None]
    return texts[:count]


def test_embeddings_follow_the_same_windows_and_limits(caplog, monkeypatch):
    from sqlalchemy.exc import OperationalError

    from app.core.rate_limit_storage import DatabaseStorage
    from app.gateway.embeddings import EmbeddingError, embedding_problem

    caplog.set_level(logging.INFO, logger="qcai.gateway")
    documents = _documents(2)
    assert len(documents) == 2
    # Units are per item: two documents cost 4 units of the provider's day of 8, twice; the third request crosses it.
    rest = {"fake": 1000, PAID: 1000}
    (gateway,) = _instances(_package(provider_daily={**rest, "openai-embeddings": 8}), 1)
    seen: list = []
    adapter = _embedder(gateway, seen)
    adapter.embed_documents(documents)
    adapter.embed_documents(documents)
    with pytest.raises(EmbeddingError) as excinfo:
        adapter.embed_documents(documents)
    assert excinfo.value.kind == "budget" and len(seen) == 2 and gateway.stop_reason == "budget_breach" and _day_spent() == 8
    assert [(line["window"], line["provider"]) for line in _events(caplog, "gateway.budget_exhausted")] == [("provider_day", "openai-embeddings")]
    from app.gateway.controls import DatabaseStopStore, clear_shared_controls

    DatabaseStopStore("development").clear()
    clear_shared_controls()
    # A window of 0 refuses before anything is sent or spent, with no stop.
    (zero,) = _instances(_package(provider_daily={**rest, "openai-embeddings": 0}), 1)
    seen = []
    with pytest.raises(EmbeddingError) as excinfo:
        _embedder(zero, seen).embed_documents(documents)
    assert excinfo.value.kind == "budget" and seen == [] and zero.state == "open" and _day_spent() == 0
    # The shared call rate: one request a minute across two instances; the second is rate_limited, no stop, no spend.
    first, second = _instances(_package(rates={**rest, "openai-embeddings": 1}))
    seen = []
    _embedder(first, seen).embed_documents(documents[:1])
    with pytest.raises(EmbeddingError) as excinfo:
        _embedder(second, seen).embed_documents(documents[:1])
    assert excinfo.value.kind == "rate_limited" and len(seen) == 1 and second.state == "open" and _day_spent() == 2
    assert _events(caplog, "gateway.rate_limited")[-1] == {"event": "gateway.rate_limited", "registry": "development", "provider": "openai-embeddings"}
    # A call-rate store fault: rate_limit_unavailable, nothing sent or spent, no stop.
    monkeypatch.setattr(DatabaseStorage, "incr", lambda *args, **kwargs: (_ for _ in ()).throw(OperationalError("UPDATE", {}, Exception("down"))))
    with pytest.raises(EmbeddingError) as excinfo:
        _embedder(first, seen).embed_documents(documents[:1])
    assert excinfo.value.kind == "rate_limit_unavailable" and len(seen) == 1 and first.state == "open" and _day_spent() == 2
    monkeypatch.undo()
    # embedding_problem keeps its Phase 5 reasons (the windows are enforced at each attempt, above): it never returns
    # None, so no provider embedder is built, whatever the windows are; a zero registry day is still no_budget.
    decided = {**PACKAGE.owner_decisions, "D-07": {"state": "decided"}, "D-12": {"state": "decided"}, "Q-09": {"state": "resolved"},
               "Q-15": {"state": "reviewed"}}

    def pinned(package):
        spec = dataclasses.replace(package.gateway.embeddings, model_id="text-embedding-3-small", model_version="2024-01-25")
        return dataclasses.replace(package, owner_decisions=decided, gateway=dataclasses.replace(package.gateway, embeddings=spec))

    opted = Settings(model_egress_providers=["openai-embeddings"])
    store = FakeSecretStore({"OPENAI_API_KEY": "k" * 24})
    (open_gateway,) = _instances(_package(), 1)
    assert embedding_problem(opted, pinned(_package(daily=0)), secret_store=store, gateway=open_gateway) == "no_budget"
    for package in (_package(), _package(provider_daily={**rest, "openai-embeddings": 0}), _package(monthly=0),
                    _package(rates={**rest, "openai-embeddings": 0}), _package(provider_daily=rest), _package(rates=rest)):
        assert embedding_problem(opted, pinned(package), secret_store=store, gateway=open_gateway) == "learner_text"
    # An absent embedding-provider window or call rate refuses every attempt at run time: nothing sent or spent, no stop.
    for package, kind in ((_package(provider_daily=rest), "budget"), (_package(rates=rest), "rate_limited")):
        (absent,) = _instances(package, 1)
        seen = []
        with pytest.raises(EmbeddingError) as excinfo:
            _embedder(absent, seen).embed_documents(documents[:1])
        assert excinfo.value.kind == kind and seen == [] and absent.state == "open" and _day_spent() == 2


@pytest.mark.parametrize("missing", ["provider_daily_units", "monthly_units", "provider_calls_per_minute"])
def test_absent_window_value_refuses_without_spend(missing, caplog, no_policy):
    from app.gateway.controls import stop_rows
    from app.gateway.gateway import GatewayRefused, GatewayStopped

    # Design E22c: the loader refuses a package that omits a window value (test_config_package.py); a package object
    # built without the loader may still omit one, and at run time an absent value is 0, which refuses: never unlimited,
    # never the registry-day value.
    caplog.set_level(logging.INFO, logger="qcai.gateway")
    package = _package(drop=(missing,))
    (gateway,) = _instances(package, 1)
    fake, _ = _members()
    _wire((gateway,), fake)
    expected = "rate_limited" if missing == "provider_calls_per_minute" else "budget"
    assert gateway.ineligible_reason(fake, settings=Settings()) == expected and gateway.eligible([fake], settings=Settings()) == []
    with pytest.raises(GatewayRefused) as excinfo:
        gateway.verify(fake, _claim_item(), context=None)
    assert not isinstance(excinfo.value, GatewayStopped) and gateway.state == "open"
    assert gateway._adapters[fake.adapter_id].calls == 0 and _day_spent() == 0 and _window_rows() == {} and stop_rows() == []
    assert gateway.budget.snapshot()["spent_today"] == 0
    for event in ("gateway.budget_exhausted", "gateway.rate_limited", "gateway.stopped"):
        assert _events(caplog, event) == [], event


def _call_counts(value) -> list[int]:
    found = []
    if isinstance(value, dict):
        for key, item in value.items():
            if "calls" in key and isinstance(item, int) and not isinstance(item, bool):
                found.append(item)
            elif "calls" in key and isinstance(item, dict):
                found.extend(number for number in item.values() if isinstance(number, int) and not isinstance(number, bool))
            found.extend(_call_counts(item))
    elif isinstance(value, list):
        for item in value:
            found.extend(_call_counts(item))
    return found


def test_development_fake_provider_rate_is_not_hit_by_the_fixture_suites():
    # Design E22d and the C3 environment split (PD-82): the development fake providers' call rate is above every call
    # count the committed fixture and golden-set records report (a whole run's count bounds its count in any minute),
    # so neither those runs nor the API suites become rate_limited; every non-fake provider stays at most 60 a minute in
    # every registry while Q-13 is open.
    from app.core.config_package import PROVIDER_CALLS_PER_MINUTE_MAX

    rates = PACKAGE.gateway.provider_calls_per_minute
    records = sorted((REPO_ROOT / "docs" / "evaluation").glob("phase[3-9]/*.json"))
    counts = [count for path in records for count in _call_counts(json.loads(path.read_text(encoding="utf-8")))]
    assert counts and max(counts) >= 1000  # the v2 fixture report's first-pass calls are among them
    assert rates["development"]["fake"] > max(counts)
    assert all(rate <= PROVIDER_CALLS_PER_MINUTE_MAX for registry in rates.values() for provider, rate in registry.items() if provider != "fake")
    assert all("fake" not in registry for name, registry in rates.items() if name != "development")
