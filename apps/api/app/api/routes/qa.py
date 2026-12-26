from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.auth import AuthUser, get_current_user
from app.core.db import get_db
from app.core.config import get_settings
from app.core.config_package import get_config_package
from app.core.rate_limit import limiter
from app.db_models import QAInteraction
from app.core.corpus_governance import get_corpus_registry
from app.schemas import Citation, LabelledSource, QAHistoryItem, QARequest, QAResponse
from app.services.answer_history import WITHDRAWN_ANSWER, stored_before_containment
from app.services.evidence_panel import stored_conflicts
from app.services.ledger import LegacyDelivery, LegacyPreparationFailed, record_legacy_delivery
from app.services.provenance import is_withheld_unapproved, stored_sources
from app.services.span_resolver import SpanResolver
from app.services.retrieval_metrics import record_citations
from app.services.span_store import persist_cited_spans
from app.services.store import get_course_store, get_qa_engine, get_span_resolver
from app.services.text_utils import sanitize_user_text

router = APIRouter(prefix="/qa", tags=["qa"])


@router.post("/ask", response_model=QAResponse)
@limiter.limit(lambda: get_settings().qa_ask_rate_limit)
def ask_question(
    request: Request,
    response: Response,
    payload: QARequest,
    db: Session = Depends(get_db),
    user: AuthUser = Depends(get_current_user),
):
    question = sanitize_user_text(payload.question)
    if not question:
        raise HTTPException(status_code=422, detail="Question cannot be empty.")
    response = get_qa_engine().ask(question, payload.lesson_slug, payload.top_k)
    db.add(
        QAInteraction(
            user_id=user.user_id,
            lesson_slug=payload.lesson_slug,
            question=question,
            answer=response.answer,
            citations=[citation.model_dump() for citation in response.citations],
        )
    )
    # Text-free identity of the cited spans, so these citations keep resolving (task 2.2).
    persist_cited_spans(db, response.citations, get_course_store())
    db.commit()
    # Plan task 3.8 / F-1: the delivery's ledger record, after the commit and before the answer leaves; bounded and
    # fail-open (ledger.record_legacy_delivery never raises and never changes the response). The attempt is counted
    # there, so an answer whose commit fails is never an attempt (spec 18.7 E5).
    delivery = getattr(response, "_ledger", None)
    if isinstance(delivery, (LegacyDelivery, LegacyPreparationFailed)):
        record_legacy_delivery(delivery)
    return response


@router.get("/history", response_model=list[QAHistoryItem])
def read_question_history(
    lesson_slug: str | None = None,
    limit: Annotated[int, Query(ge=1, le=20)] = 5,
    offset: Annotated[int, Query(ge=0)] = 0,
    db: Session = Depends(get_db),
    user: AuthUser = Depends(get_current_user),
):
    filters = [QAInteraction.user_id == user.user_id]
    if lesson_slug:
        filters.append(QAInteraction.lesson_slug == lesson_slug)
    records = db.scalars(
        select(QAInteraction)
        .where(*filters)
        .order_by(QAInteraction.created_at.desc(), QAInteraction.id.desc())
        .offset(min(offset, 2**63 - 1)).limit(limit)
    ).all()
    entries = [raw for row in records if not stored_before_containment(row.created_at)
               and isinstance(row.citations, list) for raw in row.citations]
    resolver = get_span_resolver().for_history(db, entries) if entries else None
    return [_history_item(record, db, resolver=resolver) for record in records]


def _history_item(record: QAInteraction, db: Session, *, resolver: SpanResolver | None = None) -> QAHistoryItem:
    # An answer the uncontained build stored is withheld with its citations; the question stays (R-16).
    withdrawn = stored_before_containment(record.created_at)
    citations = []
    sources = []
    conflicts = None
    if not withdrawn and isinstance(record.citations, list) and record.citations:
        # Dual-read (plan Phase 2 G): v0/v1 citations come back labelled legacy_unresolved, never as resolved
        # (AC-2-3), and a governed build withholds citations of items the manifest does not approve ([R13]).
        settings = get_settings()
        registry = get_corpus_registry(settings)
        stored = record.citations
        reader = resolver or get_span_resolver().for_history(db, stored)
        sources = stored_sources(stored, resolver=reader, db=db, settings=settings, registry=registry)
        # Preserve the existing flat projection, including its original schema and near_floor value.
        citations = [
            Citation(**entry.citation.model_dump(exclude={"near_floor"}), near_floor=entry.citation.near_floor)
            for entry in sources if isinstance(entry, LabelledSource)
        ]
        withheld = sum(1 for raw in stored if is_withheld_unapproved(raw, settings=settings, registry=registry))
        if withheld:
            record_citations("qa_history", 0, 0, withheld)
        # AC-4-6 where the answer is shown again: the V1.7 labels of its quotations (positions in the stored order,
        # which the answer's [n] numbering follows), whatever EVIDENCE_PANEL_ENABLED says (Phase 4 spec 4.15).
        conflicts = stored_conflicts(stored, get_config_package(settings))
    return QAHistoryItem(
        id=record.id,
        lesson_slug=record.lesson_slug,
        question=record.question,
        answer=WITHDRAWN_ANSWER if withdrawn else record.answer,
        citations=citations,
        sources=sources or None,
        created_at=record.created_at,
        withdrawn=withdrawn,
        conflicts=conflicts,
    )
