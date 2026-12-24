"""scripts/export_citation_spans.py (AC-12-6, PD-263, DI-410), and what both export commands share in
scripts/read_only_export.py: one read-only snapshot, one complete object on standard output or in a new file, fixed
refusals. The PostgreSQL session is checked by its statements with a stub and, where the suite runs on PostgreSQL, by
the server itself."""

from __future__ import annotations

import argparse
import ast
import contextlib
from datetime import UTC, datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import types
from typing import Any

import pytest
from sqlalchemy import create_engine, event, insert, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from app.core.db import Base, engine as suite_engine
from app.db_models import CorpusSpan, QAInteraction, TutorThread, TutorTurn
from scripts import export_citation_spans as command, export_x6_audit_snapshot as audit, read_only_export as shared
import v3_fakes

REPO_ROOT = Path(__file__).resolve().parents[3]
FILES = [REPO_ROOT / "scripts" / name for name in ("read_only_export.py", "export_x6_audit_snapshot.py", "export_citation_spans.py")]
ON_POSTGRES = suite_engine.dialect.name == "postgresql"
NOW = datetime(2027, 4, 2, 8, 0, 0, 999999, tzinfo=UTC)
LEARNER = "synthetic-marker-learner"
S1, S2, S3, V1 = ("span-" + digit * 64 for digit in "1239")
VERSION, HASH = "sha256:" + "a" * 16, "c" * 64

# The key set of every object of the annex's EXPORT.
TOP = ("report", "format_version", "environment", "exported_utc", "citations", "not_checked", "registered_spans")
CITATION = {"place", "span_id", "item_id", "item_version", "content_hash", "count"}
SPAN = {"span_id", "scheme", "item_id", "item_version", "item_kind", "plane", "section_ordinal", "char_start", "char_end", "content_hash",
        "corpus_version_first_seen"}
PLACES = ["qa_interactions.citations", "tutor_turns.citations", "tutor_turns.claims"]


def cited(span_id: str, **changes) -> dict:
    return {"chunk_id": span_id, "span_id": span_id, "content_hash": HASH, "item_id": "authored-curriculum", "item_version": VERSION, "citation_schema": 2,
            "resolution": "resolved", "migration_status": "native", "excerpt": "marker excerpt", "source_title": "marker title", **changes}


OLD = {"chunk_id": V1, "excerpt": "marker excerpt", "section_title": "marker section"}


def claim(*span_ids) -> dict:
    return {"claim_id": "marker", "text": "marker claim", "cited_span_ids": list(span_ids)}


def add_answer(db, citations) -> None:
    db.execute(insert(QAInteraction).values(user_id=LEARNER, question="marker question", answer="marker answer", citations=citations))


def add_turn(db, name: str, citations, claims) -> None:
    db.execute(insert(TutorTurn).values(id=f"turn-marker-{name}", thread_id="thread-marker", user_id=LEARNER, resolved_query="marker question", retrieval_mode="m",
                                        provider="none", model="m", decision="answer", decision_reason="r", citations=citations, claims=claims,
                                        corpus_version="c", policy_version="p"))


def add_span(db, span_id: str, version: str = VERSION, **changes) -> None:
    db.execute(insert(CorpusSpan).values(**{**dict(
        span_id=span_id, scheme="span-v2", item_id="authored-curriculum", item_version=version, item_kind="authored", plane="public", section_ordinal=0,
        char_start=49, char_end=749, content_hash=HASH, source_title_hash="e" * 64, section_title_hash="e" * 64, legacy_key_lexical="e" * 64,
        legacy_key_semantic="e" * 64, corpus_version_first_seen="corpus-" + "b" * 16, registered_by="seed"), **changes}))


def fill(factory) -> None:
    with factory() as db:
        db.execute(insert(TutorThread).values(id="thread-marker", user_id=LEARNER, title="marker title"))
        add_answer(db, [cited(S2), cited(S1)])
        add_answer(db, [cited(S1), OLD, cited(S1, resolution="legacy_unresolved")])
        add_answer(db, [])
        add_turn(db, "b", [cited(S3), OLD], [claim(S3, V1), claim(S3)])
        add_turn(db, "a", [cited(S3)], [claim(S3)])
        # Registered in the opposite order of the ids; one span in two versions.
        add_span(db, S3)
        add_span(db, S1, "sha256:" + "f" * 16)
        add_span(db, S1)
        db.commit()


def export(engine, *arguments: str) -> tuple[int, bytes]:
    out = io.BytesIO()
    return command.main(["--environment", "development", *arguments], engine=engine, stdout=out), out.getvalue()


@pytest.fixture(autouse=True)
def _clock(monkeypatch):
    monkeypatch.setattr(shared, "clock", lambda: NOW)


@pytest.fixture
def database():
    with v3_fakes.fresh_v3_sessions() as (factory, engine):
        yield factory, engine


@pytest.fixture
def filled(database):
    fill(database[0])
    return database


@pytest.fixture
def file_engine(tmp_path):
    """A SQLite file in WAL mode: another connection can commit while the export reads."""
    engine = create_engine(f"sqlite:///{(tmp_path / 'export.db').as_posix()}")
    try:
        with engine.connect() as connection:
            connection.exec_driver_sql("PRAGMA journal_mode=WAL")
        Base.metadata.create_all(engine)
        fill(sessionmaker(bind=engine))
        yield engine
    finally:
        engine.dispose()


def registered(span_id: str, version: str) -> dict:
    return {"span_id": span_id, "scheme": "span-v2", "item_id": "authored-curriculum", "item_version": version, "item_kind": "authored", "plane": "public",
            "section_ordinal": 0, "char_start": 49, "char_end": 749, "content_hash": HASH, "corpus_version_first_seen": "corpus-" + "b" * 16}


# ---------------------------------------------------------------------------------------------- the citation export


def test_the_export_holds_every_place_and_every_registered_span(filled, capsys):
    code, out = export(filled[1])
    full = {"item_id": "authored-curriculum", "item_version": VERSION, "content_hash": HASH}
    none = {"item_id": None, "item_version": None, "content_hash": None}
    assert code == 0 and capsys.readouterr().err == "" and json.loads(out) == {
        "report": "qcai-citation-span-export", "format_version": 1, "environment": "development", "exported_utc": "2027-04-02T08:00:00Z",
        "citations": [{"place": PLACES[0], "span_id": S1, **full, "count": 2}, {"place": PLACES[0], "span_id": S2, **full, "count": 1},
                      {"place": PLACES[1], "span_id": S3, **full, "count": 2}, {"place": PLACES[2], "span_id": S3, **none, "count": 3}],
        "not_checked": {PLACES[0]: {"legacy_unresolved": 2, "unreadable": 0}, PLACES[1]: {"legacy_unresolved": 1, "unreadable": 0},
                        PLACES[2]: {"legacy_unresolved": 1, "unreadable": 0}},
        "registered_spans": [registered(S3, VERSION), registered(S1, "sha256:" + "f" * 16), registered(S1, VERSION)]}


def test_the_key_sets_are_the_annex_s_and_the_bytes_are_the_same_each_time(filled, monkeypatch):
    code, out = export(filled[1])
    value = json.loads(out)
    assert code == 0 and tuple(value) == TOP and list(value["not_checked"]) == PLACES
    assert all(set(row) == CITATION for row in value["citations"]) and all(set(row) == SPAN for row in value["registered_spans"])
    assert all(set(counts) == {"legacy_unresolved", "unreadable"} for counts in value["not_checked"].values())
    for size in (1, 2):
        monkeypatch.setattr(shared, "BATCH", size)
        assert export(filled[1]) == (0, out)


def test_no_learner_value_or_text_leaves(filled, capsys):
    _, out = export(filled[1])
    assert b"arker" not in out and b"turn-" not in out and V1.encode() not in out and capsys.readouterr().err == ""


def test_an_empty_database_gives_an_empty_export(database):
    value = json.loads(export(database[1])[1])
    assert value["citations"] == value["registered_spans"] == []
    assert value["not_checked"] == {place: {"legacy_unresolved": 0, "unreadable": 0} for place in PLACES}


@pytest.mark.parametrize("value,counts", [
    ([cited(S1)], (1, 0, 0)), ([], (0, 0, 0)), (None, (0, 0, 0)), ([OLD], (0, 1, 0)), ([cited(S1, citation_schema=1)], (0, 1, 0)),
    ([cited(S1, citation_schema=True)], (0, 1, 0)), ([cited(S1, resolution=None)], (0, 1, 0)), ({"marker": 1}, (0, 0, 1)), ("marker", (0, 0, 1)),
    (["marker", 7, None, {"marker": "marker"}], (0, 0, 4)), ([cited("marker", chunk_id="marker")], (0, 0, 1)), ([cited(S1, item_id="Marker text")], (0, 0, 1)),
    ([cited(S1, item_version=None)], (0, 0, 1)), ([cited(S1, content_hash=HASH + "\n")], (0, 0, 1)), ([cited(None, chunk_id=S1)], (1, 0, 0)),
    ([{"resolution": "legacy_unresolved", "legacy_span_id": V1}], (0, 1, 0))])
def test_each_stored_value_is_a_citation_a_legacy_citation_or_unreadable(database, value, counts):
    factory, engine = database
    with factory() as db:
        add_answer(db, value)
        db.commit()
    code, out = export(engine)
    exported = json.loads(out)
    missed = exported["not_checked"][PLACES[0]]
    assert code == 0 and b"arker" not in out
    assert (sum(row["count"] for row in exported["citations"]), missed["legacy_unresolved"], missed["unreadable"]) == counts


def test_an_item_id_is_checked_by_its_form_only_and_the_docstring_says_so(database):
    """An id that the corpus no longer holds must reach the reader, which reports it; so it is not left out here."""
    factory, engine = database
    with factory() as db:
        add_answer(db, [cited(S1, item_id="no-item.of_the-corpus")])
        db.commit()
    assert json.loads(export(engine)[1])["citations"][0]["item_id"] == "no-item.of_the-corpus"
    assert "An item id is checked by its form only" in command.__doc__


@pytest.mark.parametrize("stored", ["{marker", "[" * 100_000, ""], ids=["broken", "deep", "absent"])
def test_a_stored_text_that_is_no_json_is_counted_and_not_a_failure(filled, stored):
    factory, engine = filled
    with factory() as db:
        db.execute(text("UPDATE tutor_turns SET citations = :value, claims = :value WHERE id = 'turn-marker-a'"), {"value": stored})
        db.commit()
    code, out = export(engine)
    missed = json.loads(out)["not_checked"]
    assert code == 0 and [missed[place]["unreadable"] for place in PLACES] == ([0, 1, 1] if stored else [0, 0, 0])


@pytest.mark.parametrize("citations,claims,counts", [
    ([cited(S1)], [claim(S1), claim()], (1, 0, 0)), ([OLD], [claim(V1)], (0, 1, 0)), ([cited(S1), {**OLD, "chunk_id": S1}], [claim(S1)], (1, 0, 0)),
    ([cited(S1, resolution="legacy_unresolved", legacy_chunk_id=V1)], [claim(V1)], (0, 1, 0)), ([], [claim(S2)], (1, 0, 0)),
    ([cited(S1, resolution="legacy_unresolved", legacy_span_id=V1)], [claim(V1)], (0, 1, 0)),
    ([cited(S1)], [claim("marker", 7), {"text": "marker"}, "marker"], (0, 0, 4))])
def test_a_claim_is_read_against_the_citations_of_its_own_turn(database, citations, claims, counts):
    factory, engine = database
    with factory() as db:
        db.execute(insert(TutorThread).values(id="thread-marker", user_id=LEARNER, title="marker title"))
        add_turn(db, "a", citations, claims)
        db.commit()
    exported = json.loads(export(engine)[1])
    missed = exported["not_checked"][PLACES[2]]
    found = sum(row["count"] for row in exported["citations"] if row["place"] == PLACES[2])
    assert (found, missed["legacy_unresolved"], missed["unreadable"]) == counts


@pytest.mark.parametrize("change", [{"item_id": "Marker text"}, {"scheme": "marker text"}, {"content_hash": "marker"}, {"corpus_version_first_seen": "Marker"}])
def test_a_registered_span_with_a_malformed_field_is_refused(filled, capsys, change):
    factory, engine = filled
    with factory() as db:
        add_span(db, S2)
        db.commit()
    assert export(engine)[0] == 0
    with factory() as db:
        add_span(db, V1, **change)
        db.commit()
    assert export(engine) == (1, b"")
    said = capsys.readouterr().err
    assert said.startswith("refused: stored_value_refused: ") and "arker" not in said


def test_the_size_limit_is_the_readers_own(filled, monkeypatch, capsys):
    size = len(export(filled[1])[1])
    assert shared.MAX_BYTES == 64 * 1024 * 1024
    monkeypatch.setattr(shared, "MAX_BYTES", size)
    assert export(filled[1])[0] == 0
    monkeypatch.setattr(shared, "MAX_BYTES", size - 1)
    assert export(filled[1]) == (1, b"")
    monkeypatch.setattr(shared, "MAX_BYTES", 3 * command.MIN_CITATION_BYTES)      # four distinct citations are stored
    assert export(filled[1]) == (1, b"")
    assert capsys.readouterr().err.count("refused: export_too_large: ") == 2


def test_the_smallest_citation_row_is_larger_than_the_limit_assumes():
    row = {"place": PLACES[2], "span_id": S1, "item_id": None, "item_version": None, "content_hash": None, "count": 1}
    assert len(shared.encode(row)) >= command.MIN_CITATION_BYTES


# ------------------------------------------------------------------------------------------------ one read-only snapshot


def test_a_row_written_during_the_export_is_not_in_it(file_engine, monkeypatch):
    before = export(file_engine)
    real, written = command.tally, []

    def tally(db):
        result = real(db)
        with file_engine.begin() as other:          # after the citations were read, before the registered spans are
            add_span(other, S2)
            add_answer(other, [cited(S2)])
        written.append(True)
        return result

    monkeypatch.setattr(command, "tally", tally)
    assert export(file_engine) == before and before[0] == 0 and written
    monkeypatch.setattr(command, "tally", real)
    after = json.loads(export(file_engine)[1])
    assert S2 in [row["span_id"] for row in after["registered_spans"]] and after["citations"][1]["count"] == 2


def test_the_snapshot_starts_before_the_export_takes_its_time(file_engine, monkeypatch):
    def clock():
        with file_engine.begin() as other:
            add_answer(other, [cited(S2)])
        return NOW

    before = export(file_engine)
    monkeypatch.setattr(shared, "clock", clock)
    assert export(file_engine) == before


def test_the_session_refuses_a_write_and_leaves_the_connection_as_it_was(filled):
    factory, engine = filled
    with pytest.raises(DBAPIError, match="readonly"):
        with shared.read_only_session(engine) as db:
            add_answer(db, [])
    with factory() as db:                         # the same pooled connection writes again
        assert db.scalar(text("PRAGMA query_only")) == 0
        add_answer(db, [])
        db.commit()


@pytest.mark.parametrize("which", ["citations", "audit"])
def test_each_statement_of_an_export_only_reads(filled, which):
    """Every statement that reaches the driver; the same code sends them to PostgreSQL."""
    from tutor_fakes import make_entry

    factory, engine = filled
    v3_fakes.append_all(factory, [make_entry()], now=datetime(2027, 1, 5, tzinfo=UTC))
    seen = []
    listener = lambda conn, cursor, statement, *rest: seen.append(" ".join(statement.split()))  # noqa: E731
    event.listen(engine, "before_cursor_execute", listener)
    try:
        if which == "citations":
            assert export(engine)[0] == 0
        else:
            assert audit.main(["--environment", "development", "--quarter", "2027-Q1"], engine=engine, stdout=io.BytesIO()) == 0
    finally:
        event.remove(engine, "before_cursor_execute", listener)
    assert seen[:3] == ["PRAGMA query_only", "PRAGMA query_only=ON", "BEGIN"] and seen[-1] == "PRAGMA query_only=0" and len(seen) > 7
    rest = [statement for statement in seen[3:-1] if statement != "PRAGMA query_only"]
    assert all(statement.startswith("SELECT ") and "FOR UPDATE" not in statement for statement in rest), rest


@pytest.mark.parametrize("before", [0, 1])
@pytest.mark.parametrize("fails", [False, True])
def test_a_pooled_connection_keeps_the_restriction_that_it_had(database, before, fails):
    engine = database[1]
    with engine.connect() as connection:
        connection.exec_driver_sql(f"PRAGMA query_only={before}")
    try:
        with pytest.raises(LookupError) if fails else contextlib.nullcontext():
            with shared.read_only_session(engine) as db:
                assert db.scalar(text("PRAGMA query_only")) == 1
                if fails:
                    raise LookupError
        with engine.connect() as connection:
            assert connection.exec_driver_sql("PRAGMA query_only").scalar() == before
    finally:
        with engine.connect() as connection:
            connection.exec_driver_sql("PRAGMA query_only=0")


def test_a_connection_that_cannot_be_put_back_leaves_the_pool(file_engine):
    dropped = []
    event.listen(file_engine, "invalidate", lambda *given: dropped.append(1))

    @event.listens_for(file_engine, "before_cursor_execute")
    def fail(conn, cursor, statement, *rest):
        if statement == "PRAGMA query_only=0":
            raise RuntimeError("marker")

    with pytest.raises(RuntimeError):
        with shared.read_only_session(file_engine):
            pass
    assert dropped == [1]


class PostgresStub:
    """An engine that records what a PostgreSQL connection is asked for."""

    def __init__(self, read_only: str = "on", isolation: str = "repeatable read"):
        self.dialect, self.log = types.SimpleNamespace(name="postgresql"), []
        self.answers = {"SHOW transaction_read_only": read_only, "SHOW transaction_isolation": isolation}

    def connect(self):
        return self

    def execution_options(self, **options):
        self.log.append(options)
        return self

    def exec_driver_sql(self, statement):
        self.log.append(statement)
        return types.SimpleNamespace(scalar=lambda: self.answers.get(statement, 1))

    def rollback(self):
        self.log.append("rollback")

    def close(self):
        self.log.append("close")


def test_postgresql_is_asked_for_one_read_only_snapshot_before_any_row_is_read(monkeypatch):
    monkeypatch.setattr("sqlalchemy.orm.Session", lambda bind, autoflush: types.SimpleNamespace(bind=bind, close=lambda: None))
    stub = PostgresStub()
    with shared.read_only_session(stub):
        stub.log.append("work")
    assert stub.log == [{"isolation_level": "REPEATABLE READ", "postgresql_readonly": True}, "SHOW transaction_read_only", "SHOW transaction_isolation",
                        "SELECT count(*) FROM response_ledger_head", "work", "rollback", "close"]


@pytest.mark.parametrize("answers", [("off", "repeatable read"), ("on", "read committed")])
def test_a_postgresql_server_that_does_not_confirm_the_snapshot_is_refused(answers, capsys):
    stub = PostgresStub(*answers)
    assert export(stub) == (2, b"")
    assert capsys.readouterr().err.startswith("refused: database_not_read_only: ")
    assert stub.log[-2:] == ["rollback", "close"] and not [entry for entry in stub.log if str(entry).startswith("SELECT")]


@pytest.mark.skipif(not ON_POSTGRES, reason="the server's own answer needs PostgreSQL")
def test_postgresql_itself_refuses_a_write_in_the_export_s_session():
    with pytest.raises(DBAPIError):
        with shared.read_only_session(suite_engine) as db:
            assert db.execute(select(QAInteraction.id).limit(1)).all() is not None
            add_answer(db, [])
    assert export(suite_engine)[0] == 0


@pytest.mark.parametrize("scheme", ["file", "FILE"])
def test_a_file_address_is_refused_before_it_can_create_a_database(capsys, tmp_path, scheme):
    path = tmp_path / "marker-absent.db"
    engine = create_engine(f"sqlite+pysqlite:///{scheme}:{path.as_posix()}?uri=true")
    try:
        assert export(engine) == (2, b"")
        assert capsys.readouterr().err == f"refused: database_uri_refused: {command.REFUSALS['database_uri_refused'][1]}\n"
    finally:
        engine.dispose()
    assert list(tmp_path.iterdir()) == []


def test_another_database_and_a_failing_one_are_refused(database, capsys, tmp_path):
    other = types.SimpleNamespace(dialect=types.SimpleNamespace(name="mysql"))
    absent = tmp_path / "marker-absent.db"
    empty = tmp_path / "marker-empty.db"
    empty.write_bytes(b"")
    absent_engine = create_engine(f"sqlite:///{absent.as_posix()}")
    empty_engine = create_engine(f"sqlite:///{empty.as_posix()}")

    def fail():
        raise RuntimeError("marker password")

    failing = types.SimpleNamespace(dialect=types.SimpleNamespace(name="postgresql"), connect=fail)
    try:
        for engine, code in ((other, "database_not_read_only"), (absent_engine, "database_not_found"), (empty_engine, "database_failed"),
                             (failing, "database_failed")):
            assert export(engine) == (2, b"")
            said = capsys.readouterr().err
            assert said == f"refused: {code}: {command.REFUSALS[code][1]}\n" and "marker" not in said
    finally:
        absent_engine.dispose()
        empty_engine.dispose()
    assert not absent.exists() and empty.read_bytes() == b""
    assert export(database[1])[0] == 0


def test_an_unexpected_error_prints_no_text_of_its_own(database, monkeypatch, capsys):
    def fail(db):
        raise KeyError("marker value")

    monkeypatch.setattr(command, "tally", fail)
    assert export(database[1]) == (2, b"")
    assert capsys.readouterr().err == "refused: failed: the command stopped on an unexpected error\n"


# ------------------------------------------------------------------------------------------------- the API's own engine


@pytest.fixture
def replaced():
    """Patches that end with the test, before the shared cleanup uses the API's engine. The common `monkeypatch` ends after
    it when the evaluation tests are collected in the same run, because a fixture of theirs asks for it first."""
    with pytest.MonkeyPatch.context() as patch:
        yield patch


def test_the_database_is_named_by_the_process_and_agrees_with_the_option(filled, replaced, capsys):
    from app.core.config import Settings

    replaced.setitem(Settings.model_config, "env_file", "marker")      # put back after the test: the command changes it
    replaced.setattr("app.core.db.engine", filled[1])
    replaced.setattr("app.core.config.get_settings", lambda: types.SimpleNamespace(environment="Production"))

    def run(environment):
        out = io.BytesIO()
        code = command.main(["--environment", environment], stdout=out)
        said = capsys.readouterr().err
        return code, said.split(":")[1].strip() if said else "", bool(out.getvalue())

    replaced.setenv("DATABASE_URL", "sqlite:///marker.db")
    replaced.delenv("ENVIRONMENT", raising=False)
    assert run("production") == (2, "database_not_named", False)
    replaced.setenv("ENVIRONMENT", "production")
    assert run("production") == (0, "", True)
    assert run("staging") == (2, "other_environment", False)
    replaced.setenv("DATABASE_URL", "")
    assert run("production") == (2, "database_not_named", False)
    replaced.setenv("DATABASE_URL", "sqlite:///marker.db")

    def broken():
        raise ValueError("marker secret")

    replaced.setattr("app.core.config.get_settings", broken)
    assert run("production") == (2, "settings_refused", False)


def child(*command_line: str, settings: dict[str, str], **options) -> subprocess.Popen:
    """A process of its own whose environment names nothing but `settings` of what the exports read."""
    environment = {name: value for name, value in os.environ.items() if name not in ("CLOUD_SQL_CONNECTION_NAME", "DATABASE_URL", "ENVIRONMENT")}
    return subprocess.Popen([sys.executable, "-B", *command_line], env={**environment, **settings}, stderr=subprocess.PIPE, text=True, **options)


@pytest.mark.parametrize("named", [False, True])
def test_a_settings_file_of_the_working_folder_names_no_database(tmp_path, named):
    """The file stands under another name for the one that the application reads. The connector is a stand-in: the real one
    asks for a Google login when it is made. No connection is opened."""
    (tmp_path / "settings.txt").write_text("CLOUD_SQL_CONNECTION_NAME=marker:region:other\nCONFIG_PACKAGE_PATH=marker.json\n", encoding="utf-8")
    code = (f"import sys; sys.path[:0] = [{str(REPO_ROOT)!r}, {str(REPO_ROOT / 'apps' / 'api')!r}]\n"
            "from app.core.config import Settings\n"
            "Settings.model_config['env_file'] = 'settings.txt'\n"
            "assert Settings().cloud_sql_connection_name\n"
            "import google.cloud.sql.connector as cloud_sql\n"
            "asked = []\n"
            "class Connector:\n"
            "    def __init__(self, **options): pass\n"
            "    def connect(self, *given, **options): asked.append(given)\n"
            "    def close(self): pass\n"
            "cloud_sql.Connector = Connector\n"
            "from scripts.read_only_export import connect_as_the_api\n"
            "engine = connect_as_the_api('development')\n"
            "from app.core.db import cloud_sql_connector, settings\n"
            "print(engine.url.host, cloud_sql_connector is None, settings.cloud_sql_connection_name, settings.config_package_path, asked)")
    settings = {"DATABASE_URL": "postgresql+pg8000://u:p@named.invalid/db", "ENVIRONMENT": "development"}
    if named:
        settings["CLOUD_SQL_CONNECTION_NAME"] = "own:region:instance"
    process = child("-c", code, settings=settings, cwd=tmp_path, stdout=subprocess.PIPE)
    out, err = process.communicate(timeout=120)
    assert process.returncode == 0, err
    assert out.split() == (["None", "False", "own:region:instance", "None", "[]"] if named else ["named.invalid", "True", "None", "None", "[]"])


def test_the_api_s_log_redaction_is_on_before_the_database_is_used(filled, replaced):
    from app.core.config import Settings

    calls = []
    replaced.setitem(Settings.model_config, "env_file", None)
    replaced.setattr("app.core.db.engine", filled[1])
    replaced.setattr("app.core.config.get_settings", lambda: types.SimpleNamespace(environment="development"))
    replaced.setattr("app.core.log_redaction.install_log_redaction", lambda: calls.append("on"))
    replaced.setenv("DATABASE_URL", "sqlite:///marker.db")
    replaced.setenv("ENVIRONMENT", "development")
    assert shared.connect_as_the_api("development") is filled[1] and calls == ["on"]


# ----------------------------------------------------------------------------------------------------------- the output


def test_a_closed_standard_output_is_one_refusal(file_engine, tmp_path):
    """The reader of the pipe has gone. The interpreter's own flush at exit must not add an error or change the code."""
    process = child(str(FILES[2]), "--environment", "development", cwd=tmp_path, stdout=subprocess.PIPE,
                    settings={"DATABASE_URL": str(file_engine.url), "ENVIRONMENT": "development"})
    process.stdout.close()
    err = process.stderr.read()
    process.stderr.close()
    assert (process.wait(timeout=120), err) == (2, f"refused: output_failed: {command.REFUSALS['output_failed'][1]}\n")


@pytest.mark.parametrize("arguments,wrong", [(["--environment", "development"], False), (["--environment", "marker"], True)])
def test_a_closed_standard_error_sends_no_message_to_standard_output(capsys, monkeypatch, arguments, wrong):
    monkeypatch.setattr(sys, "stderr", None)
    if wrong:
        with pytest.raises(SystemExit) as stopped:
            command.main(arguments, engine=object())
        code = stopped.value.code
    else:
        code = command.main(arguments, engine=types.SimpleNamespace(dialect=types.SimpleNamespace(name="mysql")))
    sys.stderr.close()
    assert code == 2 and capsys.readouterr().out == ""


def test_a_part_that_a_broken_standard_output_keeps_is_named_in_the_docstrings(filled, monkeypatch, capsys):
    class Half(io.BytesIO):
        def write(self, data):
            if self.tell():
                raise OSError("marker")
            return super().write(data)

    monkeypatch.setattr(shared, "SPOOL_BYTES", 64)
    out = Half()
    assert command.main(["--environment", "development"], engine=filled[1], stdout=out) == 2
    assert len(out.getvalue()) == 64 and capsys.readouterr().err.startswith("refused: output_failed: ")
    for module in (command, audit, shared):
        said = " ".join(module.__doc__.split())
        assert "nothing on standard output, except output_failed" in said, module.__name__
    assert "`Start-up refused: <reason>`" in shared.__doc__


def test_a_stored_time_of_any_zone_is_written_in_utc():
    east = timezone(timedelta(hours=14))
    assert shared.seconds(datetime(2027, 1, 1, 13, 59, 59, 999999, tzinfo=east)) == "2026-12-31T23:59:59Z"
    assert shared.seconds(datetime(2027, 1, 1)) == "2027-01-01T00:00:00Z"


def test_the_new_file_is_for_its_owner_and_an_existing_one_stops_before_the_database(filled, tmp_path, monkeypatch, capsys):
    path, real, modes = tmp_path / "export.json", os.open, []

    def opened(name, flags, mode=0o777, **options):
        if Path(name) == path:
            modes.append(mode)
        return real(name, flags, mode, **options)

    monkeypatch.setattr(os, "open", opened)
    assert export(filled[1], "--output", str(path)) == (0, b"") and modes == [0o600]
    assert export(object(), "--output", str(path)) == (2, b"") and modes == [0o600]
    assert capsys.readouterr().err.startswith("refused: output_exists: ")


def test_a_new_file_holds_the_same_bytes_and_is_never_overwritten(filled, tmp_path, capsys):
    path = tmp_path / "export.json"
    printed = export(filled[1])[1]
    assert export(filled[1], "--output", str(path)) == (0, b"") and path.read_bytes() == printed
    path.write_bytes(b"kept")
    assert export(filled[1], "--output", str(path)) == (2, b"") and path.read_bytes() == b"kept"
    assert capsys.readouterr().err.startswith("refused: output_exists: ")


def test_a_file_that_appears_during_the_export_is_not_overwritten(filled, tmp_path, monkeypatch, capsys):
    path, real = tmp_path / "export.json", command.tally

    def tally(db):
        path.write_bytes(b"kept")
        return real(db)

    monkeypatch.setattr(command, "tally", tally)
    assert export(filled[1], "--output", str(path)) == (2, b"") and path.read_bytes() == b"kept"
    assert capsys.readouterr().err.startswith("refused: output_exists: ")


def test_an_output_in_a_checkout_or_in_no_folder_is_refused_before_the_database_is_opened(tmp_path, monkeypatch, capsys):
    assert shared.REPO_ROOT == REPO_ROOT
    # A stand-in for this checkout without a Git mark, and another checkout with one: each rule refuses by itself.
    own, other = tmp_path / "own", tmp_path / "other"
    (own / "docs").mkdir(parents=True)
    (other / ".git").mkdir(parents=True)
    monkeypatch.setattr(shared, "REPO_ROOT", own)
    for path in (own / "export.json", own / "docs" / "export.json", other / "export.json", tmp_path / "absent" / "export.json"):
        assert export(object(), "--output", str(path)) == (2, b""), path
        assert capsys.readouterr().err.startswith("refused: output_not_allowed: ")
        assert not path.exists()


class Stream(io.RawIOBase):
    """A raw stream that takes at most `most` bytes of a block, or answers `says`."""

    def __init__(self, most: int, says: Any = "count") -> None:
        self.most, self.says, self.held, self.calls = most, says, b"", 0

    def write(self, block) -> Any:
        self.calls += 1
        assert self.calls < 1000, "the export writes without an end"
        self.held += bytes(block[:self.most])
        return min(self.most, len(block)) if self.says == "count" else self.says


def test_a_stream_that_takes_a_part_gets_the_rest(filled):
    whole, stream = export(filled[1])[1], Stream(7)
    assert command.main(["--environment", "development"], engine=filled[1], stdout=stream) == 0
    assert stream.held == whole and stream.calls == -(-len(whole) // 7) and json.loads(stream.held)


@pytest.mark.parametrize("says", [None, 0, -1, True, 10**9])
def test_a_stream_that_takes_nothing_is_a_failed_output(filled, capsys, says):
    stream = Stream(0, says)
    assert command.main(["--environment", "development"], engine=filled[1], stdout=stream) == 2
    assert stream.calls == 1 and capsys.readouterr().err.startswith("refused: output_failed: ")


def test_a_write_that_fails_leaves_no_file(filled, tmp_path, monkeypatch, capsys):
    path = tmp_path / "export.json"

    def fail(_):
        raise OSError("marker")

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", fail)
        assert export(filled[1], "--output", str(path)) == (2, b"")
    assert not path.exists() and capsys.readouterr().err.startswith("refused: output_failed: ")
    closed = types.SimpleNamespace(write=fail, flush=lambda: None)
    assert command.main(["--environment", "development"], engine=filled[1], stdout=closed) == 2
    said = capsys.readouterr().err
    assert said.startswith("refused: output_failed: ") and "marker" not in said


@pytest.mark.parametrize("arguments", [[], ["--environment", "marker"], ["--environment", "staging", "--environment", "staging"], ["--env", "staging"],
                                       ["--environment", "staging", "extra"]])
def test_wrong_arguments_exit_2(arguments, capsys):
    with pytest.raises(SystemExit) as stopped:
        command.main(arguments, engine=object(), stdout=io.BytesIO())
    assert stopped.value.code == 2 and capsys.readouterr().out == ""


# ------------------------------------------------------------------------------------------------------------ the files


def test_the_export_files_start_no_process_open_no_network_and_name_no_write():
    imported = set()
    for path in FILES:
        source = path.read_text(encoding="utf-8")
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                imported |= {alias.name for alias in node.names}
            elif isinstance(node, ast.ImportFrom):
                imported.add(node.module)
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                assert node.func.attr not in ("commit", "merge", "add_all", "delete", "begin_nested"), (path.name, node.lineno)
    allowed_app = {"app.core.config", "app.core.config_package", "app.core.corpus_governance", "app.core.db", "app.core.log_redaction", "app.db_models",
                   "app.gateway.claude_tutor", "app.services.ledger", "app.services.store", "app.services.v3.draw", "app.services.v3.queue",
                   "app.services.v3.rules"}
    assert {name for name in imported if name.startswith("app")} == allowed_app
    assert {name.split(".")[0] for name in imported} <= {"__future__", "app", "argparse", "collections", "contextlib", "datetime", "json", "os", "pathlib",
                                                         "re", "scripts", "sqlalchemy", "sys", "tempfile", "typing"}


def test_the_docstring_names_every_refusal_with_its_exit_code():
    refused, rest = command.__doc__.split("Exit codes: ", 1)[1].split("; 2 wrong arguments", 1)
    for code, (exit_code, message) in command.REFUSALS.items():
        assert (code in refused, code in rest) == ((True, False) if exit_code == 1 else (False, True)) and message, code
    assert isinstance(shared.base_parser(None), argparse.ArgumentParser)
