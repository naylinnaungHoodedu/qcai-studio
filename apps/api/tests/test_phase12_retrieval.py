"""Exercise the retrieval kill switch through the public routing and retrieval contracts."""

import pytest
from fastapi.testclient import TestClient

from app.core.claude_tutor_settings import ClaudeTutorSettings
from app.core.corpus_governance import get_corpus_registry
from app.core.structured_logging import FIELDS
from app.main import app
from app.services import retrieval_engine
from app.services.store import get_retrieval_engine, get_teaching_assistant
from app.services.tutor_pipeline.contracts import RetrievalRequest
from app.services.tutor_pipeline.retrieve import retrieve
from rollout_fakes import ANSWER_ROUTES, CHAT_ROUTES, QUESTION, TutorClientProbe, answer_request, install_grounded_service


class GroundedDispatchStillActive(AssertionError):
    """DI-418: the grounded tutor selects passages separately."""


def test_phase12_retrieval_sweep_includes_each_answer_route():
    assert set(ANSWER_ROUTES) == {
        ("GET", "/search"), ("POST", "/qa/ask"), ("POST", "/assistant/chat"), ("POST", "/tutor/turns"),
    }


@pytest.mark.parametrize("method,path", ANSWER_ROUTES)
def test_ac_12_3_the_contained_answer_routes_abstain_with_no_spans(monkeypatch, method, path):
    engine = get_retrieval_engine()
    monkeypatch.setattr(get_teaching_assistant(), "claude_settings", ClaudeTutorSettings(_env_file=None, mode="off"))
    client = TestClient(app)
    monkeypatch.setattr(engine.settings, "retrieval_kill_switch", "none")
    normal = answer_request(client, method, path)
    assert normal.status_code == 200, path
    if method == "GET":
        assert normal.json() and normal.headers["x-retrieval-decision"] == "evidence"
    else:
        assert normal.json()["citations"] and normal.json()["decision"] == "answer", path

    monkeypatch.setattr(engine.settings, "retrieval_kill_switch", "abstain_only")
    held = answer_request(client, method, path)
    assert held.status_code == 200, path
    if method == "GET":
        assert held.json() == [] and held.headers["x-retrieval-decision"] == "abstain"
    else:
        result = held.json()
        assert (result["decision"], result["citations"]) == ("abstain", []), path


def test_phase12_protective_switch_stops_before_searching_any_backend(monkeypatch):
    engine = get_retrieval_engine()
    monkeypatch.setattr(engine.settings, "retrieval_kill_switch", "abstain_only")
    monkeypatch.setattr(engine, "_search", lambda *args: pytest.fail("retrieval backend was reached"))
    response = engine.search(QUESTION)
    assert response.abstained and response.results == [] and response.gate_scores == {}
    assert response.index_version == engine.store.index_version and response.gate == engine.store.gate


def test_phase12_held_search_records_one_text_free_retrieval_decision(monkeypatch, caplog):
    engine = get_retrieval_engine()
    monkeypatch.setattr(engine.settings, "retrieval_kill_switch", "abstain_only")
    counts = []
    monkeypatch.setattr(retrieval_engine, "record_decision", lambda *args: counts.append(args))
    with caplog.at_level("INFO", logger=retrieval_engine.DECISION_LOGGER.name):
        response = engine.search(QUESTION, surface="qa")
    assert len(counts) == 1
    assert counts[0][:5] == ("qa", response.mode, response.gate, True, "no_match")
    events = [getattr(record, FIELDS, {}) for record in caplog.records]
    event, = [fields for fields in events if fields.get("event") == "retrieval.decision"]
    assert event["results"] == event["near_floor"] == 0 and event["top_score"] is None
    assert event["surface"] == "qa" and event["abstained"] and QUESTION not in str(event)


def test_phase12_shadow_retrieval_switch_withholds_the_evidence_bundle(monkeypatch):
    engine = get_retrieval_engine()
    request = RetrievalRequest(text=QUESTION, lesson_slug=None, corpus_version=engine.store.corpus_version)
    registry = get_corpus_registry(engine.settings)
    monkeypatch.setattr(engine.settings, "retrieval_kill_switch", "none")
    normal = retrieve(engine, request, top_k=4, registry=registry)
    assert normal.spans
    monkeypatch.setattr(engine.settings, "retrieval_kill_switch", "abstain_only")
    held = retrieve(engine, request, top_k=4, registry=registry)
    assert held.spans == () and held.sufficiency.decision == "abstain"
    monkeypatch.setattr(engine.settings, "retrieval_kill_switch", "none")
    assert retrieve(engine, request, top_k=4, registry=registry).spans == normal.spans


def test_phase12_shadow_stop_precedes_lexical_reads_and_never_emits_a_delivery_decision(monkeypatch):
    engine = get_retrieval_engine()
    monkeypatch.setattr(engine.settings, "retrieval_kill_switch", "abstain_only")
    monkeypatch.setattr(engine.store, "evaluate", lambda *args, **kwargs: pytest.fail("shadow stop read lexical evidence"))
    monkeypatch.setattr(retrieval_engine, "record_decision", lambda *args: pytest.fail("shadow retrieval counted as delivery"))
    request = RetrievalRequest(text=QUESTION, lesson_slug=None, corpus_version=engine.store.corpus_version)
    held = retrieve(engine, request, top_k=4, registry=get_corpus_registry(engine.settings))
    assert held.spans == () and held.sufficiency.decision == "abstain"


@pytest.mark.parametrize("path", CHAT_ROUTES)
@pytest.mark.xfail(strict=True, raises=GroundedDispatchStillActive, reason="DI-418: the main track owns the grounded tutor gate")
def test_ac_12_3_the_retrieval_switch_stops_the_claude_tutor(monkeypatch, path):
    probe = TutorClientProbe()
    service = install_grounded_service(monkeypatch, probe)
    client = TestClient(app)
    monkeypatch.setattr(service.retrieval_engine.settings, "retrieval_kill_switch", "none")
    control = answer_request(client, "POST", path)
    assert control.status_code == 200
    assert control.json()["provider"] == "anthropic", "The positive control must deliver a fake-provider answer before testing the stop"
    assert probe.call_count == 1
    monkeypatch.setattr(service.retrieval_engine.settings, "retrieval_kill_switch", "abstain_only")
    held = answer_request(client, "POST", path)
    assert held.status_code == 200
    if probe.call_count > 1:
        raise GroundedDispatchStillActive(f"{path} reached the fake provider with retrieval held")
    assert held.json()["decision"] == "abstain" and held.json()["citations"] == []
