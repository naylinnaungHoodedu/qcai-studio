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


def submission_key() -> str:
    milliseconds = int(datetime.now(UTC).timestamp() * 1000)
    return str(UUID(int=(milliseconds << 80) | (7 << 76) | (randbits(12) << 64) | (2 << 62) | randbits(62)))


@pytest.fixture
def grounded_api(monkeypatch):
    monkeypatch.setenv("TUTOR_PROVIDER_ATTEMPTS_ENABLED", "true")
    get_settings.cache_clear()
    settings = Settings(model_egress_providers=OPEN.model_egress_providers,
                        enforce_corpus_governance=True, retrieval_gate=OPEN.retrieval_gate,
                        corpus_manifest_path=OPEN.corpus_manifest_path)
    assert get_config_package(settings).package_version == "10.0.0"
    fake = FakeAnthropicClient(*(final_message(answer_payload("S1")) for _ in range(2)))
    # The isolated fake stays eligible whenever the suite runs.
    authorization = GROUNDED.model_copy(update={"expires_at": datetime.now(UTC) + timedelta(minutes=10)})
    service = _service(settings=settings, client=fake, claude=authorization)
    monkeypatch.setattr(assistant_route, "get_tutor_orchestrator", lambda: TutorOrchestrator(service, settings))
    user = _user()
    monkeypatch.setitem(app.dependency_overrides, assistant_route.get_current_user, lambda: user)
    try:
        with TestClient(app) as client:
            yield client, fake
    finally:
        get_settings.cache_clear()


@pytest.mark.parametrize("route", ["/assistant/chat", "/tutor/turns"])
def test_a_paid_turn_rolled_back_before_delivery_is_never_dispatched_again(grounded_api, monkeypatch, route):
    client, provider = grounded_api
    headers = {"Idempotency-Key": submission_key()}
    payload = {"message": QUESTION}

    def fail_publication(*_args, **_kwargs):
        raise HTTPException(status_code=503, detail="Injected publication failure")

    with monkeypatch.context() as failure:
        failure.setattr(assistant_route, "persist_cited_spans", fail_publication)
        first = client.post(route, json=payload, headers=headers)
    assert first.status_code == 503
    assert len(provider.calls) == 1
    retry = client.post(route, json=payload, headers=headers)
    assert len(provider.calls) == 1, "a local publication retry repeated an already paid request"
    assert retry.status_code == 503


@pytest.mark.parametrize("route", ["/assistant/chat", "/tutor/turns"])
def test_an_old_tab_without_a_submission_key_receives_containment(grounded_api, route):
    client, provider = grounded_api
    response = client.post(route, json={"message": QUESTION})
    assert response.status_code == 200
    assert not provider.calls, "a browser without the new key still used the paid gateway"
    assert response.json()["provider"] == "none"
