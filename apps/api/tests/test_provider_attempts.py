"""Slice A acceptance tests for at-most-once paid dispatch on the two tutor routes."""

from datetime import UTC, datetime, timedelta
from secrets import randbits
from uuid import UUID

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.api.routes import assistant as assistant_route
from app.core.config import Settings, get_settings
from app.core.config_package import get_config_package
from app.main import app
from app.services.tutor_orchestrator import TutorOrchestrator
from test_claude_tutor import FakeAnthropicClient, GROUNDED, OPEN, QUESTION, _service, _user, answer_payload, final_message


def submission_key(at: datetime | None = None) -> str:
    milliseconds = int((at or datetime.now(UTC)).timestamp() * 1000)
    return str(UUID(int=(milliseconds << 80) | (7 << 76) | (randbits(12) << 64) | (2 << 62) | randbits(62)))

@pytest.mark.parametrize(("route", "question", "draft", "expected", "audience"), [
    ("/assistant/chat", "What percentage of the QUBISS training dataset was selected? Explain for a beginner reader.",
     "The study selected 20% of the available training pairs.", "answer", "beginner"),
    ("/tutor/turns", "What percentage of QUBISS experiments failed to converge?",
     "The study selected 20% of the training data. No convergence failure rate is reported.", "abstain", None),
])
def test_paid_reading_keeps_its_evidence_checks_and_replays_once(grounded_api, route, question, draft, expected, audience):
    from unittest.mock import patch

    from app.gateway import claude_tutor as gateway

    client, fake = grounded_api
    citations = _service().claude_passages(question)
    index = next(i for i, (_, passage) in enumerate(citations, 1) if "COINCIDE" in passage.text and "20%" in passage.text)
    fake.outcomes[:] = [final_message(answer_payload(f"S{index}", text=draft))]
    key = submission_key()
    with patch.object(gateway, "_call", wraps=gateway._call) as worker:
        original = client.post(route, json={"message": question}, headers={"Idempotency-Key": key})
        replay = client.post(route, json={"message": question}, headers={"Idempotency-Key": key})
    assert original.status_code == replay.status_code == 200
    assert original.content == replay.content and replay.headers["Idempotent-Replayed"] == "true"
    assert worker.call_count == len(fake.calls) == 1
    assert worker.call_args.kwargs["asks_percentage"] and worker.call_args.kwargs["audience_request"][1] == audience
    body = original.json()
    assert body["decision"] == expected and bool(body["citations"]) == (expected == "answer")
    _, state, postings = attempt_record(key)
    assert state[:3] == ("completed", "actual", "counted") and [p[0] for p in postings] == ["reserve", "settle"]


def _test_dispatch_policy(monkeypatch, *, enabled, cutover):
    # Imported startup settings and per-request settings share this cache entry.
    # Change only our two fields and restore them with the rest of the fixture.
    monkeypatch.setattr(get_settings(), "tutor_provider_attempts_enabled", enabled)
    monkeypatch.setattr(get_settings(), "tutor_provider_attempts_cutover", cutover)
    monkeypatch.setenv("TUTOR_PROVIDER_ATTEMPTS_ENABLED", str(enabled).lower())
    if cutover is None:
        monkeypatch.delenv("TUTOR_PROVIDER_ATTEMPTS_CUTOVER", raising=False)
    else:
        monkeypatch.setenv("TUTOR_PROVIDER_ATTEMPTS_CUTOVER", cutover.isoformat())


@pytest.fixture
def grounded_api(monkeypatch):
    # These requests share TestClient's address. Keep the actual per-learner and budget counters active.
    monkeypatch.setattr(assistant_route.limiter, "enabled", False)
    _test_dispatch_policy(monkeypatch, enabled=True, cutover=datetime.now(UTC) - timedelta(days=3))
    settings = Settings(model_egress_providers=OPEN.model_egress_providers,
                        enforce_corpus_governance=True, retrieval_gate=OPEN.retrieval_gate,
                        corpus_manifest_path=OPEN.corpus_manifest_path)
    from app.core.config_package import LATEST_SCHEMA_VERSION
    assert get_config_package(settings).package_version == f"{LATEST_SCHEMA_VERSION}.0.0"
    fake = FakeAnthropicClient(*(final_message(answer_payload("S1")) for _ in range(2)))
    # The isolated fake stays eligible whenever the suite runs.
    authorization = GROUNDED.model_copy(update={"expires_at": datetime.now(UTC) + timedelta(minutes=10)})
    service = _service(settings=settings, client=fake, claude=authorization)
    monkeypatch.setattr(assistant_route, "get_tutor_orchestrator", lambda: TutorOrchestrator(service, settings))
    user = _user()
    from app.core.db import SessionLocal
    from app.db_models import UserAccount, TutorProviderDispatchPolicy
    from app.services import provider_attempts
    monkeypatch.setattr(provider_attempts, "_cutover_observed", False)
    with SessionLocal.begin() as db:
        existing_cutover = provider_attempts.stored_cutover(db)
        db.add(UserAccount(user_id=user.user_id, email=user.user_id + "@example.invalid", password_hash="unused", role="learner"))
    monkeypatch.setitem(app.dependency_overrides, assistant_route.get_current_user, lambda: user)
    try:
        with TestClient(app) as client:
            yield client, fake
    finally:
        if existing_cutover is None:
            with SessionLocal.begin() as db:
                marker = db.get(TutorProviderDispatchPolicy, 1)
                if marker is not None:
                    db.delete(marker)


@pytest.mark.parametrize("route", ["/assistant/chat", "/tutor/turns"])
def test_a_paid_turn_rolled_back_before_delivery_is_never_dispatched_again(grounded_api, monkeypatch, route):
    from app.gateway import claude_tutor as ct

    client, provider = grounded_api
    headers = {"Idempotency-Key": submission_key()}
    payload = {"message": QUESTION}
    budget = ct.default_budget(GROUNDED)
    before = budget.snapshot()["spent_today"]

    def fail_publication(*_args, **_kwargs):
        raise HTTPException(status_code=503, detail="Injected publication failure")

    with monkeypatch.context() as failure:
        failure.setattr(assistant_route, "persist_cited_spans", fail_publication)
        first = client.post(route, json=payload, headers=headers)
    assert first.status_code == 503
    assert first.headers.get("X-Tutor-Submission-Status") == "new-submission-required"
    assert len(provider.calls) == 1
    retry = client.post(route, json=payload, headers=headers)
    assert len(provider.calls) == 1, "a local publication retry repeated an already paid request"
    assert retry.status_code == 503
    assert retry.headers.get("X-Tutor-Submission-Status") == "new-submission-required"
    principal, (state, settlement, slot, reserved, actual), moves = attempt_record(headers["Idempotency-Key"])
    assert (state, settlement, slot) == ("publication_blocked", "actual", "counted")
    assert budget.snapshot()["spent_today"] - before == actual
    assert moves == [("reserve", reserved, 1), ("settle", actual - reserved, 0)]
    turns = ct.PrincipalTurns(30)
    assert turns.storage.get(turns.key(principal, datetime.now(UTC))) == 1
    assert client.get("/assistant/threads").json() == []


@pytest.mark.parametrize("route", ["/assistant/chat", "/tutor/turns"])
def test_an_old_tab_without_a_submission_key_receives_containment(grounded_api, route):
    client, provider = grounded_api
    payload = {"message": QUESTION}
    if route == "/assistant/chat":
        payload.update(thread_id=None, lesson_slug=None, page_path="/", top_k=4,
                       history=[{"role": "user", "content": QUESTION}])
    response = client.post(route, json=payload)
    assert response.status_code == 200
    assert not provider.calls, "a browser without the new key still used the paid gateway"
    assert response.json()["provider"] == "none"
    assert response.headers["x-tutor-submission-status"] == "refresh-required"


def attempt_record(key):
    from sqlalchemy import select
    from app.core.db import SessionLocal
    from app.db_models import TutorProviderAccountingMovement as Movement, TutorProviderAttempt as Attempt
    from app.db_models import TutorProviderReplayLink as Link, TutorTurnIdempotency as Replay
    from app.services.turn_idempotency import key_sha256

    with SessionLocal() as db:
        row = db.scalars(select(Replay).where(Replay.key_sha256 == key_sha256(key))).one()
        link = db.get(Link, row.id)
        attempt = db.get(Attempt, link.attempt_id) if link.attempt_id else None
        if attempt is None:
            return row.user_id, None, []
        postings = db.scalars(select(Movement).where(Movement.attempt_id == attempt.id).order_by(Movement.kind)).all()
        return row.user_id, (attempt.state, attempt.settlement_state, attempt.slot_state,
                             attempt.reserved_micro_usd, attempt.reported_micro_usd), [
            (item.kind, item.micro_usd_delta, item.slot_delta) for item in postings
        ]


@pytest.mark.parametrize("route", ["/assistant/chat", "/tutor/turns"])
def test_completed_send_replays_exact_bytes_and_charges_once(grounded_api, route):
    from app.gateway import claude_tutor as ct

    client, provider = grounded_api
    key = submission_key()
    headers = {"Idempotency-Key": key}
    payload = {"message": QUESTION}
    budget = ct.default_budget(GROUNDED)
    before = budget.snapshot()["spent_today"]
    original = client.post(route, json=payload, headers=headers)
    retry = client.post(route, json=payload, headers=headers)
    assert original.status_code == retry.status_code == 200
    assert original.json()["provider"] == "anthropic" and retry.content == original.content
    assert retry.headers["Idempotent-Replayed"] == "true"
    assert retry.headers["x-assistant-model"] == original.headers["x-assistant-model"]
    principal, (state, settled, slot, reserved, actual), movements = attempt_record(key)
    assert (state, settled, slot) == ("completed", "actual", "counted")
    assert movements == [("reserve", reserved, 1), ("settle", actual - reserved, 0)]
    assert len(provider.calls) == 1 and budget.snapshot()["spent_today"] - before == actual
    assert key not in repr(provider.calls) and principal not in repr(provider.calls)
    turns = ct.PrincipalTurns(GROUNDED.principal_daily_turns)
    assert turns.storage.get(turns.key(principal, datetime.now(UTC))) == 1
    assert client.post(route, json={"message": "What is QUBO?"}, headers=headers).status_code == 422
    other = "/assistant/chat" if route == "/tutor/turns" else "/tutor/turns"
    assert client.post(other, json=payload, headers=headers).status_code == 422
    assert len(provider.calls) == 1


@pytest.mark.parametrize("route", ["/assistant/chat", "/tutor/turns"])
def test_replay_is_still_fenced_after_flag_rollback(grounded_api, monkeypatch, route):
    client, provider = grounded_api
    _test_dispatch_policy(monkeypatch, enabled=True, cutover=datetime.now(UTC) - timedelta(minutes=1))
    assert client.get("/health").json()["tutor_submission_keys"] == "uuidv7"
    headers = {"Idempotency-Key": submission_key()}
    payload = {"message": QUESTION}
    original = client.post(route, json=payload, headers=headers)
    assert original.status_code == 200 and original.json()["provider"] == "anthropic"
    _test_dispatch_policy(monkeypatch, enabled=False, cutover=get_settings().tutor_provider_attempts_cutover)
    assert client.get("/health").json()["tutor_submission_keys"] == "replay-only"
    replay = client.post(route, json=payload, headers=headers)
    assert replay.status_code == 200 and replay.content == original.content and len(provider.calls) == 1
    assert replay.headers["Idempotent-Replayed"] == "true"
    for path in ("/assistant/chat", "/tutor/turns"):
        for fresh_headers in ({}, {"Idempotency-Key": submission_key()}):
            contained = client.post(path, json=payload, headers=fresh_headers)
            assert contained.status_code == 200 and contained.json()["provider"] == "none"
    assert len(provider.calls) == 1


@pytest.mark.parametrize("route", ["/assistant/chat", "/tutor/turns"])
def test_a_completed_submission_whose_key_has_expired_is_refused_and_not_replayed(grounded_api, route):
    """A stored answer replays only while its key is unexpired. Once the replay link's expiry has passed, a retry with
    the same key and request gets 410, without the stored body or the replay header, and runs nothing. The link expires
    one window after the key's stamp or the first claim, whichever is earlier. issued_at() refuses a key whose own window
    has closed before claim() runs, so claim()'s check is the one that refuses a retry in the gap a key stamped ahead of
    the server clock (up to FUTURE_SKEW) leaves between the two. The link's expiry is moved into the past directly to
    reach that check."""
    from sqlalchemy import select

    from app.core.db import SessionLocal
    from app.db_models import TutorProviderReplayLink as Link, TutorTurnIdempotency as Replay
    from app.services.turn_idempotency import REPLAYED_HEADER, key_sha256

    client, provider = grounded_api
    key = submission_key()
    headers, payload = {"Idempotency-Key": key}, {"message": QUESTION}
    original = client.post(route, json=payload, headers=headers)
    assert original.status_code == 200 and original.json()["provider"] == "anthropic" and len(provider.calls) == 1
    completed = attempt_record(key)
    assert completed[1][:3] == ("completed", "actual", "counted")
    with SessionLocal.begin() as db:
        replay_id = db.scalars(select(Replay.id).where(Replay.key_sha256 == key_sha256(key))).one()
        db.get(Link, replay_id).expires_at = datetime.now(UTC) - timedelta(seconds=1)
    retry = client.post(route, json=payload, headers=headers)
    assert retry.status_code == 410 and retry.json() == {"detail": "This submission key has expired."}
    assert REPLAYED_HEADER not in retry.headers and "x-assistant-provider" not in retry.headers
    assert len(provider.calls) == 1 and attempt_record(key) == completed


@pytest.mark.parametrize("route", ["/assistant/chat", "/tutor/turns"])
def test_unknown_stream_keeps_one_hold_and_no_generated_answer(grounded_api, route):
    from app.gateway import claude_tutor as ct

    client, provider = grounded_api
    provider.outcomes[:] = [RuntimeError("Synthetic lost response after opening the stream")]
    key = submission_key()
    budget = ct.default_budget(GROUNDED)
    before = budget.snapshot()["spent_today"]
    for _ in range(2):
        response = client.post(route, json={"message": QUESTION}, headers={"Idempotency-Key": key})
        assert response.status_code == 503 and "answer" not in response.json()
        assert response.headers.get("X-Tutor-Submission-Status") == "new-submission-required"
        assert "Retry-After" not in response.headers and "new submission" in response.json()["detail"].lower()
        assert "allowance" in response.json()["detail"].lower()
    principal, (state, settled, slot, reserve, actual), moves = attempt_record(key)
    assert (state, settled, slot, actual) == ("uncertain", "held", "counted", None)
    assert moves == [("reserve", reserve, 1)]
    assert budget.snapshot()["spent_today"] - before == reserve and len(provider.calls) == 1
    turns = ct.PrincipalTurns(30)
    assert turns.storage.get(turns.key(principal, datetime.now(UTC))) == 1


def test_quota_fault_rolls_back_money_slot_and_journal_together(grounded_api, monkeypatch):
    from app.core.rate_limit_storage import DatabaseStorage
    from app.gateway import claude_tutor as ct

    client, provider = grounded_api
    key = submission_key()
    budget = ct.default_budget(GROUNDED)
    before = budget.snapshot()["spent_today"]
    take = DatabaseStorage.take_bounded_in

    def fail_after_increment(self, *args):
        assert take(self, *args)
        raise RuntimeError("Injected failure inside the quota transaction")

    monkeypatch.setattr(DatabaseStorage, "take_bounded_in", fail_after_increment)
    response = client.post("/assistant/chat", json={"message": QUESTION}, headers={"Idempotency-Key": key})
    assert response.status_code == 200 and response.json()["provider"] == "none"
    principal, attempt, moves = attempt_record(key)
    assert attempt is None and not moves and not provider.calls
    assert budget.snapshot()["spent_today"] == before
    turns = ct.PrincipalTurns(30)
    assert turns.storage.get(turns.key(principal, datetime.now(UTC))) == 0


def test_another_authenticated_subject_cannot_replay(grounded_api, monkeypatch):
    from app.core.db import SessionLocal
    from app.db_models import UserAccount

    client, provider = grounded_api
    headers = {"Idempotency-Key": submission_key()}
    assert client.post("/assistant/chat", json={"message": QUESTION}, headers=headers).status_code == 200
    other = _user()
    with SessionLocal.begin() as db:
        db.add(UserAccount(user_id=other.user_id, email=other.user_id + "@example.invalid", password_hash="unused", role="learner"))
    monkeypatch.setitem(app.dependency_overrides, assistant_route.get_current_user, lambda: other)
    result = client.post("/assistant/chat", json={"message": QUESTION}, headers=headers)
    assert result.status_code == 410 and "answer" not in result.json() and len(provider.calls) == 1


def test_loss_after_delivery_commit_replays_the_committed_body(grounded_api, monkeypatch):
    client, provider = grounded_api
    key = submission_key()
    headers = {"Idempotency-Key": key}

    def fail_followup(*args):
        raise RuntimeError("Lost HTTP acknowledgement after the turn committed")

    with monkeypatch.context() as lost:
        lost.setattr(assistant_route, "run_turn_followups", fail_followup)
        first = client.post("/assistant/chat", json={"message": QUESTION}, headers=headers)
    assert first.status_code == 503
    assert first.headers.get("X-Tutor-Submission-Status") is None
    retry = client.post("/assistant/chat", json={"message": QUESTION}, headers=headers)
    assert retry.status_code == 200 and retry.headers["Idempotent-Replayed"] == "true"
    assert retry.json()["provider"] == "anthropic" and len(provider.calls) == 1
    assert attempt_record(key)[1][:3] == ("completed", "actual", "counted")


def test_failure_before_stream_releases_both_holds(grounded_api, monkeypatch):
    from app.gateway import claude_tutor as ct

    client, provider = grounded_api
    key = submission_key()
    budget = ct.default_budget(GROUNDED)
    before = budget.snapshot()["spent_today"]

    attempts = []

    def fail_before_open(*args):
        attempts.append(1)
        raise RuntimeError("The test transport failed before opening a stream")

    # The service holds a bound factory already; fail the worker before dispatch.open().
    stream = ct._run_with_deadline

    def failed_client(factory, secret, request, deadline, dispatch, refusal):
        return stream(fail_before_open, secret, request, deadline, dispatch, refusal)

    monkeypatch.setattr(ct, "_run_with_deadline", failed_client)
    response = client.post("/assistant/chat", json={"message": QUESTION}, headers={"Idempotency-Key": key})
    assert response.status_code == 200 and response.json()["provider"] == "none" and not provider.calls
    assert attempts == [1]
    principal, state, moves = attempt_record(key)
    assert state[:3] == ("completed", "released", "released")
    assert moves == [("release", -state[3], -1), ("reserve", state[3], 1)]
    assert budget.snapshot()["spent_today"] == before
    turns = ct.PrincipalTurns(30)
    assert turns.storage.get(turns.key(principal, datetime.now(UTC))) == 0


def test_submission_windows_and_cutover_refuse_without_call(grounded_api, monkeypatch):
    from app.core.db import SessionLocal
    from app.db_models import TutorProviderKeyTombstone
    from app.services.provider_attempts import WINDOW, FUTURE_SKEW, issued_at
    from app.services.turn_idempotency import key_sha256

    client, provider = grounded_api
    now = datetime.now(UTC)
    k = submission_key()
    seen = issued_at(k, now)
    assert seen is not None
    for clock, expected in ((seen + WINDOW, 410), (seen - FUTURE_SKEW - timedelta(seconds=1), 422)):
        with pytest.raises(HTTPException) as exc:
            issued_at(k, clock)
        assert exc.value.status_code == expected
    with pytest.raises(HTTPException) as exc:
        issued_at(k.upper(), now)
    assert exc.value.status_code == 422

    old = str(UUID(int=((int((now - timedelta(days=9)).timestamp() * 1000)) << 80) |
                       (7 << 76) | (randbits(12) << 64) | (2 << 62) | randbits(62)))
    for route in ("/assistant/chat", "/tutor/turns"):
        result = client.post(route, json={"message": QUESTION}, headers={"Idempotency-Key": old})
        assert result.status_code == 410
    with SessionLocal() as db:
        assert db.get(TutorProviderKeyTombstone, key_sha256(old)) is None
    _test_dispatch_policy(monkeypatch, enabled=True, cutover=now + timedelta(seconds=15))
    assert client.post("/assistant/chat", json={"message": QUESTION}, headers={"Idempotency-Key": k}).status_code == 410
    assert not provider.calls


def test_pre_send_lease_transfers_once_and_preserves_first_seen(grounded_api):
    from app.core.db import SessionLocal
    from app.db_models import TutorProviderAttempt, TutorTurnIdempotency
    from app.gateway import claude_tutor as ct
    from app.schemas import AssistantChatRequest
    from app.services import provider_attempts as pa
    from app.services.ledger import _utc

    client, _ = grounded_api
    user = app.dependency_overrides[assistant_route.get_current_user]()
    now = datetime.now(UTC).replace(hour=12, minute=0, second=0, microsecond=0)
    key = submission_key(now - timedelta(seconds=1))
    later = now + pa.LEASE + timedelta(seconds=1)
    payload = AssistantChatRequest(message=QUESTION)
    budget = ct.default_budget(GROUNDED)
    turns = ct.PrincipalTurns(1)
    with SessionLocal() as db:
        first = pa.claim(db, user, key, pa.issued_at(key, now), "/assistant/chat", payload, None, now, get_settings())
    assert first.reserve(budget, turns, 327, now, 3600) is None
    with SessionLocal() as db, pytest.raises(HTTPException) as live:
        pa.claim(db, user, key, pa.issued_at(key, now), "/assistant/chat", payload, None, now, get_settings())
    assert live.value.status_code == 409
    with pytest.raises(HTTPException) as expired_owner:
        first.dispatch(later)
    assert expired_owner.value.status_code == 409
    with SessionLocal() as db:
        second = pa.claim(db, user, key, pa.issued_at(key, later), "/assistant/chat", payload, None, later, get_settings())
        row = db.get(TutorTurnIdempotency, second.replay_id)
        assert _utc(row.created_at) == now and second.expires == first.expires
    assert second.generation == 2 and second.attempt_id == first.attempt_id
    with pytest.raises(HTTPException):
        first.dispatch(later)
    assert second.reserve(budget, turns, 327, later, 3000) is None
    assert second.dispatch(later)
    first.account(budget, turns, "unsent", 0)
    with SessionLocal() as db:
        assert db.get(TutorProviderAttempt, second.attempt_id).state == "dispatch_possible"
    second.account(budget, turns, "unsent", 0)
    second.account(budget, turns, "unsent", 0)
    assert attempt_record(key)[2] == [("release", -327, -1), ("reserve", 327, 1)]
    assert turns.storage.get(turns.key(user.user_id, now)) == 0


def test_recovered_pre_send_reservation_is_refunded_if_gate_has_closed(grounded_api, monkeypatch):
    from app.core.db import SessionLocal
    from app.db_models import TutorProviderAttempt
    from app.gateway import claude_tutor as ct
    from app.schemas import AssistantChatRequest
    from app.services import provider_attempts as pa

    client, provider = grounded_api
    user = app.dependency_overrides[assistant_route.get_current_user]()
    key = submission_key()
    now = datetime.now(UTC)
    budget = ct.default_budget(GROUNDED)
    before = budget.snapshot()["spent_today"]
    with SessionLocal() as db:
        owner = pa.claim(db, user, key, pa.issued_at(key, now), "/assistant/chat",
                         AssistantChatRequest(message=QUESTION), None, now, get_settings())
    assert owner.reserve(budget, ct.PrincipalTurns(30), 100, now, 3600) is None
    with SessionLocal.begin() as db:
        db.get(TutorProviderAttempt, owner.attempt_id).lease_until = now - timedelta(seconds=1)
    monkeypatch.setattr(ct, "closed_reason", lambda *args, **kwargs: "kill_switch")
    result = client.post("/assistant/chat", json={"message": QUESTION}, headers={"Idempotency-Key": key})
    assert result.status_code == 200 and result.json()["provider"] == "none" and not provider.calls
    assert budget.snapshot()["spent_today"] == before
    assert attempt_record(key)[2] == [("release", -100, -1), ("reserve", 100, 1)]


@pytest.mark.parametrize("operation", ["erase", "expire"])
def test_unsent_hold_is_released_before_erasure_or_expiry(grounded_api, operation):
    from app.core.db import SessionLocal
    from app.db_models import TutorProviderAttempt, TutorProviderKeyTombstone
    from app.gateway import claude_tutor as ct
    from app.schemas import AssistantChatRequest
    from app.services import provider_attempts as pa
    from app.services.erasure import erase_user
    from app.services.retention import run_retention_cleanup
    from app.services.turn_idempotency import key_sha256

    user = app.dependency_overrides[assistant_route.get_current_user]()
    key = submission_key()
    now = datetime.now(UTC)
    budget = ct.default_budget(GROUNDED)
    before = budget.snapshot()["spent_today"]
    turns = ct.PrincipalTurns(30)
    with SessionLocal() as db:
        owner = pa.claim(db, user, key, pa.issued_at(key, now), "/assistant/chat",
                         AssistantChatRequest(message=QUESTION), None, now, get_settings())
    assert owner.reserve(budget, turns, 123, now, 3600) is None
    with SessionLocal() as db:
        if operation == "erase":
            erase_user(db, user.user_id)
            db.commit()
        else:
            run_retention_cleanup(db, owner.expires)
        record = db.get(TutorProviderAttempt, owner.attempt_id)
        assert record.state in ("unsent", "publication_blocked") and record.settlement_state == "released"
        assert db.get(TutorProviderKeyTombstone, key_sha256(key)) is not None
    assert budget.snapshot()["spent_today"] == before
    assert turns.storage.get(turns.key(user.user_id, now)) == 0


def test_erasure_during_generation_cannot_publish_the_paid_reply(grounded_api, monkeypatch):
    from sqlalchemy import func, select
    from app.core.db import SessionLocal
    from app.db_models import QAInteraction, TutorProviderAttempt, TutorProviderKeyTombstone
    from app.db_models import TutorProviderReplayLink, TutorThread, TutorTurnIdempotency
    from app.services.erasure import erase_user
    from app.services.turn_idempotency import key_sha256

    client, provider = grounded_api
    user = app.dependency_overrides[assistant_route.get_current_user]()
    key = submission_key()
    key_digest = key_sha256(key)
    seen = []
    original_stream = provider.beta.messages.stream

    def erase_before_reply(**request):
        with SessionLocal.begin() as db:
            seen.append(db.scalar(select(TutorProviderReplayLink.attempt_id).join(
                TutorTurnIdempotency, TutorTurnIdempotency.id == TutorProviderReplayLink.replay_id
            ).where(TutorTurnIdempotency.key_sha256 == key_digest)))
            erase_user(db, user.user_id)
        return original_stream(**request)

    monkeypatch.setattr(provider.beta.messages, "stream", erase_before_reply)
    headers = {"Idempotency-Key": key}
    for _ in range(2):
        response = client.post("/assistant/chat", json={"message": QUESTION}, headers=headers)
        assert response.status_code == 401 and "answer" not in response.json()
    assert len(provider.calls) == len(seen) == 1
    with SessionLocal() as db:
        assert db.get(TutorProviderKeyTombstone, key_digest) is not None
        assert db.get(TutorProviderAttempt, seen[0]).settlement_state == "actual"
        for table in (QAInteraction, TutorTurnIdempotency, TutorThread):
            assert db.scalar(select(func.count()).select_from(table).where(table.user_id == user.user_id)) == 0


def test_unused_prior_day_hold_returns_to_its_original_day(grounded_api):
    from app.core.db import SessionLocal
    from app.gateway import claude_tutor as ct
    from app.schemas import AssistantChatRequest
    from app.services import provider_attempts as pa

    user = app.dependency_overrides[assistant_route.get_current_user]()
    start = datetime.now(UTC).replace(hour=23, minute=58, second=0, microsecond=0)
    later = start + timedelta(minutes=12)
    key = submission_key(start)
    payload = AssistantChatRequest(message=QUESTION)
    budget = ct.default_budget(GROUNDED)
    before = budget.snapshot()["spent_today"]
    turns = ct.PrincipalTurns(30)
    with SessionLocal() as db:
        owner = pa.claim(db, user, key, start, "/assistant/chat", payload, None, start, get_settings())
    assert owner.reserve(budget, turns, 432, start, 3600) is None
    with SessionLocal() as db:
        recovery = pa.claim(db, user, key, start, "/assistant/chat", payload, None, later, get_settings())
    assert recovery.reserve(budget, turns, 432, later, 3600) == "reservation_changed"
    assert budget.snapshot()["spent_today"] == before
    assert attempt_record(key)[2] == [("release", -432, -1), ("reserve", 432, 1)]
    assert turns.storage.get(turns.key(user.user_id, start)) == turns.storage.get(turns.key(user.user_id, later)) == 0


def test_late_usage_failure_logs_only_a_class_and_reason(monkeypatch, caplog):
    import logging
    from app.gateway import claude_tutor as ct
    from app.core.structured_logging import FIELDS
    from test_claude_tutor import FakeAnthropicClient, final_message

    fake = FakeAnthropicClient(final_message())
    dispatch = ct._Dispatch()
    original_stream = fake.beta.messages.stream

    def delayed(**request):
        stream = original_stream(**request)
        original_final = stream.get_final_message

        def late():
            dispatch.cancel()
            return original_final()

        stream.get_final_message = late
        return stream

    monkeypatch.setattr(fake.beta.messages, "stream", delayed)

    def broken(_message):
        raise RuntimeError("private diagnostic must not be logged")

    dispatch.recover_late_usage = broken
    with caplog.at_level(logging.WARNING, logger=ct.LOGGER.name):
        ct._stream_final(fake.factory, "synthetic", {}, dispatch, {})
    events = [getattr(record, FIELDS, {}) for record in caplog.records]
    assert [event for event in events if event.get("reason") == "recover_late_usage"] == [
        {"event": "claude_tutor.failed", "reason": "recover_late_usage", "error": "RuntimeError"}
    ]
    assert "private diagnostic" not in caplog.text and "private diagnostic" not in repr(events)


@pytest.mark.parametrize("crossed_fence", [False, True])
def test_expired_orphan_reservation_after_stock_erasure(grounded_api, crossed_fence):
    from app.core.db import SessionLocal
    from app.db_models import TutorProviderAttempt as Attempt, TutorProviderAccountingMovement as Movement
    from app.db_models import TutorTurnIdempotency as Replay
    from app.gateway import claude_tutor as ct
    from app.schemas import AssistantChatRequest
    from app.services import provider_attempts as pa
    from sqlalchemy import delete, select

    user = app.dependency_overrides[assistant_route.get_current_user]()
    key = submission_key()
    now = datetime.now(UTC)
    budget = ct.default_budget(GROUNDED)
    before = budget.snapshot()["spent_today"]
    with SessionLocal() as db:
        owner = pa.claim(
            db,
            user,
            key,
            pa.issued_at(key, now),
            "/assistant/chat",
            AssistantChatRequest(message=QUESTION),
            None,
            now,
            get_settings(),
        )
    assert owner.reserve(budget, ct.PrincipalTurns(30), 123, now, 3600) is None
    if crossed_fence:
        assert owner.dispatch(now)
    with SessionLocal.begin() as db:
        # Stock erasure knows only the personal parent; the database cascades its replay link.
        db.execute(delete(Replay).where(Replay.id == owner.replay_id))
        pa.retire_expired_attempts(db, now)
        assert db.get(Attempt, owner.attempt_id).settlement_state == "held"
    later = now + pa.LEASE + timedelta(seconds=1)
    for _ in range(2):
        with SessionLocal.begin() as db:
            pa.retire_expired_attempts(db, later)
    with SessionLocal() as db:
        row = db.get(Attempt, owner.attempt_id)
        moves = db.scalars(select(Movement).where(Movement.attempt_id == row.id, Movement.kind == "release")).all()
        if crossed_fence:
            assert (row.state, row.settlement_state) == ("uncertain", "held") and not moves
        else:
            assert (row.state, row.settlement_state) == ("publication_blocked", "released")
            assert len(moves) == 1 and moves[0].micro_usd_delta == -123 and moves[0].slot_delta == 0
    assert budget.snapshot()["spent_today"] - before == (123 if crossed_fence else 0)


@pytest.mark.parametrize("route", ["/assistant/chat", "/tutor/turns"])
@pytest.mark.parametrize("change", ["day", "cost"])
def test_changed_reservation_requires_a_new_submission_without_publishing(grounded_api, monkeypatch, route, change):
    from app.core.db import SessionLocal
    from app.api.routes import tutor as tutor_route
    from app.gateway import claude_tutor as ct
    from app.services import provider_attempts as pa
    from app.schemas import AssistantChatRequest

    client, provider = grounded_api
    actual = datetime.now(UTC)
    start = actual.replace(hour=23 if change == "day" else 12, minute=58, second=0, microsecond=0)
    later = start + timedelta(minutes=12)

    class RequestTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return later.astimezone(tz) if tz else later.replace(tzinfo=None)

    monkeypatch.setattr(tutor_route, "datetime", RequestTime)
    monkeypatch.setattr(assistant_route, "datetime", RequestTime)
    monkeypatch.setattr(pa, "datetime", RequestTime)
    monkeypatch.setattr(ct, "_utc_now", lambda: later)
    monkeypatch.setattr(ct, "reservation_micro_usd", lambda _: 123 if change == "day" else 124)
    # Keep the injected gateway authorization current under the simulated request clock.
    monkeypatch.setattr(ct, "closed_reason", lambda *_args, **_kwargs: None)
    user = app.dependency_overrides[assistant_route.get_current_user]()
    key = submission_key(start)
    budget = ct.default_budget(GROUNDED)
    with SessionLocal() as db:
        before = budget._spent(db.connection(), start.date().isoformat())[0]
        original = pa.claim(
            db, user, key, start, route, AssistantChatRequest(message=QUESTION), None, start, get_settings()
        )
    assert original.reserve(budget, ct.PrincipalTurns(30), 123, start, 3600) is None
    for _ in range(2):
        response = client.post(route, json={"message": QUESTION}, headers={"Idempotency-Key": key})
        assert response.status_code == 503 and "answer" not in response.json()
        assert response.headers.get("X-Tutor-Submission-Status") == "new-submission-required"
        assert "Retry-After" not in response.headers and "released" in response.json()["detail"].lower()
    assert not provider.calls and client.get("/assistant/threads").json() == []
    principal, state, moves = attempt_record(key)
    assert state[:3] == ("publication_blocked", "released", "released")
    assert moves == [("release", -123, -1), ("reserve", 123, 1)]
    with SessionLocal() as db:
        assert budget._spent(db.connection(), start.date().isoformat())[0] == before


def test_dark_revision_with_missing_environment_remembers_an_enabled_peer(grounded_api, monkeypatch):
    from app.gateway import claude_tutor as ct
    from app.core.db import SessionLocal
    from app.services import provider_attempts as pa

    client, provider = grounded_api
    data = {"message": QUESTION}
    paid_key = {"Idempotency-Key": submission_key()}
    delivered = client.post("/assistant/chat", json=data, headers=paid_key)
    assert delivered.status_code == 200 and delivered.json()["provider"] == "anthropic"
    _test_dispatch_policy(monkeypatch, enabled=False, cutover=None)
    dark = Settings(
        model_egress_providers=OPEN.model_egress_providers,
        enforce_corpus_governance=True,
        retrieval_gate=OPEN.retrieval_gate,
        corpus_manifest_path=OPEN.corpus_manifest_path,
    )
    service = _service(settings=dark, client=provider, claude=GROUNDED)
    monkeypatch.setattr(assistant_route, "get_tutor_orchestrator", lambda: TutorOrchestrator(service, dark))
    with TestClient(app) as restarted:
        for route in ("/assistant/chat", "/tutor/turns"):
            for headers in ({}, {"Idempotency-Key": submission_key()}):
                reply = restarted.post(route, json=data, headers=headers)
                assert reply.status_code == 200 and reply.json()["provider"] == "none"
        assert restarted.get("/health").json()["tutor_submission_keys"] == "replay-only"
        again = restarted.post("/assistant/chat", json=data, headers=paid_key)
        assert again.content == delivered.content and len(provider.calls) == 1
    with SessionLocal() as db:
        assert pa.stored_cutover(db) is not None


def test_final_worker_guard_reads_cutover_set_by_another_revision(monkeypatch):
    from sqlalchemy import delete
    from app.core.db import SessionLocal
    from app.db_models import TutorProviderDispatchPolicy as Policy
    from app.services import provider_attempts as pa
    from app.gateway import claude_tutor as ct
    from test_claude_tutor import MemoryBudget, MemoryTurns, PASSAGES, Secrets

    monkeypatch.setattr(pa, "_cutover_observed", False)
    with SessionLocal() as db:
        assert pa.stored_cutover(db) is None
    settings = OPEN.model_copy(
        update={"tutor_provider_attempts_enabled": False, "tutor_provider_attempts_cutover": None}
    )
    fake = FakeAnthropicClient(final_message(answer_payload("S1")))
    budget = MemoryBudget()
    turns = MemoryTurns()

    def build_client(secret):
        with SessionLocal.begin() as db:
            db.add(Policy(id=1, cutover_at=datetime.now(UTC)))
        return fake.factory(secret)

    try:
        outcome = ct.answer(
            QUESTION,
            PASSAGES,
            principal="synthetic-dark",
            settings=settings,
            claude=GROUNDED,
            secrets=Secrets(),
            client_factory=build_client,
            budget=budget,
            turns=turns,
        )
        assert outcome is None and not fake.calls and fake.keys
        assert budget.spent == 0 and pa.cutover_observed()
    finally:
        with SessionLocal.begin() as db:
            db.execute(delete(Policy))
