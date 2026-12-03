"""The teaching assistant's candidate answer: retrieval, then D-19 containment (AC-1-14), or, only while
TUTOR_CLAUDE_MODE is grounded, a grounded Claude answer (P2-12-D-18).

TeachingAssistantService.chat answers with verbatim approved spans or an abstention (contained_answers.contain_answer;
provider "none", grounded false), and the orchestrator re-contains and guards it before a learner sees it. It calls
no model provider itself: model egress belongs only to the gateway (app.gateway; plan Phase 5 E1), and the dead provider
path this class once held is retired with its settings (Phase 5 spec 4.18). pipeline is the two-pass pipeline over the
same retrieval engine, which runs in shadow only.

P2-12-D-18 (grounded only): when the caller names the learner (principal; the orchestrator's tutor turn) and
TUTOR_CLAUDE_MODE is grounded, the selected lesson passages (claude_passages: the authored text of the lessons that
match the question, the learner's current lesson first, at most claude_tutor.MAX_PASSAGES of them; never a document span
or a video chapter) and the sanitised question go to app.gateway.claude_tutor. The selection is its own
(app.services.tutor_passages), not the quotation gate's: that gate is tuned for verbatim quotation and sends a model the
wrong fragments. A validated grounded answer
comes back as provider "anthropic", the model that answered, every span of each cited passage as a provisional citation, no claims and
grounded false (no verifier has checked it). Anything else (a closed gate, a refusal, an abstention, an invalid answer,
an error) is today's containment, unchanged. With the mode off nothing here differs from before: no call, no counter.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
import logging
from functools import cached_property

from app.core.config import Settings
from app.core.corpus_governance import get_corpus_registry
from app.schemas import AssistantChatMessage, AssistantChatResponse
from app.core.claude_tutor_settings import ClaudeTutorSettings
from app.gateway import claude_tutor
from app.schemas import Citation, SearchResult
from app.services import tutor_passages
from app.services.contained_answers import EXTRACTIVE_MODE, contain_answer
from app.services.retrieval_engine import RetrievalEngine, RetrievalResponse
from app.services.provenance import native_citation
from app.services.text_utils import sanitize_user_text, truncate_display_excerpt

LOGGER = logging.getLogger(__name__)


class TeachingAssistantService:
    # P2-12-D-18 seams: None reads TUTOR_CLAUDE_* from the environment, the key from ANTHROPIC_API_KEY and builds the
    # SDK client; a test sets fakes here.
    claude_settings: ClaudeTutorSettings | None = None
    claude_client_factory = None
    claude_secrets = None

    def __init__(self, retrieval_engine: RetrievalEngine, settings: Settings):
        self.retrieval_engine = retrieval_engine
        self.settings = settings

    def chat(
        self,
        message: str,
        *,
        lesson_slug: str | None = None,
        page_path: str | None = None,
        history: list[AssistantChatMessage] | None = None,
        top_k: int = 4,
        principal: str | None = None,
        learner_message: str | None = None,
        previous_messages: Sequence[str] = (),
    ) -> AssistantChatResponse:
        # page_path and history are accepted for interface stability; contained answers do not use them, and neither
        # does the Claude path (no learner state leaves the platform; AC-1-14, R-41). principal only keys the learner's
        # daily Claude turn count; it is never sent. learner_message is the message without the orchestrator's follow-up
        # framing (the message itself by default) and previous_messages the learner's earlier messages of the thread,
        # latest first: they choose the lesson passages, and the question Claude is sent is the sanitised learner_message
        # with the one earlier message it refers back to, if any (P2-12-D-27).
        clean_message = sanitize_user_text(message)

        store = self.retrieval_engine.store
        retrieval = self.retrieval_engine.search(clean_message, lesson_slug=lesson_slug, top_k=top_k, surface="assistant")
        # Phase 2: every citation names a span record (AC-2-3); corpus_version is a field, not an id input.
        citations = [native_citation(hit, corpus_version=store.corpus_version, settings=self.settings) for hit in retrieval.results]

        if principal is not None and claude_tutor.mode_enabled(self.claude_settings):
            generated = self._claude_answer(
                lesson_slug=lesson_slug, principal=principal, retrieval=retrieval,
                learner_message=clean_message if learner_message is None else sanitize_user_text(learner_message),
                previous_messages=previous_messages,
            )
            if generated is not None:
                return generated

        # Decision D-19: no provider is called and nothing generated is delivered until the verified
        # tutor exists; the learner gets verbatim approved spans or an abstention (AC-1-14).
        contained = contain_answer(citations, get_corpus_registry(self.settings), store.span_registry, settings=self.settings)
        response = AssistantChatResponse(
            answer=contained.answer,
            citations=contained.citations,
            retrieval_mode=f"{retrieval.mode}-{EXTRACTIVE_MODE}",
            provider="none",
            model=EXTRACTIVE_MODE,
            grounded=contained.grounded,
            decision=contained.decision,
            decision_reason=contained.reason,
            claims=contained.claims,
        )
        # Not serialised: the retrieval set behind the quotations, for the turn's ledger record (Phase 3 spec M20).
        response._retrieval = retrieval
        return response

    def claude_passages(self, question: str, lesson_slug: str | None = None,
                        previous_messages: Sequence[str] = ()) -> list[tuple[list[Citation], claude_tutor.EvidencePassage]]:
        """The passages Claude may read for this question, best first, at most claude_tutor.MAX_PASSAGES: one per selected
        lesson, that lesson's authored text (app.services.tutor_passages; the lesson the learner is on first when it
        matches). Authored lesson text only (the owner's approval covers authored lesson text; P2-12-D-18): every span
        a passage holds is a public authored span of the registry whose hash is recomputed, and its index entry is a
        lesson entry. A document span, even an approved quotable one, and a video chapter (P2-12-D-13) are never sent.
        Each passage comes with the citations of all its spans, which an answer citing the passage cites."""
        store = self.retrieval_engine.store
        selected: list[tuple[list[Citation], claude_tutor.EvidencePassage]] = []
        for lesson in tutor_passages.lesson_index(store).select(question, lesson_slug, previous_messages):
            citations = [self._lesson_citation(store, record, lesson.lesson_slug) for record in lesson.records]
            passage = claude_tutor.EvidencePassage(
                local_id=f"S{len(selected) + 1}",
                span_id=lesson.records[0].span_id,
                source_title=lesson.records[0].source_title,
                section_title=lesson.title,
                text=lesson.text[: claude_tutor.MAX_PASSAGE_CHARS],
                span_ids=tuple(record.span_id for record in lesson.records),
                authored_reading=lesson.title.startswith(tutor_passages.READING_PREFIX),
            )
            selected.append((citations, passage))
            if len(selected) >= claude_tutor.MAX_PASSAGES:
                break
        return selected

    def _lesson_citation(self, store, record, lesson_slug: str) -> Citation:
        entry = store.entry(record.span_id)
        result = SearchResult(
            chunk_id=record.span_id, title=record.section_title, source_kind="lesson", source_title=record.source_title,
            excerpt=truncate_display_excerpt(record.text, 320), lesson_slug=lesson_slug, score=0.0, span_id=record.span_id,
            item_id=record.item_id, item_version=record.item_version, start=record.start, end=record.end,
            content_hash=record.content_hash, lesson_slugs=list(entry.lesson_slugs) if entry is not None else [lesson_slug],
        )
        return native_citation(result, corpus_version=store.corpus_version, settings=self.settings)

    def _claude_answer(self, *, lesson_slug: str | None, principal: str, retrieval, learner_message: str,
                       previous_messages: Sequence[str]) -> AssistantChatResponse | None:
        # The selector reads every message with its identifiers removed (claude_tutor.selection_text), so a word inside an
        # address never selects a lesson; the earlier question sent is the learner's own, redacted again at egress.
        question = claude_tutor.selection_text(learner_message)
        previous = [claude_tutor.selection_text(message) for message in previous_messages]
        selected = self.claude_passages(question, lesson_slug, previous)
        topic = tutor_passages.lesson_index(self.retrieval_engine.store).earlier_question(question, lesson_slug, previous)
        earlier = previous_messages[previous.index(topic)] if topic is not None else None
        outcome = claude_tutor.answer(
            " ".join(learner_message.split()),
            [passage for _, passage in selected],
            earlier=sanitize_user_text(earlier) if earlier is not None else "",
            principal=principal,
            settings=self.settings,
            claude=self.claude_settings,
            secrets=self.claude_secrets,
            client_factory=self.claude_client_factory,
        )
        if outcome is None or outcome.decision != "answer":
            return None
        by_span = {citation.span_id: citation for citations, _ in selected for citation in citations}
        cited = [by_span[span_id] for span_id in outcome.cited_span_ids]
        response = AssistantChatResponse(
            answer=outcome.answer,
            citations=cited,
            retrieval_mode=f"{retrieval.mode}-{claude_tutor.GENERATOR_ID}",
            provider=claude_tutor.PROVIDER,
            model=outcome.model,
            grounded=False,
            decision="answer",
            decision_reason=outcome.reason,
            claims=[],
        )
        # Not serialised: the validated outcome the orchestrator delivers only while the mode is grounded, and the
        # evidence for the ledger. A delivered Claude answer's record holds every span sent to Claude (so every span it
        # cited; review F2); a candidate the orchestrator contains instead (a citation that no longer resolves, the
        # mode switched off) is today's path and is recorded with the quotation gate's retrieval (second review F3).
        response._retrieval = retrieval
        response._sent_retrieval = self._sent_evidence(retrieval, selected)
        response._claude = outcome
        return response

    @staticmethod
    def _sent_evidence(retrieval: RetrievalResponse, selected) -> RetrievalResponse:
        """The retrieval view of what was sent to Claude: one result per span of each sent passage, in the order sent,
        under the gate's own labels (mode, gate, index version, floor, margin). The gate scored none of them (the
        passages were not chosen by the gate): its sufficiency is an answer with no score, and the ledger stores each
        span with no score (ledger.legacy_delivery_for, for a delivered generator's answer), never the 0.0 a
        SearchResult needs here."""
        results = [SearchResult(chunk_id=citation.span_id, title=citation.section_title, source_kind=citation.source_kind,
                                source_title=citation.source_title, excerpt=citation.excerpt, score=0.0, span_id=citation.span_id,
                                item_id=citation.item_id, item_version=citation.item_version, start=citation.start,
                                end=citation.end, content_hash=citation.content_hash)
                   for citations, _ in selected for citation in citations]
        return replace(retrieval, results=results, abstained=False, reason="evidence", near_floor=0, gate_scores={})

    @cached_property
    def pipeline(self):
        """The two-pass pipeline over this assistant's retrieval engine (plan Phase 3 E: "teaching_assistant (two
        passes)"). It runs in shadow only until the Phase 4 exit; rebuild_course_store() drops it with the store."""
        from app.services.tutor_pipeline.pipeline import TwoPassPipeline

        return TwoPassPipeline(self.retrieval_engine, self.settings)
