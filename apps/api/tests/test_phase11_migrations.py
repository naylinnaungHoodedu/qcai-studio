"""Phase 11 slice 11-A: the Alembic revision 20261128_phase11_operations and the matching start-up schema upgrades
(Phase 11 design E5, QC-04, G3; build plan C4).

The revision adds public_web_vitals.build_sha, form_factor and route, makes path nullable (PostgreSQL only), deletes
later duplicates of a metric_id and recreates ix_public_web_vitals_metric_id as unique, adds
gateway_budget_days.exhausted and creates gateway_budget_windows. Start-up's create_all and run_schema_upgrades do the
same on a database Alembic never ran on. Its downgrade refuses while a Phase 11 value exists unless run with
-x allow_phase11_drop=true (only "true"). Each test uses a fresh database of the session's dialect (SQLite, or
PostgreSQL with psycopg or pg8000), except the SQLite test, which always runs on SQLite.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine, text
from sqlalchemy import inspect as sa_inspect

from app.core.db import Base
from app.core.schema_upgrades import run_schema_upgrades
from app.services.ledger import SCHEMA_REVISION

from test_response_ledger_migrations import PHASE8_REVISION, PHASE11_REVISION, PHASE11_TABLES, SLICE_A_TABLES, _alembic, _stamp, _tables


API_ROOT = Path(__file__).resolve().parents[1]
DOWNGRADE = ("downgrade", PHASE8_REVISION)
ALLOW_TRUE = ("-x", "allow_phase11_drop=true", *DOWNGRADE)
VITAL_COLUMNS = {"build_sha": 48, "form_factor": 8, "route": 64}
# The tables whose shape the revision changes or creates; every other table is created from the models as it is.
CHANGED = {"public_web_vitals", "gateway_budget_days", *PHASE11_TABLES}


def _engine(url: str):
    return create_engine(url, connect_args={"check_same_thread": False} if url.startswith("sqlite") else {})


def _phase8_shapes() -> sa.MetaData:
    """public_web_vitals and gateway_budget_days exactly as the models defined them before Phase 11."""
    metadata = sa.MetaData()
    sa.Table(
        "public_web_vitals", metadata,
        sa.Column("id", sa.Integer(), primary_key=True, index=True),
        sa.Column("metric_id", sa.String(255), nullable=False, index=True),
        sa.Column("metric_name", sa.String(32), nullable=False, index=True),
        sa.Column("path", sa.String(255), nullable=False, index=True),
        sa.Column("value", sa.Float(), nullable=False),
        sa.Column("delta", sa.Float(), nullable=True),
        sa.Column("rating", sa.String(32), nullable=False, index=True),
        sa.Column("navigation_type", sa.String(64), nullable=True),
        sa.Column("user_agent", sa.String(512), nullable=True),
        sa.Column("connection_type", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False, index=True),
        sa.Index("ix_public_web_vitals_metric_name_created_at", "metric_name", "created_at"),
        sa.Index("ix_public_web_vitals_path_created_at", "path", "created_at"),
    )
    sa.Table(
        "gateway_budget_days", metadata,
        sa.Column("registry", sa.String(32), primary_key=True),
        sa.Column("day", sa.String(10), primary_key=True),
        sa.Column("spent", sa.Integer(), nullable=False),
        sa.Column("alerted", sa.Boolean(), nullable=False),
    )
    return metadata


def _phase8_database(engine) -> None:
    """A database as a Phase 8 image's create_all left it: every other table from the models, the two changed tables
    in their Phase 8 shape, and no gateway_budget_windows."""
    Base.metadata.create_all(engine, tables=[table for table in Base.metadata.sorted_tables if table.name not in CHANGED | SLICE_A_TABLES])
    _phase8_shapes().create_all(engine)


def _vital(connection, metric_id: str, *, path: str | None = "/lessons", **extra) -> None:
    columns = {"metric_id": metric_id, "metric_name": "CLS", "path": path, "value": 0.05, "rating": "good", **extra}
    if path is None:
        del columns["path"]
    names = ", ".join(columns)
    connection.execute(text(f"INSERT INTO public_web_vitals ({names}) VALUES ({', '.join(':' + name for name in columns)})"), columns)


def _metric_id_index(engine) -> dict | None:
    try:
        return next((index for index in sa_inspect(engine).get_indexes("public_web_vitals")
                     if index["name"] == "ix_public_web_vitals_metric_id"), None)
    finally:
        engine.dispose()


def _columns(engine, table: str) -> dict[str, dict]:
    try:
        return {column["name"]: column for column in sa_inspect(engine).get_columns(table)}
    finally:
        engine.dispose()


def _differences(engine) -> list:
    """compare_metadata against the models, as `alembic check` does. On SQLite the path column stays NOT NULL on a
    database made before Phase 11 (SQLite cannot drop NOT NULL by ALTER; spec conflict), so that one difference is
    named and removed there; on PostgreSQL nothing is removed."""
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    try:
        with engine.connect() as connection:
            found = compare_metadata(MigrationContext.configure(connection, opts={"compare_type": True}), Base.metadata)
    finally:
        engine.dispose()
    if engine.dialect.name != "sqlite":
        return found

    def sqlite_path_nullability(difference) -> bool:
        return (isinstance(difference, list) and len(difference) == 1 and difference[0][0] == "modify_nullable"
                and difference[0][2:4] == ("public_web_vitals", "path"))

    return [difference for difference in found if not sqlite_path_nullability(difference)]


def _assert_phase11_shape(engine) -> None:
    vitals = _columns(engine, "public_web_vitals")
    for name, length in VITAL_COLUMNS.items():
        assert vitals[name]["nullable"] and vitals[name]["type"].length == length, name
    if engine.dialect.name == "postgresql":
        assert vitals["path"]["nullable"]
    index = _metric_id_index(engine)
    assert index is not None and index["unique"] and index["column_names"] == ["metric_id"]
    assert _columns(engine, "gateway_budget_days")["exhausted"]["nullable"]
    assert PHASE11_TABLES <= _tables(engine)


def _assert_phase8_shape(engine) -> None:
    vitals = _columns(engine, "public_web_vitals")
    assert not set(VITAL_COLUMNS) & set(vitals)
    assert not vitals["path"]["nullable"]
    index = _metric_id_index(engine)
    assert index is not None and not index["unique"] and index["column_names"] == ["metric_id"]
    assert "exhausted" not in _columns(engine, "gateway_budget_days")
    assert not PHASE11_TABLES & _tables(engine)


def _at_phase11(url: str):
    """A Phase 8 database stamped at the Phase 8 revision and upgraded to the historical Phase 11 revision."""
    engine = _engine(url)
    _phase8_database(engine)
    engine.dispose()
    assert _alembic(url, "stamp", PHASE8_REVISION).returncode == 0
    upgraded = _alembic(url, "upgrade", PHASE11_REVISION)
    assert upgraded.returncode == 0, upgraded.stderr[-2000:]
    assert _stamp(engine) == [PHASE11_REVISION]
    return engine


def test_phase11_revision_up_down_up(fresh_database_url):
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    script = ScriptDirectory.from_config(Config(str(API_ROOT / "alembic.ini")))
    assert script.get_heads() == [SCHEMA_REVISION] and len(SCHEMA_REVISION) <= 32
    assert script.get_revision(SCHEMA_REVISION).down_revision == "20261204_d21_outbox_slice_a"
    assert script.get_revision("20261204_d21_outbox_slice_a").down_revision == PHASE11_REVISION
    assert script.get_revision(PHASE11_REVISION).down_revision == PHASE8_REVISION
    engine = _at_phase11(fresh_database_url)
    try:
        _assert_phase11_shape(engine)
        down = _alembic(fresh_database_url, *DOWNGRADE)  # no Phase 11 value yet: no flag needed
        assert down.returncode == 0, down.stderr[-2000:]
        assert _stamp(engine) == [PHASE8_REVISION]
        if engine.dialect.name == "postgresql":
            _assert_phase8_shape(engine)
        else:
            # SQLite keeps the path as the upgrade left it (NOT NULL, since it never relaxed it); the rest is Phase 8's.
            vitals = _columns(engine, "public_web_vitals")
            assert not set(VITAL_COLUMNS) & set(vitals) and not vitals["path"]["nullable"]
            assert not _metric_id_index(engine)["unique"] and not PHASE11_TABLES & _tables(engine)
        up = _alembic(fresh_database_url, "upgrade", "head")
        assert up.returncode == 0, up.stderr[-2000:]
        _assert_phase11_shape(engine)
        assert _differences(engine) == []
    finally:
        engine.dispose()


def _seed_each_phase11_value(engine) -> list[tuple[str, str]]:
    """One row of each kind the downgrade must keep, each with the text its refusal names."""
    with engine.begin() as connection:
        connection.execute(text("INSERT INTO gateway_budget_windows (registry, scope, window_key, spent, alerted, exhausted) "
                                "VALUES ('verification', 'fake', '2026-11', 1, FALSE, FALSE)"))
        _vital(connection, "m-build", build_sha="0" * 40)
        # No path where the schema allows it (PostgreSQL); SQLite kept path NOT NULL (spec conflict), so a path there.
        _vital(connection, "m-route-only", path=None if engine.dialect.name == "postgresql" else "/lessons",
               route="/lessons/[slug]", form_factor="mobile")
        _vital(connection, "m-legacy")
        connection.execute(text("INSERT INTO gateway_budget_days (registry, day, spent, alerted, exhausted) "
                                "VALUES ('verification', '2026-11-28', 5, TRUE, TRUE)"))
    engine.dispose()
    return [("gateway_budget_windows holds 1 rows", "gateway_budget_windows"),
            ("public_web_vitals holds 2 rows with a build_sha, form_factor or route or no path", "public_web_vitals"),
            ("gateway_budget_days holds 1 exhausted rows", "gateway_budget_days")]


def test_phase11_downgrade_refuses_with_rows(fresh_database_url):
    engine = _at_phase11(fresh_database_url)
    try:
        # Each kind of Phase 11 value alone is enough to refuse.
        for statement, named in (
            ("INSERT INTO gateway_budget_windows (registry, scope, window_key, spent, alerted, exhausted) "
             "VALUES ('verification', 'registry', '2026-11', 0, FALSE, FALSE)", "gateway_budget_windows holds 1 rows"),
            ("INSERT INTO public_web_vitals (metric_id, metric_name, path, value, rating, form_factor) "
             "VALUES ('m-1', 'LCP', '/', 1.0, 'good', 'desktop')", "public_web_vitals holds 1 rows"),
            ("INSERT INTO gateway_budget_days (registry, day, spent, alerted, exhausted) "
             "VALUES ('verification', '2026-11-28', 1, FALSE, TRUE)", "gateway_budget_days holds 1 exhausted rows"),
        ):
            with engine.begin() as connection:
                connection.exec_driver_sql(statement)
            engine.dispose()
            refused = _alembic(fresh_database_url, *DOWNGRADE)
            assert refused.returncode != 0 and named in refused.stderr, refused.stderr[-2000:]
            assert "alembic -x allow_phase11_drop=true downgrade 20261123_phase8_learner" in refused.stderr
            assert _stamp(engine) == [PHASE11_REVISION]
            _assert_phase11_shape(engine)
            table = statement.split()[2]
            with engine.begin() as connection:
                connection.exec_driver_sql(f"DELETE FROM {table}")
            engine.dispose()
        # A legacy row (a path, no Phase 11 field) and a day that is not exhausted refuse nothing.
        with engine.begin() as connection:
            _vital(connection, "m-legacy")
            connection.exec_driver_sql("INSERT INTO gateway_budget_days (registry, day, spent, alerted, exhausted) "
                                       "VALUES ('verification', '2026-11-27', 1, FALSE, FALSE)")
        engine.dispose()
        down = _alembic(fresh_database_url, *DOWNGRADE)
        assert down.returncode == 0, down.stderr[-2000:]
        assert _stamp(engine) == [PHASE8_REVISION]
    finally:
        engine.dispose()


def test_phase11_downgrade_refuses_allow_flag_1(fresh_database_url):
    engine = _at_phase11(fresh_database_url)
    try:
        named = _seed_each_phase11_value(engine)
        for flag in ("1", "True", "yes"):
            refused = _alembic(fresh_database_url, "-x", f"allow_phase11_drop={flag}", *DOWNGRADE)
            assert refused.returncode != 0, flag
            assert all(text_ in refused.stderr for text_, _ in named), refused.stderr[-2000:]
            assert _stamp(engine) == [PHASE11_REVISION]
            _assert_phase11_shape(engine)
    finally:
        engine.dispose()


def test_phase11_downgrade_allows_allow_flag_true(fresh_database_url):
    engine = _at_phase11(fresh_database_url)
    try:
        _seed_each_phase11_value(engine)
        dropped = _alembic(fresh_database_url, *ALLOW_TRUE)
        assert dropped.returncode == 0, dropped.stderr[-2000:]
        assert _stamp(engine) == [PHASE8_REVISION]
        if engine.dialect.name == "postgresql":
            _assert_phase8_shape(engine)
        else:
            assert not set(VITAL_COLUMNS) & set(_columns(engine, "public_web_vitals"))
            assert not PHASE11_TABLES & _tables(engine) and "exhausted" not in _columns(engine, "gateway_budget_days")
        with engine.connect() as connection:
            # A row without a path is deleted (the Phase 8 schema cannot hold it); the others keep their values.
            kept = connection.execute(text("SELECT metric_id, path FROM public_web_vitals ORDER BY metric_id")).all()
            days = connection.execute(text("SELECT registry, day, spent FROM gateway_budget_days")).all()
        expected = [("m-build", "/lessons"), ("m-legacy", "/lessons")]
        if engine.dialect.name != "postgresql":
            expected.append(("m-route-only", "/lessons"))
        assert [tuple(row) for row in kept] == expected
        assert [tuple(row) for row in days] == [("verification", "2026-11-28", 5)]
    finally:
        engine.dispose()


def test_phase11_downgrade_refuses_a_row_with_no_path_alone(fresh_database_url):
    # A row with no path and no build_sha, form_factor or route: only the "no path" condition refuses it, and without
    # that refusal the downgrade would delete it (the earlier schema cannot hold it) with no flag given.
    engine = _at_phase11(fresh_database_url)
    try:
        if engine.dialect.name != "postgresql":
            # SQLite keeps path NOT NULL (spec conflict), so such a row cannot exist there to be lost.
            with pytest.raises(sa.exc.IntegrityError):
                with engine.begin() as connection:
                    _vital(connection, "m-no-path", path=None)
            return
        with engine.begin() as connection:
            _vital(connection, "m-no-path", path=None)
        engine.dispose()
        refused = _alembic(fresh_database_url, *DOWNGRADE)
        assert refused.returncode != 0, refused.stdout[-2000:]
        assert "public_web_vitals holds 1 rows with a build_sha, form_factor or route or no path" in refused.stderr, \
            refused.stderr[-2000:]
        assert "alembic -x allow_phase11_drop=true downgrade 20261123_phase8_learner" in refused.stderr
        assert _stamp(engine) == [PHASE11_REVISION]
        _assert_phase11_shape(engine)
        with engine.connect() as connection:
            kept = connection.execute(text(
                "SELECT metric_id, path, build_sha, form_factor, route FROM public_web_vitals")).all()
        engine.dispose()
        assert [tuple(row) for row in kept] == [("m-no-path", None, None, None, None)]
    finally:
        engine.dispose()


def test_phase11_create_all_database_gets_added_columns_nullability_and_unique_index(fresh_database_url):
    engine = _engine(fresh_database_url)
    try:
        _phase8_database(engine)
        with engine.begin() as connection:
            for metric_id in ("m-a", "m-b", "m-a", "m-c", "m-a", "m-b"):
                _vital(connection, metric_id)
            connection.execute(text("INSERT INTO gateway_budget_days (registry, day, spent, alerted) VALUES ('verification', '2026-11-28', 3, FALSE)"))
        with engine.connect() as connection:
            first = {row[0]: row[1] for row in connection.execute(text(
                "SELECT metric_id, MIN(id) FROM public_web_vitals GROUP BY metric_id"))}
        engine.dispose()
        # A Phase 11 image's start-up: create_all (it adds gateway_budget_windows, never alters a table), then the
        # schema upgrades; a second start changes nothing.
        for _ in range(2):
            Base.metadata.create_all(engine)
            run_schema_upgrades(engine)
            engine.dispose()
            _assert_phase11_shape(engine)
            with engine.connect() as connection:
                rows = {row[0]: row[1] for row in connection.execute(text("SELECT metric_id, id FROM public_web_vitals"))}
                exhausted = connection.execute(text("SELECT exhausted FROM gateway_budget_days")).scalar_one()
            engine.dispose()
            assert rows == first  # one row per metric_id: the lowest id of each
            assert exhausted is None  # the earlier row reads NULL (the code reads it as false)
        if engine.dialect.name == "sqlite":
            assert not _columns(engine, "public_web_vitals")["path"]["nullable"]
        assert _differences(engine) == []
        with pytest.raises(sa.exc.IntegrityError):
            with engine.begin() as connection:
                _vital(connection, "m-a")
    finally:
        engine.dispose()


def _record_statements(engine) -> list[tuple[str, object]]:
    """Every statement the engine runs, whitespace-normalised and upper-cased, with the transaction it ran in (the
    Transaction object itself, held so its identity cannot be reused)."""
    recorded: list[tuple[str, object]] = []

    @sa.event.listens_for(engine, "before_cursor_execute")
    def record(connection, cursor, statement, parameters, context, executemany):
        recorded.append((" ".join(statement.split()).upper(), connection.get_transaction()))

    return recorded


WEB_VITAL_DEDUPE_STATEMENTS = (
    "LOCK TABLE PUBLIC_WEB_VITALS",
    "DELETE FROM PUBLIC_WEB_VITALS",
    "DROP INDEX IX_PUBLIC_WEB_VITALS_METRIC_ID",
    "CREATE UNIQUE INDEX IX_PUBLIC_WEB_VITALS_METRIC_ID",
    "ALTER TABLE PUBLIC_WEB_VITALS",
)


def test_phase11_startup_dedupe_locks_first_and_runs_only_while_not_unique(fresh_database_url):
    # On PostgreSQL the start-up dedupe takes the table lock before it deletes and rebuilds the index, in the same
    # transaction, so no repeated metric_id is written in between; once the index is unique, a later start runs none of
    # the dedupe statements (no delete, no index rebuild, no lock).
    engine = _engine(fresh_database_url)
    try:
        _phase8_database(engine)
        with engine.begin() as connection:
            for metric_id in ("m-a", "m-a", "m-b"):
                _vital(connection, metric_id)
        engine.dispose()
        Base.metadata.create_all(engine)
        first = _record_statements(engine)
        run_schema_upgrades(engine)
        engine.dispose()

        def position(prefix: str) -> int:
            found = [index for index, (statement, _) in enumerate(first) if statement.startswith(prefix)]
            assert len(found) == 1, (prefix, found)
            return found[0]

        delete, drop, create = (position(prefix) for prefix in WEB_VITAL_DEDUPE_STATEMENTS[1:4])
        assert delete < drop < create
        assert first[delete][1] is first[drop][1] is first[create][1]
        if engine.dialect.name == "postgresql":
            lock = position("LOCK TABLE PUBLIC_WEB_VITALS IN SHARE ROW EXCLUSIVE MODE")
            assert lock < delete and first[lock][1] is first[delete][1]
            assert first[lock - 1][0].startswith("SET LOCAL LOCK_TIMEOUT") and first[lock - 1][1] is first[lock][1]
        else:
            assert not any(statement.startswith("LOCK TABLE") for statement, _ in first)
        assert _metric_id_index(engine)["unique"]

        # A second start on the deduplicated database.
        Base.metadata.create_all(engine)
        second = _record_statements(engine)
        run_schema_upgrades(engine)
        engine.dispose()
        assert second, "the recorder saw no statement"
        ran = [statement for statement, _ in second if statement.startswith(WEB_VITAL_DEDUPE_STATEMENTS)]
        assert ran == []
        _assert_phase11_shape(engine)
    finally:
        engine.dispose()


def _revision_module():
    import importlib.util

    path = API_ROOT / "alembic" / "versions" / f"{PHASE11_REVISION}.py"
    spec = importlib.util.spec_from_file_location("phase11_operations_revision", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_phase11_revision_dedupe_takes_the_startup_path_s_lock_first(fresh_database_url):
    # Review 5: the revision deletes the later duplicates and creates the unique index under the same lock as the
    # start-up path (on PostgreSQL: SET LOCAL lock_timeout, then LOCK TABLE ... IN SHARE ROW EXCLUSIVE MODE, before the
    # delete, in its transaction), so a pre-11-A image still serving cannot write a repeated metric_id in between and
    # fail the index. The revision's upgrade runs in process so that its statements can be recorded.
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    from app.core.schema_upgrades import COLUMN_LOCK_TIMEOUT_MS

    revision = _revision_module()
    assert revision.LOCK_TIMEOUT_MS == COLUMN_LOCK_TIMEOUT_MS
    engine = _engine(fresh_database_url)
    try:
        _phase8_database(engine)
        with engine.begin() as connection:
            for metric_id in ("m-a", "m-a", "m-b"):
                _vital(connection, metric_id)
        engine.dispose()
        recorded = _record_statements(engine)
        with engine.begin() as connection:
            with Operations.context(MigrationContext.configure(connection)):
                revision.upgrade()
        engine.dispose()

        def position(prefix: str) -> int:
            found = [index for index, (statement, _) in enumerate(recorded) if statement.startswith(prefix)]
            assert len(found) == 1, (prefix, found)
            return found[0]

        delete = position("DELETE FROM PUBLIC_WEB_VITALS")
        create = position("CREATE UNIQUE INDEX IX_PUBLIC_WEB_VITALS_METRIC_ID")
        assert delete < create and recorded[delete][1] is recorded[create][1]
        if engine.dialect.name == "postgresql":
            lock = position("LOCK TABLE PUBLIC_WEB_VITALS IN SHARE ROW EXCLUSIVE MODE")
            assert lock < delete and recorded[lock][1] is recorded[delete][1]
            assert recorded[lock - 1][0] == f"SET LOCAL LOCK_TIMEOUT = '{COLUMN_LOCK_TIMEOUT_MS}MS'"
            assert recorded[lock - 1][1] is recorded[lock][1]
        else:
            assert not any(statement.startswith("LOCK TABLE") for statement, _ in recorded)
        assert _metric_id_index(engine)["unique"]
        with engine.connect() as connection:
            assert sorted(connection.execute(text("SELECT metric_id FROM public_web_vitals")).scalars()) == ["m-a", "m-b"]
    finally:
        engine.dispose()


def _dedupe_events(caplog) -> list[dict]:
    return [record.json_fields for record in caplog.records
            if getattr(record, "json_fields", {}).get("event") == "db.schema.web_vitals_deduplicated"]


@pytest.mark.parametrize("metric_ids, deleted", [(("m-a", "m-a", "m-b"), 1), (("m-a", "m-b"), 0)])
def test_phase11_startup_dedupe_logs_its_event_only_when_it_deletes_and_always_leaves_the_index_unique(fresh_database_url, caplog, metric_ids, deleted):
    # deployment.md (slice 11-A) and observability.md: the start-up step that makes metric_id unique logs
    # db.schema.web_vitals_deduplicated with the number deleted only when it deleted a row; with none, no line, and the
    # unique index is what shows the step ran (the runbooks' confirmation). A later start logs nothing.
    import logging

    caplog.set_level(logging.INFO, logger="qcai.db")
    engine = _engine(fresh_database_url)
    try:
        _phase8_database(engine)
        with engine.begin() as connection:
            for metric_id in metric_ids:
                _vital(connection, metric_id)
        engine.dispose()
        Base.metadata.create_all(engine)
        run_schema_upgrades(engine)
        assert _dedupe_events(caplog) == ([{"event": "db.schema.web_vitals_deduplicated", "deleted": deleted}] if deleted else [])
        assert _metric_id_index(engine)["unique"]
        caplog.clear()
        run_schema_upgrades(engine)
        assert _dedupe_events(caplog) == []
    finally:
        engine.dispose()


def test_phase11_head_matches_metadata_for_the_new_tables(fresh_database_url):
    # The revision, not create_all, makes the Phase 11 objects here; the result equals the models (alembic check).
    engine = _at_phase11(fresh_database_url)
    try:
        assert SLICE_A_TABLES.isdisjoint(_tables(engine))
        current = _alembic(fresh_database_url, "upgrade", "head")
        assert current.returncode == 0, current.stderr[-2000:]
        assert _differences(engine) == []
        if engine.dialect.name == "postgresql":
            checked = _alembic(fresh_database_url, "check")
            assert checked.returncode == 0 and "No new upgrade operations detected" in (checked.stdout + checked.stderr), checked.stderr[-2000:]
        windows = _columns(engine, "gateway_budget_windows")
        assert set(windows) == {"registry", "scope", "window_key", "spent", "alerted", "exhausted"}
        assert not any(windows[name]["nullable"] for name in windows)
        try:
            primary_key = sa_inspect(engine).get_pk_constraint("gateway_budget_windows")["constrained_columns"]
        finally:
            engine.dispose()
        assert primary_key == ["registry", "scope", "window_key"]
    finally:
        engine.dispose()


def test_phase11_sqlite_upgrade_skips_path_nullability_and_still_dedupes(tmp_path):
    # Always on SQLite (development and test only): the path stays NOT NULL, a spec conflict, while the duplicates are
    # removed and metric_id becomes unique, by the start-up upgrades and by the revision alike.
    for route in ("startup", "alembic"):
        url = f"sqlite:///{(tmp_path / f'{route}.db').as_posix()}"
        engine = _engine(url)
        try:
            _phase8_database(engine)
            with engine.begin() as connection:
                for metric_id in ("m-a", "m-a", "m-b"):
                    _vital(connection, metric_id)
            engine.dispose()
            if route == "startup":
                Base.metadata.create_all(engine)
                run_schema_upgrades(engine)
            else:
                assert _alembic(url, "stamp", PHASE8_REVISION).returncode == 0
                upgraded = _alembic(url, "upgrade", "head")
                assert upgraded.returncode == 0, upgraded.stderr[-2000:]
            engine.dispose()
            vitals = _columns(engine, "public_web_vitals")
            assert not vitals["path"]["nullable"], route
            assert set(VITAL_COLUMNS) <= set(vitals)
            assert _metric_id_index(engine)["unique"], route
            with engine.connect() as connection:
                assert sorted(row[0] for row in connection.execute(text("SELECT metric_id FROM public_web_vitals"))) == ["m-a", "m-b"]
            engine.dispose()
            assert _differences(engine) == [], route
        finally:
            engine.dispose()
