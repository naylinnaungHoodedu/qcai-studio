"""D-21 Slice A expands the v10 database before any dispatcher may use it."""
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy.orm import Session

from app.core.db import Base
from test_response_ledger_migrations import API_ROOT, PHASE11_REVISION, _alembic


REVISION = "20261204_d21_outbox_slice_a"
JOURNAL = "tutor_provider_attempts"
TOMBSTONES = "tutor_provider_key_tombstones"
LINKS = "tutor_provider_replay_links"
MOVEMENTS = "tutor_provider_accounting_movements"
ADDED = {JOURNAL, TOMBSTONES, LINKS, MOVEMENTS, "tutor_provider_invoice_months", "tutor_provider_dispatch_policy"}


def test_explicit_cutover_retirement_does_not_bypass_financial_guards(fresh_database_url):
    policy = Base.metadata.tables["tutor_provider_dispatch_policy"]
    keys = Base.metadata.tables[TOMBSTONES]
    engine = sa.create_engine(fresh_database_url)
    try:
        Base.metadata.create_all(engine)
        migrate(fresh_database_url, "stamp", REVISION)
        now = datetime.now(UTC)
        with engine.begin() as conn:
            conn.execute(policy.insert().values(id=1, cutover_at=now))
        blocked = _alembic(fresh_database_url, "downgrade", PHASE11_REVISION)
        assert blocked.returncode and policy.name in blocked.stderr
        with engine.begin() as conn:
            conn.execute(keys.insert().values(key_sha256="d" * 64, expires_at=now))
        retire = ("-x", "retire_tutor_cutover=true", "downgrade", PHASE11_REVISION)
        blocked = _alembic(fresh_database_url, *retire)
        assert blocked.returncode and keys.name in blocked.stderr
        with engine.begin() as conn:
            conn.execute(keys.delete())
        migrate(fresh_database_url, *retire)
        assert policy.name not in sa.inspect(engine).get_table_names()
    finally:
        engine.dispose()


def migrate(url, *args):
    result = _alembic(url, *args)
    assert result.returncode == 0, result.stderr[-2000:]


def test_agreed_attempt_head_extends_operations():
    script = ScriptDirectory.from_config(Config(str(API_ROOT / "alembic.ini")))
    assert script.get_heads() == ["20261226_project_submission"]
    assert script.get_revision("20261226_project_submission").down_revision == REVISION
    assert script.get_revision(REVISION).down_revision == PHASE11_REVISION


def test_expand_preserves_v10_replay_and_refuses_data_loss(fresh_database_url):
    engine = sa.create_engine(fresh_database_url)
    now = datetime.now(UTC)
    legacy = Base.metadata.tables["tutor_turn_idempotency"]
    try:
        Base.metadata.create_all(engine, tables=[t for t in Base.metadata.sorted_tables if t.name not in ADDED])
        original_columns = [c["name"] for c in sa.inspect(engine).get_columns(legacy.name)]
        with engine.begin() as conn:
            conn.execute(legacy.insert().values(user_id="test-subject", key_sha256="a" * 64,
                         request_sha256="b" * 64, response_body='{"decision":"abstain"}', created_at=now))
        migrate(fresh_database_url, "stamp", PHASE11_REVISION)
        migrate(fresh_database_url, "upgrade", REVISION)
        inspector = sa.inspect(engine)
        assert ADDED <= set(inspector.get_table_names())
        assert [c["name"] for c in inspector.get_columns(legacy.name)] == original_columns
        assert set(c["name"] for c in inspector.get_columns(TOMBSTONES)) == {"key_sha256", "expires_at"}
        with engine.begin() as conn:
            assert compare_metadata(MigrationContext.configure(conn, opts={"compare_type": True}), Base.metadata) == []
            assert conn.scalar(sa.select(legacy.c.response_body)) == '{"decision":"abstain"}'
            for table in ADDED:
                assert conn.scalar(sa.text(f"SELECT COUNT(*) FROM {table}")) == 0
        tombstones = Base.metadata.tables[TOMBSTONES]
        with engine.begin() as conn:
            conn.execute(tombstones.insert().values(key_sha256="c" * 64, expires_at=now + timedelta(days=8)))
        with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:
            conn.execute(tombstones.insert().values(key_sha256="c" * 64, expires_at=now + timedelta(days=8)))
        refusal = _alembic(fresh_database_url, "downgrade", PHASE11_REVISION)
        assert refusal.returncode != 0 and "Slice A data" in refusal.stderr
        with engine.begin() as conn:
            assert conn.scalar(sa.select(tombstones.c.key_sha256)) == "c" * 64
            conn.execute(tombstones.delete())
        migrate(fresh_database_url, "downgrade", PHASE11_REVISION)
        assert ADDED.isdisjoint(sa.inspect(engine).get_table_names())
        migrate(fresh_database_url, "upgrade", REVISION)
    finally:
        engine.dispose()


def test_startup_created_schema_accepts_migration_and_unique_accounting(fresh_database_url):
    engine = sa.create_engine(fresh_database_url)
    try:
        Base.metadata.create_all(engine)
        migrate(fresh_database_url, "stamp", PHASE11_REVISION)
        migrate(fresh_database_url, "upgrade", REVISION)
        attempts = Base.metadata.tables[JOURNAL]
        movements = Base.metadata.tables[MOVEMENTS]
        now = datetime.now(UTC)
        attempt = dict(id="example-operation", state="reserved", generation=1, lease_until=now,
                       accounting_day=now.date(), reserved_micro_usd=17, slot_state="held", settlement_state="held")
        movement = dict(attempt_id=attempt["id"], kind="reserve", micro_usd_delta=17, slot_delta=1)
        with engine.begin() as conn:
            conn.execute(attempts.insert().values(**attempt))
            conn.execute(movements.insert().values(**movement))
        with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:
            conn.execute(movements.insert().values(**movement))
        assert not {"user_id", "email", "prompt", "answer", "response_body", "request_sha256", "key_sha256"} & set(attempts.c.keys())
        fk = sa.inspect(engine).get_foreign_keys(LINKS)
        assert any(f["referred_table"] == "tutor_turn_idempotency"
                   and f["options"].get("ondelete") == "CASCADE" for f in fk)
        refused = _alembic(fresh_database_url, "downgrade", PHASE11_REVISION)
        assert refused.returncode and "Slice A data" in refused.stderr
    finally:
        engine.dispose()


def test_retention_and_erasure_separate_cached_replies_from_spent_keys(fresh_database_url):
    from app.services.erasure import erase_user
    from app.services.retention import run_retention_cleanup

    now = datetime.now(UTC)
    engine = sa.create_engine(fresh_database_url)
    if engine.dialect.name == "sqlite":
        @sa.event.listens_for(engine, "connect")
        def foreign_keys(connection, _record):
            connection.execute("PRAGMA foreign_keys=ON")

    legacy = Base.metadata.tables["tutor_turn_idempotency"]
    attempts = Base.metadata.tables[JOURNAL]
    keys = Base.metadata.tables[TOMBSTONES]
    links = Base.metadata.tables[LINKS]
    try:
        Base.metadata.create_all(engine)
        with Session(engine) as db:
            for label, fingerprint in (("expired", "a" * 64), ("erased", "b" * 64)):
                expires_at = now if label == "expired" else now + timedelta(hours=1)
                db.execute(attempts.insert().values(
                    id=label, state="completed", generation=1, accounting_day=now.date(),
                    reserved_micro_usd=17, reported_micro_usd=9, slot_state="counted", settlement_state="actual",
                ))
                replay_id = db.execute(legacy.insert().values(
                    user_id=label, key_sha256=fingerprint, request_sha256="c" * 64,
                    response_body='{"test":"cached reply"}', created_at=now - timedelta(hours=23),
                )).inserted_primary_key[0]
                db.execute(links.insert().values(replay_id=replay_id, attempt_id=label, principal_provider="local", route="/assistant/chat",
                                                 expires_at=expires_at))
                db.execute(keys.insert().values(key_sha256=fingerprint, expires_at=expires_at))
            db.commit()
            erase_user(db, "erased")
            db.commit()
            assert db.scalars(sa.select(links.c.attempt_id)).all() == ["expired"]
            assert db.scalar(sa.select(sa.func.count()).select_from(keys)) == 2
            run_retention_cleanup(db, now)
            assert db.scalar(sa.select(sa.func.count()).select_from(legacy)) == 0
            assert db.scalar(sa.select(sa.func.count()).select_from(links)) == 0
            run_retention_cleanup(db, now + timedelta(days=7) - timedelta(seconds=1))
            assert db.scalar(sa.select(sa.func.count()).select_from(keys)) == 2
            run_retention_cleanup(db, now + timedelta(days=7))
            assert db.scalars(sa.select(keys.c.key_sha256)).all() == ["b" * 64]
            run_retention_cleanup(db, now + timedelta(days=7, hours=1))
            assert db.scalar(sa.select(sa.func.count()).select_from(keys)) == 0
            assert db.scalar(sa.select(sa.func.count()).select_from(attempts)) == 2
    finally:
        engine.dispose()
