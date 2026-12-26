"""The project receipt expansion must also work alongside the previous writer."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import create_engine, inspect, text

from app.core import schema_upgrades
from app.core.db import Base
from app.core.schema_upgrades import run_schema_upgrades
from app.services.ledger import SCHEMA_REVISION
from test_response_ledger_migrations import SLICE_A_REVISION, _alembic


REVISION = "20261226_project_submission"
TABLE = "project_submissions"
INDEX = "uq_project_submissions_user_request_key"
PAIR = ("request_key_sha256", "request_body_sha256")
OLD_INSERT = text(
    "INSERT INTO project_submissions "
    "(user_id, project_slug, title, solution_summary, implementation_notes, confidence_level, "
    "status, is_deleted, ai_feedback_summary, ai_recommendations) VALUES "
    "('writer', 'routing-rescue-playbook', 'old title', 'summary', 'notes', 3, 'submitted', FALSE, 'feedback', '[]')"
)


@pytest.fixture
def legacy(fresh_database_url):
    engine = create_engine(fresh_database_url)
    try:
        Base.metadata.create_all(engine)
        with engine.begin() as conn:
            conn.exec_driver_sql(f"DROP INDEX IF EXISTS {INDEX}")
            names = {c["name"] for c in inspect(conn).get_columns(TABLE)}
            for name in PAIR:
                if name in names:
                    conn.exec_driver_sql(f"ALTER TABLE {TABLE} DROP COLUMN {name}")
            conn.execute(OLD_INSERT)
        yield engine
    finally:
        engine.dispose()


def assert_expanded(engine):
    columns = {c["name"]: c for c in inspect(engine).get_columns(TABLE)}
    for name in PAIR:
        assert columns[name]["nullable"] and str(columns[name]["type"]) == "CHAR(64)"
    indexes = [i for i in inspect(engine).get_indexes(TABLE) if i["name"] == INDEX]
    assert len(indexes) == 1 and indexes[0]["unique"]
    assert indexes[0]["column_names"] == ["user_id", PAIR[0]]
    assert all(columns[name]["default"] is None for name in PAIR)
    if engine.dialect.name == "postgresql":
        with engine.connect() as conn:
            definition, ready = conn.execute(text(
                "SELECT pg_get_indexdef(indexrelid), indisvalid AND indisready AND indimmediate "
                "FROM pg_index WHERE indrelid = 'project_submissions'::regclass "
                "AND indexrelid = 'uq_project_submissions_user_request_key'::regclass"
            )).one()
            assert ready and definition == (
                f"CREATE UNIQUE INDEX {INDEX} ON public.project_submissions USING btree (user_id, request_key_sha256)"
            )
    else:
        with engine.connect() as conn:
            assert conn.exec_driver_sql("SELECT sql FROM sqlite_master WHERE type='index' AND name=?", (INDEX,)).scalar_one() == (
                f"CREATE UNIQUE INDEX {INDEX} ON project_submissions (user_id, request_key_sha256)"
            )


def test_old_insert_survives_simultaneous_and_repeated_startup(legacy):
    # SQLite's unrelated DROP/CREATE TRIGGER pairs cannot run concurrently.
    # Race the receipt expansion itself there, and the full startup on PostgreSQL.
    start = schema_upgrades._expand_project_submissions if legacy.dialect.name == "sqlite" else run_schema_upgrades
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(start, (legacy, legacy)))
    run_schema_upgrades(legacy)
    assert_expanded(legacy)
    with legacy.begin() as conn:
        conn.execute(OLD_INSERT)
        conn.exec_driver_sql("UPDATE project_submissions SET request_key_sha256 = 'a', "
                             "request_body_sha256 = 'b' WHERE id = 1")
        conn.execute(OLD_INSERT)
        assert conn.exec_driver_sql("SELECT count(*) FROM project_submissions WHERE request_key_sha256 IS NULL "
                                    "AND request_body_sha256 IS NULL AND title = 'old title'").scalar_one() == 2


@pytest.mark.parametrize("wrong", [
    "(user_id, request_key_sha256)",
    "UNIQUE (request_key_sha256, user_id)",
    "UNIQUE (user_id, request_key_sha256) WHERE is_deleted = FALSE",
])
def test_startup_rejects_a_misdefined_index(legacy, wrong, capsys, fresh_database_url):
    run_schema_upgrades(legacy)
    with legacy.begin() as conn:
        conn.exec_driver_sql(f"DROP INDEX {INDEX}")
        unique, _, columns = wrong.partition("(")
        conn.exec_driver_sql(f"CREATE {unique}INDEX {INDEX} ON project_submissions ({columns}")
    with pytest.raises(RuntimeError, match=INDEX):
        run_schema_upgrades(legacy)
    reason = f"Incompatible project_submissions index: {INDEX}"
    assert f"Start-up refused: ProjectSubmissionSchemaError: {reason}" in capsys.readouterr().err
    assert _alembic(fresh_database_url, "stamp", REVISION).returncode == 0
    result = _alembic(fresh_database_url, "downgrade", SLICE_A_REVISION)
    assert result.returncode and f"Migration refused: {reason}" in result.stderr
    assert "old title" not in result.stderr
    assert set(PAIR).issubset(c["name"] for c in inspect(legacy).get_columns(TABLE))


@pytest.mark.parametrize("startup_first", [False, True])
def test_migration_both_orders_and_no_downgrade_with_receipts(legacy, fresh_database_url, startup_first, monkeypatch):
    assert SCHEMA_REVISION == REVISION
    assert _alembic(fresh_database_url, "stamp", SLICE_A_REVISION).returncode == 0
    if startup_first:
        run_schema_upgrades(legacy)
    assert _alembic(fresh_database_url, "upgrade", "head").returncode == 0
    assert_expanded(legacy)
    assert _alembic(fresh_database_url, "check").returncode == 0
    run_schema_upgrades(legacy)
    with legacy.begin() as conn:
        conn.execute(OLD_INSERT)
        conn.exec_driver_sql("UPDATE project_submissions SET request_key_sha256 = 'a', "
                             "request_body_sha256 = 'b' WHERE id = 1")
    # A server rollback retains the schema. a7905e28 runs this same startup sequence without the receipt step.
    with monkeypatch.context() as old:
        old.setattr(schema_upgrades, "_expand_project_submissions", lambda engine: None)
        run_schema_upgrades(legacy)
    assert_expanded(legacy)
    with legacy.begin() as conn:
        conn.execute(OLD_INSERT)
        conn.execute(OLD_INSERT)
        assert conn.scalar(text("SELECT version_num FROM alembic_version")) == REVISION
        assert conn.execute(text(
            "SELECT rtrim(request_key_sha256), rtrim(request_body_sha256) FROM project_submissions "
            "WHERE user_id = 'writer' ORDER BY id"
        )).all() == [("a", "b"), (None, None), (None, None), (None, None)]
    run_schema_upgrades(legacy)
    assert_expanded(legacy)
    refused = _alembic(fresh_database_url, "downgrade", SLICE_A_REVISION)
    assert refused.returncode and "project_submissions" in refused.stderr
    assert_expanded(legacy)
    with legacy.begin() as conn:
        conn.exec_driver_sql("DELETE FROM project_submissions WHERE id = 1")
    assert _alembic(fresh_database_url, "downgrade", SLICE_A_REVISION).returncode == 0
    assert not set(PAIR).intersection(c["name"] for c in inspect(legacy).get_columns(TABLE))
    with legacy.begin() as conn:
        conn.execute(OLD_INSERT)
        assert conn.exec_driver_sql("SELECT count(*) FROM project_submissions").scalar_one() == 4


def test_receipt_schema_code_matches_the_revision_pin():
    from hashlib import sha256
    from pathlib import Path

    from app.core import project_submission_schema_v1

    helper = Path(project_submission_schema_v1.__file__).read_bytes().replace(b"\r\n", b"\n")
    assert sha256(helper).hexdigest() == "0b11f1999f203e0c559800e4c59fb369c648416e4149ba9e505f1ec872778b72"


def test_receipt_schema_rejects_an_incompatible_column_on_startup_and_upgrade(legacy, fresh_database_url, capsys):
    with legacy.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE project_submissions ADD COLUMN request_key_sha256 VARCHAR(5)")
    with pytest.raises(RuntimeError, match="request_key_sha256"):
        run_schema_upgrades(legacy)
    reason = "Incompatible project_submissions column: request_key_sha256"
    assert "Start-up refused: ProjectSubmissionSchemaError: " + reason in capsys.readouterr().err
    assert _alembic(fresh_database_url, "stamp", SLICE_A_REVISION).returncode == 0
    result = _alembic(fresh_database_url, "upgrade", REVISION)
    assert result.returncode and "Migration refused: " + reason in result.stderr
    assert "old title" not in result.stderr and "VARCHAR(5)" not in result.stderr


def test_receipt_startup_bounds_postgres_lock_wait_and_recovers(legacy):
    from time import monotonic

    from sqlalchemy.exc import DBAPIError

    from app.core.exception_text import sqlstate

    if legacy.dialect.name != "postgresql":
        pytest.skip("PostgreSQL lock_timeout")
    with ThreadPoolExecutor(max_workers=1) as pool:
        with legacy.begin() as blocker:
            blocker.execute(OLD_INSERT)
            started = monotonic()
            attempt = pool.submit(run_schema_upgrades, legacy)
            with pytest.raises(DBAPIError) as caught:
                attempt.result(timeout=12)
            assert sqlstate(caught.value) == "55P03"
            assert 4.5 <= monotonic() - started < 12
    assert not set(PAIR).intersection(c["name"] for c in inspect(legacy).get_columns(TABLE))
    run_schema_upgrades(legacy)
    assert_expanded(legacy)
    with legacy.connect() as conn:
        assert conn.exec_driver_sql("SELECT count(*) FROM project_submissions").scalar_one() == 2


def test_upgrade_guidance_uses_the_matching_revision_before_check():
    from pathlib import Path

    guide = (Path(__file__).resolve().parents[3] / "infra/cloudrun/deployment.md").read_text(encoding="utf-8")
    steps = next(line for line in guide.splitlines() if "the tables came from `create_all`" in line)
    assert steps.index(f"`alembic stamp {SLICE_A_REVISION}`") < steps.index(f"`alembic upgrade {REVISION}`") < steps.index("`alembic check`")
    assert "checkout of the matching image" in steps
