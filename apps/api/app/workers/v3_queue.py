"""The V3 queue's operator commands (plan Phase 6 F "runbook", I; Phase 6 spec 4.15; infra/cloudrun/deployment.md, Phase 6).

In-image; it connects as the API does (the Cloud SQL Python connector when CLOUD_SQL_CONNECTION_NAME is set) and logs
JSON lines on the qcai.worker logger (counts, seq numbers and hashes only).
  scan [--limit N] [--until-done]       one scan (or scans until the ledger is read); refused while V3_QUEUE is off
  cycle                                 scheduled bounded scan, then fresh status (including on refusal or failure)
  status                                v3.status with the SLIs (metrics.slis) and the stop
  verify-gold [--expect-head SEQ:HASH]  walks the gold chain; v3.gold_verified with the count, the head and the problems
  export-gold --path P [--all]          the applied items' final gold rows (every row with --all) as JSON lines, to a
                                        path outside the application tree and the repository checkout: the archive
                                        before a downgrade and the recalibration input Phase 7 consumes (DI-93)
Exit codes: 0 ok, 1 a failed check, partial cycle or operational failure, 2 a usage error or a refusal (V3 off, an export path inside the
application tree or the repository checkout). Run as: python -m app.workers.v3_queue <command> ...
Events: v3.scan_finished (scans, last), v3.scan_refused (reason), v3.status (mode and the SLIs), v3.gold_verified (count,
head_seq, head_hash, problem_count, problems), v3.gold_exported (count, applied_only), v3.gold_export_refused.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
import sys
from time import monotonic

from app.core.config import get_settings
from app.core.config_package import get_config_package
from app.core.db import SessionLocal
from app.core.structured_logging import FIELDS
from app.services import v3
from app.workers.common import LOGGER

EXIT_OK, EXIT_FAILED, EXIT_USAGE = 0, 1, 2


# A single aggregate observation only after the final short page. Keep one minute for a fresh
# status transaction. The Cloud Run task timeout is an outer backstop for blocked connections.
CYCLE_PAGE_SIZE = 500
CYCLE_MAX_PAGES = 20
CYCLE_TIMEOUT_SECONDS = 600
STATUS_RESERVE_SECONDS = 60


class _TimeLimit(Exception):
    pass


def _remaining_ms(deadline: float) -> int:
    left = int((deadline - monotonic()) * 1000)
    if left <= 0:
        raise _TimeLimit
    return left


@contextmanager
def _session_before(deadline: float):
    """Check between statements, including within a page. Bound the PostgreSQL advisory lock wait too."""
    from sqlalchemy import event

    _remaining_ms(deadline)
    with SessionLocal() as db:
        connection = db.connection()
        postgres = connection.dialect.name == "postgresql"

        def check_time(conn, cursor, statement, parameters, context, executemany):
            # After a failed statement PostgreSQL rejects SET LOCAL until the savepoint is restored.
            # The next statement and the final deadline check still enforce the original budget.
            if postgres and statement.startswith("ROLLBACK TO SAVEPOINT "):
                return
            remaining = _remaining_ms(deadline)
            if postgres:
                # Transaction-local, including the first statement. Only our integer budget is interpolated.
                cursor.execute(f"SET LOCAL statement_timeout = {remaining}")

        event.listen(connection, "before_cursor_execute", check_time)
        event.listen(db, "before_commit", lambda session: _remaining_ms(deadline))
        yield db


def _cycle_scan(settings, package, deadline: float) -> int:
    from app.services.v3.scan import run_scan

    pages = []
    for _ in range(CYCLE_MAX_PAGES):
        _remaining_ms(deadline)
        page = run_scan(settings=settings, package=package, limit=CYCLE_PAGE_SIZE, now=datetime.now(UTC),
                        session_factory=lambda: _session_before(deadline), publish=False)
        pages.append(page)
        _remaining_ms(deadline)
        if page.done:
            # Each page has already committed. Never count skipped ranges if another worker advanced the cursor.
            if any(left.to_seq != right.from_seq for left, right in zip(pages, pages[1:])):
                LOGGER.error("v3_cycle_cursor_gap", extra={FIELDS: {"event": "v3.scan", "done": False}})
                return EXIT_FAILED
            counts = {key: sum(getattr(item, key) for item in pages) for key in (
                "records", "deliveries", "drawn_x6", "drawn_x5", "items_created", "items_updated", "model_changes", "unparsed")}
            LOGGER.info("V3 scheduled scan", extra={FIELDS: {
                "event": "v3.scan", "done": True, "from_seq": pages[0].from_seq, "to_seq": page.to_seq, **counts}})
            return EXIT_OK
    LOGGER.error("v3_cycle_page_limit", extra={FIELDS: {"event": "v3.scan", "done": False}})
    return EXIT_FAILED


def _cycle() -> int:
    """One invocation. Never publish a partial numerator or denominator, even after a committed page."""
    from app.services.v3.metrics import slis
    from app.services.v3.package_check import check_v3_package

    end = monotonic() + CYCLE_TIMEOUT_SECONDS
    scan_end = end - STATUS_RESERVE_SECONDS
    try:
        settings = get_settings()
        package = get_config_package(settings)
        available = package.v3 is not None and not check_v3_package(package, structural=False)
    except Exception:  # DI-153: never log a rejected value, exception text or traceback
        available = False
    if not available:
        LOGGER.error("v3_cycle_package_unavailable", extra={FIELDS: {"event": "v3.status", "queue": None}})
        return EXIT_USAGE

    try:
        v3.require_on(settings, package)
        code = _cycle_scan(settings, package, scan_end)
    except v3.V3Off:
        LOGGER.warning("V3 scan refused", extra={FIELDS: {"event": "v3.scan_refused", "reason": "v3_off"}})
        code = EXIT_USAGE
    except Exception as exc:
        if isinstance(exc, _TimeLimit) or monotonic() >= scan_end:
            LOGGER.error("v3_cycle_time_limit", extra={FIELDS: {"event": "v3.scan", "done": False}})
        else:
            LOGGER.error("v3_cycle_scan_failed", extra={FIELDS: {"event": "v3.scan", "done": False}})
        code = EXIT_FAILED
    except BaseException:
        # A page may have committed. Mark the gap without partial counts and preserve the interruption.
        LOGGER.error("v3_cycle_interrupted", extra={FIELDS: {"event": "v3.scan", "done": False}})
        raise

    try:
        with _session_before(end) as db:
            body = slis(db, package, now=datetime.now(UTC), settings=settings)
        _remaining_ms(end)
        mode = v3.mode(settings, package)
    except Exception:
        LOGGER.error("v3_cycle_status_unavailable", extra={FIELDS: {"event": "v3.status", "queue": None}})
        return EXIT_FAILED
    LOGGER.info("V3 status", extra={FIELDS: {"event": "v3.status", "mode": mode, **body}})
    return code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    scan = commands.add_parser("scan")
    scan.add_argument("--limit", type=int, default=500)
    scan.add_argument("--until-done", action="store_true")
    commands.add_parser("status")
    commands.add_parser("cycle")
    verify = commands.add_parser("verify-gold")
    verify.add_argument("--expect-head", default=None)
    export = commands.add_parser("export-gold")
    export.add_argument("--path", type=Path, required=True)
    export.add_argument("--all", action="store_true")
    try:
        args = parser.parse_args(argv)
    except SystemExit:
        return EXIT_USAGE
    if args.command == "cycle":
        return _cycle()
    settings = get_settings()
    package = get_config_package(settings)
    if args.command == "scan":
        from app.services.v3.scan import run_scan, scan_until_done

        if not 1 <= args.limit <= 10_000:
            return EXIT_USAGE
        try:
            results = (scan_until_done(settings=settings, package=package, limit=args.limit) if args.until_done
                       else [run_scan(settings=settings, package=package, limit=args.limit)])
        except v3.V3Off:
            LOGGER.warning("V3 scan refused: V3_QUEUE is off", extra={FIELDS: {"event": "v3.scan_refused", "reason": "v3_off"}})
            return EXIT_USAGE
        LOGGER.info("V3 scan finished", extra={FIELDS: {"event": "v3.scan_finished", "scans": len(results), "last": asdict(results[-1])}})
        return EXIT_OK
    if args.command == "status":
        from app.services.v3.metrics import slis

        if package.v3 is None:
            return EXIT_USAGE
        with SessionLocal() as db:
            body = slis(db, package, now=datetime.now(UTC), settings=settings)
        LOGGER.info("V3 status", extra={FIELDS: {"event": "v3.status", "mode": v3.mode(settings, package), **body}})
        return EXIT_OK
    if args.command == "verify-gold":
        from app.services.ledger import parse_head
        from app.services.v3.gold import verify_gold_store

        try:
            expected = parse_head(args.expect_head)
        except ValueError:
            return EXIT_USAGE
        with SessionLocal() as db:
            check = verify_gold_store(db, expected_head=expected)
        LOGGER.info("V3 gold store verified", extra={FIELDS: {"event": "v3.gold_verified", "count": check.count, "head_seq": check.head_seq,
                                                               "head_hash": check.head_hash, "problem_count": len(check.problems),
                                                               "problems": list(check.problems)}})
        return EXIT_OK if check.ok else EXIT_FAILED
    from app.services.v3.gold import export_gold

    try:
        with SessionLocal() as db:
            count = export_gold(db, args.path, applied_only=not args.all)
    except ValueError:
        LOGGER.warning("V3 gold export refused: the path lies inside the application tree or the repository checkout",
                       extra={FIELDS: {"event": "v3.gold_export_refused"}})
        return EXIT_USAGE
    LOGGER.info("V3 gold rows exported", extra={FIELDS: {"event": "v3.gold_exported", "count": count, "applied_only": not args.all}})
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
