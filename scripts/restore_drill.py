"""The restore drill's tooling (plan Phase 11 task 7, AC-11-7; design E21 and E25; infra/cloudrun/disaster-recovery.md).

Modes:
  counts [--report PATH]
      Exact COUNT(*) of every table in the database's current schema, alembic_version included, read in one snapshot
      (REPEATABLE READ on PostgreSQL). The table set comes from the schema itself, never from a hard-coded list. The
      report holds table names, counts and the Alembic revision only: no row content.
  compare SOURCE TARGET [--report PATH]
      Two counts reports of one moment (Tier C: the frozen clone and the restore of its own on-demand backup; Tier L:
      the source and the restored database): the table sets, every count and the Alembic
      revision must be equal. The tolerance is package v9's operations.dr.row_count_tolerance (0). Exit 1 on any
      difference.
  verify [--expect-ledger-head SEQ:HASH] [--report PATH]
      The three verifiers, called in this process against the database: the response ledger's chain
      (app.services.ledger.verify_response_ledger), the security log's chain (verify_security_log) and the ranking
      replay check (app.workers.ranking.replay_check, which appends the ranking stop on a mismatch, as
      `python -m app.workers.ranking replay --check` does). Exit 1 when one fails.
  local [--report PATH]
      Tier L, the CI round trip (a required step of the api-postgres legs): on the PostgreSQL server DATABASE_URL names,
      it creates a source database over an AUTOCOMMIT driver connection, builds the schema as start-up does
      (create_all and the schema upgrades, stamped at the Alembic head), writes synthetic rows (security events, and
      rate-limit windows that start-up's retention pass deletes), dumps it with `pg_dump -Fc`, creates a fresh
      restore database the same way and restores into it with `pg_restore --dbname`. Then, in this order and only in
      this order: count, compare, check that the triggers came back, verify, and only then connect (start-up's
      database step: create_all, the schema upgrades and the retention pass). Both databases are dropped, the server's
      database listing is read to confirm it, and the report states the drill's lifetime. Exit 1 when a step fails.
  plan
      Prints the Tier C steps (Cloud SQL): the timed, compared restore of the frozen clone's on-demand backup (AC-11-7),
      then the backup-set check, a restore of qcai-db's own backup counted and verified (R-37, Q-03). Each gcloud command is marked as a cloud write needing D-05 approval, or as
      a cloud read needing owner approval (a list; the read mark is a deviation from build plan C12, which marks every
      gcloud line as a cloud write, recorded in the runbook's "two marks" paragraph). Nothing is run.

The database is named by DATABASE_URL in the environment only. No option takes a URL and any argument that holds "://"
is refused, so a URL with its password never reaches a command line or a shell history. pg_dump and pg_restore receive
the connection through PGHOST, PGPORT, PGUSER, PGPASSWORD and PGDATABASE in their own environment.

The only processes this script starts are pg_dump and pg_restore, through the literal allow-list PG_TOOLS (design E2;
spec conflict SC-11A-26: E2 gives the new scripts no execute path, and the Tier L round trip needs these two clients).
The verifiers run in this process, and databases are created and dropped over the driver connection, never with
createdb, psql or pg_restore --create. The client major version (`pg_dump --version`, `pg_restore --version`) must be
16 or later, the Cloud SQL major version, and equal to the server's major version. PostgreSQL does not promise that a
newer client's dump or restore loads into an older server: on branch CI run 46343749276 a newer runner pg_restore sent
`SET transaction_timeout`, which the postgres:16 service rejects. The check runs before any database is created.

Exit codes: 0 ok; 1 a difference, a failed verifier or a failed Tier L step; 2 usage or a refusal (no DATABASE_URL, a
URL on the command line, a SQLite database for local, a missing or older client, or a client major that differs from
the server's).
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from datetime import UTC, datetime
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from typing import Any
from uuid import uuid4

REPO_ROOT = Path(__file__).resolve().parents[1]
API_ROOT = REPO_ROOT / "apps" / "api"
for path in (REPO_ROOT, API_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

_AMBIENT_URL = os.environ.get("DATABASE_URL")
# Importing the app must not create or touch a database file; this script builds its own engines.
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from sqlalchemy import create_engine, inspect, text  # noqa: E402
from sqlalchemy.engine import Engine, make_url  # noqa: E402
from sqlalchemy.engine.url import URL  # noqa: E402
from sqlalchemy.exc import SQLAlchemyError  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402
from sqlalchemy.pool import NullPool  # noqa: E402

from app.core.config import normalize_sqlite_database_url  # noqa: E402
from app.core.config_package import get_config_package  # noqa: E402
from app.services.ledger import parse_head, verify_response_ledger  # noqa: E402
from app.services.security_log import verify_security_log  # noqa: E402
from app.workers.ranking import replay_check  # noqa: E402

EXIT_OK, EXIT_FAILED, EXIT_USAGE = 0, 1, 2
# The only processes this script may start (design E2; the Tier L round trip).
PG_TOOLS = ("pg_dump", "pg_restore")
# The Cloud SQL major version; CI's service is postgres:16. The clients must be this version or later and equal to the
# server's major (client_server_mismatch).
MINIMUM_CLIENT_MAJOR = 16
REPORT_NAME = "restore-drill"
FORMAT_VERSION = 1
# The order E21 requires: restore, count, verify, then and only then connect any API or job.
ORDER = ("restore", "count", "verify", "connect")
# A Tier C report's steps, exactly, in the order tier_c_plan runs them: the frozen clone, its counts and its on-demand
# backup; the compare instance's timed restore, its counts, the compare and its verify (restore, count and verify name
# these three only, so ORDER holds); the qcai-db backup's restore, counts and verify (the backup-set check); the
# teardown. A Tier C drill never connects an API or job to a restored instance.
TIER_C_STEPS = ("clone", "clone_count", "backup", "restore", "count", "compare", "verify", "backup_restore", "backup_count", "backup_verify",
                "teardown")
# Scratch database names: generated, lower-case, never a learner identifier.
SOURCE_PREFIX, RESTORE_PREFIX = "drill_source_", "drill_restore_"
# Keys every drill report carries (docs/operations/dr/drill_report_format.md). Tier C reports add TIER_C_KEYS.
REPORT_KEYS = ("report", "format_version", "tier", "started_utc", "finished_utc", "lifetime_s", "order", "steps", "source", "target",
               "compare", "verify", "teardown", "ok")
# The two tiers a report may name: L (CI, local PostgreSQL) and C (Cloud SQL). Any other tier is refused.
TIERS = ("L", "C")
# Keys a Tier L report adds (local writes them all).
TIER_L_KEYS = ("client_major", "server_major", "triggers", "connect")
# Keys a Tier C report adds. The AC-11-7 restore is the compare restore (compare_backup_id into the compare instance):
# it is timed, compared and verified. backup_id is the qcai-db backup restored as the backup-set check (R-37, Q-03),
# counted (backup_target) and verified (backup_verify), not timed.
TIER_C_KEYS = ("compare_backup_id", "restore_started_utc", "verified_utc", "restore_to_verified_s", "rto_s", "within_rto", "repoint_s",
               "backup_id", "backup_target", "backup_verify")
# The three verifiers a verify part names; its ok is their conjunction.
VERIFIERS = ("ledger", "security_log", "ranking")
# A report never holds a credential or a connection string (drill hygiene, E21).
# Production's Cloud SQL instance: a Tier C drill clones it and restores its backups, never deletes it.
PRODUCTION_INSTANCE = "qcai-db"
FORBIDDEN_REPORT_KEYS = ("url", "database_url", "password", "host", "user", "username", "dsn")
_VERSION = re.compile(r"\(PostgreSQL\) (\d+)")


class DrillRefused(Exception):
    """A usage error or a refused precondition (exit 2)."""


class DrillFailed(Exception):
    """A Tier L step that did not complete (exit 1)."""


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _iso(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


# --- processes: pg_dump and pg_restore only -------------------------------------------------------------------------


def run_pg_tool(argv: list[str], *, env: dict[str, str]) -> subprocess.CompletedProcess:
    """Run pg_dump or pg_restore. Every other program is refused, and so is any argument that holds a URL."""
    if not argv or argv[0] not in PG_TOOLS:
        raise DrillRefused(f"restore_drill may run only {' and '.join(PG_TOOLS)}, not {argv[:1]}")
    if any("://" in part for part in argv):
        raise DrillRefused("a database URL never goes on a command line; the connection is passed in the environment")
    return subprocess.run(argv, env=env, capture_output=True, text=True, timeout=900, check=False)


def client_major(tool: str) -> int:
    """The major version of an allow-listed client, from `<tool> --version`."""
    completed = run_pg_tool([tool, "--version"], env=dict(os.environ))
    found = _VERSION.search(completed.stdout or "")
    if completed.returncode != 0 or not found:
        raise DrillRefused(f"{tool} --version did not report a PostgreSQL version")
    return int(found.group(1))


def libpq_environment(url: URL, database: str) -> dict[str, str]:
    """The child environment for pg_dump/pg_restore: the parent's, without any ambient database setting, plus the
    connection to `database` on the server `url` names. The password travels only here."""
    env = {key: value for key, value in os.environ.items() if key != "DATABASE_URL" and not key.startswith("PG")}
    env.update({"PGHOST": url.host or "localhost", "PGPORT": str(url.port or 5432), "PGDATABASE": database, "PGCONNECT_TIMEOUT": "10"})
    if url.username:
        env["PGUSER"] = url.username
    if url.password:
        env["PGPASSWORD"] = str(url.password)
    sslmode = url.query.get("sslmode")
    if isinstance(sslmode, str):
        env["PGSSLMODE"] = sslmode
    return env


# --- counts and compare ---------------------------------------------------------------------------------------------


def count_tables(engine: Engine) -> dict[str, Any]:
    """Exact row counts of every table in the current schema, in one snapshot. Names and counts only."""
    with engine.connect() as connection:
        if connection.dialect.name == "postgresql":
            connection = connection.execution_options(isolation_level="REPEATABLE READ")
        with connection.begin():
            names = sorted(inspect(connection).get_table_names())
            quote = connection.dialect.identifier_preparer.quote
            counts = {name: int(connection.execute(text(f"SELECT count(*) FROM {quote(name)}")).scalar_one()) for name in names}
            revisions = sorted(connection.execute(text("SELECT version_num FROM alembic_version")).scalars()) if "alembic_version" in counts else []
    return {"tables": len(names), "rows": sum(counts.values()), "alembic_revision": revisions, "counts": counts}


def compare_counts(source: dict[str, Any], target: dict[str, Any], *, tolerance: int = 0) -> list[str]:
    """Every difference between two counts reports: the table sets, each count beyond the tolerance, the revision."""
    problems = []
    source_counts, target_counts = source.get("counts") or {}, target.get("counts") or {}
    if not source_counts:
        problems.append("the source holds no table")
    missing = sorted(set(source_counts) - set(target_counts))
    extra = sorted(set(target_counts) - set(source_counts))
    if missing or extra:
        problems.append(f"the table sets differ: missing from the target {missing}, only in the target {extra}")
    for name in sorted(set(source_counts) & set(target_counts)):
        if abs(int(source_counts[name]) - int(target_counts[name])) > tolerance:
            problems.append(f"{name}: {source_counts[name]} rows in the source, {target_counts[name]} in the target")
    if source.get("alembic_revision") != target.get("alembic_revision"):
        problems.append(f"the Alembic revision differs: {source.get('alembic_revision')} in the source, {target.get('alembic_revision')} in the target")
    return problems


def table_triggers(engine: Engine) -> list[str]:
    """The user triggers of the current schema as table.trigger (the append-only, chain and retention guards)."""
    with engine.connect() as connection:
        if connection.dialect.name == "postgresql":
            rows = connection.execute(text(
                "SELECT c.relname, t.tgname FROM pg_catalog.pg_trigger t JOIN pg_catalog.pg_class c ON c.oid = t.tgrelid "
                "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace WHERE NOT t.tgisinternal AND n.nspname = current_schema()"
            ))
        else:
            rows = connection.execute(text("SELECT tbl_name, name FROM sqlite_master WHERE type = 'trigger'"))
        return sorted(f"{table}.{name}" for table, name in rows)


def _tolerance() -> int:
    return get_config_package().operations.dr.row_count_tolerance


# --- verify ---------------------------------------------------------------------------------------------------------


def verify(session_factory: Callable[[], Session], *, expected_ledger_head: tuple[int, str] | None = None) -> dict[str, Any]:
    """The three verifiers, in this process. Counts, sequence numbers and reason codes only: no row content."""
    with session_factory() as db:
        ledger = verify_response_ledger(db, expected_head=expected_ledger_head)
    with session_factory() as db:
        security = verify_security_log(db)
    ranking_ok, ranking = replay_check(session_factory=session_factory)
    return {
        "ok": bool(ledger.ok and security.ok and ranking_ok),
        "ledger": {"ok": bool(ledger.ok), "records": ledger.count, "last_seq": ledger.last_seq, "head_hash": ledger.head_hash,
                   "problem_count": len(ledger.problems)},
        "security_log": {"ok": bool(security.ok), "events": security.count, "last_seq": security.last_seq, "head_hash": security.head_hash,
                         "problem_count": len(security.problems)},
        "ranking": {"ok": bool(ranking_ok), "mismatch": ranking.get("mismatch"), "first_mismatch_seq": ranking.get("first_mismatch_seq")},
    }


# --- Tier L ---------------------------------------------------------------------------------------------------------


def build_source(engine: Engine) -> None:
    """The schema as start-up builds it (create_all and the schema upgrades), stamped at the Alembic head the way the
    runbook stamps a create_all database (infra/cloudrun/deployment.md)."""
    from alembic.config import Config
    from alembic.runtime.migration import MigrationContext
    from alembic.script import ScriptDirectory

    from app import db_models  # noqa: F401  (registers every table)
    from app.core.db import Base
    from app.core.schema_upgrades import run_schema_upgrades

    Base.metadata.create_all(bind=engine)
    run_schema_upgrades(engine)
    script = ScriptDirectory.from_config(Config(str(API_ROOT / "alembic.ini")))
    with engine.begin() as connection:
        MigrationContext.configure(connection).stamp(script, "head")


def seed_synthetic_rows(session_factory: Callable[[], Session], *, now: datetime) -> None:
    """Synthetic rows only (no learner, no corpus text): three chained security events, and five rate-limit windows,
    three already expired, which start-up's retention pass deletes. A count taken after any API or job connects
    therefore differs from the source."""
    from app.db_models import RateLimitCounter
    from app.services.security_log import stage_security_event

    with session_factory() as db:
        for number in range(3):
            stage_security_event(db, "restore_drill.synthetic", "success", actor_role="operator", details={"n": number}, now=now)
        for number in range(5):
            key = hashlib.sha256(f"restore-drill:{number}".encode()).hexdigest()
            expires = now.timestamp() + (-3600 if number < 3 else 3600)
            db.add(RateLimitCounter(key=key, count=1, expires_at=expires))
        db.commit()


def connect_as_startup(engine: Engine) -> dict[str, int]:
    """What start-up does to the database (main._initialize_database): create_all, the schema upgrades and the
    retention pass. The drill runs it last, after counting and verifying."""
    from app import db_models  # noqa: F401
    from app.core.db import Base
    from app.core.schema_upgrades import run_schema_upgrades
    from app.services.retention import run_retention_cleanup

    Base.metadata.create_all(bind=engine)
    run_schema_upgrades(engine)
    with sessionmaker(bind=engine)() as db:
        return run_retention_cleanup(db)


def _server_major(engine: Engine) -> int:
    with engine.connect() as connection:
        return int(connection.execute(text("SHOW server_version_num")).scalar_one()) // 10000


def client_server_mismatch(majors: dict[str, int], server_major: int) -> str | None:
    """None when every client major equals the server's, else the refusal text (no URL, host or user in it)."""
    different = {tool: major for tool, major in majors.items() if major != server_major}
    if not different:
        return None
    return (f"the PostgreSQL clients must have the server's major version {server_major}: {different}; a newer client's "
            "dump or restore is not guaranteed to load into an older server")


def _tool(tool: str, arguments: list[str], url: URL, database: str) -> None:
    completed = run_pg_tool([tool, *arguments], env=libpq_environment(url, database))
    if completed.returncode != 0:
        # The synthetic source holds no learner data; the client's last line names the failing object.
        tail = (completed.stderr or "").strip().splitlines()[-1:] or [""]
        raise DrillFailed(f"{tool} exited {completed.returncode}: {tail[0][:300]}")


def local_round_trip(server_url: str, *, seed: Callable[[Callable[[], Session]], None] | None = None,
                     now: Callable[[], datetime] = _utc_now) -> dict[str, Any]:
    """Tier L. `seed` may write more synthetic rows into the source (the tests add a ledger record)."""
    url = make_url(server_url)
    if url.get_backend_name() != "postgresql":
        raise DrillRefused("local needs a PostgreSQL server (DATABASE_URL); SQLite has no pg_dump")
    majors = {tool: client_major(tool) for tool in PG_TOOLS}
    old = {tool: major for tool, major in majors.items() if major < MINIMUM_CLIENT_MAJOR}
    if old:
        raise DrillRefused(f"the PostgreSQL clients must be {MINIMUM_CLIENT_MAJOR} or later: {old}")
    admin = create_engine(url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        server_major = _server_major(admin)
    except Exception:
        admin.dispose()
        raise
    mismatch = client_server_mismatch(majors, server_major)
    if mismatch:
        admin.dispose()
        raise DrillRefused(mismatch)
    token = uuid4().hex[:12]
    source_name, restore_name = f"{SOURCE_PREFIX}{token}", f"{RESTORE_PREFIX}{token}"
    started = now()
    clock = time.monotonic()
    report: dict[str, Any] = {"report": REPORT_NAME, "format_version": FORMAT_VERSION, "tier": "L", "started_utc": _iso(started),
                              "client_major": majors, "server_major": server_major, "order": list(ORDER), "steps": []}
    steps: list[str] = report["steps"]
    created: list[str] = []
    engines: list[Engine] = []

    def database(name: str) -> Engine:
        with admin.connect() as connection:
            connection.exec_driver_sql(f'CREATE DATABASE "{name}"')
        created.append(name)
        engine = create_engine(url.set(database=name), poolclass=NullPool)
        engines.append(engine)
        return engine

    try:
        source = database(source_name)
        build_source(source)
        factory = sessionmaker(bind=source)
        seed_synthetic_rows(factory, now=started)
        if seed is not None:
            seed(factory)
        source_counts = count_tables(source)
        source_triggers = table_triggers(source)
        steps.append("source")
        with tempfile.TemporaryDirectory(prefix="restore-drill-") as scratch:
            dump = str(Path(scratch) / "source.dump")
            _tool("pg_dump", ["--format=custom", "--no-owner", "--no-privileges", f"--file={dump}"], url, source_name)
            steps.append("dump")
            target = database(restore_name)
            _tool("pg_restore", ["--no-owner", "--no-privileges", "--exit-on-error", "--single-transaction", f"--dbname={restore_name}", dump],
                  url, restore_name)
        steps.append("restore")
        # Count before anything connects: start-up's retention pass, or the daily job, would change the counts.
        target_counts = count_tables(target)
        steps.append("count")
        problems = compare_counts(source_counts, target_counts, tolerance=_tolerance())
        report.update(source=source_counts, target=target_counts, compare={"ok": not problems, "problems": problems})
        target_triggers = table_triggers(target)
        trigger_problems = [] if target_triggers == source_triggers and source_triggers else [
            f"the triggers differ: {len(source_triggers)} in the source, {len(target_triggers)} in the target"]
        report["triggers"] = {"ok": not trigger_problems, "source": len(source_triggers), "target": len(target_triggers),
                              "problems": trigger_problems}
        report["verify"] = verify(sessionmaker(bind=target))
        steps.append("verify")
        # Then, and only then, connect: start-up's database step on the restored copy.
        deleted = connect_as_startup(target)
        steps.append("connect")
        after = count_tables(target)
        report["connect"] = {"retention_deleted": deleted, "changed_after_connect": compare_counts(source_counts, after, tolerance=_tolerance())}
    finally:
        for engine in engines:
            engine.dispose()
        dropped = []
        for name in created:
            with admin.connect() as connection:
                connection.exec_driver_sql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
            dropped.append(name)
        with admin.connect() as connection:
            listing = sorted(connection.execute(text(
                "SELECT datname FROM pg_database WHERE datname LIKE 'drill\\_source\\_%' OR datname LIKE 'drill\\_restore\\_%'"
            )).scalars())
        admin.dispose()
        finished = now()
        report["teardown"] = {"created": list(created), "dropped": dropped, "listing": listing,
                              "ok": bool(created) and set(created) <= set(dropped) and not set(created) & set(listing)}
        report["finished_utc"] = _iso(finished)
        report["lifetime_s"] = round(time.monotonic() - clock, 3)
        steps.append("teardown")
    report["ok"] = bool(report["compare"]["ok"] and report["triggers"]["ok"] and report["verify"]["ok"] and report["teardown"]["ok"]
                        and steps.index("count") < steps.index("connect") and steps.index("verify") < steps.index("connect"))
    return report


# --- the report -----------------------------------------------------------------------------------------------------


def _seconds(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and value >= 0


def _moment(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None


def tier_c_rto_problems(report: dict[str, Any], *, rto_s: float | None = None) -> list[str]:
    """The AC-11-7 fields of a Tier C report must agree with each other and with package v9 (drill_report_format.md):
    restore_started_utc and verified_utc are UTC ISO times; restore_to_verified_s is a non-negative number of seconds
    equal to verified_utc minus restore_started_utc (within one second); rto_s is operations.dr.rto.database_tier_hours
    x 3600; within_rto is a bool equal to restore_to_verified_s <= rto_s; repoint_s is null or a non-negative number. A
    missing key is reported by report_problems, not here."""
    expected_rto = get_config_package().operations.dr.rto_database_hours * 3600 if rto_s is None else rto_s
    problems: list[str] = []
    measure, rto, within = report.get("restore_to_verified_s"), report.get("rto_s"), report.get("within_rto")
    times = {key: _moment(report.get(key)) for key in ("restore_started_utc", "verified_utc") if key in report}
    if any(moment is None for moment in times.values()):
        problems.append("restore_started_utc and verified_utc must be UTC ISO times")
    if "restore_to_verified_s" in report:
        if not _seconds(measure):
            problems.append("restore_to_verified_s must be a non-negative number of seconds")
        elif len(times) == 2 and None not in times.values() and abs(
                (times["verified_utc"] - times["restore_started_utc"]).total_seconds() - measure) > 1:
            problems.append("restore_to_verified_s must equal verified_utc minus restore_started_utc")
    if "rto_s" in report and (not _seconds(rto) or rto != expected_rto):
        problems.append(f"rto_s must be the package's RTO, {expected_rto} s (operations.dr.rto.database_tier_hours x 3600)")
    if "within_rto" in report:
        if not isinstance(within, bool):
            problems.append("within_rto must be true or false")
        elif _seconds(measure) and _seconds(rto) and within != (measure <= rto):
            problems.append("within_rto must equal restore_to_verified_s <= rto_s")
    if "repoint_s" in report and report["repoint_s"] is not None and not _seconds(report["repoint_s"]):
        problems.append("repoint_s must be null or a non-negative number of seconds")
    return problems


def order_held(steps: Any) -> bool:
    """Whether `steps` ran restore, count and verify once each, in that order, all three before any connect (ORDER)."""
    if not isinstance(steps, list) or not all(isinstance(step, str) for step in steps):
        return False
    if any(steps.count(step) != 1 for step in ORDER[:3]):
        return False
    first_connect = steps.index("connect") if "connect" in steps else len(steps)
    return steps.index("restore") < steps.index("count") < steps.index("verify") < first_connect


def _part_ok(report: dict[str, Any], key: str) -> bool:
    part = report.get(key)
    return isinstance(part, dict) and part.get("ok") is True


def verdict_parts(report: dict[str, Any]) -> list[str]:
    """The parts whose ok the report's ok follows from: compare, verify and teardown; Tier L also the triggers; Tier C
    also backup_verify (the backup-set check)."""
    tier = report.get("tier")
    return ["compare", "verify", "teardown", *(["triggers"] if tier == "L" else []), *(["backup_verify"] if tier == "C" else [])]


def verdict_problems(report: dict[str, Any]) -> list[str]:
    """The report's own verdict must follow from its parts (drill_report_format.md): `ok` is true exactly when the parts
    of verdict_parts are ok, `steps` ran restore, count and verify once each in that order before any connect and, for
    Tier C, the compared restore was verified within the RTO (`within_rto` true). A Tier L report's steps also include
    the connect its `connect` key reports; a Tier C report's steps are exactly TIER_C_STEPS, and its order held only
    then. Whether each part's own ok follows from its data is part_problems'."""
    problems: list[str] = []
    steps = report.get("steps")
    held = order_held(steps)
    if not held:
        problems.append("steps must run restore, count and verify once each, in that order, all before any connect")
    elif report.get("tier") == "L" and "connect" not in steps:
        problems.append("a Tier L report's steps must include connect, after verify")
    if report.get("tier") == "C" and steps != list(TIER_C_STEPS):
        held = False
        problems.append(f"a Tier C report's steps must be {list(TIER_C_STEPS)}")
    parts = verdict_parts(report)
    expected = all(_part_ok(report, key) for key in parts) and held
    tier_c = report.get("tier") == "C"
    if tier_c:
        expected = expected and report.get("within_rto") is True
    verdict = report.get("ok")
    if not isinstance(verdict, bool):
        problems.append("ok must be true or false")
    elif verdict != expected:
        problems.append(f"ok must be {str(expected).lower()}: true exactly when {', '.join(parts)} are ok and the order held"
                        + (", and the restore was within the RTO" if tier_c else ""))
    return problems


def time_problems(report: dict[str, Any]) -> list[str]:
    """The drill's times must agree: started_utc and finished_utc are UTC ISO times in that order, lifetime_s is their
    difference (within one second), and a Tier C report's restore_started_utc and verified_utc lie, in that order,
    between them (the restore and its verification happen inside the drill's lifetime)."""
    started, finished = _moment(report.get("started_utc")), _moment(report.get("finished_utc"))
    if started is None or finished is None:
        return ["started_utc and finished_utc must be UTC ISO times"]
    if finished < started:
        return ["finished_utc must not be before started_utc"]
    problems: list[str] = []
    lifetime = report.get("lifetime_s")
    if _seconds(lifetime) and abs((finished - started).total_seconds() - lifetime) > 1:
        problems.append("lifetime_s must equal finished_utc minus started_utc")
    if report.get("tier") == "C":
        restore, verified = _moment(report.get("restore_started_utc")), _moment(report.get("verified_utc"))
        if restore is not None and verified is not None and not started <= restore <= verified <= finished:
            problems.append("restore_started_utc and verified_utc must lie, in that order, between started_utc and finished_utc")
    return problems


def tier_c_backup_problems(report: dict[str, Any]) -> list[str]:
    """A Tier C report names two different backups: compare_backup_id, the frozen clone's on-demand backup whose restore
    is timed, compared with the clone and verified (AC-11-7), and backup_id, the qcai-db backup restored, counted and
    verified as the backup-set check (R-37, Q-03). A missing key is reported by report_problems, not here."""
    problems: list[str] = []
    named = {key: report.get(key) for key in ("backup_id", "compare_backup_id") if key in report}
    for key, value in named.items():
        if not isinstance(value, str) or not value.strip():
            problems.append(f"{key} must name a Cloud SQL backup")
    if len(named) == 2 and named["backup_id"] == named["compare_backup_id"]:
        problems.append("backup_id (the qcai-db backup) and compare_backup_id (the clone's backup) must differ")
    return problems


def _count(value: Any) -> bool:
    """A non-negative int (never a bool): a row, record, event or trigger count."""
    return type(value) is int and value >= 0


def _names(value: Any) -> bool:
    """A list of non-empty strings (it may be empty)."""
    return isinstance(value, list) and all(isinstance(item, str) and item for item in value)


def _seq_or_null(value: Any) -> bool:
    return value is None or _count(value)


def _text_or_null(value: Any) -> bool:
    return value is None or (isinstance(value, str) and bool(value))


# Each verifier's fields in a verify part (verify()'s output) with their checks, and the rule its ok follows: the ledger
# and the security log are ok exactly when they found no problem, the ranking exactly when no mismatch was found.
VERIFIER_FIELDS: dict[str, tuple[tuple[str, Callable[[Any], bool]], ...]] = {
    "ledger": (("records", _count), ("last_seq", _seq_or_null), ("head_hash", _text_or_null), ("problem_count", _count)),
    "security_log": (("events", _count), ("last_seq", _seq_or_null), ("head_hash", _text_or_null), ("problem_count", _count)),
    "ranking": (("mismatch", _text_or_null), ("first_mismatch_seq", _seq_or_null)),
}


def _verifier_ok(name: str, verifier: dict[str, Any]) -> bool:
    return verifier["problem_count"] == 0 if name != "ranking" else verifier["mismatch"] is None


# The count field of each chained verifier; its last_seq and head_hash are null exactly when it counted nothing.
CHAIN_COUNTS = {"ledger": "records", "security_log": "events"}


def _verify_problems(report: dict[str, Any], key: str) -> list[str]:
    """A verify part (verify, and Tier C's backup_verify) states each verifier's ok and fields (VERIFIER_FIELDS); the
    ledger's and the security log's last_seq and head_hash are null exactly when it counted nothing; each verifier's ok
    follows from its fields, and the part's ok is true exactly when all three are ok."""
    part = report.get(key)
    if not isinstance(part, dict):
        return [f"{key} must be a verify report"]
    problems: list[str] = []
    for verifier, fields in VERIFIER_FIELDS.items():
        found = part.get(verifier)
        if not isinstance(found, dict) or not isinstance(found.get("ok"), bool):
            problems.append(f"{key}.{verifier} must state ok true or false")
        elif not all(field in found and check(found[field]) for field, check in fields):
            problems.append(f"{key}.{verifier} must state {', '.join(field for field, _check in fields)}")
        elif verifier in CHAIN_COUNTS and any((found[field] is None) is not (found[CHAIN_COUNTS[verifier]] == 0)
                                              for field in ("last_seq", "head_hash")):
            problems.append(f"{key}.{verifier}.last_seq and head_hash must be null exactly when it counted nothing")
        elif found["ok"] is not _verifier_ok(verifier, found):
            rule = "its mismatch is null" if verifier == "ranking" else "its problem_count is 0"
            problems.append(f"{key}.{verifier}.ok must be true exactly when {rule}")
    oks = [part[verifier].get("ok") if isinstance(part.get(verifier), dict) else None for verifier in VERIFIERS]
    if all(isinstance(ok, bool) for ok in oks) and part.get("ok") is not all(oks):
        problems.append(f"{key}.ok must be true exactly when {', '.join(VERIFIERS)} are ok")
    return problems


# Each verify part and the counts report of the same restored database, read before anything connected: verify and the
# target (Tier C: the compare instance), Tier C's backup_verify and backup_target (the scratch instance).
VERIFIED_SIDES = {"verify": "target", "backup_verify": "backup_target"}


def _chains_stated(part: Any) -> bool:
    """Whether a verify part states the ledger's and the security log's ok and every field of theirs, well formed."""
    return isinstance(part, dict) and all(
        isinstance(part.get(verifier), dict) and isinstance(part[verifier].get("ok"), bool)
        and all(field in part[verifier] and check(part[verifier][field]) for field, check in VERIFIER_FIELDS[verifier])
        for verifier in CHAIN_COUNTS)


def verify_counts_problems(report: dict[str, Any]) -> list[str]:
    """A verify part read the database its counts report counted: verify the target, Tier C's backup_verify the
    backup_target. The security log's events equal that report's security_events rows; the ledger's records never
    exceed its response_ledger rows and equal them when the ledger is ok (it walks the records up to the chain head, so
    a record past the head is a problem it does not count). A table the counts report lacks holds 0 rows. Not compared
    while either part is malformed (_verify_problems and counts_report_problems report that)."""
    problems: list[str] = []
    for part, side in VERIFIED_SIDES.items():
        if part not in report or side not in report or (part == "backup_verify" and report.get("tier") != "C"):
            continue
        if not _chains_stated(report[part]) or counts_report_problems(report, side):
            continue
        counts, found = report[side]["counts"], report[part]
        ledger, security = found["ledger"], found["security_log"]
        rows = counts.get("response_ledger", 0)
        if ledger["records"] > rows or (ledger["ok"] and ledger["records"] != rows):
            problems.append(f"{part}.ledger.records must equal {side}.counts.response_ledger ({rows}) when the ledger is ok, "
                            "and never exceed it")
        events = counts.get("security_events", 0)
        if security["events"] != events:
            problems.append(f"{part}.security_log.events must equal {side}.counts.security_events ({events})")
    return problems


def counts_report_problems(report: dict[str, Any], side: str) -> list[str]:
    """A counts report (source, target and Tier C's backup_target), as `counts` writes it: `counts` maps each table name
    to its row count (a non-negative int: never row content), `tables` is the number of its tables, `rows` their sum,
    and `alembic_revision` the list of revision ids, one per alembic_version row. A missing side is reported by
    report_problems."""
    if side not in report:
        return []
    value = report[side]
    if not isinstance(value, dict) or not isinstance(value.get("counts"), dict):
        return [f"{side} must be a counts report: tables, rows, alembic_revision and counts"]
    counts = value["counts"]
    if not all(isinstance(name, str) and name for name in counts) or not all(_count(count) for count in counts.values()):
        return [f"{side}.counts holds something other than row counts"]
    problems: list[str] = []
    if not _count(value.get("tables")) or value["tables"] != len(counts):
        problems.append(f"{side}.tables must be the number of tables in {side}.counts")
    if not _count(value.get("rows")) or value["rows"] != sum(counts.values()):
        problems.append(f"{side}.rows must be the sum of {side}.counts")
    revision = value.get("alembic_revision")
    if not _names(revision) or len(revision) != counts.get("alembic_version", 0):
        problems.append(f"{side}.alembic_revision must list one revision id per alembic_version row")
    return problems


def compare_problems(report: dict[str, Any]) -> list[str]:
    """compare states ok and problems; problems is what compare_counts finds between source and target at package v9's
    tolerance, and ok is true exactly when it finds nothing. Not compared while source or target is not a counts
    report (counts_report_problems reports that)."""
    if "compare" not in report:
        return []
    compare = report["compare"]
    if not isinstance(compare, dict) or not isinstance(compare.get("ok"), bool) or not _names(compare.get("problems")):
        return ["compare must state ok true or false and its problems as a list"]
    if any(side not in report or counts_report_problems(report, side) for side in ("source", "target")):
        return []
    tolerance = _tolerance()
    differences = compare_counts(report["source"], report["target"], tolerance=tolerance)
    problems: list[str] = []
    if compare["problems"] != differences:
        problems.append(f"compare.problems must be the differences between source and target at tolerance {tolerance}")
    if compare["ok"] is not (not differences):
        problems.append(f"compare.ok must be {str(not differences).lower()}: the counts of source and target "
                        + ("differ" if differences else "are equal"))
    return problems


def teardown_problems(report: dict[str, Any]) -> list[str]:
    """The teardown proves its own ok: `created` lists what the drill created (Tier L: one drill_source_ and one
    drill_restore_ database; Tier C: three distinct scratch instances, never qcai-db), and teardown.ok is true exactly
    when everything created was dropped and none of it is still in the listing. A Tier C teardown never drops qcai-db.
    A missing teardown, or a dropped or listing that is not a list of names, is reported by report_problems, which then
    refuses the report."""
    teardown = report.get("teardown")
    if not isinstance(teardown, dict) or not _names(teardown.get("listing")) or not _names(teardown.get("dropped")):
        return []
    created = teardown.get("created")
    if not _names(created) or not created:
        return ["teardown.created must list the databases or instances the drill created"]
    problems: list[str] = []
    tier = report.get("tier")
    if tier == "L" and (len(created) != 2 or sorted(name.startswith(SOURCE_PREFIX) for name in created) != [False, True]
                        or sorted(name.startswith(RESTORE_PREFIX) for name in created) != [False, True]):
        problems.append(f"a Tier L teardown.created names one {SOURCE_PREFIX} and one {RESTORE_PREFIX} database")
    if tier == "C":
        if len(created) != 3 or len(set(created)) != 3 or PRODUCTION_INSTANCE in created:
            problems.append(f"a Tier C teardown.created names three distinct scratch instances, never {PRODUCTION_INSTANCE}")
        if PRODUCTION_INSTANCE in teardown["dropped"]:
            problems.append(f"a Tier C teardown never drops {PRODUCTION_INSTANCE}")
    not_dropped = sorted(set(created) - set(teardown["dropped"]))
    left = sorted(set(created) & set(teardown["listing"]))
    gone = not not_dropped and not left
    if teardown.get("ok") is not gone:
        problems.append(f"teardown.ok must be {str(gone).lower()}: " + (
            "everything created was dropped and none of it is listed" if gone
            else "; ".join([*([f"{not_dropped} not dropped"] if not_dropped else []), *([f"{left} still listed"] if left else [])])))
    return problems


def client_problems(report: dict[str, Any]) -> list[str]:
    """A Tier L report's clients match its server: client_major names pg_dump and pg_restore, each an int equal to
    server_major, an int of MINIMUM_CLIENT_MAJOR or later. Missing keys are reported by report_problems."""
    if report.get("tier") != "L" or "client_major" not in report or "server_major" not in report:
        return []
    majors, server = report["client_major"], report["server_major"]
    fine = (isinstance(server, int) and not isinstance(server, bool) and server >= MINIMUM_CLIENT_MAJOR
            and isinstance(majors, dict) and set(majors) == set(PG_TOOLS)
            and all(type(major) is int and major == server for major in majors.values()))
    return [] if fine else [f"a Tier L report's client_major names pg_dump and pg_restore at the server_major, {MINIMUM_CLIENT_MAJOR} or later"]


def triggers_problems(report: dict[str, Any]) -> list[str]:
    """A Tier L report's triggers state ok, the source and target trigger counts and problems; ok is true exactly when
    problems is empty, and never true unless the two counts are equal and above zero."""
    if report.get("tier") != "L" or "triggers" not in report:
        return []
    triggers = report["triggers"]
    if (not isinstance(triggers, dict) or not isinstance(triggers.get("ok"), bool) or not _count(triggers.get("source"))
            or not _count(triggers.get("target")) or not _names(triggers.get("problems"))):
        return ["triggers must state ok, the source and target trigger counts and problems"]
    problems: list[str] = []
    if triggers["ok"] and (triggers["source"] != triggers["target"] or triggers["source"] == 0):
        problems.append("triggers.ok must be false unless the source and target trigger counts are equal and above zero")
    if triggers["ok"] is not (not triggers["problems"]):
        problems.append("triggers.ok must be true exactly when triggers.problems is empty")
    return problems


def connect_problems(report: dict[str, Any]) -> list[str]:
    """A Tier L report's connect states retention_deleted (table name to the rows start-up's retention pass deleted) and
    changed_after_connect (how the counts then differ from the source); a pass that deleted a row changed a count, so
    changed_after_connect then names a difference."""
    if report.get("tier") != "L" or "connect" not in report:
        return []
    connect = report["connect"]
    deleted = connect.get("retention_deleted") if isinstance(connect, dict) else None
    if (not isinstance(deleted, dict) or not all(isinstance(name, str) and name and _count(rows) for name, rows in deleted.items())
            or not _names(connect.get("changed_after_connect"))):
        return ["connect must state retention_deleted (rows deleted per table) and changed_after_connect (a list)"]
    if sum(deleted.values()) > 0 and not connect["changed_after_connect"]:
        return ["connect.changed_after_connect must name a difference when the retention pass deleted a row"]
    return []


def part_problems(report: dict[str, Any]) -> list[str]:
    """Each part holds its own shape, and its ok follows from the data the same report carries
    (drill_report_format.md): the counts reports (counts_report_problems), compare against source and target
    (compare_problems), verify and Tier C's backup_verify against their three verifiers (_verify_problems) and
    against the counts of the database they read (verify_counts_problems), the teardown against what it created (teardown_problems), Tier L's triggers and connect (triggers_problems,
    connect_problems), and a Tier C backup_target with at least one table."""
    problems: list[str] = []
    for side in ("source", "target", "backup_target"):
        problems += counts_report_problems(report, side)
    problems += compare_problems(report)
    for key in ("verify", *(["backup_verify"] if report.get("tier") == "C" else [])):
        if key in report:
            problems += _verify_problems(report, key)
    problems += verify_counts_problems(report)
    problems += teardown_problems(report)
    problems += triggers_problems(report)
    problems += connect_problems(report)
    if report.get("tier") == "C" and "backup_target" in report and not counts_report_problems(report, "backup_target") \
            and not report["backup_target"]["counts"]:
        problems.append("backup_target must hold at least one table")
    return problems


def report_problems(report: dict[str, Any]) -> list[str]:
    """What a drill report lacks, contradicts or must not hold (docs/operations/dr/drill_report_format.md, its "Checks"
    table): the report name and format version; a tier of TIERS; every key of REPORT_KEYS and of the tier's own keys
    (TIER_L_KEYS with matching clients: client_problems; or TIER_C_KEYS, whose AC-11-7 fields agree:
    tier_c_rto_problems, and whose two backups differ: tier_c_backup_problems); the teardown's database or instance
    listing and the drill's lifetime; parts whose shape holds and whose ok follows from their data (part_problems); an
    `ok` that follows from its parts and the order (verdict_problems); times that agree (time_problems); and no URL,
    credential or row content."""
    problems = [f"missing {key}" for key in REPORT_KEYS if key not in report]
    for key, expected in (("report", REPORT_NAME), ("format_version", FORMAT_VERSION)):
        if key in report and (report[key] != expected or type(report[key]) is not type(expected)):
            problems.append(f"{key} must be {expected!r}")
    tier = report.get("tier")
    if tier not in TIERS:
        problems.append(f"tier must be one of {list(TIERS)}, not {tier!r}")
    problems += client_problems(report)
    if tier == "L":
        problems += [f"missing {key}" for key in TIER_L_KEYS if key not in report]
    if tier == "C":
        problems += [f"missing {key}" for key in TIER_C_KEYS if key not in report]
        problems += tier_c_rto_problems(report)
        problems += tier_c_backup_problems(report)
    problems += part_problems(report)
    teardown = report.get("teardown")
    if not isinstance(teardown, dict) or not _names(teardown.get("listing")) or not _names(teardown.get("dropped")):
        problems.append("the teardown must list what was deleted and the listing read afterwards, by name")
    lifetime = report.get("lifetime_s")
    if isinstance(lifetime, bool) or not isinstance(lifetime, (int, float)) or lifetime < 0:
        problems.append("the report must state the drill's lifetime in seconds")
    order = report.get("order")
    if order != list(ORDER):
        problems.append(f"the order must be {list(ORDER)}")
    problems += verdict_problems(report)
    problems += time_problems(report)

    def walk(value: Any, where: str) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                if str(key).lower() in FORBIDDEN_REPORT_KEYS:
                    problems.append(f"{where}{key}: a report holds no connection detail or credential")
                walk(item, f"{where}{key}.")
        elif isinstance(value, list):
            for item in value:
                walk(item, where)
        elif isinstance(value, str) and ("://" in value or "PGPASSWORD" in value):
            problems.append(f"{where.rstrip('.')}: a report holds no URL or credential")

    walk(report, "")
    return problems


# --- Tier C: printed, never run -------------------------------------------------------------------------------------

WRITE_MARK = "# cloud write, D-05 approval"
READ_MARK = "# cloud read, owner approval"


def tier_c_plan() -> list[str]:
    """The Tier C commands (infra/cloudrun/disaster-recovery.md), printed for an approved operator. The gcloud flag
    shapes are INFERRED until the first Tier C drill runs them.

    Two restores, each into its own scratch instance. First, AC-11-7's restore (design E21, "restore start to
    counts-equal-and-verifiers-pass on the restored instance within RTO, against counts from a same-moment clone"):
    the clone of qcai-db is frozen (nothing but `counts`, which only reads, ever connects to it), an on-demand backup is
    taken of that clone, and the compare instance restores that same backup; that one restore is timed from its start
    (restore_started_utc) to its counts compared equal with the clone's at tolerance 0 and every verifier passing on it
    (verified_utc). Second, the backup-set check: the latest backup of qcai-db itself (an automated daily or the
    release's on-demand backup, read from qcai-db's backup listing: Q-03) is restored into the scratch instance,
    counted and verified (R-37, Q-03), not timed. A clone taken now compared with the restore of an earlier qcai-db
    backup would differ by every row written in between, so that pair is never compared.

    Each scratch instance has a public IP and no authorized networks (`--assign-ip`, no `--authorized-networks`): the
    operator reaches it only through the Cloud SQL Auth Proxy with IAM, which needs an address the proxy can reach. An
    instance created with `--no-assign-ip` and no private network would have no connectivity at all."""
    scratch = "--region us-central1 --database-version POSTGRES_16 --assign-ip"
    return [
        f"gcloud sql instances clone qcai-db <clone-instance> --project <project>  {WRITE_MARK}",
        f"gcloud sql users set-password <drill-user> --instance <clone-instance> --project <project> --prompt-for-password  {WRITE_MARK}",
        "python scripts/restore_drill.py counts --report <clone-counts.json>      (DATABASE_URL in the environment, the frozen clone through the IAM connector)",
        f"gcloud sql backups create --instance <clone-instance> --project <project> --description restore-drill  {WRITE_MARK}",
        f"gcloud sql backups list --instance <clone-instance> --project <project>  {READ_MARK}",
        f"gcloud sql instances create <compare-instance> --project <project> {scratch}  {WRITE_MARK}",
        f"gcloud sql backups restore <clone-backup-id> --restore-instance <compare-instance> --backup-instance <clone-instance> --project <project>  {WRITE_MARK}",
        f"gcloud sql users set-password <drill-user> --instance <compare-instance> --project <project> --prompt-for-password  {WRITE_MARK}",
        "python scripts/restore_drill.py counts --report <restored-counts.json>   (DATABASE_URL in the environment, the compare instance; the restore's start is restore_started_utc)",
        "python scripts/restore_drill.py compare <clone-counts.json> <restored-counts.json> --report <compare.json>",
        "python scripts/restore_drill.py verify --expect-ledger-head <SEQ:HASH logged before the clone> --report <restored-verify.json>   (the compare instance; its end, after the compare passed, is verified_utc)",
        f"gcloud sql backups list --instance qcai-db --project <project>  {READ_MARK}",
        f"gcloud sql instances create <scratch-instance> --project <project> {scratch}  {WRITE_MARK}",
        f"gcloud sql backups restore <qcai-db-backup-id> --restore-instance <scratch-instance> --backup-instance qcai-db --project <project>  {WRITE_MARK}",
        f"gcloud sql users set-password <drill-user> --instance <scratch-instance> --project <project> --prompt-for-password  {WRITE_MARK}",
        "python scripts/restore_drill.py counts --report <backup-counts.json>     (DATABASE_URL in the environment, the scratch instance through the IAM connector)",
        "python scripts/restore_drill.py verify --expect-ledger-head <SEQ:HASH logged before the qcai-db backup> --report <backup-verify.json>   (the scratch instance: the backup-set check, not timed)",
        f"gcloud sql instances delete <compare-instance> --project <project> --quiet  {WRITE_MARK}",
        f"gcloud sql instances delete <scratch-instance> --project <project> --quiet  {WRITE_MARK}",
        f"gcloud sql instances delete <clone-instance> --project <project> --quiet  {WRITE_MARK}",
        f"gcloud sql instances list --project <project>  {READ_MARK}",
    ]


# --- the command line -----------------------------------------------------------------------------------------------


def _engine_from_environment() -> Engine:
    if not _AMBIENT_URL:
        raise DrillRefused("no database: set DATABASE_URL in the environment (never on the command line)")
    return create_engine(normalize_sqlite_database_url(_AMBIENT_URL), poolclass=NullPool)


def _emit(report: dict[str, Any], path: Path | None) -> None:
    body = json.dumps(report, indent=2, sort_keys=True)
    if path is not None:
        path.write_text(body + "\n", encoding="utf-8", newline="\n")
    print(body)


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if any("://" in argument for argument in arguments):
        print("restore_drill: a database URL never goes on the command line; set DATABASE_URL in the environment", file=sys.stderr)
        return EXIT_USAGE
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    modes = parser.add_subparsers(dest="mode", required=True)
    counts = modes.add_parser("counts")
    counts.add_argument("--report", type=Path)
    compare = modes.add_parser("compare")
    compare.add_argument("source", type=Path)
    compare.add_argument("target", type=Path)
    compare.add_argument("--report", type=Path)
    check = modes.add_parser("verify")
    check.add_argument("--expect-ledger-head", default=None, help="SEQ:HASH of a ledger head logged off the database before the backup")
    check.add_argument("--report", type=Path)
    local = modes.add_parser("local")
    local.add_argument("--report", type=Path)
    modes.add_parser("plan")
    try:
        args = parser.parse_args(arguments)
    except SystemExit:
        return EXIT_USAGE
    try:
        if args.mode == "plan":
            print("Tier C (Cloud SQL), infra/cloudrun/disaster-recovery.md. Printed only; nothing was run.")
            for line in tier_c_plan():
                print(line)
            return EXIT_OK
        if args.mode == "compare":
            source = json.loads(args.source.read_text(encoding="utf-8"))
            target = json.loads(args.target.read_text(encoding="utf-8"))
            problems = compare_counts(source, target, tolerance=_tolerance())
            _emit({"report": "restore-drill-compare", "ok": not problems, "problems": problems,
                   "source_tables": source.get("tables"), "target_tables": target.get("tables")}, args.report)
            return EXIT_OK if not problems else EXIT_FAILED
        if args.mode == "local":
            if not _AMBIENT_URL:
                raise DrillRefused("no database server: set DATABASE_URL in the environment (never on the command line)")
            report = local_round_trip(_AMBIENT_URL)
            problems = report_problems(report)
            if problems:
                report["ok"] = False
                report["report_problems"] = problems
            _emit(report, args.report)
            return EXIT_OK if report["ok"] else EXIT_FAILED
        engine = _engine_from_environment()
        try:
            if args.mode == "counts":
                _emit({"report": "restore-drill-counts", **count_tables(engine)}, args.report)
                return EXIT_OK
            result = verify(sessionmaker(bind=engine), expected_ledger_head=parse_head(args.expect_ledger_head))
            _emit({"report": "restore-drill-verify", **result}, args.report)
            return EXIT_OK if result["ok"] else EXIT_FAILED
        finally:
            engine.dispose()
    except (DrillRefused, ValueError, OSError) as exc:
        print(f"restore_drill: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except DrillFailed as exc:
        print(f"restore_drill: {exc}", file=sys.stderr)
        return EXIT_FAILED
    except SQLAlchemyError as exc:
        print(f"restore_drill: database error ({type(exc).__name__})", file=sys.stderr)
        return EXIT_USAGE


if __name__ == "__main__":
    sys.exit(main())
