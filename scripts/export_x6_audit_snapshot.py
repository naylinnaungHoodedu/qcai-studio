"""Export the X6 audit snapshot of one UTC quarter (AC-12-5, PD-261, DI-406), read only.

Run from a checkout of the serving commit:
  python scripts/export_x6_audit_snapshot.py --environment E --quarter 2027-Q1 [--reviewers FILE] [--output NEW_FILE]

It prints one JSON object, `qcai-x6-audit-snapshot`, that scripts/x6_quarterly_audit.py reads. The object holds ledger
numbers, UTC times in whole seconds (rounded down), the draw value u, fixed words, counts, configuration package hashes,
the head hash of the chain and person keys. It never holds an account, session, turn or response id, a verdict or text. u
is a public hash of the response id: whoever already holds that id can find its row. So keep the file private.

The quarter starts at its first second, included, and ends at the first second of the next one, excluded. The ledger's
time decides, row by row, because at a border the number order is not the time order.
  ledger         the lowest and highest number of the quarter and the times of the two neighbours outside; null without a
                 neighbour; the gap no_records for a quarter without a record
  ledger_check   the chain check of the same snapshot (services/ledger.py); a broken chain is exported as `broken`, but
                 refused (ledger_not_walkable) when the check finds problems and reaches no record at all
  draw           rule, packages and counts from v3_draws alone, by time; the gap never_scanned without a V3 scan. A
                 quarter without a draw row names the one rule that this checkout knows
  classes        each number from first to last in exactly one class
  non_auditable  the five classes of services/v3/metrics.py, for turns and answers created in the quarter
  deliveries     each considered delivery, in number order; u is computed with the seed of the package that drew it
  reviews        each X6 delivery's response item with its finished rounds: closed, open, or not_reviewable (open, and
                 services/v3/queue.py lets no reviewer take it: a cited span is not in the build of this checkout or may
                 not be quoted from it, or the ledger record cannot be read). A round whose reviewer was erased has the
                 gap erased
What may be quoted depends on ENFORCE_CORPUS_GOVERNANCE and the corpus settings, so give this process the values of the
serving revision. Outside development a run without governance is refused.

--reviewers names the owner's private list of person keys. It is needed as soon as one round has a reviewer:
  {"report":"qcai-x6-reviewer-keys","format_version":1,"reviewers":[{"account":"<account id>","person":"p-<32 hex>"}]}

The database is read in one read-only transaction with one snapshot (scripts/read_only_export.py).
Exit codes: 0 the whole object was written; 1 the database was read and cannot give the snapshot (export_too_large,
stored_value_refused, quarter_not_over, ledger_empty, ledger_not_walkable, draw_not_known, x6_without_a_review,
reviewer_without_a_key, review_rounds_disagree); 2 wrong arguments, or nothing could be judged (governance_off,
reviewers_unreadable, database_not_named, other_environment, settings_refused, database_not_found, database_uri_refused,
database_not_read_only, database_failed, output_exists, output_not_allowed, output_failed, failed). A refusal prints its
code on standard error and nothing on standard output, except output_failed, which can leave a part of the object there:
use the exit code or --output.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import re
import sys
from typing import IO, Any

REPO_ROOT = Path(__file__).resolve().parents[1]
for _path in (REPO_ROOT, REPO_ROOT / "apps" / "api"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from scripts import read_only_export as shared  # noqa: E402
from scripts.read_only_export import EXIT_REFUSED, EXIT_USAGE, Refused, Rows, moment, seconds  # noqa: E402

REPORT, FORMAT_VERSION = "qcai-x6-audit-snapshot", 1
KEYS_REPORT = "qcai-x6-reviewer-keys"
QUARTER = re.compile(r"(20[0-9]{2})-Q([1-4])")
PERSON = re.compile(r"p-[0-9a-f]{32}")
HASH = re.compile(r"[0-9a-f]{64}")
CLASSES = ("considered", "not_drawn_di190", "shadow", "not_scanned", "other_quarter")
MAX_KEY_FILE_BYTES = 1024 * 1024

REFUSALS = {
    **shared.COMMON_REFUSALS,
    "quarter_not_over": (EXIT_REFUSED, "the quarter has not ended"),
    "ledger_empty": (EXIT_REFUSED, "the response ledger holds no record, so there is no chain to check"),
    "ledger_not_walkable": (EXIT_REFUSED, "the ledger's head and its records do not agree, and the chain check reaches no record"),
    "draw_not_known": (EXIT_REFUSED, "a draw names a rule or a package that this checkout does not have"),
    "x6_without_a_review": (EXIT_REFUSED, "an X6 delivery has no review item"),
    "reviewer_without_a_key": (EXIT_REFUSED, "a reviewer of the quarter is not in the --reviewers file"),
    "review_rounds_disagree": (EXIT_REFUSED, "the finished rounds of a review and its stored labels do not agree"),
    "governance_off": (EXIT_USAGE, "ENFORCE_CORPUS_GOVERNANCE is off outside development, so the open reviews cannot be judged"),
    "reviewers_unreadable": (EXIT_USAGE, "the --reviewers file is not a readable list of accounts and person keys outside any Git checkout"),
}


def borders(quarter: str) -> tuple[datetime, datetime]:
    year, number = (int(part) for part in QUARTER.fullmatch(quarter).groups())
    return datetime(year, 3 * number - 2, 1, tzinfo=UTC), datetime(year + number // 4, 3 * number % 12 + 1, 1, tzinfo=UTC)


def _quarter(value: str) -> str:
    if not QUARTER.fullmatch(value):
        raise argparse.ArgumentTypeError("expected YYYY-Q1 to YYYY-Q4")
    return value


def _once(pairs: list[tuple[str, Any]]) -> dict:
    if len({name for name, _ in pairs}) != len(pairs):
        raise ValueError("a key is given twice")
    return dict(pairs)


def reviewer_keys(path: Path | None) -> dict[str, str]:
    """The person key of each account. The file links accounts to persons, so it may not lie in a checkout."""
    if path is None:
        return {}
    try:
        place = path.resolve(strict=True)
        if any((parent / ".git").exists() for parent in place.parents):
            raise ValueError("inside a checkout")
        with place.open("rb") as file:
            data = file.read(MAX_KEY_FILE_BYTES + 1)
        if len(data) > MAX_KEY_FILE_BYTES:
            raise ValueError("too large")
        value = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_once)
        if set(value) != {"report", "format_version", "reviewers"} or value["report"] != KEYS_REPORT:
            raise ValueError("another file")
        if type(value["format_version"]) is not int or value["format_version"] != 1 or not isinstance(value["reviewers"], list):
            raise ValueError("another format")
        keys: dict[str, str] = {}
        for row in value["reviewers"]:
            account, person = row["account"], row["person"]
            if len(row) != 2 or not isinstance(account, str) or not account or account in keys or not PERSON.fullmatch(person):
                raise ValueError("a malformed or repeated row")
            keys[account] = person
        return keys
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
        raise Refused("reviewers_unreadable") from exc


def shipped_draws() -> dict[str, Any]:
    """{package sha256: its v3 block} for each package of this checkout that has one."""
    from app.core.config_package import DEFAULT_PACKAGE_PATH, load_config_package

    packages = (load_config_package(path, governed=True) for path in sorted(DEFAULT_PACKAGE_PATH.parent.glob("v*.json")))
    return {package.sha256: package.v3 for package in packages if package.v3 is not None}


# --------------------------------------------------------------------------------------------- the parts of the object


def ledger_range(db: Any, start: datetime, end: datetime) -> tuple[int, int] | None:
    from sqlalchemy import func, select

    from app.db_models import ResponseLedgerRecord as Record

    first, last = db.execute(select(func.min(Record.seq), func.max(Record.seq)).where(
        Record.created_at >= moment(db, start), Record.created_at < moment(db, end))).one()
    return None if first is None else (int(first), int(last))


def ledger_part(db: Any, span: tuple[int, int] | None) -> dict:
    from sqlalchemy import select

    from app.db_models import ResponseLedgerRecord as Record

    if span is None:
        return {"not_measured": "no_records"}

    def time_of(seq: int) -> str | None:
        when = db.scalar(select(Record.created_at).where(Record.seq == seq))
        return None if when is None else seconds(when)

    return {"first_seq": span[0], "last_seq": span[1], "before_utc": time_of(span[0] - 1), "after_utc": time_of(span[1] + 1)}


def check_part(db: Any) -> dict:
    from app.services.ledger import verify_response_ledger

    check = verify_response_ledger(db)
    if check.count == 0:
        raise Refused("ledger_empty" if check.ok else "ledger_not_walkable")
    if not HASH.fullmatch(check.head_hash):
        raise Refused("stored_value_refused")
    return {"status": "ok" if check.ok else "broken", "records": check.count, "first_seq": check.first_seq, "last_seq": check.last_seq,
            "head_hash": check.head_hash}


def draw_part(db: Any, start: datetime, end: datetime, shipped: dict[str, Any]) -> dict:
    """From the draw and scan tables alone, by time: a second count beside the walk over the ledger."""
    from sqlalchemy import func, select

    from app.db_models import V3Draw, V3Scan
    from app.services.v3.rules import DRAW_RULE

    inside = (V3Draw.delivered_at >= moment(db, start), V3Draw.delivered_at < moment(db, end))
    scanned = db.scalar(select(func.max(V3Scan.to_seq)))
    names = db.execute(select(V3Draw.rule, V3Draw.package_sha256).where(*inside).distinct()).all()
    if any(rule != DRAW_RULE or package not in shipped for rule, package in names):
        raise Refused("draw_not_known")
    if scanned is None:
        return {"not_measured": "never_scanned"}

    def count(*more: Any) -> int:
        return int(db.scalar(select(func.count()).select_from(V3Draw).where(*inside, *more)))

    return {"rule": DRAW_RULE, "packages": sorted({package for _, package in names}), "scanned_to_seq": int(scanned),
            "counts": {"considered": count(), "x6": count(V3Draw.drawn == "X6"), "x5": count(V3Draw.drawn == "X5")}}


def non_auditable_part(db: Any, start: datetime, end: datetime, now: datetime) -> dict:
    """metrics.non_auditable's five classes, for the turns and answers created in the quarter."""
    from sqlalchemy import func, select

    from app.db_models import QAInteraction, ResponseLedgerRecord, TutorTurn
    from app.services.ledger import coverage_horizon_s, ledger_started_at

    settled = moment(db, now - timedelta(seconds=coverage_horizon_s()))
    unrecorded = ~select(ResponseLedgerRecord.response_id).where(ResponseLedgerRecord.response_id == TutorTurn.id).exists()

    def count(table: Any, *conditions: Any) -> int:
        return int(db.scalar(select(func.count()).select_from(table).where(
            table.created_at >= moment(db, start), table.created_at < moment(db, end), *conditions)))

    started = ledger_started_at(db)
    expected = TutorTurn.ledger_record_expected
    return {"tutor_turns": count(TutorTurn, unrecorded, expected.is_(None)),
            "qa_before_ledger": count(QAInteraction, *([] if started is None else [QAInteraction.created_at < moment(db, started)])),
            "ledger_disabled": count(TutorTurn, unrecorded, expected.is_(False)),
            "lost_records": count(TutorTurn, unrecorded, expected.is_(True), TutorTurn.created_at < settled),
            "pending": count(TutorTurn, unrecorded, expected.is_(True), TutorTurn.created_at >= settled)}


def _ledger_batches(db: Any, first: int, last: int) -> Iterator[list]:
    from sqlalchemy import select

    from app.db_models import ResponseLedgerRecord, V3Draw

    record, draw = ResponseLedgerRecord.__table__.c, V3Draw.__table__.c
    after = first - 1
    while rows := db.execute(
        select(record.seq, record.response_id, record.delivery, record.decision, record.created_at, draw.ledger_seq.label("draw_seq"),
               draw.x5_active, draw.drawn, draw.rule, draw.package_sha256)
        .select_from(ResponseLedgerRecord.__table__.outerjoin(V3Draw.__table__, draw.ledger_seq == record.seq))
        .where(record.seq > after, record.seq <= last).order_by(record.seq).limit(shared.BATCH)
    ).all():
        yield rows
        after = int(rows[-1].seq)


def _claude_answers(db: Any, seqs: list[int]) -> set[int]:
    """Those of the given records that V3 leaves out of the draw (DI-190)."""
    from sqlalchemy import select

    from app.db_models import ResponseLedgerRecord as Record
    from app.gateway.claude_tutor import claims_are_cited_evidence
    from app.services.v3.queue import parse_entry

    if not seqs:
        return set()
    rows = db.execute(select(Record.seq, Record.entry_schema, Record.entry).where(Record.seq.in_(seqs)))
    entries = ((int(row.seq), parse_entry(row)) for row in rows)
    return {seq for seq, entry in entries if entry is not None and claims_are_cited_evidence(entry)}


def walk(db: Any, span: tuple[int, int] | None, start: datetime, end: datetime, *, shipped: dict[str, Any], keys: dict[str, str],
         deliveries: Rows, reviews: Rows) -> dict:
    """Each ledger number of the range into one class; the considered deliveries and their X6 reviews into the two arrays."""
    from app.services.v3.draw import u64
    from app.services.v3.rules import DELIVERIES, DRAW_PURPOSE, DRAW_RULE

    classes = dict.fromkeys(CLASSES, 0)
    for rows in _ledger_batches(db, *span) if span else ():
        undrawn, drawn_x6 = [], []
        for row in rows:
            when = row.created_at if row.created_at.tzinfo else row.created_at.replace(tzinfo=UTC)
            if not start <= when < end:
                classes["other_quarter"] += 1
            elif row.delivery not in DELIVERIES:
                classes["shadow"] += 1
            elif row.draw_seq is None:
                undrawn.append(int(row.seq))
            else:
                block = shipped.get(row.package_sha256)
                if block is None or row.rule != DRAW_RULE:
                    raise Refused("draw_not_known")
                if row.drawn not in (None, "X5", "X6") or row.decision not in ("answer", "abstain"):
                    raise Refused("stored_value_refused")
                classes["considered"] += 1
                deliveries.add({"seq": int(row.seq), "delivered_utc": seconds(when), "draw_value": f"{u64(DRAW_PURPOSE, block.draw_seed, row.response_id):016x}",
                                "x5_active": bool(row.x5_active), "drawn": row.drawn, "decision": row.decision})
                if row.drawn == "X6":
                    drawn_x6.append(int(row.seq))
        left_out = len(_claude_answers(db, undrawn))
        classes["not_drawn_di190"] += left_out
        classes["not_scanned"] += len(undrawn) - left_out
        for review in review_rows(db, drawn_x6, keys):
            reviews.add(review)
    return classes


def _can_be_reviewed(db: Any, item: Any) -> bool:
    """Whether a reviewer could still take this open item: queue.reviewable against the build of this checkout, under the
    governance setting of this process."""
    from app.core.config import get_settings
    from app.core.corpus_governance import get_corpus_registry
    from app.services.store import get_course_store
    from app.services.v3.queue import parse_entry, record_row, reviewable

    return reviewable(item, parse_entry(record_row(db, item.ledger_seq)), store=get_course_store(), corpus_registry=get_corpus_registry(get_settings()))


def review_rows(db: Any, seqs: list[int], keys: dict[str, str]) -> Iterator[dict]:
    """One row for each X6 delivery. A finished round is a stored label; its reviewer is the finished claim of the same
    round, which an erasure deletes."""
    from sqlalchemy import select

    from app.db_models import V3Claim, V3GoldLabelRecord, V3QueueItem

    if not seqs:
        return
    items = {int(item.ledger_seq): item for item in db.execute(select(
        V3QueueItem.item_id, V3QueueItem.ledger_seq, V3QueueItem.subject, V3QueueItem.claim_key, V3QueueItem.closed_at).where(
        V3QueueItem.ledger_seq.in_(seqs), V3QueueItem.claim_key == ""))}
    if set(items) != set(seqs):
        raise Refused("x6_without_a_review")
    names = [item.item_id for item in items.values()]
    labels = {(row.item_id, int(row.review_round)): row.created_at for row in db.execute(select(
        V3GoldLabelRecord.item_id, V3GoldLabelRecord.review_round, V3GoldLabelRecord.created_at).where(V3GoldLabelRecord.item_id.in_(names)))}
    reviewers = {(row.item_id, int(row.review_round)): row.user_id for row in db.execute(select(
        V3Claim.item_id, V3Claim.review_round, V3Claim.user_id).where(V3Claim.item_id.in_(names), V3Claim.adjudicated_at.is_not(None)))}
    if not set(reviewers) <= set(labels):
        raise Refused("review_rounds_disagree")
    for seq in seqs:
        item = items[seq]
        rounds = []
        for name, number in sorted(key for key in labels if key[0] == item.item_id):
            account = reviewers.get((name, number))
            if account is not None and account not in keys:
                raise Refused("reviewer_without_a_key")
            rounds.append({"round": number, "reviewer": {"not_measured": "erased"} if account is None else keys[account],
                           "adjudicated_utc": seconds(labels[name, number])})
        state = "closed" if item.closed_at is not None else "open" if _can_be_reviewed(db, item) else "not_reviewable"
        yield {"seq": seq, "state": state, "rounds": rounds}


def build(db: Any, target: IO[bytes], *, environment: str, quarter: str, keys: dict[str, str]) -> None:
    from app.core.config import get_settings

    if environment != "development" and not get_settings().enforce_corpus_governance:
        raise Refused("governance_off")
    now = shared.clock()
    start, end = borders(quarter)
    shipped = shipped_draws()
    check = check_part(db)
    span = ledger_range(db, start, end)
    with Rows() as deliveries, Rows() as reviews:
        classes = walk(db, span, start, end, shipped=shipped, keys=keys, deliveries=deliveries, reviews=reviews)
        shared.compose([
            ("report", REPORT), ("format_version", FORMAT_VERSION), ("environment", environment), ("quarter", quarter), ("exported_utc", seconds(now)),
            ("ledger", ledger_part(db, span)), ("ledger_check", check), ("draw", draw_part(db, start, end, shipped)), ("classes", classes),
            ("non_auditable", non_auditable_part(db, start, end, now)), ("deliveries", deliveries), ("reviews", reviews)], target)


def main(argv: list[str] | None = None, *, engine: Any = None, stdout: IO[bytes] | None = None) -> int:
    parser = shared.base_parser(__doc__)
    shared.add_option(parser, "--quarter", required=True, type=_quarter, help="a UTC calendar quarter, for example 2027-Q1")
    shared.add_option(parser, "--reviewers", type=Path, default=None, help="the owner's private file of accounts and person keys")
    args = parser.parse_args(argv)

    keys: dict[str, str] = {}

    def prepare() -> None:
        if shared.clock() < borders(args.quarter)[1]:
            raise Refused("quarter_not_over")
        keys.update(reviewer_keys(args.reviewers))

    def work(db: Any, target: IO[bytes]) -> None:
        build(db, target, environment=args.environment, quarter=args.quarter, keys=keys)

    return shared.run(args, work, refusals=REFUSALS, engine=engine, stdout=stdout, prepare=prepare)


if __name__ == "__main__":
    sys.exit(main())
