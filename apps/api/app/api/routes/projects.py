from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Path, Query
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.core.auth import AuthUser, get_current_user
from app.core.db import get_db
from app.core.exception_text import sqlstate
from app.db_models import UserAccount
from app.schemas import PeerReviewCreate, PeerReviewRead, ProjectBrief, ProjectSubmissionCreate, ProjectSubmissionRead, ReviewQueueItem
from app.services.project_submission_attempts import submit_once
from app.services.project_studio import (
    begin_sqlite_project_write,
    create_project_submission,
    list_project_catalog,
    list_review_queue,
    list_user_submissions,
    retract_project_submission,
    submit_peer_review,
)


router = APIRouter(prefix="/projects", tags=["projects"])


@router.get("/catalog", response_model=list[ProjectBrief])
def read_project_catalog(db: Session = Depends(get_db)):
    return list_project_catalog(db)


@router.get("/my-submissions", response_model=list[ProjectSubmissionRead])
def read_user_project_submissions(
    limit: Annotated[int, Query(ge=1, le=50)] = 12,
    offset: Annotated[int, Query(ge=0)] = 0,
    db: Session = Depends(get_db),
    user: AuthUser = Depends(get_current_user),
):
    return list_user_submissions(db, user.user_id, limit=limit, offset=offset)


@router.get("/review-queue", response_model=list[ReviewQueueItem])
def read_project_review_queue(
    limit: Annotated[int, Query(ge=1, le=25)] = 8,
    offset: Annotated[int, Query(ge=0)] = 0,
    db: Session = Depends(get_db),
    user: AuthUser = Depends(get_current_user),
):
    return list_review_queue(db, user.user_id, limit=limit, offset=offset)


def _lock_local_writer(db: Session, user: AuthUser) -> None:
    # Authentication can precede account deletion. Fence new submissions and outgoing reviews
    # even when Phase 8 is off. On PostgreSQL the shared lock covers only this account.
    if user.provider != "local":
        return
    begin_sqlite_project_write(db)
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SET LOCAL lock_timeout = '2s'"))
    account = select(UserAccount.user_id).where(UserAccount.user_id == user.user_id)
    if db.scalar(account.with_for_update(read=True, key_share=True)) is None:
        raise HTTPException(401, "Authentication required.")


@router.post("/submissions", response_model=ProjectSubmissionRead)
def create_submission(
    payload: ProjectSubmissionCreate,
    db: Session = Depends(get_db),
    user: AuthUser = Depends(get_current_user),
    idempotency_key: Annotated[list[str] | None, Header(alias="Idempotency-Key")] = None,
):
    try:
        _lock_local_writer(db, user)
        if idempotency_key is not None:
            return submit_once(db, user.user_id, idempotency_key, payload)
        return create_project_submission(db, user.user_id, payload)
    except DBAPIError as exc:
        if idempotency_key is not None or sqlstate(exc) != "55P03":
            raise
        raise HTTPException(503, "This submission is busy. Try again.", headers={"Retry-After": "1"}) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/reviews", response_model=PeerReviewRead)
def create_peer_review(
    payload: PeerReviewCreate,
    db: Session = Depends(get_db),
    user: AuthUser = Depends(get_current_user),
):
    try:
        _lock_local_writer(db, user)
        return submit_peer_review(
            db,
            user.user_id,
            payload.submission_id,
            payload.rubric_scores,
            payload.feedback,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except DBAPIError as exc:
        # The lock timeout ended the transaction, so no review was saved.
        if sqlstate(exc) != "55P03":
            raise
        raise HTTPException(503, "This submission is busy. Try again.", headers={"Retry-After": "1"}) from exc


@router.delete("/submissions/{submission_id}", response_model=ProjectSubmissionRead)
def retract_submission(
    submission_id: Annotated[int, Path(ge=1, le=2_147_483_647)],  # project_submissions.id is a 32-bit INTEGER
    db: Session = Depends(get_db),
    user: AuthUser = Depends(get_current_user),
):
    try:
        return retract_project_submission(db, user.user_id, submission_id)
    except DBAPIError as exc:
        if sqlstate(exc) != "55P03":
            raise
        raise HTTPException(503, "This submission is busy. Try again.", headers={"Retry-After": "1"}) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
