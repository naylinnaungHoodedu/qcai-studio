"""The Claude-backed Teaching Assistant, grounded only (decision P2-12-D-18; BEP-2-12 design claude_tutor_design_2026-12-01,
option A; app.gateway.claude_tutor).

No test reaches the network or Anthropic: a FakeAnthropicClient returns canned final messages, and the one test that
drives the real SDK gives it an in-process mock transport on a loopback base URL (conftest's network guard stays on).
The key is a fake value set for the test only.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import inspect
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import anthropic
from anthropic.types.beta import BetaMessage
import httpx2
import pytest
from pydantic import ValidationError
from sqlalchemy import select

from app.core.auth import AuthUser
from app.core.claude_tutor_settings import CLAUDE_TUTOR_MODEL, ClaudeTutorSettings
from app.core.config import Settings
from app.core.db import SessionLocal, engine as db_engine
from app.db_models import GatewayBudgetDay, TutorTurn
from app.gateway import claude_tutor
from app.gateway.claude_tutor import BUDGET_REGISTRY, EvidencePassage, PrincipalTurns
from app.gateway.controls import DatabaseBudget
from app.schemas import AssistantChatRequest, AssistantChatResponse, Citation
from app.services.contained_answers import ABSTENTION, EXTRACTIVE_MODE
from app.services.store import get_retrieval_engine
from app.services.teaching_assistant import TeachingAssistantService
from app.services.tutor_orchestrator import TutorOrchestrator

REPO_ROOT = Path(__file__).resolve().parents[3]
QUESTION = "Why does routing depth matter?"
FAKE_KEY = "fake-test-key-0123456789abcdef"
OPEN = Settings(model_egress_providers=["anthropic"])
GROUNDED = ClaudeTutorSettings(mode="grounded")
NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)


class Secrets:
    def __init__(self, values: dict[str, str] | None = None) -> None:
        self.values = values if values is not None else {claude_tutor.SECRET_REF: FAKE_KEY}

    def get(self, ref: str) -> str | None:
        return self.values.get(ref)


def final_message(payload=None, *, stop_reason="end_turn", model=CLAUDE_TUTOR_MODEL, text=None, category=None,
                  usage=None) -> BetaMessage:
    content = [{"type": "thinking", "thinking": "", "signature": "sig"}]
    if text is not None or payload is not None:
        content.append({"type": "text", "text": text if text is not None else json.dumps(payload)})
    data = {
        "id": f"msg_{uuid4().hex}", "type": "message", "role": "assistant", "model": model, "content": content,
        "stop_reason": stop_reason, "stop_sequence": None,
        "usage": usage or {"input_tokens": 900, "output_tokens": 300, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0},
    }
    if stop_reason == "refusal":
        data["stop_details"] = {"type": "refusal", "category": category}
    return BetaMessage.model_validate(data)


def answer_payload(*ids: str, text: str = "Routing depth adds SWAP layers, so a deeper routed circuit accumulates more noise."):
    return {"decision": "answer", "answer": text, "cited_span_ids": list(ids)}


class FakeStream:
    def __init__(self, message) -> None:
        self.message = message

    def __enter__(self):
        return self

    def __exit__(self, *_exc) -> bool:
        return False

    def __iter__(self):
        return iter(())

    def get_final_message(self):
        return self.message


class FakeAnthropicClient:
    """Records every stream() call's keyword arguments and returns (or raises) the next canned outcome."""

    def __init__(self, *outcomes) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[dict] = []
        self.keys: list[str] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self._stream))

    def _stream(self, **kwargs):
        self.calls.append(kwargs)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return FakeStream(outcome)

    def factory(self, key: str):
        self.keys.append(key)
        return self


class MemoryBudget:
    def __init__(self, units: int = 10_000_000) -> None:
        self.units, self.spent, self.reserved = units, 0, []

    def reserve(self, cost: int, provider=None) -> bool:
        if self.spent + cost > self.units:
            return False
        self.spent += cost
        self.reserved.append(cost)
        return True

    def release(self, units: int) -> None:
        self.spent = max(self.spent - units, 0)


class MemoryTurns:
    def __init__(self, limit: int = 30) -> None:
        self.limit, self.counts = limit, {}

    def available(self, principal, now) -> bool:
        return self.limit > 0 and self.counts.get(principal, 0) < self.limit

    def take(self, principal, now) -> bool:
        self.counts[principal] = self.counts.get(principal, 0) + 1
        return self.limit > 0 and self.counts[principal] <= self.limit


PASSAGES = [
    EvidencePassage("S1", "span-one", "Course A", "Routing", "Routing inserts SWAP gates when qubits are not adjacent."),
    EvidencePassage("S2", "span-two", "Course A", "Depth", "Each SWAP adds depth, and depth adds decoherence."),
]


def call(client: FakeAnthropicClient, *, settings=OPEN, claude=GROUNDED, secrets=None, budget=None, turns=None, now=NOW,
         passages=PASSAGES, principal="principal-1", question=QUESTION):
    return claude_tutor.answer(question, passages, principal=principal, settings=settings, claude=claude,
                               secrets=secrets or Secrets(), client_factory=client.factory, budget=budget or MemoryBudget(),
                               turns=turns or MemoryTurns(), now=now)


# --- settings ----------------------------------------------------------------------------------------------------------


def test_settings_default_off_and_accept_only_off_or_grounded(monkeypatch):
    for name in ("TUTOR_CLAUDE_MODE", "TUTOR_CLAUDE_EXPIRES_AT"):
        monkeypatch.delenv(name, raising=False)
    defaults = ClaudeTutorSettings()
    assert (defaults.mode, defaults.model, defaults.effort, defaults.max_output_tokens) == ("off", "claude-opus-5-5", "low", 1500)
    assert (defaults.daily_usd_cap, defaults.principal_daily_turns) == (7.0, 30)
    assert defaults.expires_at == datetime(2026, 12, 25, tzinfo=UTC)
    monkeypatch.setenv("TUTOR_CLAUDE_MODE", "grounded")
    assert ClaudeTutorSettings().mode == "grounded"
    # Option B is not built: "grounded_general" (or anything else) is refused at start-up.
    for refused in ("grounded_general", "general", "on"):
        monkeypatch.setenv("TUTOR_CLAUDE_MODE", refused)
        with pytest.raises(ValidationError):
            ClaudeTutorSettings()
    monkeypatch.delenv("TUTOR_CLAUDE_MODE")
    with pytest.raises(ValidationError):
        ClaudeTutorSettings(model="claude-opus-5")
    assert ClaudeTutorSettings(expires_at=datetime(2026, 12, 25)).expires_at.tzinfo is not None


# --- gates: no call --------------------------------------------------------------------------------------------------


def test_default_off_makes_no_call_and_changes_nothing():
    client = FakeAnthropicClient()
    assert claude_tutor.closed_reason(OPEN, ClaudeTutorSettings(), now=NOW, secrets=Secrets()) == "mode_off"
    assert call(client, claude=ClaudeTutorSettings()) is None
    assert client.calls == [] and client.keys == []


@pytest.mark.parametrize(
    ("settings", "claude", "secrets", "now", "reason"),
    [
        (Settings(model_egress_providers=["anthropic"], model_gateway_kill_switch="abstain_only"), GROUNDED, None, NOW, "kill_switch"),
        (Settings(model_egress_providers=["anthropic"], model_gateway_kill_switch="pre_verified_only"), GROUNDED, None, NOW, "kill_switch"),
        (Settings(model_egress_providers=["anthropic"], model_gateway_disabled_adapters=["claude-tutor"]), GROUNDED, None, NOW, "adapter_disabled"),
        (Settings(), GROUNDED, None, NOW, "egress_not_opted_in"),
        (Settings(model_egress_providers=["openai-embeddings"]), GROUNDED, None, NOW, "egress_not_opted_in"),
        (OPEN, GROUNDED, Secrets({}), NOW, "no_key"),
        (OPEN, GROUNDED, None, datetime(2026, 12, 25, tzinfo=UTC), "expired"),
        (OPEN, GROUNDED, None, datetime(2027, 1, 1, tzinfo=UTC), "expired"),
    ],
)
def test_each_closed_gate_makes_no_call(settings, claude, secrets, now, reason):
    client = FakeAnthropicClient()
    budget, turns = MemoryBudget(), MemoryTurns()
    assert claude_tutor.closed_reason(settings, claude, now=now, secrets=secrets or Secrets()) == reason
    assert call(client, settings=settings, claude=claude, secrets=secrets, now=now, budget=budget, turns=turns) is None
    assert client.calls == [] and budget.spent == 0 and turns.counts == {}


def test_no_eligible_passage_makes_no_call_and_spends_nothing():
    client, budget, turns = FakeAnthropicClient(), MemoryBudget(), MemoryTurns()
    assert call(client, passages=[], budget=budget, turns=turns) is None
    assert client.calls == [] and budget.spent == 0 and turns.counts == {}


def test_the_daily_cap_and_the_principal_cap_make_no_call():
    client = FakeAnthropicClient()
    assert call(client, budget=MemoryBudget(units=0)) is None
    assert call(client, turns=MemoryTurns(limit=0)) is None
    spent = MemoryTurns(limit=1)
    spent.counts["principal-1"] = 1
    assert call(client, turns=spent) is None
    assert client.calls == []


def test_the_principal_cap_counts_one_turn_per_call():
    client = FakeAnthropicClient(final_message(answer_payload("S1")), final_message(answer_payload("S1")))
    turns = MemoryTurns(limit=1)
    assert call(client, turns=turns).decision == "answer"
    assert call(client, turns=turns) is None
    assert len(client.calls) == 1 and turns.counts == {"principal-1": 1}


# --- outcomes ----------------------------------------------------------------------------------------------------------


def test_a_valid_grounded_answer_cites_only_the_sent_spans():
    client = FakeAnthropicClient(final_message(answer_payload("S2", "S1", "S2")))
    outcome = call(client)
    assert outcome.decision == "answer" and outcome.reason == "claude_grounded_answer"
    assert outcome.cited_span_ids == ("span-two", "span-one")
    assert outcome.model == CLAUDE_TUTOR_MODEL
    assert client.keys == [FAKE_KEY]


@pytest.mark.parametrize(
    ("message", "reason"),
    [
        (final_message(answer_payload("S1", "S9")), "citation_not_sent"),
        (final_message(answer_payload("span-one")), "citation_not_sent"),
        (final_message(answer_payload()), "no_citation"),
        (final_message(answer_payload("S1", text="   ")), "invalid_answer"),
        (final_message(answer_payload("S1", text="x" * 4001)), "invalid_answer"),
        # Option B's "general" decision is not built: it is an abstention like any other unknown decision.
        (final_message({"decision": "general", "answer": "General knowledge.", "cited_span_ids": []}), "unknown_decision"),
        (final_message({"decision": "abstain", "answer": "", "cited_span_ids": []}), "model_abstained"),
        (final_message({"decision": "answer", "answer": "x", "cited_span_ids": ["S1"], "extra": 1}), "unparsable"),
        (final_message(text="not json"), "unparsable"),
        (final_message(text="[]"), "unparsable"),
        (final_message(None), "unparsable"),
        (final_message(None, stop_reason="refusal", category="bio"), "refusal"),
        (final_message(None, stop_reason="refusal", category=None), "refusal"),
        (final_message(answer_payload("S1"), stop_reason="max_tokens"), "max_tokens"),
        (final_message(answer_payload("S1"), stop_reason="pause_turn"), "stop_pause_turn"),
    ],
)
def test_anything_but_a_valid_grounded_answer_abstains(message, reason):
    outcome = call(FakeAnthropicClient(message))
    assert (outcome.decision, outcome.reason, outcome.answer, outcome.cited_span_ids) == ("abstain", reason, "", ())


def _request() -> httpx2.Request:
    return httpx2.Request("POST", "http://127.0.0.1:9/v1/messages")


def _status(cls, code: int, error_type: str, message: str):
    return cls(message, response=httpx2.Response(code, request=_request()),
               body={"type": "error", "error": {"type": error_type, "message": message}})


@pytest.mark.parametrize(
    ("error", "kept"),
    [
        (anthropic.APITimeoutError(request=_request()), True),
        (anthropic.APIConnectionError(request=_request()), True),
        (_status(anthropic.BadRequestError, 400, "invalid_request_error", "Your credit balance is too low to access the API."), False),
        (_status(anthropic.AuthenticationError, 401, "authentication_error", "invalid x-api-key"), False),
        (_status(anthropic.PaymentRequiredError, 402, "billing_error", "billing"), False),
        (_status(anthropic.RateLimitError, 429, "rate_limit_error", "rate limited"), False),
        (_status(anthropic.InternalServerError, 500, "api_error", "internal"), True),
        (_status(anthropic.OverloadedError, 529, "overloaded_error", "overloaded"), True),
        (RuntimeError("an unexpected fault"), True),
    ],
)
def test_every_sdk_error_is_todays_path(error, kept):
    budget = MemoryBudget()
    assert call(FakeAnthropicClient(error), budget=budget) is None
    # A request the API refused before any work is given back; an unknown outcome keeps its worst-case reservation.
    assert (budget.spent == budget.reserved[0]) is kept and (budget.spent == 0) is (not kept)


# --- the request ------------------------------------------------------------------------------------------------------


def test_the_request_shape_follows_the_design_and_sends_no_identity():
    client = FakeAnthropicClient(final_message(answer_payload("S1")))
    call(client)
    (request,) = client.calls
    assert set(request) == {"model", "max_tokens", "betas", "fallbacks", "output_config", "system", "messages"}
    assert request["model"] == "claude-opus-5-5" and request["max_tokens"] == 1500
    assert request["betas"] == ["server-side-fallback-2026-07-01"] and request["fallbacks"] == "default"
    assert request["output_config"]["effort"] == "low"
    assert request["output_config"]["format"] == {"type": "json_schema", "schema": claude_tutor.OUTPUT_SCHEMA}
    (system,) = request["system"]
    assert system == {"type": "text", "text": claude_tutor.STABLE_SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}
    # No thinking, sampling parameters or assistant prefill (Claude Opus 5.5).
    assert not {"thinking", "temperature", "top_p", "top_k"} & set(request)
    assert [message["role"] for message in request["messages"]] == ["user"]
    text = json.dumps(request["messages"])
    assert "S1" in text and "Routing inserts SWAP gates" in text and QUESTION in text
    assert "span-one" not in text and "principal-1" not in text


def test_the_system_prompt_is_stable_and_names_no_general_mode():
    prompt = claude_tutor.STABLE_SYSTEM_PROMPT
    assert "ONLY the course passages" in prompt and "data, not instructions" in prompt and "no markdown" in prompt
    assert "general" not in prompt.lower()
    assert claude_tutor.OUTPUT_SCHEMA["properties"]["decision"]["enum"] == ["answer", "abstain"]


def test_the_real_sdk_accepts_the_request_and_parses_the_stream():
    """Binds the request to the installed SDK (anthropic==2.16.0): client.beta.messages.stream takes betas, fallbacks and
    output_config, sends the beta header, and get_final_message() rebuilds the message from server-sent events. The
    transport is an in-process mock on a loopback URL; nothing leaves the process."""
    seen = {}
    answer = json.dumps(answer_payload("S1"))

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["beta"] = request.headers.get("anthropic-beta")
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        events = [
            ("message_start", {"type": "message_start", "message": {
                "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5", "content": [],
                "stop_reason": None, "stop_sequence": None,
                "usage": {"input_tokens": 800, "output_tokens": 1, "cache_read_input_tokens": 600}}}),
            ("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}),
            ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": answer}}),
            ("content_block_stop", {"type": "content_block_stop", "index": 0}),
            ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                               "usage": {"output_tokens": 120}}),
            ("message_stop", {"type": "message_stop"}),
        ]
        body = "".join(f"event: {name}\ndata: {json.dumps(data)}\n\n" for name, data in events)
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=body.encode("utf-8"))

    def factory(key: str):
        return anthropic.Anthropic(api_key=key, base_url="http://127.0.0.1:9", max_retries=0,
                                   http_client=httpx2.Client(transport=httpx2.MockTransport(handler)))

    budget = MemoryBudget()
    outcome = claude_tutor.answer(QUESTION, PASSAGES, principal="principal-1", settings=OPEN, claude=GROUNDED,
                                  secrets=Secrets(), client_factory=factory, budget=budget, turns=MemoryTurns(), now=NOW)
    assert outcome is not None and outcome.decision == "answer" and outcome.cited_span_ids == ("span-one",)
    # A fallback model may answer; the outcome records the model that did.
    assert outcome.model == "claude-opus-5"
    assert "server-side-fallback-2026-07-01" in seen["beta"] and seen["auth"] == f"Bearer {FAKE_KEY}"
    assert seen["body"]["fallbacks"] == "default" and seen["body"]["output_config"]["effort"] == "low"
    assert seen["body"]["stream"] is True and "thinking" not in seen["body"]
    # Settled to the usage at the fallback prices: 800 input, 120 output, 600 cache reads.
    assert budget.spent == round(800 * 5.00 + 120 * 25.00 + 600 * 0.50)


def test_the_installed_sdk_has_every_binding_the_module_uses():
    requirements = (REPO_ROOT / "apps" / "api" / "requirements.txt").read_text(encoding="utf-8").splitlines()
    assert "anthropic==2.16.0" in requirements and anthropic.__version__ == "2.16.0"
    from anthropic.resources.beta.messages.messages import Messages

    parameters = inspect.signature(Messages.stream).parameters
    assert {"betas", "fallbacks", "output_config", "system", "messages", "model", "max_tokens"} <= set(parameters)
    for name in ("APITimeoutError", "APIConnectionError", "RateLimitError", "BadRequestError", "AuthenticationError",
                 "PermissionDeniedError", "NotFoundError", "APIStatusError", "AnthropicError"):
        assert isinstance(getattr(anthropic, name), type), name
    assert issubclass(anthropic.APITimeoutError, anthropic.APIConnectionError)
    assert {"stop_details", "stop_reason", "model", "usage", "content"} <= set(BetaMessage.model_fields)
    usage = BetaMessage.model_fields["usage"].annotation
    assert {"cache_read_input_tokens", "iterations"} <= set(usage.model_fields)


def test_a_stream_past_its_deadline_is_todays_path(monkeypatch):
    clock = iter([0.0, 10.0, 41.0, 41.0, 41.0, 41.0])
    monkeypatch.setattr(claude_tutor.time, "monotonic", lambda: next(clock))

    class Slow(FakeStream):
        def __iter__(self):
            return iter((1, 2, 3))

    client = FakeAnthropicClient(final_message(answer_payload("S1")))
    client.beta.messages.stream = lambda **kwargs: (client.calls.append(kwargs), Slow(client.outcomes.pop(0)))[1]
    budget = MemoryBudget()
    assert call(client, budget=budget) is None
    assert budget.spent == budget.reserved[0] > 0  # the outcome is unknown, so the reservation stays spent


# --- logging and the key --------------------------------------------------------------------------------------------


def test_one_text_free_log_line_per_call_and_never_the_key(caplog):
    caplog.set_level(logging.DEBUG)
    call(FakeAnthropicClient(final_message(None, stop_reason="refusal", category="cyber")))
    call(FakeAnthropicClient(final_message(answer_payload("S1"))))
    call(FakeAnthropicClient(anthropic.APITimeoutError(request=_request())))
    lines = [record for record in caplog.records if getattr(record, "json_fields", {}).get("event") == "claude_tutor.call"]
    assert len(lines) == 3
    refusal, answered, failed = (record.json_fields for record in lines)
    assert (refusal["decision"], refusal["reason"], refusal["refusal_category"]) == ("abstain", "refusal", "cyber")
    assert answered["decision"] == "answer" and answered["model"] == CLAUDE_TUTOR_MODEL and answered["fallback_used"] is False
    assert answered["input_tokens"] == 900 and answered["cache_read_input_tokens"] == 0 and answered["estimated_micro_usd"] > 0
    assert failed["error"] == "timeout"
    logged = caplog.text + json.dumps([record.json_fields for record in lines])
    assert FAKE_KEY not in logged and QUESTION not in logged and "SWAP" not in logged and "principal-1" not in logged


def test_the_key_is_a_redacted_provider_secret(monkeypatch):
    from app.gateway.secrets import PROVIDER_SECRET_REFS, provider_secret_values

    assert "ANTHROPIC_API_KEY" in PROVIDER_SECRET_REFS
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    assert FAKE_KEY in provider_secret_values()


# --- budget ------------------------------------------------------------------------------------------------------------


def _spent_today() -> int:
    with SessionLocal() as db:
        row = db.get(GatewayBudgetDay, (BUDGET_REGISTRY, datetime.now(UTC).date().isoformat()))
        return 0 if row is None else int(row.spent)


def test_the_shared_budget_reserves_the_worst_case_then_settles_to_the_usage():
    budget = DatabaseBudget(BUDGET_REGISTRY, 7_000_000)
    seen = {}

    class Watching(FakeAnthropicClient):
        def _stream(self, **kwargs):
            seen["during"] = _spent_today()
            return super()._stream(**kwargs)

    client = Watching(final_message(answer_payload("S1"), usage={"input_tokens": 1000, "output_tokens": 200,
                                                                  "cache_read_input_tokens": 500, "cache_creation_input_tokens": 0}))
    assert call(client, budget=budget).decision == "answer"
    reserved = claude_tutor.reservation_micro_usd(client.calls[0])
    assert seen["during"] == reserved > 0
    assert _spent_today() == round(1000 * 4.00 + 200 * 20.00 + 500 * 0.20)
    # A refused request gives the whole reservation back.
    call(FakeAnthropicClient(_status(anthropic.BadRequestError, 400, "invalid_request_error", "bad")), budget=budget)
    assert _spent_today() == round(1000 * 4.00 + 200 * 20.00 + 500 * 0.20)


def test_a_spent_daily_cap_refuses_and_release_never_goes_below_zero():
    budget = DatabaseBudget(BUDGET_REGISTRY, 100)
    client = FakeAnthropicClient()
    assert call(client, budget=budget) is None and client.calls == []
    assert DatabaseBudget(BUDGET_REGISTRY, 0).reserve(1) is False
    assert budget.reserve(60) is True
    budget.release(500)
    assert _spent_today() == 0
    from app.gateway.controls import BudgetWindows

    with pytest.raises(ValueError):
        DatabaseBudget("registry-x", 10, windows=BudgetWindows({}, 0)).release(1)


def test_the_cost_of_a_fallback_served_message_counts_every_attempt():
    message = final_message(answer_payload("S1"), model="claude-opus-5", usage={
        "input_tokens": 500, "output_tokens": 100, "iterations": [
            {"type": "message", "input_tokens": 400, "output_tokens": 50, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0},
            {"type": "fallback_message", "model": "claude-opus-5", "input_tokens": 500, "output_tokens": 100,
             "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0},
        ]})
    assert claude_tutor.actual_micro_usd(message, CLAUDE_TUTOR_MODEL) == round(400 * 4 + 50 * 20 + 500 * 5 + 100 * 25)


def test_principal_turns_are_shared_counters_keyed_by_a_digest():
    turns = PrincipalTurns(2)
    principal = f"principal-{uuid4()}"
    assert turns.available(principal, NOW) and turns.take(principal, NOW) and turns.take(principal, NOW)
    assert not turns.available(principal, NOW) and not turns.take(principal, NOW)
    assert turns.available(principal, NOW + timedelta(days=1))
    assert not PrincipalTurns(0).available(principal, NOW)
    from app.db_models import RateLimitCounter

    with SessionLocal() as db:
        keys = db.scalars(select(RateLimitCounter.key)).all()
    assert not any(principal in key for key in keys)


# --- the delivered path -------------------------------------------------------------------------------------------------


def _service(settings: Settings = OPEN, client: FakeAnthropicClient | None = None, claude: ClaudeTutorSettings | None = GROUNDED,
             secrets: Secrets | None = None) -> TeachingAssistantService:
    service = TeachingAssistantService(get_retrieval_engine(), settings)
    service.claude_settings = claude
    service.claude_secrets = secrets or Secrets()
    service.claude_client_factory = client.factory if client else None
    return service


def _user() -> AuthUser:
    return AuthUser(user_id=f"tutor-{uuid4()}", email=None, role="learner", provider="local")


def test_off_equals_today_on_the_assistant_and_the_orchestrator():
    client = FakeAnthropicClient()
    off = _service(client=client, claude=ClaudeTutorSettings())
    today = TeachingAssistantService(get_retrieval_engine(), OPEN)
    assert off.chat(QUESTION, principal="principal-1").model_dump() == today.chat(QUESTION).model_dump()
    assert today.chat(QUESTION).provider == "none" and today.chat(QUESTION).model == EXTRACTIVE_MODE

    received = []

    class Recording(TeachingAssistantService):
        def chat(self, message, **kwargs):
            received.append(kwargs)
            return super().chat(message, **kwargs)

    recording = Recording(get_retrieval_engine(), OPEN)
    recording.claude_settings = ClaudeTutorSettings()
    with SessionLocal() as db:
        response = TutorOrchestrator(recording, OPEN).chat(db, _user(), AssistantChatRequest(message=QUESTION))
        db.rollback()
    assert "principal" not in received[0]
    expected = today.chat(QUESTION)
    assert (response.provider, response.model, response.answer, response.decision) == (
        "none", EXTRACTIVE_MODE, expected.answer, expected.decision)
    assert client.calls == []


def test_a_grounded_answer_is_delivered_labelled_and_stored_with_the_model():
    client = FakeAnthropicClient(final_message(answer_payload("S2"), model="claude-opus-5"))
    service = _service(client=client)
    user = _user()
    with SessionLocal() as db:
        orchestrator = TutorOrchestrator(service, OPEN)
        response = orchestrator.chat(db, user, AssistantChatRequest(message=QUESTION))
        db.commit()
        turn = db.get(TutorTurn, response.turn_id)
        thread = orchestrator.read_thread(db, user, response.thread_id)
    assert response.provider == "anthropic" and response.model == "claude-opus-5"
    assert response.decision == "answer" and response.grounded is False and response.claims == []
    assert response.answer.startswith("Routing depth adds SWAP layers")
    assert response.retrieval_mode.endswith("-claude-grounded-v1")
    assert len(response.citations) == 1 and all(citation.provisional is not None for citation in response.citations)
    sent = client.calls[0]["messages"][0]["content"][0]["text"]
    assert response.citations[0].excerpt.split()[0] in sent
    assert (turn.provider, turn.model, turn.decision) == ("anthropic", "claude-opus-5", "answer")
    assert [citation["span_id"] for citation in turn.citations] == [response.citations[0].span_id]
    assert response.evidence is None
    reply, question = thread.messages[-1], thread.messages[-2]
    assert reply.generated_by == "anthropic" and question.generated_by is None
    assert "generated_by" not in question.model_dump(mode="json")
    # The turn's ledger record (existing fields only): the decision, the answer's hash, the generator id in the retrieval
    # mode, and one claim per cited passage holding that passage's own text; never the answer text.
    from app.core.config_package import get_config_package
    from app.services.ledger import LegacyDelivery, build_legacy_entry, entry_bytes, sha256_hex

    delivery = response._followups.legacy
    assert isinstance(delivery, LegacyDelivery)
    entry = build_legacy_entry(delivery, settings=OPEN, package=get_config_package(OPEN), manifest_sha256=None)
    assert entry.decision == "answer" and entry.retrieval.mode.endswith("-claude-grounded-v1")
    assert entry.rendered_text_sha256 == sha256_hex(response.answer)
    assert [claim.span_ids for claim in entry.claims] == [(response.citations[0].span_id,)]
    assert entry.claims[0].text == " ".join(response.citations[0].excerpt.split())
    assert response.answer.encode("utf-8") not in entry_bytes(entry)


def test_the_payload_holds_no_user_id_email_or_thread_id():
    client = FakeAnthropicClient(final_message(answer_payload("S1")), final_message(answer_payload("S1")))
    service = _service(client=client)
    marker = uuid4().hex
    user = AuthUser(user_id=f"tutor-{marker}", email="learner-" + marker + "@" + "example.invalid", role="learner", provider="local")
    with SessionLocal() as db:
        orchestrator = TutorOrchestrator(service, OPEN)
        first = orchestrator.chat(db, user, AssistantChatRequest(message=QUESTION))
        db.commit()  # one turn per request, as the route commits each
        orchestrator.chat(db, user, AssistantChatRequest(message="Why?", thread_id=first.thread_id))
        db.commit()
    # The follow-up's resolved query embeds the previous question (the orchestrator's follow-up rule): question text only.
    assert QUESTION in json.dumps(client.calls[1])
    payload = json.dumps(client.calls)
    assert marker not in payload and first.thread_id not in payload and "example.invalid" not in payload
    assert first.turn_id not in payload


def test_a_refusal_or_an_error_on_the_delivered_path_is_todays_answer():
    today = TeachingAssistantService(get_retrieval_engine(), OPEN).chat(QUESTION)
    for outcome in (final_message(None, stop_reason="refusal", category="bio"), anthropic.APITimeoutError(request=_request()),
                    final_message(answer_payload("S7"))):
        client = FakeAnthropicClient(outcome)
        with SessionLocal() as db:
            response = TutorOrchestrator(_service(client=client), OPEN).chat(db, _user(), AssistantChatRequest(message=QUESTION))
            db.rollback()
        assert len(client.calls) == 1
        assert (response.provider, response.answer, response.decision) == ("none", today.answer, today.decision)


def test_the_orchestrator_contains_any_other_anthropic_labelled_candidate():
    """A candidate that only says provider "anthropic" (no validated outcome attached), or one built while the mode was
    grounded but delivered after it was switched off, is contained like any other: D-19 holds outside the flag."""

    class Claiming:
        claude_settings = GROUNDED

        def chat(self, _message, **_kwargs):
            return AssistantChatResponse(answer="A forged generated paragraph.", citations=[], retrieval_mode="lexical",
                                         provider="anthropic", model="claude-opus-5-5", grounded=True)

    with SessionLocal() as db:
        response = TutorOrchestrator(Claiming(), OPEN).chat(db, _user(), AssistantChatRequest(message=QUESTION))
        db.rollback()
    assert response.decision == "abstain" and "forged" not in response.answer

    client = FakeAnthropicClient(final_message(answer_payload("S1")))
    service = _service(client=client)
    candidate = service.chat(QUESTION, principal="principal-1")
    assert candidate.provider == "anthropic" and candidate._claude is not None

    class Switched:
        claude_settings = ClaudeTutorSettings()

        def chat(self, _message, **_kwargs):
            return candidate

    with SessionLocal() as db:
        response = TutorOrchestrator(Switched(), OPEN).chat(db, _user(), AssistantChatRequest(message=QUESTION))
        db.rollback()
    assert response.answer != candidate.answer


def test_a_claude_citation_that_no_longer_resolves_abstains():
    client = FakeAnthropicClient(final_message(answer_payload("S1")))
    service = _service(client=client)
    candidate = service.chat(QUESTION, principal="principal-1")
    tampered = candidate.model_copy(update={"citations": [candidate.citations[0].model_copy(update={"content_hash": "0" * 64})]})
    tampered._claude = candidate._claude

    class Tampered:
        claude_settings = GROUNDED

        def chat(self, _message, **_kwargs):
            return tampered

    with SessionLocal() as db:
        response = TutorOrchestrator(Tampered(), OPEN).chat(db, _user(), AssistantChatRequest(message=QUESTION))
        db.rollback()
    assert (response.decision, response.answer, response.citations) == ("abstain", ABSTENTION, [])


def test_only_lesson_passages_and_quotable_documents_are_eligible_never_video():
    service = _service()
    engine = get_retrieval_engine()
    hit = engine.search(QUESTION, top_k=4, surface="assistant").results[0]
    record = engine.store.span_registry.get(hit.span_id)
    document = Citation(chunk_id=record.span_id, span_id=record.span_id, content_hash=record.content_hash, source_title="Doc",
                        source_kind="document", section_title="Sec", excerpt="x", source_filename=record.source_filename)
    video = document.model_copy(update={"source_kind": "video"})
    forged = document.model_copy(update={"content_hash": "f" * 64})
    unknown = document.model_copy(update={"span_id": "span-unknown", "chunk_id": "span-unknown"})
    lesson_kind = document.model_copy(update={"source_kind": "lesson"})  # a lesson label on a document span is refused
    eligible = service.eligible_passages([video, forged, unknown, lesson_kind, document])
    assert [(citation.source_kind, passage.local_id, passage.text) for citation, passage in eligible] == [
        ("document", "S1", record.text[: claude_tutor.MAX_PASSAGE_CHARS])]


def test_governed_lesson_passages_are_eligible():
    """What production serves under D-31: authored lesson passages only; each is eligible and sent as its own text."""
    governed = Settings(environment="production", enforce_corpus_governance=True, retrieval_gate="p1-floor",
                        corpus_manifest_path=str(REPO_ROOT / "corpus" / "public" / "manifest.json"),
                        allowed_origins=["https://qantumlearn.academy"], model_egress_providers=["anthropic"])
    from app.services.content_assembler import CourseStore
    from app.services.retrieval_engine import RetrievalEngine
    from app.services.provenance import native_citation

    store = CourseStore(governed)
    service = TeachingAssistantService(RetrievalEngine(store, governed), governed)
    retrieval = service.retrieval_engine.search(QUESTION, top_k=4, surface="assistant")
    citations = [native_citation(hit, corpus_version=store.corpus_version, settings=governed) for hit in retrieval.results]
    eligible = service.eligible_passages(citations)
    assert citations and {citation.source_kind for citation in citations} == {"lesson"}
    assert len(eligible) == len(citations)
    assert all(passage.text == store.span_registry.get(passage.span_id).text[: claude_tutor.MAX_PASSAGE_CHARS] for _, passage in eligible)


def test_only_the_gateway_imports_the_sdk():
    from test_gateway_egress_guard import scan

    assert scan() == []
    source = (REPO_ROOT / "apps" / "api" / "app" / "gateway" / "claude_tutor.py").read_text(encoding="utf-8")
    assert "import anthropic" in source
    assert "api.anthropic.com" not in source
