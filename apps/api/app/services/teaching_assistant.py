"""The teaching assistant's candidate answer: retrieval, then D-19 containment (AC-1-14), or, only while
TUTOR_CLAUDE_MODE is grounded, a grounded Claude answer (P2-12-D-18).

TeachingAssistantService.chat answers with verbatim approved spans or an abstention (contained_answers.contain_answer;
provider "none", grounded false), and the orchestrator re-contains and guards it before a learner sees it. It calls
no model provider itself: model egress belongs only to the gateway (app.gateway; plan Phase 5 E1), and the dead provider
path this class once held is retired with its settings (Phase 5 spec 4.18). pipeline is the two-pass pipeline over the
same retrieval engine, which runs in shadow only.

In grounded mode a named learner's question may use public authored lessons and approved ebook excerpts.
The ebook policy pins each external JSONL by digest. The gateway receives at most four passages and the sanitised
question. Citations identify the evidence sent. All other outcomes use the existing contained-answer path.
"""

from __future__ import annotations

from dataclasses import replace
import logging
from functools import cached_property

from app.core.config import Settings
from app.core.config_package import CLAUDE_EVIDENCE_SCHEMA_VERSION, get_config_package
from app.core.corpus_governance import get_corpus_registry
from app.schemas import AssistantChatMessage, AssistantChatResponse
from app.core.claude_tutor_settings import ClaudeTutorSettings
from app.gateway import claude_tutor
from app.schemas import Citation, SearchResult
from app.services import tutor_passages
from app.services.tutor_ebooks import EbookIndex, load_index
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
    ) -> AssistantChatResponse:
        # A prior user question may identify the source of an elliptical follow-up locally.
        # History is never added to the provider request here.
        clean_message = sanitize_user_text(message)

        store = self.retrieval_engine.store
        retrieval = self.retrieval_engine.search(clean_message, lesson_slug=lesson_slug, top_k=top_k, surface="assistant")
        # Phase 2: every citation names a span record (AC-2-3); corpus_version is a field, not an id input.
        citations = [native_citation(hit, corpus_version=store.corpus_version, settings=self.settings) for hit in retrieval.results]

        if principal is not None and claude_tutor.mode_enabled(self.claude_settings):
            prior = tuple(msg.content for msg in (history or ())[-8:] if msg.role == "user")
            generated = self._claude_answer(clean_message, lesson_slug=lesson_slug, principal=principal,
                                           retrieval=retrieval, prior_questions=prior)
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

    def claude_passages(self, question: str, lesson_slug: str | None = None, *,
                        prior_questions: tuple[str, ...] = ()) -> list[tuple[list[Citation], claude_tutor.EvidencePassage]]:
        """The passages Claude may read for this question, best first, at most claude_tutor.MAX_PASSAGES: from matched ebooks and authored lessons. An explicitly configured ebook directory also enables hash-pinned paper excerpts. Every lesson span
        a passage holds is a public authored span of the registry whose hash is recomputed, and its index entry is a
        lesson entry. Ordinary document spans and video chapters are excluded.
        Each passage comes with the citations of all its spans, which an answer citing the passage cites."""
        store = self.retrieval_engine.store
        selected: list[tuple[list[Citation], claude_tutor.EvidencePassage]] = []
        question = tutor_passages.evidence_question(question)
        books = self.ebook_index()
        index = tutor_passages.lesson_index(store)
        papers = (books.select(question, limit=books.passage_limit(question), prior_questions=prior_questions,
                               lessons=index.lessons) if books else [])
        for paper in papers:
            citation = Citation(chunk_id=paper.span_id, span_id=paper.span_id, content_hash=paper.digest,
                                source_kind="approved_ebook", source_title=paper.book.title,
                                section_title=f"PDF page {paper.page}", excerpt=paper.locator, item_id=paper.item_id,
                                item_version=paper.book.digest, start=paper.start, end=paper.start + len(paper.text),
                                corpus_version=store.corpus_version, citation_schema=2, resolution="resolved",
                                migration_status="native")
            selected.append(([citation], claude_tutor.EvidencePassage(f"S{len(selected) + 1}", paper.span_id,
                                                                       paper.book.title, citation.section_title, paper.text)))
        for lesson in index.select(question, lesson_slug, limit=claude_tutor.MAX_PASSAGES - len(selected)):
            citations = [self._lesson_citation(store, record, lesson.lesson_slug) for record in lesson.records]
            passage = claude_tutor.EvidencePassage(
                local_id=f"S{len(selected) + 1}",
                span_id=lesson.records[0].span_id,
                source_title=lesson.records[0].source_title,
                section_title=lesson.title,
                text=lesson.text[: claude_tutor.MAX_PASSAGE_CHARS],
                span_ids=tuple(record.span_id for record in lesson.records),
            )
            selected.append((citations, passage))
            if len(selected) >= claude_tutor.MAX_PASSAGES:
                break
        return selected

    def ebook_index(self) -> EbookIndex | None:
        config = claude_tutor.current_settings(self.claude_settings)
        if not config or config.mode != "grounded" or not config.ebook_directory:
            return None
        package = get_config_package(self.settings)
        if package.schema_version < CLAUDE_EVIDENCE_SCHEMA_VERSION or "LedgerEntryV5" not in package.tutor_pipeline.schemas:
            return None
        return load_index(config.ebook_directory, config.disabled_ebooks)

    def _lesson_citation(self, store, record, lesson_slug: str) -> Citation:
        entry = store.entry(record.span_id)
        result = SearchResult(
            chunk_id=record.span_id, title=record.section_title, source_kind="lesson", source_title=record.source_title,
            excerpt=truncate_display_excerpt(record.text, 320), lesson_slug=lesson_slug, score=0.0, span_id=record.span_id,
            item_id=record.item_id, item_version=record.item_version, start=record.start, end=record.end,
            content_hash=record.content_hash, lesson_slugs=list(entry.lesson_slugs) if entry is not None else [lesson_slug],
        )
        return native_citation(result, corpus_version=store.corpus_version, settings=self.settings)

    def _claude_answer(self, question: str, *, lesson_slug: str | None, principal: str, retrieval,
                       prior_questions: tuple[str, ...] = ()) -> AssistantChatResponse | None:
        selected = self.claude_passages(question, lesson_slug, prior_questions=prior_questions)
        outcome = claude_tutor.answer(
            question,
            [passage for _, passage in selected],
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
        if any(c.source_kind == "approved_ebook" for c in cited):
            books = self.ebook_index()
            if books is not None:
                lessons = tutor_passages.lesson_index(self.retrieval_engine.store).lessons
                note = books.comparison_note(question, lessons, outcome.cited_span_ids)
                if note:
                    span_id, text = note
                    cited = [c.model_copy(update={"course_note": text}) if c.span_id == span_id else c
                             for c in cited]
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
        # Not serialised: the evidence for the ledger, and the validated outcome the orchestrator delivers only while
        # the mode is grounded. The ledger's evidence is every span sent to Claude (so every span it cited), not the
        # quotation gate's retrieval, which the Claude path does not use (review F2).
        response._quotation_retrieval = retrieval
        response._retrieval = self._sent_evidence(retrieval, selected)
        response._claude = outcome
        return response

    @staticmethod
    def _sent_evidence(retrieval: RetrievalResponse, selected) -> RetrievalResponse:
        """The retrieval view of what was sent to Claude: one result per span of each sent passage, in the order sent,
        under the gate's own labels (mode, gate, index version, floor, margin). It carries no gate score (the passages
        were not chosen by the gate), so its sufficiency is an answer with no score: the evidence the answer was
        written from."""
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
