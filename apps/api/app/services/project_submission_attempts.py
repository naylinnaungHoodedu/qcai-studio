"""Retry receipts for project submissions live and die with their owning rows."""

from hashlib import sha256
import json
import re
import sqlite3

from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, TimeoutError as PoolTimeout
from sqlalchemy.orm import Session

from app.services.account_write_fence import lock_local_accounts
from app.core.db import ConnectTimeout
from app.db_models import ProjectSubmission
from app.schemas import ProjectSubmissionCreate, ProjectSubmissionRead
from app.services.learner_record_lock import insert_for
from app.services.project_studio import project_submission_read, project_submission_values


_UUID4 = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")


# Freeze this order. For a future optional field append its value only when
# different from its default, so existing receipt bytes remain reproducible.
BODY_FIELDS = ("project_slug", "title", "solution_summary", "implementation_notes", "confidence_level")


def _fingerprints(user_id: str, headers: list[str], payload: ProjectSubmissionCreate) -> tuple[str, str]:
    if len(headers) != 1 or not _UUID4.fullmatch(headers[0]):
        raise HTTPException(422, {"code": "invalid_project_submission_key"})
    # Freeze the field order and include validated defaults, before any text sanitization.
    body = json.dumps(
        [getattr(payload, name) for name in BODY_FIELDS],
        ensure_ascii=True, separators=(",", ":"),
    )
    return (
        sha256(b"qcai-project-key-v1:" + json.dumps([user_id, headers[0]], separators=(",", ":")).encode("ascii")).hexdigest(),
        sha256(b"qcai-project-body-v1:" + body.encode("ascii")).hexdigest(),
    )


class ReceiptUnavailable(RuntimeError):
    """No row was visible after the insert or conflict. Do not commit this request."""


def submission_busy(exc: Exception, code: str | None) -> bool:
    """Only classify a known database or pool failure. A bare OS error is ambiguous.

    At connect, psycopg can omit SQLSTATE even for 53300 or 57P03, so an otherwise
    unclassified failure stays a 500 without inspecting driver text.
    """
    if isinstance(exc, (ReceiptUnavailable, PoolTimeout, ConnectTimeout)):
        return True
    if not isinstance(exc, DBAPIError):
        return False
    if exc.connection_invalidated or isinstance(exc.orig, ConnectTimeout):
        return True
    number = getattr(exc.orig, "sqlite_errorcode", 0)
    return code in {"55P03", "40001", "40P01", "53300", "57P03"} or (
        isinstance(number, int) and number & 255 in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
    )


def submit_once(
    db: Session,
    user_id: str,
    headers: list[str],
    payload: ProjectSubmissionCreate,
) -> ProjectSubmissionRead:
    key, body = _fingerprints(user_id, headers, payload)
    lookup = select(ProjectSubmission).where(
        ProjectSubmission.user_id == user_id, ProjectSubmission.request_key_sha256 == key,
    ).execution_options(populate_existing=True)
    # The request session closes on exit and preserves the original exception.
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SET LOCAL lock_timeout = '2s'"))
    # A read-only replay would otherwise skip the session's pre-write erasure guard.
    writer = db.info.get("learner_writer")
    if writer is not None:
        writer.lock(db)
    # Direct service calls also need the owner before the receipt lookup.
    lock_local_accounts(db, user_id)
    row = db.scalar(lookup)
    if row is None:
        # Catalogue membership and feedback are needed only for new work. On a
        # competing insert the database waits for its commit or takes over on rollback.
        statement = insert_for(db)(ProjectSubmission).values(
            **project_submission_values(user_id, payload), request_key_sha256=key, request_body_sha256=body,
        ).on_conflict_do_nothing(index_elements=["user_id", "request_key_sha256"])
        db.execute(statement)
        row = db.scalar(lookup)
    if row is None:
        raise ReceiptUnavailable()
    if row.request_body_sha256 != body:
        raise HTTPException(422, {"code": "project_submission_key_conflict"})
    result = project_submission_read(db, row)
    db.commit()
    return result
