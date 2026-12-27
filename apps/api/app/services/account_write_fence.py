"""Serialize short local-account writes with erasure, including first use without a learner guard."""

from collections.abc import Iterable
import re

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db_models import UserAccount
from app.services.erasure import USER_KEY_COLUMNS


# Registration issues acct-{uuid4()}. Identity comes from authentication, never from this test.
LOCAL_ACCOUNT = re.compile(r"acct-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def begin_sqlite_write(db: Session) -> None:
    """SQLite ignores FOR UPDATE. Take the writer slot before checking existence."""
    if db.get_bind().dialect.name == "sqlite":
        connection = db.connection()
        if not connection.connection.driver_connection.in_transaction:
            connection.exec_driver_sql("BEGIN IMMEDIATE")


def lock_local_accounts(
    db: Session, *owners: str | None, provider: str | None = None, projection: bool = False, project: bool = False,
) -> None:
    """Call before dependent locks and Core writes. Never hold this over a model call or a socket."""
    if _missing_accounts(db, owners, provider, projection, project):
        raise HTTPException(401, "Authentication required.")


def local_owners(db: Session, owners: Iterable[str | None], provider: str | None = None) -> set[str]:
    authenticated = db.info.get("local_account_id")
    return {owner for owner in owners if owner and (
        provider == "local" or owner == authenticated or LOCAL_ACCOUNT.fullmatch(owner)
    )}


def missing_projection_accounts(db: Session, owners: set[str]) -> set[str]:
    """Only the public lists can omit someone else's missing account."""
    absent = _missing_accounts(db, owners, None, True, False)
    if db.info.get("local_account_id") in absent:
        raise HTTPException(401, "Authentication required.")
    return absent


def _missing_accounts(db: Session, owners: Iterable[str | None], provider: str | None, projection: bool, project: bool) -> set[str]:
    pending = local_owners(db, owners, provider)
    if not pending:
        return set()
    transaction = db.get_nested_transaction() or db.get_transaction() or db.begin()
    previous, held = db.info.get("account_write_locks", (None, None))
    if previous is not transaction:
        held = set()
        db.info["account_write_locks"] = (transaction, held)
    pending -= held
    if not pending:
        return set()

    connection = db.connection()
    if project and connection.dialect.name == "postgresql":
        connection.exec_driver_sql("SET LOCAL lock_timeout = '2s'")
    # Class-level before_flush runs before the request's session listener. Preserve
    # principal -> account -> child here too. Handle projections guard their own authors.
    writer = db.info.get("learner_writer")
    if writer is not None and not projection:
        writer.lock(db)
    begin_sqlite_write(db)
    # A Core connection avoids re-entering the request's FOR UPDATE listener.
    key = UserAccount.user_id
    found = connection.scalars(
        select(key).where(key.in_(sorted(pending))).order_by(key).with_for_update(read=True, key_share=True)
    ).all()
    held.update(found)
    return pending.difference(found)


def fence_flush(db: Session) -> None:
    owners = set()
    projection = True
    for row in (*db.new, *db.dirty):
        if isinstance(row, UserAccount) and row in db.new:
            continue
        table = row.__table__
        if table.name != "public_handles":
            projection = False
        for name in USER_KEY_COLUMNS:
            if name in table.c:
                owners.add(getattr(row, name))
    lock_local_accounts(db, *owners, projection=projection)
