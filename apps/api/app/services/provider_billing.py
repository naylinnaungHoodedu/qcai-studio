"""Accounting for indeterminate tutor calls. None of these paths grants a send right."""

from calendar import monthrange
from datetime import UTC, datetime, timedelta
from decimal import Decimal, ROUND_HALF_EVEN
from hashlib import sha256
import json
import re

from sqlalchemy import delete, or_, select, update

from app.db_models import (
    TutorProviderAccountingMovement as Movement,
    TutorProviderAttempt as Attempt,
    TutorProviderInvoiceMonth as Invoice,
)
from app.gateway.controls import BudgetCharge
from app.services.learner_record_lock import insert_for
from app.services.ledger import _utc

HORIZON = timedelta(hours=48)
MINUTE = timedelta(minutes=1)
COUNTS = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")


class EvidenceError(ValueError):
    """The submitted evidence cannot identify one bill."""


def estimate_due(db, now):
    ids = list(
        db.scalars(
            update(Attempt)
            .where(
                Attempt.state.in_(("uncertain", "publication_blocked")),
                Attempt.slot_state == "counted",
                Attempt.settlement_state == "held",
                Attempt.deadline_at <= now - HORIZON,
            )
            .values(settlement_state="estimated")
            .returning(Attempt.id)
            .execution_options(synchronize_session=False)
        )
    )
    db.add_all(Movement(attempt_id=key, kind="estimate", micro_usd_delta=0, slot_delta=0) for key in ids)
    return len(ids)


FINANCIAL_RETENTION_MONTHS = 13
FINANCIAL_TABLES = (Movement.__tablename__, Attempt.__tablename__, Invoice.__tablename__)


def _after_months(value, months):
    year, month = divmod(value.year * 12 + value.month - 1 + months, 12)
    return value.replace(year=year, month=month + 1, day=min(value.day, monthrange(year, month + 1)[1]))


def purge_closed_finances(db, now):
    """D-41. The closure timestamp starts the calendar-month clock; original UTC days select its rows."""
    now = _utc(now)
    counts = dict.fromkeys(FINANCIAL_TABLES, 0)
    invoices = db.scalars(select(Invoice).where(Invoice.final_at.is_not(None)).order_by(Invoice.month).with_for_update())
    for invoice in invoices:
        if _after_months(_utc(invoice.final_at), FINANCIAL_RETENTION_MONTHS) > now:
            continue
        first = datetime.strptime(invoice.month, "%Y-%m").date()
        in_month = Attempt.accounting_day.between(first, _after_months(first, 1) - timedelta(days=1))
        eligible = (in_month, Attempt.settlement_state.in_(("actual", "released", "adjusted", "estimated")),
                    Attempt.slot_state != "held")
        attempts = select(Attempt.id).where(*eligible)
        counts[Movement.__tablename__] += db.execute(delete(Movement).where(Movement.attempt_id.in_(attempts))
                                                      .execution_options(synchronize_session=False)).rowcount
        counts[Attempt.__tablename__] += db.execute(delete(Attempt).where(*eligible)
                                                     .execution_options(synchronize_session=False)).rowcount
        remaining = select(Attempt.id).where(in_month).exists()
        counts[Invoice.__tablename__] += db.execute(delete(Invoice).where(Invoice.month == invoice.month, ~remaining)
                                                     .execution_options(synchronize_session=False)).rowcount
    return counts


def lock_invoice(db, month):
    if not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", month):
        raise EvidenceError("Invalid UTC invoice month.")
    db.execute(insert_for(db)(Invoice).values(month=month).on_conflict_do_nothing(index_elements=[Invoice.month]))
    # UPDATE serializes closure and adjustments on SQLite as well as on PostgreSQL.
    return db.scalar(update(Invoice).where(Invoice.month == month).values(month=month).returning(Invoice.final_at))


def close_invoice(db, month, now):
    if month > _utc(now).strftime("%Y-%m"):
        raise EvidenceError("The UTC billing month has not begun.")
    if lock_invoice(db, month) is None:
        db.execute(update(Invoice).where(Invoice.month == month).values(final_at=now))


def quantities(message, requested_model):
    """Only token counts and model from the exact SDK reply held by this worker."""
    usage = getattr(message, "usage", None)
    if usage is None:
        return None
    rows = getattr(usage, "iterations", None)
    result = {}
    for entry in rows or [usage]:
        model = (
            (getattr(entry, "model", None) or requested_model)
            if rows
            else (getattr(message, "model", None) or requested_model)
        )
        bucket = result.setdefault(model, dict.fromkeys((*COUNTS, "requests"), 0))
        bucket["requests"] += 1
        for name in COUNTS:
            value = getattr(entry, name, 0) or 0
            if type(value) is not int or value < 0:
                return None
            bucket[name] += value
    return result


def _apply_amount(db, row, amount, kind, digest, budget, measured=None):
    # The original reserve is already spent. The estimate movement has zero delta.
    delta = amount - row.reserved_micro_usd
    charge = BudgetCharge(budget.registry, row.accounting_day)
    if kind == "settle" and delta > 0 and row.accounting_day == budget.today():
        budget.overrun_in(db.connection(), delta, charge)
    else:
        budget.post_billing_delta_in(db.connection(), delta, charge)
    db.add(Movement(attempt_id=row.id, kind=kind, micro_usd_delta=delta, slot_delta=0, evidence_sha256=digest))
    row.reported_micro_usd = amount
    row.settlement_state = "adjusted" if kind == "adjust" else "actual"
    row.measured_usage = measured
    db.flush()


def original_month(db, attempt_id):
    db.flush()
    day = db.scalar(select(Attempt.accounting_day).where(Attempt.id == attempt_id))
    if day is None:
        raise EvidenceError("Unknown financial attempt.")
    return day.strftime("%Y-%m")


def _locked_attempt(db, attempt_id):
    if lock_invoice(db, original_month(db, attempt_id)) is not None:
        raise EvidenceError("The original month's provider invoice is final.")
    return db.scalar(
        select(Attempt).where(Attempt.id == attempt_id).with_for_update().execution_options(populate_existing=True)
    )


def recover_response(db, attempt_id, generation, message, requested_model, budget):
    """Invoked by the original stream worker. A tardy message can settle cost but cannot publish an answer."""
    from app.gateway.claude_tutor import actual_micro_usd

    amount = actual_micro_usd(message, requested_model)
    counts = quantities(message, requested_model)
    if amount is None or counts is None:
        return False
    row = _locked_attempt(db, attempt_id)
    if (
        row.generation != generation
        or row.settlement_state not in {"held", "estimated"}
        or row.state not in {"dispatch_possible", "uncertain", "publication_blocked"}
    ):
        return False
    _apply_amount(db, row, amount, "settle", None, budget, counts)
    row.state, row.lease_until = "publication_blocked", None
    return True


def _stamp(text):
    if not isinstance(text, str):
        raise EvidenceError("A provider UTC timestamp is required.")
    value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if value.utcoffset() != timedelta(0):
        raise EvidenceError("Provider timestamps must be explicit UTC.")
    return value.astimezone(UTC)


def _integer(value):
    if type(value) is not int or value < 0:
        raise EvidenceError("Invalid provider usage count.")
    return value


def _money(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,15}(\.[0-9]{1,6})?", value):
        raise EvidenceError("Invalid provider cost in USD cents.")
    return Decimal(value) * 10000


def _quantum_counts(usage):
    cache = usage["cache_creation"]
    if any(_integer(value) for value in (usage.get("server_tool_use") or {}).values()):
        raise EvidenceError("The tutor dispatch cannot account for billable provider tools.")
    return {
        "input_tokens": _integer(usage["uncached_input_tokens"]),
        "output_tokens": _integer(usage["output_tokens"]),
        "cache_read_input_tokens": _integer(usage["cache_read_input_tokens"]),
        "cache_creation_input_tokens": _integer(cache["ephemeral_1h_input_tokens"])
        + _integer(cache["ephemeral_5m_input_tokens"]),
    }


def _report(pages, kind, key, start, end, mature_at, now):
    from app.gateway.claude_tutor import ANSWERING_MODELS

    if not isinstance(pages, list) or not pages:
        raise EvidenceError("A complete paginated provider export is required.")
    rows = {}
    cursor = None
    cursors = set()
    for index, page in enumerate(pages):
        if cursor in cursors or page["cursor"] != cursor:
            raise EvidenceError("Incomplete or repeated provider analytics page.")
        cursors.add(cursor)
        raw = page["response"]
        if not isinstance(raw["data"], list) or page["endpoint"] != "/v1/organizations/analytics/" + kind:
            raise EvidenceError("Expected a page from the specified provider analytics endpoint.")
        refreshed = _stamp(raw["data_refreshed_at"])
        if not mature_at <= refreshed <= now:
            raise EvidenceError("The provider report has not matured for this dispatch window.")
        for item in raw["data"]:
            first = _stamp(item["starting_at"])
            last = _stamp(item["ending_at"])
            group = item["group"]
            model = group["model"]
            if (
                first < start
                or last > end
                or first.second
                or first.microsecond
                or last - first != MINUTE
                or group["api_key_id"] != key
                or model not in ANSWERING_MODELS
                or any(value is not None for name, value in group.items() if name not in {"api_key_id", "model"})
            ):
                raise EvidenceError("A report row is outside the certified key, model or minute.")
            identity = first, model
            if identity in rows:
                raise EvidenceError("Duplicate provider minute and model.")
            values = item[kind]
            if kind == "usage":
                rows[identity] = (_quantum_counts(values), _integer(values["requests"]))
            else:
                if values["currency"] != "USD":
                    raise EvidenceError("USD cost evidence is required.")
                rows[identity] = (
                    _money(values["amount"]),
                    _money(values["list_amount"]),
                    _integer(values["requests"]),
                )
        cursor = raw["next_page"]
        if type(raw["has_more"]) is not bool or raw["has_more"] != (cursor is not None):
            raise EvidenceError("Invalid pagination state.")
        if (index == len(pages) - 1) != (cursor is None):
            raise EvidenceError("Incomplete provider analytics export.")
    return rows


def _minute_range(first, last):
    start = _utc(first).replace(second=0, microsecond=0)
    last = _utc(last)
    end = last.replace(second=0, microsecond=0)
    if end < last:
        end += MINUTE
    return start, end


def _provider_groups(doc, row, start, end, now):
    q = doc["query"]
    if (
        doc["source"] != "anthropic-organization-admin-analytics"
        or not row.billing_key_id
        or set(q) != {"starting_at", "ending_at", "time_bucket_width", "group_by", "api_key_ids"}
        or q["api_key_ids"] != [row.billing_key_id]
        or q["time_bucket_width"] != "1m"
        or sorted(q["group_by"]) != ["api_key_id", "model"]
        or _stamp(q["starting_at"]) != start
        or _stamp(q["ending_at"]) != end
        or end <= start
    ):
        raise EvidenceError("Export must cover the requested UTC range for the tutor API key.")
    original_month_start = datetime.combine(row.accounting_day.replace(day=1), datetime.min.time(), UTC)
    mature_at = _after_months(original_month_start, 1) + timedelta(days=7)
    usage = _report(doc["usage_pages"], "usage", row.billing_key_id, start, end, mature_at, now)
    cost = _report(doc["cost_pages"], "cost", row.billing_key_id, start, end, mature_at, now)
    if set(usage) != set(cost):
        raise EvidenceError("Usage and cost rows do not cover the same groups.")
    groups = {}
    for group, (counts, requests) in usage.items():
        amount, listed, cost_requests = cost[group]
        if requests != cost_requests:
            raise EvidenceError("Provider usage and cost request counts disagree.")
        groups[group] = (counts, requests, amount, listed)
    return groups


def _totals(groups, start, end):
    totals = {}
    for group, (counts, requests, amount, listed) in groups.items():
        if not start <= group[0] < end:
            continue
        model = group[1]
        value = totals.setdefault(
            model, {"usage": dict.fromkeys(COUNTS, 0), "amount": Decimal(0), "list": Decimal(0), "requests": 0}
        )
        for name in COUNTS:
            value["usage"][name] += counts[name]
        value["amount"] += amount
        value["list"] += listed
        value["requests"] += requests
    return totals


def _measured_peers(db, row, start, end):
    peers = db.scalars(
        select(Attempt)
        .where(
            Attempt.id != row.id,
            Attempt.dispatched_at < end,
            or_(Attempt.deadline_at > start, Attempt.deadline_at.is_(None)),
            or_(Attempt.billing_key_id == row.billing_key_id, Attempt.billing_key_id.is_(None)),
        )
        .with_for_update()
    )
    known = {}
    for other in peers:
        if other.settlement_state == "released":
            continue
        if (
            other.settlement_state != "actual"
            or not other.measured_usage
            or other.billing_key_id is None
            or _utc(other.dispatched_at) < start
            or other.deadline_at is None
            or _utc(other.deadline_at) > end
        ):
            raise EvidenceError("An overlapping attempt prevents attribution to a single submission.")
        for model, counts in other.measured_usage.items():
            combined = known.setdefault(model, dict.fromkeys((*COUNTS, "requests"), 0))
            for name in (*COUNTS, "requests"):
                combined[name] += _integer(counts[name])
    return known


def _residual_cost(totals, known):
    from app.core.claude_tutor_settings import PRICES

    prices = dict(zip(COUNTS, ("input", "output", "cache_read", "cache_write")))
    if set(known) - set(totals):
        raise EvidenceError("The provider report omits measured peer usage.")
    result = Decimal(0)
    for model, group in totals.items():
        counts = group["usage"]
        peer = known.get(model, dict.fromkeys((*COUNTS, "requests"), 0))
        residual = {name: counts[name] - peer[name] for name in COUNTS}
        remaining_requests = group["requests"] - peer["requests"]
        if remaining_requests not in (0, 1) or (not remaining_requests and any(residual.values())):
            raise EvidenceError("The grouped request counts cannot identify this attempt.")
        if min(residual.values()) < 0:
            raise EvidenceError("Measured usage exceeds its provider bucket.")
        if not peer["requests"]:
            if not remaining_requests and group["amount"]:
                raise EvidenceError("Provider cost has no attributable request.")
            result += group["amount"]
        elif remaining_requests:
            # Only subtract measured peers when their pricing basis matches the provider's
            # exact, undiscounted total. A fallback price ceiling cannot value a mixed bucket.
            rates = PRICES.get(model)
            if rates is None or group["list"] != group["amount"]:
                raise EvidenceError("Mixed provider costs cannot be attributed on a common price basis.")
            unit = {name: Decimal(str(rates[field])) for name, field in prices.items()}
            if sum(counts[n] * unit[n] for n in COUNTS) != group["amount"]:
                raise EvidenceError("The measured and provider price bases differ.")
            result += group["amount"] - sum(peer[n] * unit[n] for n in COUNTS)
    return int(result.quantize(Decimal(1), rounding=ROUND_HALF_EVEN))


def _check_measured_counts(totals, known):
    """Compare provider request and token counts on each model, including a genuinely empty padding minute."""
    for model in set(totals) | set(known):
        observed = totals.get(model)
        counts = dict.fromkeys((*COUNTS, "requests"), 0)
        if observed:
            counts.update(observed["usage"], requests=observed["requests"])
            if not counts["requests"] and (observed["amount"] or observed["list"]):
                raise EvidenceError("An unexplained provider charge is present in a control minute.")
        expected = known.get(model, dict.fromkeys(counts, 0))
        if counts != expected:
            raise EvidenceError("The control export does not reconcile with the measured requests and tokens.")


def _downward_controls(db, row, document, now, start, end, primary):
    day = datetime.combine(row.accounting_day, datetime.min.time(), UTC)
    next_day = day + timedelta(days=1)
    # One-minute analytics queries span at most 24 hours. Keep the day and any
    # adjacent extension separate, including a dispatch straddling midnight.
    ranges = [(day, next_day)]
    if start - MINUTE < day:
        ranges.append((start - MINUTE, day))
    if end + MINUTE > next_day:
        ranges.append((next_day, end + MINUTE))
    exports = document.get("control_exports")
    if not isinstance(exports, list) or len(exports) != len(ranges):
        raise EvidenceError("A downward correction needs a same-day positive control and both padding minutes.")
    by_range = {(_stamp(part["query"]["starting_at"]), _stamp(part["query"]["ending_at"])): part for part in exports}
    if set(by_range) != set(ranges):
        raise EvidenceError("Incomplete or duplicate day and edge controls.")
    groups = {}
    for left, right in ranges:
        groups.update(_provider_groups(by_range[left, right], row, left, right, now))
    if {k: v for k, v in groups.items() if start <= k[0] < end} != primary:
        raise EvidenceError("The dispatch and control exports disagree on their shared minutes.")
    for left, right in ((start - MINUTE, start), (end, end + MINUTE)):
        known = _measured_peers(db, row, left, right)
        _check_measured_counts(_totals(groups, left, right), known)

    # Coalesce overlapping minute ranges. A group containing uncertainty cannot prove
    # the key identity. Every independently measurable group must agree, and at least
    # one of them must contain an actual positive provider-side measurement.
    attempts = db.scalars(
        select(Attempt)
        .where(
            Attempt.dispatched_at < next_day,
            or_(Attempt.deadline_at > day, Attempt.deadline_at.is_(None)),
            or_(Attempt.billing_key_id == row.billing_key_id, Attempt.billing_key_id.is_(None)),
            Attempt.settlement_state != "released",
        )
        .order_by(Attempt.dispatched_at)
        .with_for_update()
    )
    windows = []
    for peer in attempts:
        left, right = _minute_range(peer.dispatched_at, peer.deadline_at or next_day)
        measurable = (
            peer.billing_key_id == row.billing_key_id
            and peer.settlement_state == "actual"
            and bool(peer.measured_usage)
            and left >= day
            and right <= next_day
        )
        if windows and left < windows[-1][1]:
            previous, stop, eligible = windows.pop()
            windows.append((previous, max(stop, right), eligible and measurable))
        else:
            windows.append((left, right, measurable))
    verified = False
    for left, right, measurable in windows:
        if measurable:
            known = _measured_peers(db, row, left, right)
            _check_measured_counts(_totals(groups, left, right), known)
            verified |= any(counts["requests"] > 0 and any(counts[k] > 0 for k in COUNTS) for counts in known.values())
    if not verified:
        raise EvidenceError("No independent, measured same-day provider usage confirms this tutor key ID.")


def adjust_from_analytics(db, attempt_id, evidence, now, budget):
    """Owner-only offline operation. The caller confirms current invoice status before importing both provider exports."""
    row = _locked_attempt(db, attempt_id)
    digest = sha256(json.dumps(evidence, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    if row.settlement_state == "adjusted":
        prior = db.get(Movement, (row.id, "adjust"))
        if prior and prior.evidence_sha256 == digest:
            return row.reported_micro_usd
        raise EvidenceError("A correction has already been posted.")
    if row.settlement_state != "estimated" or row.dispatched_at is None or row.deadline_at is None:
        raise EvidenceError("Only an estimated dispatch is eligible for a correction.")
    if now < _utc(row.deadline_at) + HORIZON:
        raise EvidenceError("The reconciliation period is still open.")
    try:
        start, end = _minute_range(row.dispatched_at, row.deadline_at)
        groups = _provider_groups(evidence, row, start, end, now)
        amount = _residual_cost(_totals(groups, start, end), _measured_peers(db, row, start, end))
        if amount < row.reserved_micro_usd:
            _downward_controls(db, row, evidence, now, start, end, groups)
    except (KeyError, TypeError, IndexError) as exc:
        raise EvidenceError("Incomplete provider usage and cost evidence.") from exc
    _apply_amount(db, row, amount, "adjust", digest, budget)
    return amount
