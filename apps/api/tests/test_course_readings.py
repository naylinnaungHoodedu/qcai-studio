"""The governed tutor can cite the readings shown in the corresponding course lesson."""
import pytest

from test_claude_tutor import _service


@pytest.mark.parametrize(("prompt", "terms"), [
    ("Explain how the QUBISS paper evaluated multimodal fine-tuning.",
     ("QUBISS", "MME-C", "cognition", "MME-P", "perception", "COINCIDE", "PDF")),
    ("Explain the trial setting of the acute hypotension deep Q-learning study.",
     ("MIMIC-III", "synthetic", "GAN", "PDF")),
    ("How do label-guided diffusion methods make few-shot predictions?",
     ("QDM-LGGI", "QDM-LGNAI", "QDM-LGDI", "PDF")),
    ("How do the qubit counts of IBM Condor and Quantinuum Helios compare?",
     ("IBM Condor (1,121", "Quantinuum Helios (98)", "PDF p. 43")),
    ("How many qubits does IBM Condor have?", ("IBM Condor (1,121", "PDF p. 43")),
    ("How many qubits does Quantinuum Helios have?", ("Quantinuum Helios (98)", "PDF p. 43")),
])
def test_reader_gets_a_citable_passage_with_the_study_context(prompt, terms):
    service = _service()
    selected = service.claude_passages(prompt)
    assert 0 < len(selected) <= 4
    for citations, passage in selected:
        assert len(passage.text) <= 2400
        if all(term.casefold() in passage.text.casefold() for term in terms):
            assert citations and all(c.source_kind == "lesson" for c in citations)
            assert {c.span_id for c in citations} == set(passage.span_ids)
            assert all(service.retrieval_engine.store.span_registry.get(c.span_id).item_kind == "authored" for c in citations)
            break
    else:
        pytest.fail("selected passages omit the study context or its source")


def test_reported_percentages_must_be_supported_by_a_cited_passage():
    from app.gateway import claude_tutor as gateway
    from test_claude_tutor import answer_payload, final_message

    counts = gateway.EvidencePassage("S1", "span-a", "Course", "Experiment", "Of twelve runs, three completed.", authored_reading=True)
    rate = gateway.EvidencePassage("S2", "span-b", "Course", "Rate", "The completion rate was 25.0 percent.", authored_reading=True)
    message = final_message(answer_payload("S1", text="The study reports a 25% completion rate."))
    assert gateway.parse_final(message, [counts, rate]).decision == "abstain"
    cited = final_message(answer_payload("S2", text="The study reports a 25% completion rate."))
    assert gateway.parse_final(cited, [counts, rate]).decision == "answer"


def test_publication_name_requires_a_source_cue_and_anaphora_retains_a_single_study():
    from app.services.tutor_passages import lesson_index

    index = lesson_index(_service().retrieval_engine.store)
    readings = index.readings
    assert not readings.select("How do you assess whether a QC+AI claim is plausible?")
    assert "Moraglio" in readings.select("Who edited the proceedings of QC+AI 2025?")[0].text
    prior = "What does the graph shrinking paper in the 2026 proceedings investigate?"
    passages = readings.follow_up("Can you identify its authors?", [prior])
    assert passages and "Sharma" in passages[0].text
    assert not readings.follow_up("What is quantum routing and why is it necessary?", [prior])


def test_two_named_editions_each_supply_evidence_for_their_own_clause():
    service = _service()
    passages = service.claude_passages("Contrast the graph shrinking hardware in the 2026 proceedings versus the annealing platform in the Industry volume.")
    bodies = [passage.text for _, passage in passages]
    assert any("Osprey" in text and "PDF p. 43" in text for text in bodies)
    assert any("D-Wave" in text and "PDF p. 180" in text for text in bodies)
    shared = service.claude_passages("How is NISQ discussed in the 2025 preface versus in the Industry book?")
    assert any("variational" in p.text for _, p in shared)
    assert any("gate-based" in p.text for _, p in shared)
    chapters = service.claude_passages("What comes after the machine-learning chapter in the Industry 5.0 reading?")
    assert any("chapter 16" in p.text and "Chapter 17" in p.text and "PDF pp. 447 and 465" in p.text
               for _, p in chapters)
    assert all("NISQ" in p.text for _, p in shared)



def test_an_explicit_new_industry_generation_uses_its_own_source_without_previous_text():
    from app.services.tutor_passages import lesson_index

    index = lesson_index(_service().retrieval_engine.store)
    previous = ("Who wrote that study?", "Which study developed QGShap?")
    question = "Is there a follow-on chapter about Industry 5.0?"
    assert index.earlier_question(question, previous=previous) is None
    assert "Gharib" in index.select(question, previous=previous)[0].text

@pytest.mark.parametrize("question", [
    "Where do wild condors nest?",
    "Who was Helios in Greek mythology?",
    "When does IBM report its quarterly earnings?",
])
def test_common_names_without_the_processor_model_do_not_trigger_readings(question):
    from app.services.tutor_passages import lesson_index

    readings = lesson_index(_service().retrieval_engine.store).readings
    assert not readings.names_subject(question)
    assert readings.select(question) == []


def test_quotation_search_and_citable_grounded_readings_have_distinct_membership():
    from app.services.reading_passages import READING_PREFIX

    store = _service().retrieval_engine.store
    supplements = {s.span_id for s in store.span_registry.records if s.section_title.startswith(READING_PREFIX)}
    assert supplements and all(store.entry(span).source_kind == "lesson" for span in supplements)
    assert not supplements.intersection(e.span_id for e in store.chunks)
    assert any(e.source_kind == "lesson" for e in store.chunks)


def test_an_explicit_request_for_a_percentage_cannot_be_answered_by_a_qualitative_result():
    from app.gateway import claude_tutor as gateway
    from test_claude_tutor import answer_payload, final_message

    assert gateway._ASKS_PERCENTAGE.search("What percentage reduction did the paper report?")
    assert not gateway._ASKS_PERCENTAGE.search("What did the benchmark demonstrate?")
    assert not gateway._ASKS_PERCENTAGE.search("What is a percentage?")
    source = gateway.EvidencePassage("S1", "span-a", "Course", "Trial", "The second detector was faster.", authored_reading=True)
    output = final_message(answer_payload("S1", text="The second detector was faster."))
    assert gateway.parse_final(output, [source], asks_percentage=True).decision == "abstain"
    assert gateway.parse_final(output, [source]).decision == "answer"

def test_the_industry_qaoa_reading_cites_its_own_application():
    service = _service()
    selected = service.claude_passages("Which optimization problems does the Industry book discuss for QAOA?")
    _, first = selected[0]
    assert "QAOA" in first.text and "combinatorial" in first.text and "PDF p. 264" in first.text
    assert "chemistry" not in first.text



def test_reading_response_and_record_use_the_dispatched_prompt_and_rendered_answer():
    from app.gateway import claude_tutor as gateway
    from app.services.ledger import build_legacy_entry
    from test_claude_tutor import (
        AssistantChatRequest, FakeAnthropicClient, OPEN, SessionLocal, TutorOrchestrator, _user,
        answer_payload, final_message,
    )
    from app.core.config_package import get_config_package

    model = FakeAnthropicClient(final_message(answer_payload("S1", text="The two measurements were compared.")))
    service = _service(client=model)
    with SessionLocal() as db:
        result = TutorOrchestrator(service, OPEN).chat(
            db, _user(), AssistantChatRequest(message="Explain the two MME scores reported by the QUBISS study."))
    assert model.calls[0]["system"][0]["text"] == gateway.READING_SYSTEM_PROMPT
    assert all(x in result.answer for x in ("MME-C", "MME-P", "COINCIDE"))
    assert "[[" not in result.answer and result.citations
    delivery = result._followups.legacy
    entry = build_legacy_entry(delivery, settings=OPEN, package=get_config_package(OPEN), manifest_sha256=None)
    assert entry.provenance.evidential_prompt_hash == gateway.READING_PROMPT_SHA256 != gateway.PROMPT_SHA256



def test_lookup_renders_only_selected_authored_facts_in_citation_order():
    from app.gateway import claude_tutor as gateway
    from test_claude_tutor import answer_payload, final_message

    def passage(key, text):
        return gateway.EvidencePassage(key, key, "Course", "Course reading: Calibration",
                                      text + "\n\nSource: Instrument manual, p. 3.", authored_reading=True)

    evidence = [passage("S1", "Sensor A was compared with reference B on sensitivity and repeatability."),
                passage("S2", "The detector was assembled indoors.")]
    response = final_message(answer_payload("S1", text="The authors measured sensitivity and repeatability."))
    out = gateway.parse_final(response, evidence, reading_lookup=True)
    assert out.answer == "Course reading excerpt\n\nSensor A was compared with reference B on sensitivity and repeatability."
    assert out.cited_span_ids == ("S1",)
    assert gateway.parse_final(response, evidence).answer == "The authors measured sensitivity and repeatability."


def test_lookup_rejects_a_source_without_authored_provenance_or_a_complete_locator():
    from dataclasses import replace
    from app.gateway import claude_tutor as gateway
    from test_claude_tutor import answer_payload, final_message

    source = gateway.EvidencePassage("S1", "span", "Course", "Course reading: Detector",
                                     "The detector is optical.\n\nSource: Manual, p. 3.", authored_reading=True)
    reply = final_message(answer_payload("S1", text="The detector is optical."))
    for broken in (replace(source, authored_reading=False), replace(source, text="A truncated statement")):
        assert gateway.parse_final(reply, [broken], reading_lookup=True).decision == "abstain"


def test_explicit_register_changes_presentation_only_for_authored_readings():
    from app.gateway import claude_tutor as g
    from app.services.reading_passages import reading_register
    from test_claude_tutor import GROUNDED, answer_payload, final_message
    text = ("The experiment studies an unstructured search.\n\nFurther context\n"
            "The experiment used four detectors.\n\nSource: Laboratory manual, p. 9.")
    passage = g.EvidencePassage("S1", "manual-span", "Course", "Course reading: Synthetic experiment", text, authored_reading=True)
    question = "What kind of search does the experiment study?"
    messages, responses = [], []
    for role in ("beginner", "intermediate", "advanced"):
        full = f"{question} Explain for an {role} reader."
        subject, requested = reading_register(full)
        assert subject == question and requested == role
        request = g.build_request(full, [passage], GROUNDED)
        messages.append(request["messages"])
        result = g.parse_final(final_message(answer_payload("S1", text="The study concerns search.")), [passage],
                               reading_lookup=True, audience_request=(subject, requested))
        assert result.cited_span_ids == ("manual-span",) and "detectors" not in result.answer
        responses.append(result.answer)
    assert messages[0] == messages[1] == messages[2]
    assert "unsorted data" in responses[0] and "unstructured search" in responses[2]
    assert reading_register("Does the paper study advanced optimization?")[1] is None
    assert reading_register("Which textbook was written for a beginner?")[1] is None
    full = g.parse_final(final_message(answer_payload("S1", text="Four detectors.")), [passage],
                         reading_lookup=True, audience_request=("How many detectors were used?", "beginner"))
    assert "four detectors" in full.answer


def test_ordinary_lesson_keeps_equivalent_percentage_wording():
    from app.gateway import claude_tutor as gateway
    from test_claude_tutor import answer_payload, final_message

    note = gateway.EvidencePassage("S1", "regular", "Lesson", "Detector",
                                   "The detector efficiency is fifty percent.")
    message = final_message(answer_payload("S1", text="The detector efficiency is 50%."))
    assert gateway.parse_final(message, [note], asks_percentage=True).decision == "answer"


@pytest.mark.parametrize(("question", "draft", "expected"), [
    ("What percentage of QUBISS experiments failed to converge?",
     "The cited study describes the training set but does not report the convergence failure percentage.", "abstain"),
    ("What percentage of the QUBISS training dataset was selected?",
     "The study selected 20% of the available training pairs.", "answer"),
    ("What percentage of QUBISS experiments failed to converge?",
     "The authors selected 20% of the training data. No convergence failure rate was reported.", "abstain"),
    ("What percentage of the QUBISS training dataset was selected?",
     "The study selected 20% of the training data. No energy measurement was reported.", "answer"),
])
def test_reading_rate_must_be_answered_by_the_draft_and_its_citation(question, draft, expected):
    from unittest.mock import patch
    from fastapi.testclient import TestClient
    from app.api.routes import assistant as route
    from app.main import app
    from test_claude_tutor import FakeAnthropicClient, OPEN, TutorOrchestrator, _user, answer_payload, final_message

    service = _service()
    index = next(i for i, (_, passage) in enumerate(service.claude_passages(question), 1)
                 if "COINCIDE" in passage.text and "20%" in passage.text)
    fake = FakeAnthropicClient(final_message(answer_payload(f"S{index}", text=draft)))
    tutor = TutorOrchestrator(_service(client=fake), OPEN)
    user = _user()
    with patch.dict(app.dependency_overrides, {route.get_current_user: lambda: user}), \
         patch.object(route, "get_tutor_orchestrator", return_value=tutor), TestClient(app) as http:
        response = http.post("/assistant/chat", json={"message": question})
    assert response.status_code == 200 and len(fake.calls) == 1
    body = response.json()
    assert body["decision"] == expected
    assert bool(body["citations"]) == (expected == "answer")
    assert ("20%" in body["answer"]) == (expected == "answer")


def test_lookup_cannot_substitute_another_percentage_after_register_rendering():
    from app.gateway import claude_tutor as gateway
    from test_claude_tutor import answer_payload, final_message

    source = gateway.EvidencePassage(
        "S1", "public", "Course", "Course reading: Detector",
        "Ten trials formed a 10% sample.\n\nFurther context\nThe detector efficiency was 50%.\n\nSource: Manual, p. 2.",
        authored_reading=True,
    )
    message = final_message(answer_payload("S1", text="The measurement was 50%."))
    outcome = gateway.parse_final(message, [source], asks_percentage=True, reading_lookup=True,
                                  audience_request=("What percentage was reported?", "beginner"))
    assert outcome.decision == "abstain"



def test_the_reading_prompt_digest_is_the_one_the_reader_registered():
    """Reader-first: the digest a reading answer is stamped with is the one the R0 reader (and so the rollback target)
    verifies. A change to the reading prompt or the output schema fails here until the reader registers the new digest
    in its own release first."""
    from app.gateway import claude_tutor
    from app.services import ledger

    assert claude_tutor.READING_PROMPT_SHA256 == ledger.REGISTERED_READING_PROMPT_SHA256 != claude_tutor.PROMPT_SHA256


def test_course_reading_preserves_metrics_methods_and_comparison_direction():
    readings = _service().claude_passages("Compare the E5-V QUBISS result to COINCIDE on MME cognition and perception.")
    result = next(p for _, p in readings if "experimental results" in p.section_title)
    assert "349" in result.text and "286" in result.text and "1,336" in result.text and "1,504" in result.text
    assert "higher on cognition (349 versus 286)" in result.text
    assert "lower on perception (1,336 versus 1,504)" in result.text
    assert "higher" in result.text and "lower" in result.text and "Table 1" in result.text
    # The locator names Table 1's pages ("2026" in the title also contains "20", so the page range itself is checked).
    assert "19–20" in result.section_title and "E5-V" in result.text


def test_solver_role_venue_and_hardware_comparison_are_citable():
    service = _service()
    method = service.claude_passages("How does the Singapore workshop distinguish the ALM controller from its solver?")
    assert any(all(x in p.text for x in ("Singapore", "augmented Lagrangian method", "classical loop",
                                         "simulated VQE", "future work")) for _, p in method)
    devices = service.claude_passages("Compare the processors in the graph-shrinking paper.")
    assert any(all(x in p.text for x in ("Condor (1,121", "Helios (98)", "more qubits than Helios", "PDF p. 43"))
               for _, p in devices)
