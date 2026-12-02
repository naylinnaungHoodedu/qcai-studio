"""The teaching assistant's candidate answer: retrieval, then D-19 containment (AC-1-14), or, only while
TUTOR_CLAUDE_MODE is grounded, a grounded Claude answer (P2-12-D-18).

TeachingAssistantService.chat answers with verbatim approved spans or an abstention (contained_answers.contain_answer;
provider "none", grounded false), and the orchestrator re-contains and guards it before a learner sees it. It calls
no model provider itself: model egress belongs only to the gateway (app.gateway; plan Phase 5 E1), and the dead provider
path this class once held is retired with its settings (Phase 5 spec 4.18). pipeline is the two-pass pipeline over the
same retrieval engine, which runs in shadow only.

P2-12-D-18 (grounded only): when the caller names the learner (principal; the orchestrator's tutor turn) and
TUTOR_CLAUDE_MODE is grounded, the retrieved eligible passages (authored lesson passages and quotable approved
documents, never a video chapter) and the sanitised question go to app.gateway.claude_tutor. A validated grounded answer
comes back as provider "anthropic", the model that answered, the cited passages as provisional citations, no claims and
grounded false (no verifier has checked it). Anything else (a closed gate, a refusal, an abstention, an invalid answer,
an error) is today's containment, unchanged. With the mode off nothing here differs from before: no call, no counter.
"""

from __future__ import annotations

import logging
from functools import cached_property

from app.core.config import Settings
from app.core.corpus_governance import get_corpus_registry
from app.schemas import AssistantChatMessage, AssistantChatResponse
from app.core.claude_tutor_settings import ClaudeTutorSettings
from app.gateway import claude_tutor
from app.schemas import Citation
from app.services.contained_answers import EXTRACTIVE_MODE, contain_answer, is_quotable
from app.services.retrieval_engine import RetrievalEngine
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
        # page_path and history are accepted for interface stability; contained answers do not use them, and neither
        # does the Claude path (no learner state leaves the platform; AC-1-14, R-41). principal only keys the learner's
        # daily Claude turn count; it is never sent.
        clean_message = sanitize_user_text(message)

        store = self.retrieval_engine.store
        retrieval = self.retrieval_engine.search(clean_message, lesson_slug=lesson_slug, top_k=top_k, surface="assistant")
        # Phase 2: every citation names a span record (AC-2-3); corpus_version is a field, not an id input.
        citations = [native_citation(hit, corpus_version=store.corpus_version, settings=self.settings) for hit in retrieval.results]

        if principal is not None and claude_tutor.mode_enabled(self.claude_settings):
            generated = self._claude_answer(clean_message, citations, principal=principal, retrieval=retrieval)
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

    def eligible_passages(self, citations: list[Citation]) -> list[tuple[Citation, claude_tutor.EvidencePassage]]:
        """The retrieved passages Claude may read, in retrieval order: an authored lesson passage, or a document passage
        contain_answer could quote (approved, public). Each is checked against the span registry (it exists, its hash
        and plane match) and sent as the span's own text. A video chapter is never ground truth (P2-12-D-13)."""
        store = self.retrieval_engine.store
        registry = get_corpus_registry(self.settings)
        eligible: list[tuple[Citation, claude_tutor.EvidencePassage]] = []
        for citation in citations:
            if citation.source_kind == "video":
                continue
            record = store.span_registry.get(citation.span_id or citation.chunk_id)
            if record is None or record.content_hash != citation.content_hash or record.plane != "public":
                continue
            lesson = citation.source_kind == "lesson" and record.item_kind == "authored"
            document = (
                record.item_kind == "document"
                and is_quotable(citation, registry)
                and record.source_filename == citation.source_filename
                and registry.is_indexable(record.source_filename or "")
            )
            if not (lesson or document) or not record.text.strip():
                continue
            passage = claude_tutor.EvidencePassage(
                local_id=f"S{len(eligible) + 1}",
                span_id=record.span_id,
                source_title=citation.source_title,
                section_title=citation.section_title,
                text=record.text[: claude_tutor.MAX_PASSAGE_CHARS],
            )
            eligible.append((citation, passage))
        return eligible

    def _claude_answer(self, question: str, citations: list[Citation], *, principal: str, retrieval) -> AssistantChatResponse | None:
        eligible = self.eligible_passages(citations)
        outcome = claude_tutor.answer(
            question,
            [passage for _, passage in eligible],
            principal=principal,
            settings=self.settings,
            claude=self.claude_settings,
            secrets=self.claude_secrets,
            client_factory=self.claude_client_factory,
        )
        if outcome is None or outcome.decision != "answer":
            return None
        store = self.retrieval_engine.store
        by_span = {passage.span_id: citation for citation, passage in eligible}
        cited = [
            by_span[span_id].model_copy(update={"excerpt": truncate_display_excerpt(store.span_registry.get(span_id).text, 320)})
            for span_id in outcome.cited_span_ids
        ]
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
        # Not serialised: the retrieval for the ledger, and the validated outcome the orchestrator delivers only while
        # the mode is grounded.
        response._retrieval = retrieval
        response._claude = outcome
        return response

    @cached_property
    def pipeline(self):
        """The two-pass pipeline over this assistant's retrieval engine (plan Phase 3 E: "teaching_assistant (two
        passes)"). It runs in shadow only until the Phase 4 exit; rebuild_course_store() drops it with the store."""
        from app.services.tutor_pipeline.pipeline import TwoPassPipeline

        return TwoPassPipeline(self.retrieval_engine, self.settings)
