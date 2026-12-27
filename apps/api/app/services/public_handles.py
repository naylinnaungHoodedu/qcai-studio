from collections.abc import Iterable
import re
import secrets

from fastapi import HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.services.account_write_fence import LOCAL_ACCOUNT, lock_local_accounts, missing_projection_accounts
from app.core.client_identity import AUTH0_LEGACY_FALLBACK, is_legacy_auth0_fallback
from app.core.config import get_settings
from app.db_models import ArenaProfile, BuilderShare, LearnerWriteGuard, ProjectSubmission, PublicHandle, UserAccount
from app.services.learner_record_lock import guard_key, guard_key_expression, guard_order, insert_for, lock_learner_write, phase8_writes_enabled

# Seeded audit personas are fictional and already listed on the public audit-fixtures page.
PUBLIC_FIXTURE_ID_PATTERN = re.compile(r"fixture-ac-\d{2}", re.IGNORECASE)


def _new_handle() -> str:
    return f"learner-{secrets.token_hex(6)}"


def _lock_projection(db: Session, user_id: str) -> None:
    writer = db.info.get("learner_writer")
    if writer is not None and writer.identifier == user_id:
        writer.lock(db)
        return
    # Older public rows can carry a shared Auth0 placeholder. It never owns a Phase 8 lock.
    if is_legacy_auth0_fallback(user_id):
        return
    lock_learner_write(db, user_id)
    guard = db.get(LearnerWriteGuard, guard_key(user_id), populate_existing=True)
    if guard.erasure_epoch is not None:
        # A retained principal may have reopened their write guard while a public read still holds erased rows.
        visible = or_(
            select(ArenaProfile.id).where(ArenaProfile.player_id == user_id).exists(),
            select(BuilderShare.id).where(BuilderShare.user_id == user_id).exists(),
            select(ProjectSubmission.id).where(ProjectSubmission.user_id == user_id).exists(),
        )
        if not db.scalar(select(visible)):
            raise HTTPException(409, "Public learner activity is no longer available.")


def available_author(db: Session, owner):
    """Exclude unavailable authors before pagination, even if they already have a handle."""
    local = owner.regexp_match(f"^{LOCAL_ACCOUNT.pattern}$")
    if caller := db.info.get("local_account_id"):
        local = or_(local, owner == caller)
    present = ~local | select(UserAccount.user_id).where(UserAccount.user_id == owner).exists()
    if not phase8_writes_enabled(get_settings()):
        return present
    erased = select(LearnerWriteGuard.key_digest).where(
        LearnerWriteGuard.key_digest == guard_key_expression(db, owner), LearnerWriteGuard.erased.is_(True)
    ).exists()
    return present & or_(owner == AUTH0_LEGACY_FALLBACK, func.trim(owner) == "", ~erased)


def _assign_handles(db: Session, owners: set[str]) -> dict[str, str]:
    # Overlapping lists acquire conflicts in one order. Read the stored winners in this transaction.
    db.execute(insert_for(db)(PublicHandle).values(
        [{"user_id": owner, "handle": _new_handle()} for owner in sorted(owners)]
    ).on_conflict_do_nothing(index_elements=[PublicHandle.user_id]))
    return dict(db.execute(select(PublicHandle.user_id, PublicHandle.handle).where(PublicHandle.user_id.in_(owners))).all())


def public_handles(db: Session, user_ids: Iterable[str], *, omit_unavailable: bool = False) -> dict[str, str]:
    """Map internal ids to stable public handles, assigning a random handle on first use."""
    wanted = set(user_ids)
    caller = db.info.get("local_account_id") or getattr(db.info.get("learner_writer"), "identifier", None)
    guarded = phase8_writes_enabled(get_settings())
    handles = {user_id: user_id for user_id in wanted if PUBLIC_FIXTURE_ID_PATTERN.fullmatch(user_id)}
    missing = wanted - handles.keys()
    if not missing:
        return handles

    for row in db.scalars(select(PublicHandle).where(PublicHandle.user_id.in_(missing))):
        handles[row.user_id] = row.handle
    missing = wanted - handles.keys()
    if not missing:
        return handles

    if guarded:
        # Match guest claim even if retention removed the last public row since the list read.
        for user_id in sorted(missing, key=guard_order):
            try:
                _lock_projection(db, user_id)
            except HTTPException as exc:
                if not omit_unavailable or user_id == caller or exc.status_code not in (401, 409):
                    raise
                missing.remove(user_id)
    if omit_unavailable:
        # Erasure may have won since the list read. Take account locks after guards.
        missing -= missing_projection_accounts(db, missing)
    else:
        lock_local_accounts(db, *missing, projection=True)
    if not missing:
        return handles
    handles.update(_assign_handles(db, missing))
    db.commit()
    return handles


def public_handle(db: Session, user_id: str, *, with_share: bool = False) -> str:
    if not with_share or PUBLIC_FIXTURE_ID_PATTERN.fullmatch(user_id):
        return public_handles(db, [user_id])[user_id]
    # The builder commits the share and its public name together. A competing
    # allocation wins by user_id, without a rollback of the pending share.
    if phase8_writes_enabled(get_settings()):
        _lock_projection(db, user_id)
    lock_local_accounts(db, user_id, projection=True)
    return _assign_handles(db, {user_id})[user_id]
