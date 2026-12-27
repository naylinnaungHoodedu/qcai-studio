from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Path, Query
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.services.account_write_fence import lock_local_accounts
from app.core.auth import AuthUser, get_current_user
from app.core.db import get_db
from app.core.exception_text import sqlstate
from app.schemas import PeerReviewCreate, PeerReviewRead, ProjectBrief, ProjectSubmissionCreate, ProjectSubmissionRead, ReviewQueueItem
from app.services.project_submission_attempts import submit_once
from app.services.project_studio import (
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


@router.post("/submissions", response_model=ProjectSubmissionRead)
def create_submission(
    payload: ProjectSubmissionCreate,
    db: Session = Depends(get_db),
    user: AuthUser = Depends(get_current_user),
    idempotency_key: Annotated[list[str] | None, Header(alias="Idempotency-Key")] = None,
):
    try:
        lock_local_accounts(db, user.user_id, provider=user.provider, project=True)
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
        lock_local_accounts(db, user.user_id, provider=user.provider, project=True)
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
