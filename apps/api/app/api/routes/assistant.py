from collections.abc import Callable
from datetime import UTC, datetime

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.auth import AuthUser, get_current_user, require_bearer_subject, require_verified_principal
from app.core.config import Settings, get_settings
from app.core.db import get_db
from app.core.config_package import get_config_package
from app.core.rate_limit import limiter
from app.db_models import QAInteraction
from app.gateway import claude_tutor
from app.schemas import AssistantChatRequest, AssistantChatResponse, TutorThreadCreate, TutorThreadDetail, TutorThreadRead, TutorTurnResponse
from app.services import provider_attempts, turn_idempotency
from app.services.learner_record_lock import guard_request_writes
from app.services.span_store import persist_cited_spans
from app.services.store import get_course_store, get_tutor_orchestrator
from app.services.text_utils import sanitize_user_text
from app.services.tutor_followups import run_turn_followups


router = APIRouter(prefix="/assistant", tags=["assistant"])

# One rate-limit window for every path that delivers a tutor turn (spec 18.10 H5): POST /assistant/chat and
# POST /tutor/turns both run deliver_tutor_turn, and slowapi keeps one window per endpoint unless they share a
# scope, so a client alternating the two got twice the budget (as the /spans alias did, 18.4). The rate is
# ASSISTANT_CHAT_RATE_LIMIT, the production route's own limit, so /assistant/chat keeps its budget; requests to
# POST /tutor/turns, which answers 404 outside development, count against the same window.
TUTOR_TURN_RATE_LIMIT_SCOPE = "tutor-turn"


def tutor_turn_rate_limit() -> str:
    return get_settings().assistant_chat_rate_limit


def require_tutor_learner_subject(user: AuthUser, settings: Settings) -> None:
    if settings.learner_planner == "shadow" and settings.tutor_ledger_enabled and settings.two_pass_tutor in {"shadow", "on"}:
        require_bearer_subject(user)


def deliver_tutor_turn(
    request: Request,
    response: Response,
    payload: AssistantChatRequest,
    background_tasks: BackgroundTasks,
    db: Session,
    user: AuthUser,
    *,
    presentation_plan: str | None = None,
    before_commit: Callable[[AssistantChatResponse], None] | None = None,
) -> AssistantChatResponse:
    """One tutor turn as /assistant/chat has always delivered it, then its Phase 3 follow-ups after the commit:
    the legacy ledger record (bounded, fail-open) and, in shadow mode, the two-pass run as a background task.
    before_commit (POST /tutor/turns with an Idempotency-Key) adds rows to the turn's own transaction, so a turn and
    its idempotency record commit together or not at all."""
    orchestrator = get_tutor_orchestrator()
    extra = {"presentation_plan": presentation_plan} if presentation_plan is not None else {}
    raw_key = request.headers.get(turn_idempotency.IDEMPOTENCY_HEADER)
    if provider_attempts.current.get() is None:
        policy = get_settings()
        if policy.tutor_provider_attempts_enabled:
            extra["allow_generation"] = False
            response.headers["x-tutor-submission-status"] = "refresh-required"
        elif (policy.tutor_provider_attempts_cutover is not None or provider_attempts.cutover_observed()
              or provider_attempts.uuid7(raw_key) is not None):
            # Attempt-aware rollback can serve contained responses to fresh v7 keys, never an unfenced paid call.
            extra["allow_generation"] = False
            response.headers["x-tutor-submission-status"] = "replay-only"
    # P2-12-D-18: a Claude call's deadline counts from when the API received this request (set by main.log_http_request),
    # so retrieval and thread work before the call shorten it and the whole turn stays under the web proxy's 45 s.
    with claude_tutor.turn_clock(getattr(request.state, "monotonic_started", None)):
        assistant_response = orchestrator.chat(db, user, payload, **extra)
    db.add(
        QAInteraction(
            user_id=user.user_id,
            lesson_slug=payload.lesson_slug,
            question=payload.message,
            answer=assistant_response.answer,
            citations=[citation.model_dump() for citation in assistant_response.citations],
        )
    )
    # Idempotent: the tutor already registered the spans it cited (task 2.2).
    persist_cited_spans(db, assistant_response.citations, get_course_store())
    if before_commit is not None:
        before_commit(assistant_response)
    db.commit()
    run_turn_followups(assistant_response, orchestrator, background_tasks)
    response.headers["x-assistant-provider"] = assistant_response.provider
    response.headers["x-assistant-model"] = assistant_response.model
    return assistant_response


def paid_submission(request, response, payload, background_tasks, db, user, *, key, issued, route, presentation_plan=None):
    require_verified_principal(user)
    try:
        owner = provider_attempts.claim(db, user, key, issued, route, payload, presentation_plan, datetime.now(UTC), get_settings())
    except SQLAlchemyError as exc:
        db.rollback()
        raise provider_attempts.unavailable() from exc
    if isinstance(owner, Response):
        return owner
    guard_request_writes(db, owner.writer)
    serialized = None

    def remember(result):
        nonlocal serialized
        body = TutorTurnResponse(**result.model_dump(), delivery="legacy") if route == "/tutor/turns" else result
        serialized = body.model_dump_json()
        owner.publish(db, result.turn_id, serialized, result.provider)

    try:
        with owner.active():
            deliver_tutor_turn(request, response, payload, background_tasks, db, user,
                               before_commit=remember, presentation_plan=presentation_plan)
    except Exception as exc:
        db.rollback()
        try:
            terminal = owner.publication_failed()
        except SQLAlchemyError as recovery_error:
            raise provider_attempts.unavailable() from recovery_error
        if isinstance(exc, HTTPException) and exc.status_code < 500:
            raise
        if terminal is not None:
            raise terminal from exc
        if isinstance(exc, HTTPException):
            raise
        raise provider_attempts.unavailable() from exc
    return provider_attempts.replay_response(serialized)


@router.post("/chat", response_model=AssistantChatResponse)
@limiter.shared_limit(tutor_turn_rate_limit, scope=TUTOR_TURN_RATE_LIMIT_SCOPE)
def chat_with_teaching_assistant(
    request: Request,
    response: Response,
    payload: AssistantChatRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    user: AuthUser = Depends(get_current_user),
):
    require_tutor_learner_subject(user, get_settings())
    clean_message = sanitize_user_text(payload.message)
    if not clean_message:
        raise HTTPException(status_code=422, detail="Message cannot be empty.")
    clean = payload.model_copy(update={"message": clean_message})
    key = request.headers.get(turn_idempotency.IDEMPOTENCY_HEADER)
    enabled = get_settings().tutor_provider_attempts_enabled
    if enabled or provider_attempts.uuid7(key) is not None:
        key = turn_idempotency.parse_key(key, get_config_package().tutor_pipeline)
        issued = provider_attempts.issued_at(key, datetime.now(UTC))
        if issued is not None and (enabled or provider_attempts.tracked(db, key)):
            return paid_submission(request, response, clean, background_tasks, db, user,
                                   key=key, issued=issued, route="/assistant/chat")
    return deliver_tutor_turn(request, response, clean, background_tasks, db, user)


@router.get("/threads", response_model=list[TutorThreadRead])
def list_tutor_threads(
    db: Session = Depends(get_db),
    user: AuthUser = Depends(get_current_user),
):
    return get_tutor_orchestrator().list_threads(db, user)


@router.post("/threads", response_model=TutorThreadRead, status_code=201)
def create_tutor_thread(
    payload: TutorThreadCreate,
    db: Session = Depends(get_db),
    user: AuthUser = Depends(get_current_user),
):
    thread = get_tutor_orchestrator().create_thread(db, user, payload.title)
    db.commit()
    return thread


@router.get("/threads/{thread_id}", response_model=TutorThreadDetail)
def read_tutor_thread(
    thread_id: str,
    db: Session = Depends(get_db),
    user: AuthUser = Depends(get_current_user),
):
    return get_tutor_orchestrator().read_thread(db, user, thread_id)
