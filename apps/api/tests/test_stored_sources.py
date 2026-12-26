"""The displayed number belongs to the saved citation, even after a change of approval."""

from dataclasses import replace
from datetime import timedelta
import logging
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import event

from app.core.config import SOURCE_DOCUMENT_NAMES, get_settings
from app.core.structured_logging import FIELDS
from app.core.corpus_governance import CorpusRegistry, get_corpus_registry
from app.core.db import SessionLocal, engine
from app.db_models import QAInteraction, TutorMessage, TutorThread, TutorTurn
from app.main import app
from app.schemas import QAHistoryItem, TutorMessageRead
from app.services.answer_history import CONTAINMENT_STARTED_AT
from app.services.provenance import UNRESOLVED_LABEL, native_citation, stored_sources
from app.services.span_store import persist_spans
from app.services.store import get_course_store, get_span_resolver
from app.services.tutor_orchestrator import MESSAGE_TICK, THREAD_MESSAGES
from test_claude_tutor import OPEN, QUESTION, _service
from test_provider_attempts import grounded_api, submission_key  # noqa: F401

client = TestClient(app)
LEGACY = dict(chunk_id="prior", source_title="Earlier edition", section_title="Section",
              source_kind="document", excerpt="Synthetic excerpt.")
NOW = CONTAINMENT_STARTED_AT + timedelta(days=1)


def _headers():
    return {"x-demo-user": f"stored-{uuid4().hex}", "x-demo-role": "learner"}


def _citation():
    store = get_course_store()
    hit = next(hit for hit in store.search("Why does routing depth matter?", top_k=8) if hit.source_kind == "document")
    return native_citation(hit, corpus_version=store.corpus_version, settings=get_settings()).model_dump()


def _save(values, *, repeats=1, decision="answer", stamp=NOW, gap=MESSAGE_TICK, foreign=False, copies=1):
    headers = _headers()
    owner = headers["x-demo-user"]
    thread = f"thread-{uuid4()}"
    with SessionLocal.begin() as db:
        db.add(TutorThread(id=thread, user_id=owner, title="Example"))
        db.flush()
        db.add(QAInteraction(user_id=owner, question="Question", answer="Answer", citations=values, created_at=stamp))
        for i in range(repeats):
            when = stamp + timedelta(seconds=i)
            # Older replies and turns share a stamp. Keep the question distinctly earlier in that fixture.
            question_time = when if gap else when - MESSAGE_TICK
            for role, at in (("user", question_time), ("assistant", when + gap)):
                db.add(TutorMessage(id=str(uuid4()), thread_id=thread, role=role, content=role, created_at=at))
            for _ in range(copies):
                db.add(TutorTurn(id=str(uuid4()), thread_id=thread, user_id="unrelated" if foreign else owner,
                                 resolved_query="Question", retrieval_mode="test", provider="local", model="test",
                                 decision=decision, decision_reason="test", citations=values, corpus_version="test",
                                 policy_version="test", created_at=when))
    return f"/assistant/threads/{thread}", headers


def _read(saved):
    url, headers = saved
    thread = client.get(url, headers=headers)
    history = client.get("/qa/history", headers=headers)
    assert thread.status_code == history.status_code == 200
    question, reply = thread.json()["messages"]
    assert "sources" not in question
    return reply, history.json()[0]


def test_both_histories_preserve_positions_and_the_old_citations_projection(monkeypatch):
    native = dict(_citation(), near_floor=True)
    hidden = dict(LEGACY, source_filename="removed.pdf", source_title="Hidden title", chunk_id="hidden-id")
    saved = _save([hidden, native, LEGACY, native])
    monkeypatch.setattr(CorpusRegistry, "is_withdrawn", lambda self, name: name == "removed.pdf")
    reply, item = _read(saved)
    assert reply["sources"] == item["sources"]
    first, second, third, fourth = reply["sources"]
    assert first == {"number": 1, "state": "withheld"}
    assert [(s["number"], s["state"]) for s in (second, third, fourth)] == [(2, "shown"), (3, "unresolved"), (4, "shown")]
    assert [s["citation"]["chunk_id"] for s in (second, third, fourth)] == [native["chunk_id"], "prior", native["chunk_id"]]
    assert second["citation"]["resolution"] == "resolved"
    assert third["citation"]["resolution"] == "legacy_unresolved"
    assert third["citation"]["label"] == UNRESOLVED_LABEL and third["citation"]["provisional"] is True
    assert [c["chunk_id"] for c in item["citations"]] == [native["chunk_id"], "prior", native["chunk_id"]]
    assert item["citations"][0]["near_floor"] is True
    assert "near_floor" not in str(reply["sources"])
    for private in ("removed.pdf", "Hidden title", "hidden-id"):
        assert private not in str((reply, item))


@pytest.mark.parametrize("rule", ["is_public_asset", "is_bound", "is_private_item", "is_withdrawn"])
def test_approval_is_rechecked_even_when_the_span_was_cached(monkeypatch, rule):
    native = _citation()
    saved = _save([native])
    assert all(row["sources"][0]["state"] == "shown" for row in _read(saved))
    monkeypatch.setattr(CorpusRegistry, rule, lambda self, value: rule in {"is_private_item", "is_withdrawn"})
    for row in _read(saved):
        assert row["sources"] == [{"number": 1, "state": "withheld"}]
        assert not row.get("citations") and native["source_title"] not in str(row)


def test_a_forged_asset_identity_cannot_borrow_another_files_approval():
    native = _citation()
    bad = [dict(native, source_filename="other.pdf"), dict(native, source_filename=None),
           dict(native, item_id="other-id"), dict(native, item_id=None),
           dict(native, source_filename=None, source_kind="lesson")]
    for row in _read(_save(bad)):
        assert row["sources"] == [{"number": i, "state": "withheld"} for i in range(1, len(bad) + 1)]
        assert not row.get("citations")


def test_unverifiable_v2_uses_the_existing_unresolved_label():
    wrong = dict(_citation(), content_hash="0" * 64)
    for row in _read(_save([wrong])):
        source, = row["sources"]
        assert (source["state"], source["number"]) == ("unresolved", 1)
        citation = source["citation"]
        assert citation["label"] == UNRESOLVED_LABEL and citation["provisional"]
        assert citation["unresolved_reason"] == "not_resolvable_on_read"


def test_damaged_entries_are_placeholders_without_losing_the_rest():
    native = _citation()
    bad = [17, "string", [], None, {"title": "bad"}, dict(native, span_id=[]),
           dict(native, excerpt="\ud800"), dict(native, source_title="\ud800")]
    bad.extend(dict(native, citation_schema=schema) for schema in (-1, 3, True, "2", 2.0, None))
    for row in _read(_save([*bad, native])):
        assert row["sources"][:-1] == [{"number": i, "state": "withheld"} for i in range(1, len(bad) + 1)]
        assert row["sources"][-1]["number"] == len(bad) + 1
        assert row["sources"][-1]["state"] == "shown"


@pytest.mark.parametrize("values", [None, 12, {}, "text", []])
def test_missing_or_non_array_citations_omit_the_new_key(values):
    reply, item = _read(_save(values))
    assert "sources" not in reply and "sources" not in item and item["citations"] == []


@pytest.mark.parametrize("overrides", [
    {"decision": "abstain"}, {"decision": "refuse"}, {"decision": "fallback"},
    {"copies": 0}, {"copies": 2}, {"foreign": True}, {"gap": MESSAGE_TICK * 3},
])
def test_only_an_unambiguous_delivered_turn_supplies_sources(overrides):
    reply, item = _read(_save([LEGACY], **overrides))
    assert "sources" not in reply
    # QAInteraction has no stored decision. Its own list is the only evidence here.
    assert item["sources"][0]["state"] == "unresolved"


def test_earlier_same_clock_turn_and_withdrawn_reply():
    reply, _ = _read(_save([LEGACY], gap=timedelta(0)))
    assert reply["sources"][0]["number"] == 1
    for row in _read(_save([LEGACY], stamp=CONTAINMENT_STARTED_AT - timedelta(days=1))):
        assert row["withdrawn"] and "sources" not in row and not row.get("citations")


def test_foreign_read_matches_missing_thread():
    url, headers = _save([LEGACY])
    stranger = _headers()
    assert client.get(url, headers=headers).status_code == 200
    missing = client.get(f"/assistant/threads/thread-{uuid4()}", headers=stranger)
    foreign = client.get(url, headers=stranger)
    assert missing.status_code == foreign.status_code == 404
    assert missing.json() == foreign.json() == {"detail": "Tutor thread not found."}
    assert client.get("/qa/history", headers=stranger).json() == []


def test_thread_keeps_the_latest_pairs_and_the_last_answers_conflict_and_sources(monkeypatch):
    from sqlalchemy import select
    from app.services import tutor_orchestrator
    from test_v1_legacy_guard import _conflicting

    contained, package = _conflicting()
    monkeypatch.setattr(tutor_orchestrator, "get_config_package", lambda _: package)
    for size in (1, 50, 60, 120):
        url, headers = _save([], repeats=size)
        thread = url.rsplit("/", 1)[-1]
        with SessionLocal.begin() as db:
            rows = db.scalars(select(TutorMessage).where(TutorMessage.thread_id == thread)
                              .order_by(TutorMessage.created_at)).all()
            for i, row in enumerate(rows):
                row.content = f"{row.role} {i // 2}"
            last = db.scalar(select(TutorTurn).where(TutorTurn.thread_id == thread)
                             .order_by(TutorTurn.created_at.desc()).limit(1))
            last.citations = [c.model_dump() for c in contained.citations]

        response = client.get(url, headers=headers)
        assert response.status_code == 200
        messages = response.json()["messages"]
        assert [m["content"] for m in messages] == [
            f"{role} {i}" for i in range(max(0, size - 50), size) for role in ("user", "assistant")
        ]
        assert [s["state"] for s in messages[-1]["sources"]] == ["shown", "shown"]
        assert [label["passages"] for label in messages[-1]["conflicts"]] == [[1, 2]]
        assert all(not m.get("sources") and not m.get("conflicts") for m in messages[:-1])


@pytest.mark.parametrize("gap", [MESSAGE_TICK, timedelta(0)])
def test_thread_cutoff_keeps_the_larger_message_id_but_never_links_a_tied_turn(gap):
    # A sparse history puts two tied turns at ranks 100 and 101. The message IDs break
    # the display tie, but neither turn may supply that message's sources or AI label.
    headers = _headers()
    thread = f"thread-{uuid4()}"
    prefix = uuid4().hex
    native = _citation()
    with SessionLocal.begin() as db:
        db.add(TutorThread(id=thread, user_id=headers["x-demo-user"], title="Ties"))
        db.flush()
        for i in range(101):
            stamp = NOW + timedelta(seconds=max(i, 1))
            db.add(TutorMessage(id=f"{prefix}-m{i:03}", thread_id=thread, role="assistant",
                                content=f"reply {i}", created_at=stamp + gap))
            db.add(TutorTurn(id=f"{prefix}-t{i:03}", thread_id=thread, user_id=headers["x-demo-user"],
                             resolved_query="Question", retrieval_mode="test", provider="anthropic", model="test",
                             decision="answer", decision_reason="test", citations=[native], corpus_version="test",
                             policy_version="test", created_at=stamp))
    response = client.get(f"/assistant/threads/{thread}", headers=headers)
    assert response.status_code == 200
    messages = response.json()["messages"]
    assert [m["content"] for m in messages] == [f"reply {i}" for i in range(1, 101)]
    assert not messages[0].get("generated_by") and not messages[0].get("sources")
    assert all(m["generated_by"] == "anthropic" and m["sources"][0]["state"] == "shown" for m in messages[1:])

    # Move rank 100 off the tie. Rank 101 is now a unique match outside the allowed window.
    with SessionLocal.begin() as db:
        db.get(TutorTurn, f"{prefix}-t001").created_at = NOW + timedelta(milliseconds=1500)
    first = client.get(f"/assistant/threads/{thread}", headers=headers).json()["messages"][0]
    assert first["content"] == "reply 1" and not first.get("sources") and not first.get("generated_by")


def test_thread_tail_preserves_the_withdrawal_cutoff():
    url, headers = _save([_citation()], repeats=60, stamp=CONTAINMENT_STARTED_AT - timedelta(seconds=11))
    response = client.get(url, headers=headers)
    assert response.status_code == 200
    messages = response.json()["messages"]
    assert len(messages) == 100 and messages[0]["content"] == "user"
    assert [i for i, row in enumerate(messages) if row.get("withdrawn")] == [1]
    assert messages[1]["content"] != "assistant" and not messages[1].get("sources")
    assert messages[-1]["content"] == "assistant" and messages[-1]["sources"][0]["state"] == "shown"


def test_thread_queries_are_bounded_at_the_message_limit():
    native = _citation()

    def count(n):
        # Distinct absent span IDs exercise negative lookups too.
        values = [native, *(dict(native, span_id=f"span-{i:064x}") for i in range(min(n, 3)))]
        url, headers = _save(values, repeats=n)
        reads = []

        def observe(conn, cursor, statement, *args):
            if statement.lstrip().upper().startswith("SELECT"):
                reads.append(1)

        event.listen(engine, "before_cursor_execute", observe)
        try:
            response = client.get(url, headers=headers)
        finally:
            event.remove(engine, "before_cursor_execute", observe)
        assert response.status_code == 200
        messages = response.json()["messages"]
        assert len(messages) == min(n * 2, THREAD_MESSAGES)
        latest = TutorMessageRead.model_validate(messages[-1]).created_at
        if latest.tzinfo is None:  # SQLite stores UTC without an offset.
            latest = latest.replace(tzinfo=NOW.tzinfo)
        assert latest == NOW + timedelta(seconds=n - 1) + MESSAGE_TICK
        for reply in messages[1::2]:
            assert [s["state"] for s in reply["sources"]] == ["shown", *(["unresolved"] * (len(values) - 1))]
        return len(reads)

    # Two authentication reads, thread, messages, matching turns and one batch of span registrations.
    short = count(1)
    full = count(THREAD_MESSAGES // 2)
    assert short == full == count(120) == 6


@pytest.mark.parametrize("route", ["/assistant/chat", "/tutor/turns"])
def test_paid_replay_and_reopen_keep_the_live_order(grounded_api, route):
    http, fake = grounded_api
    headers = {"Idempotency-Key": submission_key()}
    live = http.post(route, headers=headers, json={"message": QUESTION})
    replay = http.post(route, headers=headers, json={"message": QUESTION})
    assert live.status_code == replay.status_code == 200
    assert live.content == replay.content and replay.headers["Idempotent-Replayed"] == "true"
    assert len(fake.calls) == 1
    body = live.json()
    assert body["provider"] == "anthropic" and body["citations"] and "sources" not in body
    expected = [(i, c["span_id"]) for i, c in enumerate(body["citations"], 1)]
    reply = http.get(f"/assistant/threads/{body['thread_id']}").json()["messages"][-1]
    assert reply["generated_by"] == "anthropic"
    history, = http.get("/qa/history").json()
    for row in (reply, history):
        assert all(s["state"] == "shown" for s in row["sources"])
        assert [(s["number"], s["citation"]["span_id"]) for s in row["sources"]] == expected


def test_approved_quotations_survive_and_abstentions_have_no_sources():
    for query, decision in (("Why does routing depth matter?", "answer"), ("How do I bake a cake?", "abstain")):
        headers = _headers()
        live = client.post("/assistant/chat", headers=headers, json={"message": query}).json()
        assert live["decision"] == decision and "sources" not in live
        reply, history = _read((f"/assistant/threads/{live['thread_id']}", headers))
        assert "generated_by" not in reply
        asked = client.post("/qa/ask", headers=headers, json={"question": query}).json()
        assert asked["decision"] == decision
        item = client.get("/qa/history", headers=headers).json()[0]
        for row, answer in ((reply, live), (history, live), (item, asked)):
            if decision == "answer":
                assert row["sources"] and all(s["state"] == "shown" for s in row["sources"])
                for i, citation in enumerate(answer["citations"], 1):
                    assert f"[{i}]" in answer["answer"]
                    assert row["sources"][i - 1]["number"] == i
                    assert row["sources"][i - 1]["citation"]["chunk_id"] == citation["chunk_id"]
            else:
                assert not answer["citations"] and "sources" not in row


@pytest.mark.parametrize("model", [QAHistoryItem, TutorMessageRead])
def test_output_models_forbid_mixed_states(model):
    fields = (dict(id=1, question="?", answer="!") if model is QAHistoryItem
              else dict(id="message", role="assistant", content="!"))
    withheld = {"number": 1, "state": "withheld"}
    row = model(**fields, created_at=NOW, sources=[withheld])
    assert row.model_dump()["sources"] == [withheld]
    for entry in (dict(withheld, citation=None), dict(withheld, citation=LEGACY), dict(withheld, title="leak"),
                  dict(withheld, number=0), dict(withheld, state="shown"), dict(withheld, state="unresolved"),
                  dict(withheld, state="shown", citation=LEGACY), dict(withheld, state="unresolved", citation=LEGACY)):
        with pytest.raises(ValidationError):
            model(**fields, created_at=NOW, sources=[entry])


def test_read_batch_includes_retired_public_spans_and_does_not_cache_misses_across_requests():
    shared = get_span_resolver()
    native = _citation()
    record = shared.store.span_registry.get(native["span_id"])
    span_id = "span-" + uuid4().hex * 2
    old = dict(native, span_id=span_id, chunk_id=span_id)
    settings = get_settings()
    with SessionLocal() as db:
        def lookup():
            reader = shared.for_history(db, [old])
            return stored_sources([old], resolver=reader, db=db, settings=settings,
                                  registry=get_corpus_registry(settings))[0].state

        assert lookup() == "unresolved"
        persist_spans(db, [replace(record, span_id=span_id)], corpus_version="prior", registered_by="migration")
        assert lookup() == "shown"
        assert shared.resolve_current(span_id) is None
        db.rollback()


def test_authored_references_require_current_public_binding_and_no_withdrawal(monkeypatch):
    service = _service()
    raw = service.claude_passages(QUESTION)[0][0][0].model_dump()
    registry = get_corpus_registry(OPEN)
    authored = registry.authored_item
    assert authored is not None
    with SessionLocal() as db:
        def read_one():
            result, = stored_sources([raw], resolver=get_span_resolver().for_history(db, [raw]),
                                     db=db, settings=OPEN, registry=registry)
            return result.model_dump()

        assert read_one()["state"] == "shown"
        for changed in (None, replace(authored, bound=False), replace(authored, plane="private")):
            with monkeypatch.context() as patch:
                patch.setattr(CorpusRegistry, "authored_item", property(lambda self: changed))
                assert read_one() == {"number": 1, "state": "withheld"}
        monkeypatch.setattr(CorpusRegistry, "_withdrawn", lambda self, item: True)
        assert read_one() == {"number": 1, "state": "withheld"}


def test_openapi_adds_only_optional_numbered_sources_on_saved_rows():
    schemas = app.openapi()["components"]["schemas"]
    for model in ("TutorMessageRead", "QAHistoryItem"):
        assert "sources" not in schemas[model].get("required", [])
        shapes = schemas[model]["properties"]["sources"]["anyOf"]
        items = next(part["items"] for part in shapes if part["type"] == "array")
        assert set(items["discriminator"]["mapping"]) == {"shown", "withheld", "unresolved"}
    assert set(schemas["WithheldSource"]["properties"]) == {"number", "state"}
    assert schemas["WithheldSource"]["additionalProperties"] is False
    assert "citation" in schemas["LabelledSource"]["required"]
    assert "near_floor" not in schemas["StoredCitation"]["properties"]
    for model in ("AssistantChatResponse", "QAResponse"):
        assert "sources" not in schemas[model]["properties"]


def _approved_reads(monkeypatch):
    from app.api.routes import assistant, qa
    from app.services.span_resolver import SpanResolver
    from app.services.tutor_orchestrator import TutorOrchestrator
    from test_phase2_acceptance import settings_for, store_for

    settings = settings_for("all_public_approved")
    store = store_for("all_public_approved")
    monkeypatch.setattr(qa, "get_settings", lambda: settings)
    monkeypatch.setattr(qa, "get_span_resolver", lambda: SpanResolver(store))
    tutor = TutorOrchestrator(_service(), settings)
    monkeypatch.setattr(tutor, "_store", lambda: store)
    monkeypatch.setattr(assistant, "get_tutor_orchestrator", lambda: tutor)
    return settings, get_corpus_registry(settings)


def _logged(caplog, event_name):
    rows = [getattr(record, FIELDS, {}) or {} for record in caplog.records]
    return [row for row in rows if row.get("event") == event_name]


@pytest.mark.parametrize("reason", ["withdrawn", "unapproved", "ok"])
def test_governed_read_counts_approval_losses_once_per_surface(monkeypatch, caplog, reason):
    from app.services import retrieval_metrics

    native = _citation()
    _, registry = _approved_reads(monkeypatch)
    assert registry.is_servable_asset(native["source_filename"])
    url, headers = _save([native, 12, dict(native, source_filename=None, excerpt="\ud800")], repeats=2)
    if reason == "withdrawn":
        monkeypatch.setattr(CorpusRegistry, "is_withdrawn", lambda self, name: name == native["source_filename"])
    if reason == "unapproved":
        monkeypatch.setattr(CorpusRegistry, "is_public_asset", lambda self, name: False)
    for path, surface, count in ((url, "tutor_history", 2), ("/qa/history", "qa_history", 1)):
        caplog.clear()
        before = retrieval_metrics.snapshot()["citation_resolution"]["withheld_unapproved"]
        with caplog.at_level(logging.INFO, logger="qcai.citations"):
            response = client.get(path, headers=headers)
        assert response.status_code == 200
        lines = _logged(caplog, "citations.delivered")
        assert lines == ([] if reason == "ok" else [
            dict(event="citations.delivered", surface=surface, delivered=0, dropped_unresolved=0, withheld_unapproved=count)
        ])
        assert retrieval_metrics.snapshot()["citation_resolution"]["withheld_unapproved"] == before + (0 if reason == "ok" else count)
        assert not _logged(caplog, "citations.unresolved_on_read")


def test_unidentified_legacy_reference_stays_hidden_under_full_approval(monkeypatch):
    settings, registry = _approved_reads(monkeypatch)
    reply, history = _read(_save([LEGACY]))
    assert reply["sources"] == history["sources"] == [{"number": 1, "state": "withheld"}]
    assert history["citations"] == []
    source, = stored_sources([LEGACY], resolver=get_span_resolver(), db=None, settings=settings, registry=registry)
    assert source.model_dump() == {"number": 1, "state": "withheld"}


def _other_file(native):
    registry = get_corpus_registry(get_settings())
    name = next(n for n in SOURCE_DOCUMENT_NAMES if registry.span_item_id(n) != native["item_id"]
                and registry.is_servable_asset(n))
    return name, registry.span_item_id(name)


@pytest.mark.parametrize("case,signals", [
    ("wrong_item", 1), ("wrong_pair", 1), ("wrong_filename", 0), ("withdrawn", 0),
    ("withdrawn_wrong_item", 0), ("bad_hash", 1), ("unknown", 0), ("legacy_conflict", 0),
    ("legacy_wrong_item", 0), ("old_schema_wrong_item", 0), ("private_item", 0),
])
def test_stop_signal_requires_failed_native_verification_without_withdrawal(monkeypatch, caplog, case, signals):
    native = _citation()
    other, item = _other_file(native)
    changes = {
        "wrong_item": dict(item_id="other-id"),
        "wrong_pair": dict(item_id=item, source_filename=other),
        "wrong_filename": dict(source_filename=other),
        "withdrawn": {},
        "withdrawn_wrong_item": dict(item_id="other-id"),
        "bad_hash": dict(content_hash="0"*64),
        "unknown": dict(item_id="other-id", citation_schema=7),
        "legacy_conflict": dict(item_id=item, source_filename=other, resolution="legacy_unresolved"),
        "legacy_wrong_item": dict(item_id="other-id", resolution="legacy_unresolved"),
        "old_schema_wrong_item": dict(item_id="other-id", citation_schema=1),
        "private_item": dict(item_id="other-id"),
    }
    if case.startswith("withdrawn"):
        monkeypatch.setattr(CorpusRegistry, "is_withdrawn", lambda self, name: True)
    if case == "private_item":
        monkeypatch.setattr(CorpusRegistry, "is_private_item", lambda self, ident: ident == "other-id")
    url, headers = _save([dict(native, **changes[case])])
    for path in (url, "/qa/history"):
        caplog.clear()
        with caplog.at_level(logging.INFO, logger="qcai.citations"):
            response = client.get(path, headers=headers)
        # The withheld counter belongs to governed builds only.
        assert not _logged(caplog, "citations.delivered")
        assert response.status_code == 200
        row = response.json()[0] if path == "/qa/history" else response.json()["messages"][-1]
        assert _logged(caplog, "citations.unresolved_on_read") == [{"event": "citations.unresolved_on_read"}] * signals
        if case == "bad_hash":
            assert row["sources"][0]["state"] == "unresolved"
        else:
            assert row["sources"] == [{"number": 1, "state": "withheld"}] and not row.get("citations")


@pytest.mark.parametrize("private", [True, False])
def test_both_ids_are_checked_before_legacy_labelling_even_for_retired_spans(monkeypatch, private):
    native = _citation()
    shared = get_span_resolver()
    record = shared.store.span_registry.get(native["span_id"])
    other, item = _other_file(native)
    wrong = dict(native, item_id=item, source_filename=other)
    if private:
        monkeypatch.setattr(CorpusRegistry, "is_private_item", lambda self, ident: ident == record.item_id)
    settings = get_settings()
    registry = get_corpus_registry(settings)
    with SessionLocal() as db:
        span = "span-" + uuid4().hex * 2
        persist_spans(db, [replace(record, span_id=span)], corpus_version="past", registered_by="migration")
        bad = [
            wrong,
            dict(wrong, resolution="legacy_unresolved"),
            dict(LEGACY, span_id=span, source_filename=other),
            dict(wrong, span_id="span-" + "b"*64, chunk_id=span),
            dict(wrong, span_id=span, chunk_id="span-" + "b"*64),
        ]
        if private:
            bad += [dict(LEGACY, span_id=span), dict(LEGACY, chunk_id=native["span_id"])]
        reader = shared.for_history(db, bad)
        sources = stored_sources(bad, resolver=reader, db=db, settings=settings, registry=registry)
        assert [src.model_dump() for src in sources] == [
            {"number": i, "state": "withheld"} for i in range(1, len(bad)+1)
        ]
        db.rollback()


def test_each_identity_conflict_is_found_from_its_own_row_alone():
    native = _citation()
    shared = get_span_resolver()
    _, item = _other_file(native)
    foreign = next(r for r in shared.store.span_registry.records if r.item_id == item)
    settings = get_settings()
    retired = "span-" + uuid4().hex * 2
    absent = "span-" + "b" * 64
    with SessionLocal() as db:
        persist_spans(db, [replace(foreign, span_id=retired)], corpus_version="past", registered_by="migration")

        def state(raw, session):
            # One reader per entry: a neighbour in the same batch must not supply the lookup.
            source, = stored_sources([raw], resolver=shared.for_history(db, [raw]), db=session, settings=settings,
                                     registry=get_corpus_registry(settings))
            return source.state

        assert state(native, db) == "shown"
        # The span verifies, but the second ID names another item.
        assert state(dict(native, chunk_id=retired), db) == "withheld"
        assert state(dict(native, span_id=absent, chunk_id=retired), db) == "withheld"
        # Without a session only the current build can name the item.
        assert state(dict(native, chunk_id=foreign.span_id), None) == "withheld"
        assert state(dict(native, resolution="legacy_unresolved", span_id=foreign.span_id), None) == "withheld"
        db.rollback()


def test_zero_schema_is_labelled_and_retired_reference_by_chunk_id_alone_resolves():
    native = _citation()
    shared = get_span_resolver()
    span = "span-" + uuid4().hex * 2
    record = shared.store.span_registry.get(native["span_id"])
    values = [dict(LEGACY, citation_schema=0), dict(native, span_id=None, chunk_id=span)]
    settings = get_settings()
    with SessionLocal() as db:
        persist_spans(db, [replace(record, span_id=span)], corpus_version="past", registered_by="migration")
        reader = shared.for_history(db, values)
        old, retired = stored_sources(values, resolver=reader, db=db, settings=settings, registry=get_corpus_registry(settings))
        assert old.state == "unresolved" and old.citation.label == UNRESOLVED_LABEL
        assert retired.state == "shown" and retired.citation.chunk_id == span
        db.rollback()


def test_conflict_positions_include_withheld_entries(monkeypatch):
    from app.api.routes import qa
    from test_v1_legacy_guard import _conflicting

    contained, package = _conflicting()
    values = [dict(LEGACY, source_filename="removed.pdf"), *[c.model_dump() for c in contained.citations]]
    monkeypatch.setattr(CorpusRegistry, "is_withdrawn", lambda self, name: name == "removed.pdf")
    monkeypatch.setattr(qa, "get_config_package", lambda _: package)
    _, history = _read(_save(values))
    assert [row["state"] for row in history["sources"]] == ["withheld", "shown", "shown"]
    assert [label["passages"] for label in history["conflicts"]] == [[2, 3]]


def _history_rows(size, values):
    headers = _headers()
    rows = [QAInteraction(user_id=headers["x-demo-user"], question="Question", answer="Answer",
                          citations=values(i), created_at=NOW + timedelta(seconds=i // 4)) for i in range(size)]
    with SessionLocal.begin() as db:
        db.add_all(rows)
        db.flush()
        expected = [r.id for r in sorted(rows, key=lambda r: (r.created_at, r.id), reverse=True)]
    return headers, expected


def test_history_pages_follow_the_original_order_including_timestamp_ties_and_large_offsets():
    headers, expected = _history_rows(23, lambda i: [])
    for offset in (0, 1, 5, 20, 22, 23, 40, 2**63-1, 2**63, 2**70):
        for limit in (1, 5, 20):
            page = client.get("/qa/history", headers=headers, params={"offset": offset, "limit": limit})
            assert page.status_code == 200
            assert [row["id"] for row in page.json()] == expected[offset:offset+limit]


def test_history_batches_positive_and_negative_resolutions_across_a_whole_page():
    native = _citation()
    headers, _ = _history_rows(20, lambda i: [native, dict(native, span_id=f"span-{i:064x}")])

    def reads(size):
        queries = []

        def count(conn, cursor, statement, *args):
            if statement.lstrip().upper().startswith("SELECT"):
                queries.append(1)

        event.listen(engine, "before_cursor_execute", count)
        try:
            response = client.get("/qa/history", headers=headers, params={"limit": size})
        finally:
            event.remove(engine, "before_cursor_execute", count)
        assert response.status_code == 200 and len(response.json()) == size
        return len(queries)

    assert reads(1) == reads(20) > 0
