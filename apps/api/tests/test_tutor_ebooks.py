"""Offline regression checks for the owner-approved ebook channel."""
import hashlib
import json
from dataclasses import replace
from types import SimpleNamespace
from copy import deepcopy
from pydantic import ValidationError

import pytest

from app.core.config_package import canonical_sha256, get_config_package, parse_config_package
from app.services import tutor_ebooks as ebooks
from app.services.ledger import build_legacy_entry, record_legacy_delivery, verify_response_ledger
from app.services.tutor_pipeline.contracts import ENTRY_SCHEMAS, LedgerEntryV5
from test_claude_tutor import (
    AssistantChatRequest, FakeAnthropicClient, GROUNDED, OPEN, SessionLocal, TutorOrchestrator,
    _sent_passages, _service, _user, answer_payload, final_message,
)


@pytest.fixture
def review_package(monkeypatch):
    """Exercise the v11 registration without changing the shipped package or its history."""
    from app.services import ledger, teaching_assistant, tutor_orchestrator
    from app.services.tutor_pipeline.package_check import check_tutor_pipeline_package

    shipped = get_config_package(OPEN)
    payload = deepcopy(shipped.raw)
    payload.update(schema_version=11, package_version="11.0.0")
    tutor = payload["tutor_pipeline"]
    tutor["ledger"]["entry_schemas"] = list(dict.fromkeys([*tutor["ledger"]["entry_schemas"], "ledger-entry-v5"]))
    tutor["schemas"]["LedgerEntryV5"] = {
        "version": "ledger-entry-v5", "path": "schemas/ledger-entry.v5.schema.json",
        "sha256": canonical_sha256(LedgerEntryV5.model_json_schema(mode="validation")),
    }
    package = parse_config_package(payload, path=shipped.path, sha256=canonical_sha256(payload), hash_verified=False)
    assert check_tutor_pipeline_package(package, structural=True) == []
    for module in (ledger, teaching_assistant, tutor_orchestrator):
        monkeypatch.setattr(module, "get_config_package", lambda settings: package)
    return package


@pytest.fixture
def collection(tmp_path, monkeypatch, review_package):
    books = []
    for original in ebooks.BOOKS:
        text = f"Energy landscapes have valleys. The calibration analysis compares plateaus and valleys in {original.identity}."
        pages = [text, *["Independent instrumentation notes for detector readouts."] * 5]
        data = "".join(json.dumps({"book_id": original.identity, "page": n, "n_pages": len(pages), "text": body})
                       + "\n" for n, body in enumerate(pages, 1)).encode()
        book = replace(original, digest=hashlib.sha256(data).hexdigest(), pages=len(pages),
                       cleared_pages=(ebooks.ClearedPages(1, 1, "synthetic grant", "synthetic privacy review"),))
        (tmp_path / book.name).write_bytes(data)
        books.append(book)
    monkeypatch.setattr(ebooks, "BOOKS", tuple(books))
    ebooks.load_index.cache_clear()
    yield tmp_path
    ebooks.load_index.cache_clear()


@pytest.mark.parametrize("cue,identity", [("2025 workshop", "qcai_2025"), ("2026 workshop", "qcai_2026"),
                                        ("Industry volume", "qcai_use_cases")])
def test_approved_book_reaches_gateway_and_ledger_with_page_citation(collection, review_package, cue, identity):
    fake = FakeAnthropicClient(final_message(answer_payload("S1", text="The comparison considers valleys and plateaus.")))
    service = _service(client=fake, claude=GROUNDED.model_copy(update={"ebook_directory": str(collection)}))
    with SessionLocal() as db:
        reply = TutorOrchestrator(service, OPEN).chat(
            db, _user(), AssistantChatRequest(message=f"What does the {cue} say about energy landscapes and valleys?"))
        db.commit()
    assert reply.provider == "anthropic" and len(fake.calls) == 1
    sent = _sent_passages(fake.calls[0])
    assert 1 <= len(sent) <= 4 and max(map(len, sent)) <= 2400
    assert identity in sent[0]
    assert not any(b.identity in sent[0] for b in ebooks.BOOKS if b.identity != identity)
    citation, = reply.citations
    assert citation.source_kind == "approved_ebook" and citation.section_title == "PDF page 1"
    assert citation.content_hash == hashlib.sha256(sent[0].encode()).hexdigest()
    delivery = reply._followups.legacy
    entry = build_legacy_entry(delivery, settings=OPEN, package=review_package, manifest_sha256=None)
    stored = entry.model_dump_json()
    assert ENTRY_SCHEMAS[entry.entry_schema].model_validate_json(stored) == entry
    assert entry.entry_schema == "ledger-entry-v5"
    assert entry.claims == entry.span_ids == () and entry.claim_set_hash is None
    assert entry.counts.proposed_claims == entry.counts.bound_claims == 0 and not entry.counts.dropped
    assert entry.cited_span_ids == tuple(c.span_id for c in reply.citations)
    assert set(entry.cited_span_ids) <= {e.span_id for e in entry.retrieval.evidence}
    assert len(entry.retrieval.evidence) > len(entry.cited_span_ids)
    for change in ({"cited_span_ids": []}, {"cited_span_ids": ["span-" + "f" * 64]},
                   {"cited_span_ids": [citation.span_id] * 2}, {"decision": "abstain"},
                   {"counts": {**entry.counts.model_dump(), "bound_claims": 1, "proposed_claims": 1}}):
        with pytest.raises(ValidationError):
            LedgerEntryV5.model_validate({**entry.model_dump(), **change})
    assert any(e.span_id == citation.span_id and e.license_class == "licensed_tutor" for e in entry.retrieval.evidence)
    assert sent[0] not in stored and sent[0] not in citation.excerpt
    assert record_legacy_delivery(delivery, settings=OPEN) is not None
    with SessionLocal() as db:
        assert not verify_response_ledger(db).problems


def test_unapproved_files_and_changed_book_are_excluded(collection):
    book = ebooks.BOOKS[0]
    original = (collection / book.name).read_bytes()
    (collection / "unapproved.jsonl").write_bytes(original)
    (collection / book.name).write_bytes(original + b" ")
    index = ebooks.load_index(str(collection))
    assert {p.book.identity for p in index.by_id.values()} == {b.identity for b in ebooks.BOOKS[1:]}
    assert index.select("What does the 2025 paper say about energy landscapes?", 4) == []
    assert index.select("Tell me a joke about finance", 4) == []
    assert index.select("What are energy landscapes?", 4) == []
    assert index.select("How can I fold a paper model of valleys and plateaus?", 4) == []
    assert index.select("What does the Industry volume say about valleys?", 0) == []


def test_ebook_directory_is_optional_and_off_mode_skips_books(collection):
    from app.core.claude_tutor_settings import ClaudeTutorSettings
    client = FakeAnthropicClient()
    assert _service(client=client).ebook_index() is None
    off = _service(client=client, claude=ClaudeTutorSettings(mode="off", ebook_directory=str(collection)))
    assert off.ebook_index() is None
    off.chat("What does the Industry volume say about valleys?", principal="reviewer")
    assert not client.calls


@pytest.mark.parametrize("folder", [None, "", "   "])
def test_grounded_dispatch_without_folder_sends_only_authored_lessons(collection, monkeypatch, folder):
    from app.core.claude_tutor_settings import ClaudeTutorSettings
    from app.services import teaching_assistant
    from app.services.tutor_passages import lesson_index

    # Prove this even after a different configuration warmed the ebook index.
    assert ebooks.load_index(str(collection)).by_id
    monkeypatch.delenv("TUTOR_CLAUDE_EBOOK_DIRECTORY", raising=False)
    if folder is not None:
        monkeypatch.setenv("TUTOR_CLAUDE_EBOOK_DIRECTORY", folder)

    def unexpected_read(*args):
        pytest.fail("ebook index was accessed with no folder configured")

    monkeypatch.setattr(teaching_assistant, "load_index", unexpected_read)
    client = FakeAnthropicClient(final_message(answer_payload("S1")))
    service = _service(client=client, claude=ClaudeTutorSettings(mode="grounded"))
    response = service.chat("What is a barren plateau?", principal="test-learner")
    assert response.provider == "anthropic" and len(client.calls) == 1
    passages = _sent_passages(client.calls[0])
    bodies = {lesson.text for lesson in lesson_index(service.retrieval_engine.store).lessons}
    assert passages and all(text in bodies for text in passages)
    payload = json.dumps(client.calls[0]["messages"])
    assert all(book.title not in payload and book.identity not in payload for book in ebooks.BOOKS)


@pytest.mark.parametrize("disabled", [0, 1, 2])
def test_per_book_setting_excludes_only_that_book_before_read_and_dispatch(collection, monkeypatch, disabled):
    from pathlib import Path
    from app.core.claude_tutor_settings import ClaudeTutorSettings

    book = ebooks.BOOKS[disabled]
    assert {p.book.identity for p in ebooks.load_index(str(collection)).by_id.values()} == {b.identity for b in ebooks.BOOKS}
    read_bytes = Path.read_bytes

    def read_enabled(path):
        assert path != collection / book.name, "disabled book was opened"
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", read_enabled)
    monkeypatch.setenv("TUTOR_CLAUDE_DISABLED_EBOOKS", json.dumps([book.identity]))
    config = ClaudeTutorSettings(mode="grounded", ebook_directory=str(collection))
    client = FakeAnthropicClient(*[final_message(answer_payload("S1")) for _ in ebooks.BOOKS])
    service = _service(client=client, claude=config)
    active = {part.book.identity for part in service.ebook_index().by_id.values()}
    assert active == {b.identity for b in ebooks.BOOKS if b != book}
    for n, requested in enumerate(ebooks.BOOKS):
        before = len(client.calls)
        cue = ("2025 workshop", "2026 workshop", "Industry volume")[n]
        service.chat(f"What does the {cue} say about energy landscapes and valleys?", principal=f"test-{n}")
        if requested != book:
            assert len(client.calls) == before + 1
            assert requested.identity in _sent_passages(client.calls[-1])[0]
    assert all(book.title not in json.dumps(call["messages"]) and book.identity not in json.dumps(call["messages"])
               for call in client.calls)


def test_unknown_disabled_book_id_is_refused(monkeypatch):
    from app.core.claude_tutor_settings import ClaudeTutorSettings
    monkeypatch.setenv("TUTOR_CLAUDE_DISABLED_EBOOKS", '["unknown"]')
    with pytest.raises(ValidationError, match="approved_tutor_ebooks"):
        ClaudeTutorSettings()


@pytest.mark.parametrize("schemas,enabled", [(["ledger-entry-v1"], False),
                                           (["ledger-entry-v1", "ledger-entry-v5"], True)])
def test_ebooks_require_the_production_package_pin(collection, monkeypatch, schemas, enabled):
    from test_claude_tutor import _governed_service
    from app.services import teaching_assistant

    package = SimpleNamespace(schema_version=11, tutor_pipeline=SimpleNamespace(
        schemas={"LedgerEntryV5": True} if "ledger-entry-v5" in schemas else {}))
    monkeypatch.setattr(teaching_assistant, "get_config_package", lambda settings: package)
    service = _governed_service(FakeAnthropicClient())
    service.claude_settings = GROUNDED.model_copy(update={"ebook_directory": str(collection)})
    assert (service.ebook_index() is not None) == enabled


def test_industry_lesson_teaches_the_conflict_even_without_an_ebook_mount():
    service = _service(client=FakeAnthropicClient())
    question = "Explain the Industry book's accounts of Grover search complexity."
    lesson_text = service.retrieval_engine.store.lessons["industry-use-cases"].key_notes
    note, = [text for text in lesson_text if "Grover" in text]
    assert all(term in note for term in ("fourfold", "quadratic", "PDF p. 49", "88–89"))
    selected = service.claude_passages(question)
    assert any(note in p.text for _, p in selected)


def test_contact_details_are_excluded_from_paper_passages():
    assert not list(ebooks._excerpts(ebooks.BOOKS[0], 1, "Contact the author at person@example.test."))
    text = "A sufficiently long selection of synthetic scholarly text. " * 80
    for excerpt in ebooks._excerpts(ebooks.BOOKS[0], 2, text):
        assert excerpt.text == text[excerpt.start:excerpt.start + len(excerpt.text)]
        assert len(excerpt.text) <= 2400
        assert excerpt.digest == hashlib.sha256(excerpt.text.encode()).hexdigest()


def test_only_licence_and_privacy_cleared_pages_are_eligible(collection, monkeypatch):
    first, second, third = ebooks.BOOKS
    monkeypatch.setattr(ebooks, "BOOKS", (
        first, replace(second, cleared_pages=()), replace(third, cleared_pages=(ebooks.ClearedPages(1, 6, "", "review"),)),
    ))
    index = ebooks.load_index(str(collection))
    assert {(e.book.identity, e.page) for e in index.by_id.values()} == {(first.identity, 1)}
    assert not ebooks.ClearedPages(1, 1, "grant", "").covers(1, 6)


@pytest.mark.parametrize("change", [
    {"text": "x" * 2401}, {"text": "Reply to person@example.test."},
    {"section_title": "Contact +1 (202) 555-0199"}, {"source_title": "person＠example.test"},
])
def test_gateway_rechecks_passage_bounds_and_identifiers_before_spending(change):
    from test_claude_tutor import MemoryBudget, MemoryTurns, PASSAGES, call
    fake, budget, turns = FakeAnthropicClient(), MemoryBudget(), MemoryTurns()
    assert call(fake, passages=[replace(PASSAGES[0], **change)], budget=budget, turns=turns) is None
    assert not fake.calls and not budget.reserved and not turns.counts


def test_identifier_split_across_chunks_never_leaks_a_fragment():
    raw = "A" * 1028 + " contact person@example.test " + "B" * 1200
    assert list(ebooks._excerpts(ebooks.BOOKS[0], 1, raw)) == []


def test_author_contact_block_is_omitted_and_clean_body_keeps_its_offsets():
    raw = "A test paper\nFirst Author\ncontact@example.test\n\nAbstract. Results on energy landscapes."
    part, = ebooks._excerpts(ebooks.BOOKS[0], 1, raw)
    assert part.text.strip() == "Results on energy landscapes."
    assert raw[part.start:part.start + len(part.text)] == part.text


def test_hardware_overview_attributes_all_four_platform_sizes():
    notes = _service(client=FakeAnthropicClient()).retrieval_engine.store.lessons["nisq-reality-overview"].key_notes
    fact, = [note for note in notes if "Osprey" in note]
    for value in ("433", "Condor (1,121)", "Fujitsu–RIKEN (256)", "Helios (98)", "PDF p. 43"):
        assert value in fact


def test_qubit_count_in_compact_paper_notation_is_searchable():
    book = ebooks.BOOKS[1]
    text = "The example processor (73 q) illustrates a hardware capacity limit."
    part, = ebooks._excerpts(book, 1, text)
    index = ebooks.EbookIndex([part])
    assert index.select("What qubit count does the 2026 paper give?", 3) == [part]


def test_excerpt_keeps_a_short_measurement_list_together_at_the_soft_limit():
    before = "Context. " * 112
    sentence = "The hardware examples have 43, 52, 61 and 73 qubits respectively."
    raw = before + sentence + " More context. " * 120
    excerpts = list(ebooks._excerpts(ebooks.BOOKS[0], 2, raw))
    assert any(sentence in part.text for part in excerpts)
    assert all(len(part.text) <= 2400 for part in excerpts)


def test_source_scope_survives_a_contextual_followup_but_not_a_topic_change(collection):
    index = ebooks.load_index(str(collection))
    history = ("What does the 2025 workshop say about energy landscapes?",)
    followup = "Previous question: And the experiments?\nFollow-up question: What did they find about valleys?"
    result = index.select(followup, 3, prior_questions=history)
    assert result and {part.book.identity for part in result} == {"qcai_2025"}
    changed = "Previous question: And the experiments?\nFollow-up question: Bake a chocolate cake"
    assert index.select(changed, 3, prior_questions=history) == []


def test_cross_volume_comparison_has_evidence_from_both_named_volumes(collection):
    selected = ebooks.load_index(str(collection)).select(
        "Compare energy landscapes in the 2025 and 2026 proceedings.", 2)
    assert {part.book.identity for part in selected} == {"qcai_2025", "qcai_2026"}


def test_explicit_pdf_page_uses_only_the_named_eligible_page(collection):
    index = ebooks.load_index(str(collection))
    hit, = index.select("What is on PDF page 1 of the 2026 workshop?", 3)
    assert (hit.book.identity, hit.page) == ("qcai_2026", 1)
    assert index.select("What does PDF page 2 of the 2026 workshop say about valleys?", 3) == []


def test_only_trusted_source_identifiers_survive_the_source_filter():
    from app.gateway.claude_tutor import redact_identifiers, source_text_is_safe

    isbn = "9781234567897"
    assert source_text_is_safe("ISBN " + isbn, publication_ids=(isbn,))
    assert redact_identifiers(isbn) != isbn
    assert not source_text_is_safe("ISBN " + isbn + " contact a@example.test", publication_ids=(isbn,))
    assert not source_text_is_safe("ISBN " + isbn + "-234567", publication_ids=(isbn,))


def test_requested_explanation_level_keeps_evidence_constant(collection):
    service = _service(client=FakeAnthropicClient(), claude=GROUNDED.model_copy(update={"ebook_directory": str(collection)}))
    query = "What does the 2025 workshop say about energy landscapes?"
    expected = [p.cited_spans for _, p in service.claude_passages(query)]
    assert expected
    for level in ("a beginner", "an intermediate reader", "an advanced reader"):
        assert [p.cited_spans for _, p in service.claude_passages(f"{query} Explain for {level}.")] == expected


def test_mixed_page_restores_a_known_public_isbn_without_contact_data():
    book = ebooks.BOOKS[0]
    raw = f"Contact person@example.test\nISBN {book.publication_ids[0]}\n"
    part, = ebooks._excerpts(book, 1, raw)
    assert part.text.strip() == f"ISBN {book.publication_ids[0]}"
    assert raw[part.start:part.start + len(part.text)] == part.text


def test_authored_note_can_select_two_conflicting_primary_pages():
    book = ebooks.BOOKS[1]
    bodies = ["Spectral calibration tolerates a shift of two units.",
              "Spectral calibration tolerates a shift of five units.",
              "Spectral calibration and spectral calibration benchmarks."]
    bodies += ["Orthogonal transformations preserve inner products."] * 25
    entries = [part for page, body in enumerate(bodies, 1) for part in ebooks._excerpts(book, page, body)]
    lesson = SimpleNamespace(text="Key note: The 2026 workshop gives different spectral calibration limits "
                                  "(PDF p. 2 and 1).")
    selected = ebooks.EbookIndex(entries).select("What does the 2026 paper say about spectral calibration?",
                                                limit=2, lessons=(lesson,))
    assert [part.page for part in selected] == [2, 1]
    index = ebooks.EbookIndex(entries)
    q = "What does the 2026 paper say about spectral calibration?"
    match = index.comparison_note(q, (lesson,), (selected[0].span_id,))
    assert match == (selected[0].span_id, lesson.text.removeprefix("Key note: "))
    assert index.comparison_note(q, (lesson,), (entries[-1].span_id,)) is None


def test_delivered_course_note_survives_thread_read(collection, monkeypatch):
    client = FakeAnthropicClient(final_message(answer_payload("S1")))
    service = _service(client=client, claude=GROUNDED.model_copy(update={"ebook_directory": str(collection)}))
    note = "Two measurements use different units; consult the cited pages."
    monkeypatch.setattr(service.ebook_index(), "comparison_note", lambda q, lessons, ids: (ids[0], note))
    user = _user()
    with SessionLocal() as db:
        tutor = TutorOrchestrator(service, OPEN)
        reply = tutor.chat(db, user, AssistantChatRequest(message="What does the Industry volume say about energy landscapes?"))
        db.commit()
        assert reply.provider == "anthropic" and reply.citations[0].course_note == note
        messages = tutor.read_thread(db, user, reply.thread_id).messages
        assert messages[-1].course_note == note and messages[-1].generated_by == "anthropic"
        assert "course_note" not in messages[0].model_dump()
        assert note not in reply.answer

def test_v11_authored_only_answer_records_citations_without_claims(review_package):
    client = FakeAnthropicClient(final_message(answer_payload("S1")))
    service = _service(client=client)
    with SessionLocal() as db:
        reply = TutorOrchestrator(service, OPEN).chat(db, _user(), AssistantChatRequest(message="What is a barren plateau?"))
        db.commit()
    assert reply.provider == "anthropic" and reply._followups.legacy.claims == ()
    entry = build_legacy_entry(reply._followups.legacy, settings=OPEN, package=review_package, manifest_sha256=None)
    assert entry.entry_schema == "ledger-entry-v5" and entry.claims == entry.span_ids == ()
    assert entry.counts.bound_claims == entry.counts.proposed_claims == 0
    assert entry.cited_span_ids == tuple(c.span_id for c in reply.citations)
    assert all(s.kind == "authored" for s in entry.retrieval.evidence)
    assert record_legacy_delivery(reply._followups.legacy, settings=OPEN) is not None
    with SessionLocal() as db:
        assert not verify_response_ledger(db).problems


@pytest.mark.parametrize("omit", ["schema", "registration", "version"])
def test_v11_refuses_incomplete_claude_ledger_registration(review_package, omit):
    from app.core.config_package import ConfigPackageError

    payload = deepcopy(review_package.raw)
    if omit == "schema":
        del payload["tutor_pipeline"]["schemas"]["LedgerEntryV5"]
    elif omit == "registration":
        payload["tutor_pipeline"]["ledger"]["entry_schemas"].remove("ledger-entry-v5")
    else:
        payload["tutor_pipeline"]["schemas"]["LedgerEntryV5"]["version"] = "ledger-entry-v1"
    with pytest.raises(ConfigPackageError):
        parse_config_package(payload, path=review_package.path, sha256=canonical_sha256(payload), hash_verified=False)
