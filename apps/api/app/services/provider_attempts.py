"""Paid tutor submission ownership and its independent accounting transactions (D-30)."""
import json
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from fastapi import HTTPException
from starlette.responses import Response
from sqlalchemy import or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.services.account_write_fence import lock_local_accounts
from app.core.config_package import canonical_sha256
from app.core.db import SessionLocal
from app.db_models import (
    TutorProviderAccountingMovement as Movement, TutorProviderAttempt as Attempt,
    TutorProviderKeyTombstone as Key, TutorProviderReplayLink as Link, TutorTurnIdempotency as Replay,
    TutorProviderDispatchPolicy as DispatchPolicy,
)
from app.gateway.controls import BudgetCharge
from app.services import turn_idempotency as legacy
from app.services.learner_record_lock import LearnerWriter, insert_for, learner_writer
from app.services.ledger import _utc

WINDOW = timedelta(hours=24)
LEASE = timedelta(seconds=600)
FUTURE_SKEW = timedelta(seconds=60)
current = ContextVar("tutor_paid_submission", default=None)
_cutover_observed = False


def stored_cutover(db: Session) -> datetime | None:
    value = db.scalar(select(DispatchPolicy.cutover_at).where(DispatchPolicy.id == 1))
    return _utc(value) if value is not None else None


def initialize_dispatch_policy(settings) -> None:
    """Commit the first enabled revision's cutover before it can serve a paid request."""
    with SessionLocal.begin() as db:
        if settings.tutor_provider_attempts_enabled:
            now = datetime.now(UTC)
            cutover = settings.tutor_provider_attempts_cutover or now.replace(microsecond=(now.microsecond // 1000) * 1000)
            db.execute(insert_for(db)(DispatchPolicy).values(id=1, cutover_at=cutover)
                       .on_conflict_do_nothing(index_elements=[DispatchPolicy.id]))
        observed = stored_cutover(db) is not None
    global _cutover_observed
    _cutover_observed = observed


def cutover_observed() -> bool:
    """Last positive observation for database-independent health reporting."""
    return _cutover_observed


def unfenced_dispatch_blocked() -> bool:
    global _cutover_observed
    if _cutover_observed:
        return True
    try:
        with SessionLocal() as db:
            if stored_cutover(db) is not None:
                _cutover_observed = True
    except SQLAlchemyError:
        return True
    return _cutover_observed


def unavailable() -> HTTPException:
    return HTTPException(503, "This submission could not be delivered. Retry using the same submission key.",
                         headers={"Cache-Control": "no-store", "Retry-After": "5"})


def new_submission_required(slot_state: str) -> HTTPException:
    reason = ("The unused reservation was released." if slot_state == "released"
              else "The provider attempt counts toward the original day's turn allowance.")
    return HTTPException(503, f"This question could not be delivered. {reason} Start a new submission to ask again.",
                         headers={"Cache-Control": "no-store", "X-Tutor-Submission-Status": "new-submission-required"})


def conflict() -> HTTPException:
    return HTTPException(409, "This submission is still being processed.", headers={"Cache-Control": "no-store", "Retry-After": "5"})


def uuid7(raw: str | None) -> UUID | None:
    if raw is None:
        return None
    try:
        parsed = UUID(raw)
    except ValueError:
        return None
    if parsed.version != 7:
        return None
    return parsed


def issued_at(raw: str | None, now: datetime) -> datetime | None:
    """Legacy keys remain usable only for local containment or their own existing replay."""
    parsed = uuid7(raw)
    if parsed is None:
        return None
    if str(parsed) != raw:
        raise HTTPException(422, "A submission key must use canonical UUIDv7 spelling.")
    # Compare integers first: the full 48-bit range exceeds datetime's maximum.
    milliseconds = parsed.int >> 80
    if milliseconds > int((now + FUTURE_SKEW).timestamp() * 1000):
        raise HTTPException(422, "The submission key was issued in the future.")
    stamp = datetime.fromtimestamp(milliseconds / 1000, UTC)
    if stamp + WINDOW <= now:
        raise HTTPException(410, "This submission key has expired.")
    return stamp


def tracked(db: Session, key: str) -> bool:
    try:
        return db.get(Key, legacy.key_sha256(key)) is not None
    except SQLAlchemyError as exc:
        raise unavailable() from exc


class LimitReached(Exception):
    def __init__(self, reason):
        self.reason = reason


@dataclass
class Submission:
    replay_id: int
    token: str
    writer: LearnerWriter
    expires: datetime
    attempt_id: str | None = None
    generation: int = 1
    deadline_at: datetime | None = None
    billing_key_id: str | None = None

    @contextmanager
    def active(self):
        previous = current.set(self)
        try:
            yield
        finally:
            current.reset(previous)

    def _owned_link(self, db: Session, now: datetime) -> Link:
        self.writer.lock(db)
        link = db.scalar(select(Link).join(Replay, Replay.id == Link.replay_id).where(
            Link.replay_id == self.replay_id, Replay.claim_token == self.token, Replay.response_body.is_(None)))
        if link is None:
            raise legacy.ClaimLost()
        if _utc(link.expires_at) <= now:
            raise HTTPException(410, "This submission key has expired.")
        if link.lease_until is not None and _utc(link.lease_until) <= now:
            raise legacy.ClaimLost()
        return link

    def reserve(self, budget, turns, cost, now, slot_expiry):
        try:
            with SessionLocal.begin() as db:
                link = self._owned_link(db, now)
                if link.attempt_id is not None:
                    row = db.get(Attempt, link.attempt_id)
                    if row.state != "reserved" or row.generation != self.generation:
                        raise unavailable()
                    self.attempt_id = row.id
                    if row.accounting_day == now.date() and row.reserved_micro_usd == cost:
                        return None
                    raise LimitReached("reservation_changed")
                ok, alerted = budget.reserve_charge_in(db.connection(), cost, now.date())
                if not ok:
                    raise LimitReached("daily_cap")
                attempt_id = str(uuid4())
                if not turns.storage.take_bounded_in(db.connection(), turns.key(self.writer.identifier, now),
                                                     slot_expiry, turns.limit, attempt_id):
                    raise LimitReached("principal_cap")
                attempt = Attempt(id=attempt_id, state="reserved", generation=self.generation, lease_until=now + LEASE,
                                  accounting_day=now.date(), reserved_micro_usd=cost, slot_state="held", settlement_state="held")
                db.add(attempt)
                db.flush()
                link.attempt_id = attempt_id
                db.add(Movement(attempt_id=attempt_id, kind="reserve", micro_usd_delta=cost, slot_delta=1))
                self.attempt_id = attempt_id
            budget.report_alert(alerted)
        except LimitReached as limit:
            if limit.reason == "daily_cap":
                budget.mark_exhausted(cost)
            if limit.reason == "reservation_changed":
                self.account(budget, turns, "unsent", 0, abandon=True)
            return limit.reason
        except Exception:
            # No socket can open during reservation. If commit succeeded but its reply
            # was lost, refund only the original generation's durable reservation.
            if self.attempt_id is not None:
                self.account(budget, turns, "unsent", 0)
            raise
        return None

    def dispatch(self, now):
        """Commit the one-way send right. An ambiguous commit acknowledgement never opens a stream."""
        with SessionLocal.begin() as db:
            self._owned_link(db, now)
            changed = db.execute(update(Attempt).where(
                Attempt.id == self.attempt_id, Attempt.generation == self.generation, Attempt.state == "reserved",
                Attempt.lease_until > now, Attempt.accounting_day == now.date(),
            ).values(state="dispatch_possible", dispatched_at=now, slot_state="counted",
                     deadline_at=self.deadline_at, billing_key_id=self.billing_key_id))
            if changed.rowcount != 1:
                raise unavailable()
        return self.permits_stream(now)

    def permits_stream(self, now):
        with SessionLocal.begin() as db:
            self._owned_link(db, now)
            row = db.get(Attempt, self.attempt_id)
            return bool(row and row.state == "dispatch_possible" and row.generation == self.generation
                        and row.accounting_day == now.date() and _utc(row.lease_until) > now)

    def account(self, budget, turns, outcome, actual, measured=None, *, abandon=False):
        """Change the charge, learner counter and accounting movement once, on the original day."""
        if self.attempt_id is None:
            return
        with SessionLocal.begin() as db:
            excess_spend = _post(db, self.attempt_id, self.generation, self.writer.identifier,
                                 budget, turns, outcome, actual, ("reserved", "dispatch_possible"), measured)
            if abandon:
                db.execute(update(Attempt).where(
                    Attempt.id == self.attempt_id, Attempt.generation == self.generation, Attempt.state == "unsent",
                ).values(state="publication_blocked", lease_until=None))
        if excess_spend is not None:
            budget.report_overrun(excess_spend)

    def publish(self, db, turn_id, serialized, provider):
        link = self._owned_link(db, datetime.now(UTC))
        if link.attempt_id:
            if provider == "none":
                release_reserved(db, link.attempt_id, self.generation, self.writer.identifier)
            changed = db.execute(update(Attempt).where(
                Attempt.id == link.attempt_id, Attempt.generation == self.generation,
                Attempt.state.in_(("settled", "unbilled", "unsent")),
            ).values(state="completed", lease_until=None))
            if changed.rowcount != 1:
                raise unavailable()
        link.lease_until = None
        # Expiry and erasure take the link before the replay. Autoflush is off.
        db.flush()
        legacy.fill(db, Replay(id=self.replay_id, claim_token=self.token, user_id=self.writer.identifier),
                    turn_id=turn_id, response_body=serialized)

    def publication_failed(self):
        if self.attempt_id is None:
            return
        with SessionLocal.begin() as db:
            release_reserved(db, self.attempt_id, self.generation, self.writer.identifier)
            db.execute(update(Attempt).where(
                Attempt.id == self.attempt_id, Attempt.generation == self.generation,
                Attempt.state.in_(("settled", "unbilled", "unsent")),
            ).values(state="publication_blocked", lease_until=None))
            stopped_slot = db.scalar(select(Attempt.slot_state).where(
                Attempt.id == self.attempt_id, Attempt.generation == self.generation,
                Attempt.state.in_(("uncertain", "publication_blocked"))))
        if stopped_slot is not None:
            return new_submission_required(stopped_slot)


def _post(db, attempt_id, generation, principal, budget, turns, outcome, actual, allowed_states, measured=None):
    excess_spend = None
    changed = db.execute(update(Attempt).where(
        Attempt.id == attempt_id, Attempt.generation == generation,
        Attempt.state.in_(allowed_states), Attempt.settlement_state == "held",
    ).values(state=outcome))
    if changed.rowcount != 1:
        return
    row = db.get(Attempt, attempt_id)
    if outcome == "uncertain":
        return
    charge = BudgetCharge(budget.registry, row.accounting_day)
    delta = actual - row.reserved_micro_usd
    if delta > 0:
        excess_spend = budget.overrun_in(db.connection(), delta, charge)
    elif delta < 0:
        budget.release_in(db.connection(), -delta, charge)
    return_slot = outcome == "unsent" and principal is not None
    if return_slot:
        day = datetime.combine(row.accounting_day, datetime.min.time(), UTC)
        turns.storage.release_taken_in(db.connection(), turns.key(principal, day), row.id)
        row.slot_state = "released"
    elif outcome == "unsent":
        # Stock erasure has removed the binding. Its identity-scoped counter expires
        # as usual; do not manufacture a slot refund for an unidentifiable principal.
        row.slot_state = "counted"
    releasing = outcome in {"unsent", "unbilled"}
    row.reported_micro_usd = None if releasing else actual
    row.measured_usage = measured
    row.settlement_state = "released" if releasing else "actual"
    db.add(Movement(attempt_id=row.id, kind="release" if releasing else "settle", micro_usd_delta=delta,
                    slot_delta=-1 if return_slot else 0))
    return excess_spend


def release_reserved(db, attempt_id, generation, principal):
    """A recovered owner can prove no send only while the durable state is reserved."""
    from app.gateway.claude_tutor import BUDGET_REGISTRY, PrincipalTurns
    from app.gateway.controls import DatabaseBudget

    _post(db, attempt_id, generation, principal, DatabaseBudget(BUDGET_REGISTRY, 0),
          PrincipalTurns(0), "unsent", 0, ("reserved",))


def release_bound_reservations(db: Session, condition) -> None:
    """Return provably unsent holds before their personal replay bindings disappear."""
    reservations = db.execute(select(Attempt.id, Attempt.generation, Replay.user_id)
                              .join(Link, Link.attempt_id == Attempt.id)
                              .join(Replay, Replay.id == Link.replay_id)
                              .where(Attempt.state == "reserved", condition)).all()
    for attempt_id, generation, principal in reservations:
        release_reserved(db, attempt_id, generation, principal)


def retire_expired_attempts(db: Session, now: datetime) -> None:
    release_bound_reservations(db, or_(Link.expires_at <= now, Attempt.accounting_day < now.date()))
    linked = select(Link.replay_id).where(Link.attempt_id == Attempt.id).exists()
    orphans = db.execute(select(Attempt.id, Attempt.generation).where(
        Attempt.state == "reserved", Attempt.lease_until <= now, ~linked)).all()
    for attempt_id, generation in orphans:
        release_reserved(db, attempt_id, generation, None)
    # A process can die after the socket right commits. Lease expiry supplies
    # no evidence about billing, so keep the original charge and learner slot.
    db.execute(update(Attempt).where(Attempt.state == "dispatch_possible", Attempt.lease_until <= now)
               .values(state="uncertain", lease_until=None).execution_options(synchronize_session=False))
    db.execute(update(Attempt).where(Attempt.state.in_(("settled", "unsent", "unbilled")), Attempt.lease_until <= now)
               .values(state="publication_blocked", lease_until=None).execution_options(synchronize_session=False))


def replay_response(body, *, replayed=False):
    fields = json.loads(body)
    headers = {"Cache-Control": "no-store", "x-assistant-provider": fields["provider"], "x-assistant-model": fields["model"]}
    if replayed:
        headers[legacy.REPLAYED_HEADER] = "true"
    return Response(body, media_type="application/json", headers=headers)


def claim(db: Session, user, key, issued, route, payload, plan, now, settings):
    """Serialize admission globally by key and personally by the erasable replay binding."""
    writer = db.info.get("learner_writer") or learner_writer(db, user.provider, user.user_id)
    writer.lock(db)
    lock_local_accounts(db, user.user_id)
    digest = legacy.key_sha256(key)
    request_digest = canonical_sha256({"route": route, "payload": payload.model_dump(mode="json"), "presentation_plan": plan})
    expiry = min(issued + WINDOW, now + WINDOW)
    fresh = db.scalar(insert_for(db)(Key).values(key_sha256=digest, expires_at=expiry)
                      .on_conflict_do_nothing(index_elements=[Key.key_sha256]).returning(Key.key_sha256))
    if fresh and db.scalar(select(Replay.id).where(Replay.key_sha256 == digest).limit(1)) is not None:
        # Retain the fingerprint even if the legacy binding is erased immediately after this check.
        db.commit()
        writer.lock(db)
        lock_local_accounts(db, user.user_id)
        fresh = False
    if fresh:
        if not settings.tutor_provider_attempts_enabled:
            raise unavailable()
        cutover = settings.tutor_provider_attempts_cutover
        stored = stored_cutover(db)
        if stored is not None and (cutover is None or cutover < stored):
            cutover = stored
        if cutover and (now < cutover or issued < cutover):
            raise HTTPException(410, "This submission predates protected dispatch. Start a new submission.")
        row = legacy.new_claim(user_id=user.user_id, key_digest=digest, request_digest=request_digest, now=now)
        db.add(row)
        db.flush()
        db.add(Link(replay_id=row.id, principal_provider=user.provider, route=route, expires_at=expiry, lease_until=now + LEASE))
        owner = Submission(row.id, row.claim_token, writer, expiry)
        db.commit()
        return owner
    row = db.scalar(select(Replay).where(Replay.key_sha256 == digest, Replay.user_id == user.user_id))
    if row is None:
        raise HTTPException(410, "This submission key is unavailable.")
    link = db.get(Link, row.id)
    if link is None:
        # A key used by a pre-A server has unknown dispatch history, including an abandoned claim.
        if route == "/tutor/turns" and row.response_body and _utc(row.created_at) + WINDOW > now:
            old_digest = legacy.request_sha256(message=payload.message, thread_id=payload.thread_id, lesson_slug=payload.lesson_slug, presentation_plan=plan)
            return legacy.answer_for(row, old_digest)
        raise unavailable()
    if link.principal_provider != user.provider:
        raise HTTPException(410, "This submission key is unavailable.")
    if _utc(link.expires_at) <= now:
        raise HTTPException(410, "This submission key has expired.")
    if row.request_sha256 != request_digest or link.route != route:
        raise HTTPException(422, "This submission key was already used for a different request.")
    if row.response_body is not None:
        return replay_response(row.response_body, replayed=True)
    attempt = db.get(Attempt, link.attempt_id) if link.attempt_id else None
    if attempt and attempt.state in {"uncertain", "publication_blocked"}:
        raise new_submission_required(attempt.slot_state)
    if not settings.tutor_provider_attempts_enabled:
        raise unavailable()
    until = attempt.lease_until if attempt else link.lease_until
    lease = _utc(until) if until else _utc(row.created_at) + LEASE
    if lease > now:
        raise conflict()
    if attempt and attempt.state != "reserved":
        if attempt.state == "dispatch_possible":
            attempt.state = "uncertain"
        else:
            attempt.state = "publication_blocked"
        attempt.lease_until = None
        refusal = new_submission_required(attempt.slot_state)
        db.commit()
        raise refusal
    # Takeover follows the same order as publication and expiry, independent
    # of the ORM's ordering of dirty objects within a single flush.
    if attempt:
        attempt.generation += 1
        attempt.lease_until = now + LEASE
        db.flush()
    link.lease_until = now + LEASE
    db.flush()
    row.claim_token = uuid4().hex
    owner = Submission(row.id, row.claim_token, writer, _utc(link.expires_at), link.attempt_id, attempt.generation if attempt else 1)
    db.commit()
    return owner
