"""Persistent Tutor orchestration with explicit evidence and pedagogical channels.

Phase 3 (docs/architecture/phase3-implementation-spec.md 7.11): the learner still receives only the legacy
contained answer (D-19, unchanged). Each turn also prepares its follow-ups, which the route runs after the commit:
a legacy ledger record (TUTOR_LEDGER_ENABLED) and, when two_pass_tutor is in shadow, a two-pass shadow run whose
output reaches no learner (AC-3-6). The evidence panel (task 3.8) is added only when EVIDENCE_PANEL_ENABLED.

Phase 4 (spec 7.4; plan Phase 4 L): the contained answer passes the legacy guard (V1.1 and V1.2; no flag) before
anything reads it (every current quotation passes, so the body is unchanged), and the shadow job carries the learner's
decision for V1's comparison. Conflicting quotations (V1.7) are labelled by the evidence panel when it is shown and
the package's conflict policy is disclose, and otherwise withheld by the guard (AC-4-6). A stored reply that
read_thread shows again carries the V1.7 labels the package in force at read time gives its turn's citations, whether
or not the panel is on (Phase 4 spec 4.15 item 3; nothing stores the labels shown at delivery, DI-68).

P2-12-D-18 (grounded only; an owner override of D-19 for the tutor surface, effective only while TUTOR_CLAUDE_MODE is
grounded): a candidate that the assistant built from a validated Claude outcome (provider "anthropic") is delivered as
Claude wrote it, after its citations are re-checked against the span registry; the legacy guard's V1.2 verbatim binding
is not applied to it. Every other candidate is contained and guarded exactly as above. With the mode off (the default)
this module behaves as before.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import dataclasses
import logging
from uuid import uuid4

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.services.account_write_fence import lock_local_accounts
from app.core.config_package import get_config_package
from app.core.corpus_governance import CorpusRegistry, get_corpus_registry
from app.core.config import Settings
from app.core.auth import AuthUser
from app.core.structured_logging import FIELDS
from app.db_models import TutorMessage, TutorThread, TutorTurn
from app.schemas import (
    AssistantChatMessage,
    AssistantChatRequest,
    AssistantChatResponse,
    EvidenceConflict,
    GroundedClaim,
    StoredSource,
    TutorMessageRead,
    TutorThreadDetail,
    TutorThreadRead,
)
from app.services.answer_history import WITHDRAWN_ANSWER, stored_before_containment
from app.gateway import claude_tutor
from app.services.contained_answers import ABSTENTION, EXTRACTIVE_MODE, ContainedAnswer, contain_answer
from app.services.evidence_panel import build_evidence_panel, panel_conflicts, stored_conflicts
from app.services.ledger import LegacyDelivery, LegacyPreparationFailed, legacy_delivery_for, preparation_failed
from app.services.provenance import is_withheld_unapproved, stored_sources
from app.services.retrieval_metrics import record_citations
from app.services.span_resolver import SpanResolver
from app.services.span_store import persist_cited_spans
from app.services.teaching_assistant import TeachingAssistantService
from app.services.tutor_followups import TurnFollowups
from app.services.tutor_pipeline.contracts import PresentationPlan
from app.services.tutor_pipeline.metrics import TWO_PASS_METRICS
from app.services.tutor_pipeline.shadow import ShadowJob, effective_mode
from app.services.tutor_pipeline.shadow import run_shadow as run_shadow_job
from app.services.v1_checks.legacy_guard import guard_claude, guard_contained

TUTOR_LOGGER = logging.getLogger("qcai.tutor")
# The reply follows the learner's message by this much, and each turn follows the thread's latest message by it.
MESSAGE_TICK = timedelta(microseconds=1)
# Display the newest messages in chronological order. Read the newest turns plus one
# lookahead to detect an ambiguous timestamp across the turn cutoff.
THREAD_MESSAGES = 100
THREAD_TURNS = 100


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: datetime) -> datetime:
    # SQLite returns these timestamps without a zone (stored as UTC); PostgreSQL returns them with one.
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def next_message_time(db: Session, thread_id: str) -> datetime:
    """The time of a new turn's first message: now (timezone-aware UTC), but never before the thread's latest message
    plus MESSAGE_TICK, so a thread's messages keep a strict order whatever the clocks of the instances that wrote them.

    The thread row is locked first (SELECT ... FOR UPDATE on PostgreSQL, held until the turn commits; SQLite
    serialises writers), so two concurrent turns of one thread take their times one after the other: the second
    reads the first's committed messages. The thread row was already locked from the turn's UPDATE of updated_at to
    its commit; this takes the same lock a few statements earlier. Phase 3 spec M5 and 18.5 (a production change
    to stored data that ships only with a D-05 release)."""
    db.execute(select(TutorThread.id).where(TutorThread.id == thread_id).with_for_update())
    latest = db.scalar(select(func.max(TutorMessage.created_at)).where(TutorMessage.thread_id == thread_id))
    now = _utc_now()
    if latest is not None and now < _as_utc(latest) + MESSAGE_TICK:
        now = _as_utc(latest) + MESSAGE_TICK
    return now


def _thread_title(message: str) -> str:
    compact = " ".join(message.split())
    return (compact[:120] + "...") if len(compact) > 123 else compact


def _withdrawn(message: TutorMessage) -> bool:
    return message.role == "assistant" and stored_before_containment(message.created_at)


def _message_read(message: TutorMessage, conflicts: list[EvidenceConflict] | None = None,
                  generated_by: str | None = None, sources: list[StoredSource] | None = None) -> TutorMessageRead:
    # A reply the uncontained build stored is withheld; the learner's own messages stay (R-16).
    withdrawn = _withdrawn(message)
    return TutorMessageRead(
        id=message.id,
        role=message.role,
        content=WITHDRAWN_ANSWER if withdrawn else message.content,
        created_at=message.created_at,
        withdrawn=withdrawn,
        conflicts=None if withdrawn else conflicts,
        generated_by=None if withdrawn else generated_by,
        sources=sources if not withdrawn and message.role == "assistant" else None,
    )


def _claude_ledger_view(contained: ContainedAnswer) -> ContainedAnswer:
    """What the legacy ledger record of a delivered Claude answer holds as claims (P2-12-D-18; the ledger-entry-v1
    contract, which this module does not own, requires an answer to have claims): one row per cited passage, that
    passage's own corpus text (the excerpt) bound to its span id. These rows are the CITED EVIDENCE, not claims Claude
    made and nothing verified: none is marked supported, and the record names the Claude generator (claude-grounded-v1),
    its prompt hash and the model that answered (ledger.build_legacy_entry), so no reader takes them for the extractive
    generator's quotations. Claude's text is never ledgered (only its sha256); the learner's response and the turn row
    keep no claims."""
    if contained.decision != "answer":
        return contained
    claims = [GroundedClaim(text=" ".join(citation.excerpt.split()), cited_span_ids=[citation.span_id], supported=False)
              for citation in contained.citations if citation.span_id and citation.excerpt.strip()]
    return dataclasses.replace(contained, claims=claims)


@dataclasses.dataclass(frozen=True)
class _SavedAnswer:
    citations: list
    provider: str


def _reply_turns(db: Session, thread_id: str, messages: list[TutorMessage]) -> dict[str, _SavedAnswer]:
    """Link once for the source list, provider and conflict labels, after thread authorization.

    chat() timestamps the turn one MESSAGE_TICK before its reply (Phase 3 M5). Earlier database clocks used
    the same instant. Never infer a link from text, position, or a timestamp shared by multiple turns.
    """
    replies = [message for message in messages if message.role == "assistant" and not _withdrawn(message)]
    if not replies:
        return {}
    turns = db.execute(
        select(TutorTurn.created_at, TutorTurn.decision, TutorTurn.citations, TutorTurn.provider)
        .join(TutorThread, TutorThread.id == TutorTurn.thread_id)
        .where(TutorTurn.thread_id == thread_id, TutorTurn.user_id == TutorThread.user_id)
        .order_by(TutorTurn.created_at.desc(), TutorTurn.id.desc())
        .limit(THREAD_TURNS + 1)
    ).all()
    by_time: dict[datetime, _SavedAnswer | None] = {}
    for created_at, decision, citations, provider in turns[:THREAD_TURNS]:
        stamp = _as_utc(created_at)
        if stamp in by_time or decision != "answer":
            by_time[stamp] = None
        else:
            by_time[stamp] = _SavedAnswer(citations if isinstance(citations, list) else [], provider)
    # The extra row can invalidate the boundary link but can never supply one.
    if len(turns) > THREAD_TURNS and turns[-1].created_at == turns[-2].created_at:
        by_time[_as_utc(turns[-1].created_at)] = None
    found = {}
    for reply in replies:
        stamp = _as_utc(reply.created_at)
        linked = by_time.get(stamp - MESSAGE_TICK, by_time.get(stamp))
        if linked is not None:
            found[reply.id] = linked
    return found


def _reply_conflicts(db: Session, thread_id: str, messages: list[TutorMessage], package, *,
                     turns: dict[str, _SavedAnswer] | None = None) -> dict[str, list[EvidenceConflict]]:
    """AC-4-6 uses the original positions, including citations now withheld."""
    if package.v1 is None:
        return {}
    if turns is None:
        turns = _reply_turns(db, thread_id, messages)
    return {key: labels for key, turn in turns.items() if (labels := stored_conflicts(turn.citations, package))}


class TutorOrchestrator:
    def __init__(self, assistant: TeachingAssistantService, settings: Settings):
        self.assistant = assistant
        self.settings = settings

    def list_threads(self, db: Session, user: AuthUser) -> list[TutorThreadRead]:
        records = db.scalars(
            select(TutorThread)
            .where(TutorThread.user_id == user.user_id)
            .order_by(TutorThread.updated_at.desc(), TutorThread.id.desc())
            .limit(50)
        ).all()
        return [self._thread_read(record) for record in records]

    def create_thread(self, db: Session, user: AuthUser, title: str | None = None) -> TutorThreadRead:
        thread = TutorThread(id=f"thread-{uuid4()}", user_id=user.user_id, title=(title or "New Tutor thread").strip()[:255])
        db.add(thread)
        db.flush()
        return self._thread_read(thread)

    def read_thread(self, db: Session, user: AuthUser, thread_id: str) -> TutorThreadDetail:
        thread = self._require_thread(db, user, thread_id)
        messages = list(db.scalars(
            select(TutorMessage)
            .where(TutorMessage.thread_id == thread.id)
            .order_by(TutorMessage.created_at.desc(), TutorMessage.id.desc())
            .limit(THREAD_MESSAGES)
        ).all())
        messages.reverse()
        # AC-4-6 where a reply is shown again: its V1.7 labels, whatever EVIDENCE_PANEL_ENABLED says (spec 4.15).
        turns = _reply_turns(db, thread.id, messages)
        conflicts = _reply_conflicts(db, thread.id, messages, get_config_package(self.settings), turns=turns)
        sources = {}
        if any(turn.citations for turn in turns.values()):
            registry = get_corpus_registry(self.settings)
            resolver = SpanResolver(self._store()).for_history(db, (
                raw for turn in turns.values() for raw in turn.citations
            ))
            withheld = sum(is_withheld_unapproved(raw, settings=self.settings, registry=registry)
                           for turn in turns.values() for raw in turn.citations)
            if withheld:
                record_citations("tutor_history", 0, 0, withheld)
            for key, turn in turns.items():
                sources[key] = stored_sources(
                    turn.citations, resolver=resolver, db=db, settings=self.settings, registry=registry,
                )
        result = []
        for message in messages:
            answer = turns.get(message.id)
            generated = claude_tutor.PROVIDER if answer and answer.provider == claude_tutor.PROVIDER else None
            result.append(_message_read(message, conflicts.get(message.id), generated, sources.get(message.id) or None))
        return TutorThreadDetail(**self._thread_read(thread).model_dump(), messages=result)

    def chat(
        self, db: Session, user: AuthUser, payload: AssistantChatRequest, *, presentation_plan: str | None = None,
        allow_generation: bool = True,
    ) -> AssistantChatResponse:
        # P2-12-D-18: while TUTOR_CLAUDE_MODE is grounded the assistant may call Claude, so a new thread is written only
        # after the candidate exists: the turn's transaction holds no pending write during that call.
        generating = allow_generation and claude_tutor.mode_enabled(getattr(self.assistant, "claude_settings", None))
        thread = self._require_thread(db, user, payload.thread_id) if payload.thread_id else None
        new_thread = thread is None
        if new_thread:
            thread = TutorThread(id=f"thread-{uuid4()}", user_id=user.user_id, title=_thread_title(payload.message))

        resolved_query, history = self._resolve_query(db, thread, payload.message, payload.history)
        # Learner state stays out of the assistant until the two-pass tutor exists (AC-1-14, R-41). P2-12-D-18: only
        # while TUTOR_CLAUDE_MODE is grounded does the assistant also get the learner's id, which keys their daily Claude
        # turn count and is never sent.
        # The learner's own message and their earlier ones of the thread choose the lesson passages of that call; it sends
        # that message, with the one earlier question it refers back to, if any (P2-12-D-27), never resolved_query.
        extra = {
            "principal": user.user_id,
            "learner_message": payload.message,
            "previous_messages": self._previous_messages(db, thread),
        } if generating else {}
        candidate = self.assistant.chat(
            resolved_query,
            lesson_slug=payload.lesson_slug,
            page_path=payload.page_path,
            history=history,
            top_k=payload.top_k,
            **extra,
        )

        registry = get_corpus_registry(self.settings)
        package = get_config_package(self.settings)
        generated = self._claude_candidate(candidate)
        # The provider, model and retrieval mode follow the decision delivered: a Claude candidate whose citations no
        # longer resolve is today's abstention and is labelled as one.
        provider, model, retrieval_mode = candidate.provider, candidate.model, candidate.retrieval_mode
        if generated:
            # P2-12-D-18 (an owner override of D-19 for the tutor surface while TUTOR_CLAUDE_MODE is grounded): a
            # validated grounded Claude answer is delivered as written. Its citations are re-checked against the span
            # registry (V1.1, by the guard's own line: DI-427); V1.2 verbatim binding, which a paraphrase always fails, is
            # not applied to it.
            contained = self._claude_contained(candidate)
            if contained.decision != "answer":
                generated = False
                provider, model, retrieval_mode = "none", EXTRACTIVE_MODE, self._extractive_mode(candidate)
        else:
            contained = None
        turn_id = f"turn-{uuid4()}"
        claude_record: LegacyDelivery | None = None
        if generated and self.settings.tutor_ledger_enabled:
            # Codex review of 7e6226f: the record of a Claude answer is prepared before anything is stored or delivered,
            # and must hold every span sent and every citation delivered (ledger.ClaudeRecordIncomplete); when it cannot,
            # the learner gets today's abstention, recorded as today's path, never an answer whose record misses part
            # of its evidence.
            try:
                claude_record = self._legacy_delivery(
                    turn_id, candidate, _claude_ledger_view(contained), registry, provider=provider, model=model,
                    retrieval_mode=retrieval_mode, generator_id=claude_tutor.GENERATOR_ID,
                    retrieval=getattr(candidate, "_sent_retrieval", None))
            except Exception as exc:  # noqa: BLE001 - withheld, not lost: the abstention is recorded instead
                TUTOR_LOGGER.warning("Claude answer withheld: its ledger record is incomplete", extra={FIELDS: {
                    "event": "claude_tutor.failed", "error": type(exc).__name__}})
                generated = False
                provider, model, retrieval_mode = "none", EXTRACTIVE_MODE, self._extractive_mode(candidate)
                contained = ContainedAnswer(answer=ABSTENTION, decision="abstain", reason="claude_record_incomplete")
        if contained is None:
            if candidate.provider == claude_tutor.PROVIDER:
                # A Claude-labelled candidate that is not delivered (the mode switched off after it was written, or no
                # validated outcome attached) is today's containment, and is labelled and recorded as today's path.
                provider, model, retrieval_mode = "none", EXTRACTIVE_MODE, self._extractive_mode(candidate)
            # Decision D-19, enforced here whatever the assistant returned: only verbatim approved spans or
            # an abstention reach the learner, never candidate.answer itself.
            contained = contain_answer(candidate.citations, registry, self._span_registry(), settings=self.settings)
            # Plan Phase 4 L: V1.1 and V1.2 stay enforced on every contained delivery, in every V1_PIPELINE mode (no
            # flag); P2-12-D-18 overrides this only for a validated Claude answer, above. AC-4-6: conflicting
            # quotations are labelled by the evidence panel when it is shown and the package's conflict policy is
            # disclose, else withheld (V1.7); when read_thread shows the stored reply again, and the ledger route its
            # record, each labels it by the package in force at read time.
            contained = guard_contained(contained, store=self._store(), package=package, surface="tutor",
                                        disclosure_shown=self.settings.evidence_panel_enabled).contained
        record_citations("tutor", len(contained.citations), contained.dropped_unresolved, 0)
        # Generation, retrieval and containment are finished. Acquire the owner
        # before either creating a thread or taking the existing thread's row lock.
        lock_local_accounts(db, user.user_id)
        if new_thread:
            db.add(thread)
            db.flush()
        user_message_id = f"message-{uuid4()}"
        # Times are set here, not by the database, so the learner's turns of a thread have a strict order even
        # within one second on SQLite and within one transaction on PostgreSQL (Phase 3 spec M5): the reply follows
        # the question by one microsecond, and a turn follows the thread's latest message (next_message_time).
        now = next_message_time(db, thread.id)
        db.add(TutorMessage(id=user_message_id, thread_id=thread.id, role="user", content=payload.message, created_at=now))
        db.add(
            TutorMessage(
                id=f"message-{uuid4()}",
                thread_id=thread.id,
                role="assistant",
                content=contained.answer,
                created_at=now + MESSAGE_TICK,
            )
        )
        db.add(
            TutorTurn(
                id=turn_id,
                thread_id=thread.id,
                user_id=user.user_id,
                resolved_query=resolved_query,
                retrieval_mode=retrieval_mode,
                provider=provider,
                model=model,
                decision=contained.decision,
                decision_reason=contained.reason,
                citations=[citation.model_dump() for citation in contained.citations],
                claims=[claim.model_dump() for claim in contained.claims],
                corpus_version=registry.corpus_version,
                policy_version=self.settings.grounding_policy_version,
                created_at=now,
                # Whether this turn's delivery is ledgered (spec 18.8 F12): an image that keeps no ledger leaves it
                # null, so a turn it served is never read as a lost record.
                ledger_record_expected=bool(self.settings.tutor_ledger_enabled),
            )
        )
        thread.updated_at = now
        # Text-free identity of the spans this turn cited, so its citations keep resolving (task 2.2).
        persist_cited_spans(db, contained.citations, self._store())
        db.flush()
        response = AssistantChatResponse(
            answer=contained.answer,
            citations=contained.citations,
            retrieval_mode=retrieval_mode,
            provider=provider,
            model=model,
            grounded=contained.grounded,
            thread_id=thread.id,
            turn_id=turn_id,
            decision=contained.decision,
            decision_reason=contained.reason,
            claims=contained.claims,
        )
        # The evidence panel describes a contained answer (extractive only); a Claude answer has none.
        if self.settings.evidence_panel_enabled and not generated:
            response.evidence = build_evidence_panel(
                decision=contained.decision, citations=contained.citations, retrieval_mode=retrieval_mode, settings=self.settings,
                conflicts=panel_conflicts(contained, package),
            )
        response._followups = TurnFollowups(
            legacy=claude_record if generated and claude_record is not None else self._legacy_followup(
                turn_id, candidate, _claude_ledger_view(contained) if generated else contained, registry,
                provider=provider, model=model, retrieval_mode=retrieval_mode,
                generator_id=claude_tutor.GENERATOR_ID if generated else None, generated=generated),
            shadow=self._shadow_followup(turn_id, thread.id, user_message_id, payload.lesson_slug, presentation_plan,
                                         legacy_decision=contained.decision, db=db, learner=user),
        )
        return response

    # --- P2-12-D-18: a grounded Claude answer ---

    def _claude_candidate(self, candidate: AssistantChatResponse) -> bool:
        """Whether this candidate is a validated Claude answer to deliver: provider "anthropic", the outcome the gateway
        module validated attached (never serialised, so no request can forge it), and TUTOR_CLAUDE_MODE grounded now.
        Any other candidate, a provider-labelled one included, is contained as before."""
        outcome = getattr(candidate, "_claude", None)
        return (
            candidate.provider == claude_tutor.PROVIDER
            and outcome is not None
            and outcome.decision == "answer"
            and claude_tutor.mode_enabled(getattr(self.assistant, "claude_settings", None))
        )

    @staticmethod
    def _extractive_mode(candidate: AssistantChatResponse) -> str:
        """The retrieval mode today's path labels a turn with (TeachingAssistantService.chat): the retrieval's mode and
        the extractive generator, in place of a Claude candidate's generator id."""
        mode = getattr(getattr(candidate, "_retrieval", None), "mode", None)
        if not isinstance(mode, str) or not mode:
            suffix = f"-{claude_tutor.GENERATOR_ID}"
            mode = candidate.retrieval_mode.removesuffix(suffix)
        return f"{mode}-{EXTRACTIVE_MODE}"

    def _claude_contained(self, candidate: AssistantChatResponse) -> ContainedAnswer:
        """The delivered form of a Claude answer: its text as written and its cited passages, each of which must still
        resolve in the span registry (it exists, the hash matches, it is public, it is not a video chapter) and be one
        the outcome cited; else today's abstention. guard_claude counts and logs a withheld answer."""
        outcome = candidate._claude
        citations = list(candidate.citations)
        if guard_claude(candidate.answer, citations, set(outcome.cited_span_ids), self._span_registry()) is not None:
            return ContainedAnswer(answer=ABSTENTION, decision="abstain", reason="claude_citation_unresolved")
        return ContainedAnswer(answer=candidate.answer, decision="answer", reason=outcome.reason, citations=citations,
                               claims=[], grounded=False)

    # --- Phase 3 follow-ups: prepared here, run by the route after the commit (tutor_followups) ---

    def _legacy_followup(
        self, turn_id: str, candidate: AssistantChatResponse, contained: ContainedAnswer, registry: CorpusRegistry, *,
        provider: str | None = None, model: str | None = None, retrieval_mode: str | None = None, generator_id: str | None = None,
        generated: bool = False,
    ) -> LegacyDelivery | LegacyPreparationFailed | None:
        """The turn's legacy record, prepared before the commit. Nothing is counted here: the route's
        run_turn_followups counts the attempt (and a preparation failure) only once the turn has committed, so a turn
        that rolls back never lowers the ledger coverage SLI (spec 18.7 E5). provider, model and retrieval_mode are the
        delivered decision's (the candidate's when not given); generator_id names a delivered Claude answer's generator
        (claude-grounded-v1), None on today's contained path. generated says the Claude answer itself is delivered: only
        then is the evidence the passages sent to Claude; else it is the quotation gate's retrieval (today's record)."""
        if not self.settings.tutor_ledger_enabled:
            return None
        retrieval = getattr(candidate, "_sent_retrieval" if generated else "_retrieval", None)
        try:
            return self._legacy_delivery(turn_id, candidate, contained, registry, provider=provider, model=model,
                                         retrieval_mode=retrieval_mode, generator_id=generator_id, retrieval=retrieval)
        except Exception as exc:  # noqa: BLE001 - a lost record is counted after the commit (plan L stop); the answer is unchanged
            return preparation_failed(exc, contained=contained, retrieval=retrieval, surface="tutor")

    def _legacy_delivery(self, turn_id: str, candidate: AssistantChatResponse, contained: ContainedAnswer, registry: CorpusRegistry, *,
                         provider: str | None = None, model: str | None = None, retrieval_mode: str | None = None,
                         generator_id: str | None = None, retrieval=None) -> LegacyDelivery:
        store = self._store()
        return legacy_delivery_for(
            response_id=turn_id,
            contained=contained,
            retrieval=retrieval if retrieval is not None and isinstance(getattr(retrieval, "results", None), list) else None,
            store=store,
            registry=registry,
            retrieval_mode=retrieval_mode if retrieval_mode is not None else candidate.retrieval_mode,
            provider=provider if provider is not None else candidate.provider,
            model=model if model is not None else candidate.model,
            policy_version=self.settings.grounding_policy_version,
            surface="legacy",
            generator_id=generator_id,
            prompt_sha256=getattr(getattr(candidate, "_claude", None), "prompt_sha256", None) if generator_id else None,
        )

    def _shadow_followup(
        self, turn_id: str, thread_id: str, user_message_id: str, lesson_slug: str | None, presentation_plan: str | None,
        *, legacy_decision: str | None = None, db: Session | None = None, learner: AuthUser | None = None,
    ) -> ShadowJob | None:
        try:
            package = get_config_package(self.settings)
            if effective_mode(self.settings, package) != "shadow" or package.tutor_pipeline is None:
                return None
            if self.settings.learner_planner == "shadow" and db is not None and learner is not None:
                from sqlalchemy import text
                from app.services.learner_record_shadow import PLANNER_BUDGET_MS, planner_clock, shadow_presentation

                try:
                    started = planner_clock()
                    with db.begin_nested():
                        connection = db.connection()
                        if connection.dialect.name == "postgresql":
                            previous = connection.execute(text("SHOW statement_timeout")).scalar_one()
                            connection.execute(text("SELECT set_config('statement_timeout', :limit, true)"),
                                               {"limit": f"{PLANNER_BUDGET_MS}ms"})
                        proposed = shadow_presentation(
                            db, learner.provider, learner.user_id, tuple(self._store().lessons),
                            package.tutor_pipeline.default_plan,
                        )
                        if (planner_clock() - started) * 1000 > PLANNER_BUDGET_MS:
                            raise TimeoutError("Shadow planner budget exceeded.")
                        if connection.dialect.name == "postgresql":
                            connection.execute(text("SELECT set_config('statement_timeout', :limit, true)"),
                                               {"limit": previous})
                    TUTOR_LOGGER.info("Learner planner shadow", extra={FIELDS: {
                        "event": "learner.planner.shadow", "plan_id": proposed.plan_id,
                    }})
                except Exception as exc:  # A planner fault cannot alter the evidence job.
                    TUTOR_LOGGER.warning("Learner planner degraded", extra={FIELDS: {
                        "event": "learner.planner.degraded", "error": type(exc).__name__,
                    }})
            plan_id = presentation_plan or package.tutor_pipeline.default_plan
            return ShadowJob(
                shadow_response_id=f"shadow-{uuid4()}",
                shadowed_response_id=turn_id,
                thread_id=thread_id,
                user_message_id=user_message_id,
                lesson_slug=lesson_slug,
                presentation=PresentationPlan(plan_id=plan_id, source="request" if presentation_plan else "default"),
                legacy_decision=legacy_decision if legacy_decision in ("answer", "abstain") else None,
            )
        except Exception as exc:  # noqa: BLE001 - the shadow never changes the learner's answer
            TWO_PASS_METRICS.failed("pipeline")
            TUTOR_LOGGER.error(
                "Two-pass shadow run failed", extra={FIELDS: {"event": "tutor.two_pass.shadow_failed", "step": "prepare", "error": type(exc).__name__}}
            )
            return None

    def run_shadow(self, job: ShadowJob) -> None:
        """The background task the route schedules after the response is sent. Never raises."""
        run_shadow_job(job, pipeline_factory=self._pipeline, settings=self.settings)

    def _pipeline(self):
        if isinstance(self.assistant, TeachingAssistantService):
            return self.assistant.pipeline
        from app.services.store import get_retrieval_engine
        from app.services.tutor_pipeline.pipeline import TwoPassPipeline

        return TwoPassPipeline(get_retrieval_engine(), self.settings)

    def _store(self):
        engine = getattr(self.assistant, "retrieval_engine", None)
        if engine is not None and getattr(engine, "store", None) is not None:
            return engine.store
        from app.services.store import get_course_store

        return get_course_store()

    def _span_registry(self):
        return self._store().span_registry

    def _resolve_query(
        self,
        db: Session,
        thread: TutorThread,
        message: str,
        supplied_history: list[AssistantChatMessage],
    ) -> tuple[str, list[AssistantChatMessage]]:
        stored = db.scalars(
            select(TutorMessage)
            .where(TutorMessage.thread_id == thread.id)
            .order_by(TutorMessage.created_at.desc(), TutorMessage.id.desc())
            .limit(8)
        ).all()
        stored.reverse()
        # A withheld reply never feeds a new turn (R-16).
        history = [
            AssistantChatMessage(role=record.role, content=record.content)
            for record in stored
            if record.role == "user" or (record.role == "assistant" and not _withdrawn(record))
        ]
        if not history:
            history = supplied_history[-8:]
        previous_user = next((record.content for record in reversed(stored) if record.role == "user"), None)
        normalized = " ".join(message.split())
        looks_like_follow_up = len(normalized.split()) <= 8 or normalized.lower().startswith(("why", "how", "what about", "and "))
        if previous_user and looks_like_follow_up:
            return f"Previous question: {previous_user}\nFollow-up question: {normalized}", history
        return normalized, history

    @staticmethod
    def _previous_messages(db: Session, thread: TutorThread) -> list[str]:
        """The learner's earlier messages of the thread, latest first."""
        return list(db.scalars(
            select(TutorMessage.content)
            .where(TutorMessage.thread_id == thread.id, TutorMessage.role == "user")
            .order_by(TutorMessage.created_at.desc(), TutorMessage.id.desc())
            .limit(THREAD_MESSAGES)
        ).all())

    @staticmethod
    def _thread_read(thread: TutorThread) -> TutorThreadRead:
        return TutorThreadRead(id=thread.id, title=thread.title, created_at=thread.created_at, updated_at=thread.updated_at)

    @staticmethod
    def _require_thread(db: Session, user: AuthUser, thread_id: str) -> TutorThread:
        thread = db.get(TutorThread, thread_id)
        if thread is None or thread.user_id != user.user_id:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tutor thread not found.")
        return thread
