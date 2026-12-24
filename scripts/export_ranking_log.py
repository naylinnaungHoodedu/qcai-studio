"""Export the ranking event log and its stored state for the re-commission check (W12-10, P2-12-D-61), read only.

Run from a checkout of the serving commit:
  python scripts/export_ranking_log.py --environment E --output NEW_FILE

It writes one JSON object, `qcai-ranking-log`, that scripts/recommission_check.py reads. The object holds every row of
ranking_events in the order of seq (seq, kind, payload, prev_sha256, sha256) and the stored controller state, each as
its stored text, because the reader checks the hash chain and replays the log byte for byte. The ranking code writes model
ids and versions, topic clusters, scores, costs, times of outcomes and ledger row numbers there, and no learner or
account id, no question and no answer. This command does not check that: it copies the stored text word for word, and it
neither inspects nor redacts it. The file is private, so --output is required and nothing goes to standard output.

This command judges nothing: it copies a log with a broken chain or a stop as it is, and the reader decides. An empty
log gives an empty `events` and a null `stored_state`. A value that does not have the form of its field is refused.

The database is read in one read-only transaction with one snapshot (scripts/read_only_export.py).
Exit codes: 0 the whole object was written; 1 the database was read and cannot give the export (export_too_large,
stored_value_refused); 2 wrong arguments, or nothing could be judged (database_not_named, other_environment,
settings_refused, database_not_found, database_uri_refused, database_not_read_only, database_failed, output_exists, output_not_allowed,
output_failed, failed). A refusal prints its code on standard error and leaves no file.
"""

from __future__ import annotations

from pathlib import Path
import re
import sys
from typing import IO, Any

REPO_ROOT = Path(__file__).resolve().parents[1]
for _path in (REPO_ROOT, REPO_ROOT / "apps" / "api"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from scripts import read_only_export as shared  # noqa: E402
from scripts.read_only_export import Refused, Rows, seconds  # noqa: E402

REPORT, FORMAT_VERSION = "qcai-ranking-log", 1
REFUSALS = dict(shared.COMMON_REFUSALS)
HASH = re.compile(r"[0-9a-f]{64}")
FIELDS = ("seq", "kind", "payload", "prev_sha256", "sha256")


def _event(row: Any) -> dict:
    from app.services.ranking.vocabulary import EVENT_KINDS

    event = {name: getattr(row, name) for name in FIELDS}
    if (type(event["seq"]) is not int or event["kind"] not in EVENT_KINDS or not isinstance(event["payload"], str)
            or not all(isinstance(event[name], str) and HASH.fullmatch(event[name]) for name in ("prev_sha256", "sha256"))):
        raise Refused("stored_value_refused")
    return event


def events(db: Any, target: Rows) -> None:
    """Every row in the order of seq, in batches, so memory does not grow with the log."""
    from sqlalchemy import select

    from app.db_models import RankingEvent

    after = None
    while True:
        query = select(*(getattr(RankingEvent, name) for name in FIELDS)).order_by(RankingEvent.seq).limit(shared.BATCH)
        rows = db.execute(query if after is None else query.where(RankingEvent.seq > after)).all()
        if not rows:
            return
        for row in rows:
            target.add(_event(row))
        after = rows[-1].seq


def stored_state(db: Any) -> str | None:
    """The stored text of the controller state; None when no scan has stored one."""
    from sqlalchemy import select

    from app.db_models import RankingState
    from app.services.ranking.vocabulary import STATE_KEY

    row = db.execute(select(RankingState.payload).where(RankingState.state_key == STATE_KEY)).one_or_none()
    if row is not None and not isinstance(row.payload, str):
        raise Refused("stored_value_refused")
    return None if row is None else row.payload


def build(db: Any, target: IO[bytes], *, environment: str) -> None:
    now = shared.clock()
    with Rows() as log:
        events(db, log)
        shared.compose([("report", REPORT), ("format_version", FORMAT_VERSION), ("environment", environment), ("exported_utc", seconds(now)),
                        ("events", log), ("stored_state", stored_state(db))], target)


def main(argv: list[str] | None = None, *, engine: Any = None) -> int:
    args = shared.base_parser(__doc__, private=True).parse_args(argv)
    return shared.run(args, lambda db, target: build(db, target, environment=args.environment), refusals=REFUSALS, engine=engine)


if __name__ == "__main__":
    sys.exit(main())
