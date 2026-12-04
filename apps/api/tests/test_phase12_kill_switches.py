"""AC-12-3 coverage for the existing panel and provider controls on their distinct paths."""

from dataclasses import replace
from hashlib import sha256
import json
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from app.core.claude_tutor_settings import ClaudeTutorSettings
from app.core.config import Settings
from app.gateway import claude_tutor
from app.main import app
from app.services.store import get_teaching_assistant
from ehmf_fakes import TIER2
from rollout_fakes import ANSWER_ROUTES, CHAT_ROUTES, TutorClientProbe, answer_request, install_grounded_service
from v1_fakes import run
from v2_fakes import adapters_of, fresh_gateway, make_registry, v2_pipeline


PROVIDER_STOPS = [
    pytest.param("model_gateway_kill_switch", "abstain_only", "kill_switch", id="abstain-only"),
    pytest.param("model_gateway_kill_switch", "pre_verified_only", "kill_switch", id="pre-verified-only"),
    pytest.param("model_gateway_disabled_adapters", ["claude-tutor"], "adapter_disabled", id="adapter-disabled"),
    pytest.param("model_egress_providers", [], "egress_not_opted_in", id="egress-closed"),
]


def _delivered_body_digest(response):
    """Keep the HTTP bytes except for newly issued thread/turn IDs, as in the public payload comparison."""
    assert response.status_code == 200
    payload = response.json()
    body = response.content
    if isinstance(payload, dict):
        for field in ("thread_id", "turn_id"):
            if payload.get(field) is not None:
                token = (json.dumps(field) + ":" + json.dumps(payload[field])).encode()
                assert body.count(token) == 1, field
                body = body.replace(token, f'"{field}":"{field}-placeholder"'.encode())
    return sha256(body).hexdigest()


@pytest.mark.parametrize("setting,value,_reason", PROVIDER_STOPS)
@pytest.mark.parametrize("method,path", ANSWER_ROUTES)
def test_ac_12_3_the_v2_and_provider_switches_are_vacuous_on_the_contained_path_today_di_408(monkeypatch, method, path, setting, value, _reason):
    service = get_teaching_assistant()
    monkeypatch.setattr(service, "claude_settings", ClaudeTutorSettings(_env_file=None, mode="off"))
    generation = Mock(return_value=None)
    monkeypatch.setattr(claude_tutor, "answer", generation)
    monkeypatch.setattr(service.settings, "model_egress_providers", ["anthropic"])
    client = TestClient(app)
    control = answer_request(client, method, path)
    payload = control.json()
    if method == "GET":
        assert payload and control.headers["x-retrieval-decision"] == "evidence"
    else:
        assert payload["decision"] == "answer" and payload["citations"]
    monkeypatch.setattr(service.settings, setting, value)
    held = answer_request(client, method, path)
    assert _delivered_body_digest(held) == _delivered_body_digest(control)
    generation.assert_not_called()


@pytest.mark.parametrize("setting,value,reason", PROVIDER_STOPS)
@pytest.mark.parametrize("path", CHAT_ROUTES)
def test_ac_12_3_each_provider_switch_stops_the_claude_tutor_call_and_delivers_containment(monkeypatch, path, setting, value, reason):
    probe = TutorClientProbe()
    service = install_grounded_service(monkeypatch, probe)
    client = TestClient(app)
    assert claude_tutor.closed_reason(service.settings, service.claude_settings, secrets=service.claude_secrets) is None
    assert service.claude_passages("Why does routing depth matter?")
    with monkeypatch.context() as contained:
        contained.setattr(service, "claude_settings", ClaudeTutorSettings(_env_file=None, mode="off"))
        expected = answer_request(client, "POST", path)
    body = expected.json()
    assert expected.status_code == 200 and body["provider"] == "none"
    assert body["decision"] == ("answer" if body["citations"] else "abstain")
    reasons = []
    original = claude_tutor.closed_reason

    def observe_gate(*args, **kwargs):
        result = original(*args, **kwargs)
        reasons.append(result)
        return result

    monkeypatch.setattr(claude_tutor, "closed_reason", observe_gate)
    monkeypatch.setattr(service.settings, setting, value)
    held = answer_request(client, "POST", path)
    assert reason in reasons, "The delivered request must actually observe this gate"
    assert probe.client is None and held.json()["provider"] == "none"
    assert _delivered_body_digest(held) == _delivered_body_digest(expected)


def _panel_record(**overrides):
    fakes = make_registry()
    # Exercise provider egress with an allowlisted provider identity, using in-process adapters for every member.
    registry = replace(fakes, members=tuple(replace(member, provider=member.family, fake_rule=None) for member in fakes.members))
    adapters = adapters_of(fakes)
    options = {"model_egress_providers": [member.provider for member in registry.members], **overrides}
    settings = Settings(_env_file=None, model_gateway="on", ehmf="off", **options)
    pipeline = v2_pipeline(settings, gateway=fresh_gateway(adapters=adapters), registry=registry)
    entry = run(pipeline, TIER2, legacy_decision="answer").entry
    return entry, {name: adapter.calls for name, adapter in adapters.items()}


def test_phase12_shadow_panel_open_control_judges_with_all_three_adapters():
    entry, calls = _panel_record()
    assert all(count > 0 for count in calls.values())
    assert sum(calls.values()) == entry.verification.v2.calls
    assert (entry.verification.v2.degraded_mode, entry.verification.final) == ("FULL", "deliver")


@pytest.mark.parametrize("value", ["abstain_only", "pre_verified_only"])
def test_phase12_panel_wide_stop_is_a_recorded_abstention(value):
    entry, calls = _panel_record(model_gateway_kill_switch=value)
    result = entry.verification
    assert sum(calls.values()) == result.v2.calls == 0
    assert (result.v2.kill_switch, result.v2.degraded_mode) == (value, "ZERO")
    assert (entry.decision, result.final, result.final_reason) == ("abstain", "abstain", "v2_kill_switch")


@pytest.mark.parametrize("control", ["all-members-disabled", "provider-egress-closed"])
def test_phase12_removing_every_eligible_verifier_withholds_the_generated_candidate(control):
    settings = {"model_gateway_disabled_adapters": [member.adapter_id for member in make_registry().members]}
    if control == "provider-egress-closed":
        settings = {"model_egress_providers": []}
    entry, calls = _panel_record(**settings)
    result = entry.verification
    assert sum(calls.values()) == result.v2.calls == 0
    assert (result.v2.kill_switch, result.v2.degraded_mode) == ("none", "ZERO")
    assert (result.final, result.final_reason, result.replacement) == ("withhold", "v2_degraded_withheld", "extractive_d19")


@pytest.mark.parametrize("control", ["one-member-disabled", "one-provider-excluded"])
def test_phase12_a_targeted_provider_stop_preserves_eligible_verifiers(control):
    disabled, *eligible = make_registry().members
    settings = {"model_gateway_disabled_adapters": [disabled.adapter_id]}
    if control == "one-provider-excluded":
        settings = {"model_egress_providers": [member.family for member in eligible]}
    entry, calls = _panel_record(**settings)
    assert calls[disabled.adapter_id] == 0
    assert all(calls[member.adapter_id] > 0 for member in eligible)
    assert entry.verification.v2.degraded_mode == "REDUCED-2"
