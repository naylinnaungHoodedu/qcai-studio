"""scripts/export_ranking_log.py (W12-10, P2-12-D-61): the stored ranking log and state as the replay reads them. What it
shares with the other exports (the read-only snapshot, the refusals, the new file) is checked in test_citation_span_export.py."""

from __future__ import annotations

import ast
from datetime import UTC, datetime
import json
from pathlib import Path
import types

import pytest
from sqlalchemy import create_engine, event, insert, text
from sqlalchemy.orm import sessionmaker

from app.core.db import Base
from app.db_models import RankingEvent, RankingState
from app.services.ranking.replay import compare, load_log
from app.services.ranking.vocabulary import GENESIS, STATE_KEY
import ranking_fakes
from scripts import export_ranking_log as command, read_only_export as shared
import v3_fakes

REPO_ROOT = Path(__file__).resolve().parents[3]
NOW = datetime(2027, 1, 13, 9, 0, 0, 999999, tzinfo=UTC)
TOP = ["report", "format_version", "environment", "exported_utc", "events", "stored_state"]
EVENT = ["seq", "kind", "payload", "prev_sha256", "sha256"]


@pytest.fixture(autouse=True)
def _clock(monkeypatch):
    monkeypatch.setattr(shared, "clock", lambda: NOW)


@pytest.fixture
def database():
    with v3_fakes.fresh_v3_sessions() as (factory, engine):
        yield factory, engine


@pytest.fixture
def scanned(database):
    """A log that the shipped scan wrote: records, outcomes, a commissioned model and a checkpoint."""
    factory, engine = database
    ranking_fakes.shadow_record(factory)
    ranking_fakes.commission_static(factory)
    ranking_fakes.scan(factory)
    return factory, engine


def export(engine, tmp_path, name="log.json"):
    path = tmp_path / name
    code = command.main(["--environment", "development", "--output", str(path)], engine=engine)
    return code, path.read_bytes() if path.exists() else None


def test_the_export_is_the_log_that_the_replay_accepts(scanned, tmp_path, capsys):
    factory, engine = scanned
    code, data = export(engine, tmp_path)
    value = json.loads(data)
    with factory() as db:
        rows, state = load_log(db)
    assert code == 0 and capsys.readouterr() == ("", "")
    assert list(value) == TOP and [value[name] for name in TOP[:4]] == ["qcai-ranking-log", 1, "development", "2027-01-13T09:00:00Z"]
    assert value["events"] == rows and value["stored_state"] == state and all(list(row) == EVENT for row in value["events"])
    assert len(rows) > 5 and {"config", "outcome", "commission", "checkpoint"} <= {row["kind"] for row in rows}
    assert compare(value["events"], value["stored_state"]).ok


def test_the_batches_and_the_order_do_not_change_the_bytes(scanned, tmp_path, monkeypatch):
    whole = export(scanned[1], tmp_path)
    seqs = [row["seq"] for row in json.loads(whole[1])["events"]]
    assert seqs == sorted(seqs)
    for size in (1, 2, len(seqs)):
        monkeypatch.setattr(shared, "BATCH", size)
        assert export(scanned[1], tmp_path, f"log{size}.json") == whole


def test_an_empty_log_is_an_empty_export_and_no_pass(database, tmp_path):
    code, data = export(database[1], tmp_path)
    value = json.loads(data)
    assert code == 0 and value["events"] == [] and value["stored_state"] is None


def test_a_broken_chain_is_copied_for_the_reader_to_find(scanned, tmp_path):
    factory, engine = scanned
    with factory() as db:
        db.execute(insert(RankingEvent).values(kind="tick", payload='{"at":"x"}', prev_sha256=GENESIS, sha256="1" * 64, observed_at=NOW))
        db.commit()
    code, data = export(engine, tmp_path)
    value = json.loads(data)
    assert code == 0 and compare(value["events"], value["stored_state"]).reason == "chain"


@pytest.mark.parametrize("change", [{"sha256": "MARKER"}, {"prev_sha256": "marker" * 10}, {"sha256": "1" * 63 + "\n"}])
def test_a_malformed_row_is_refused_without_its_value(scanned, tmp_path, capsys, change):
    factory, engine = scanned
    with factory() as db:
        db.execute(insert(RankingEvent).values(**{**dict(kind="tick", payload="{}", prev_sha256="0" * 64, sha256="1" * 64, observed_at=NOW), **change}))
        db.commit()
    assert export(engine, tmp_path) == (1, None)
    said = capsys.readouterr()
    assert said.out == "" and said.err.startswith("refused: stored_value_refused: ") and "arker" not in said.err.lower()


@pytest.mark.parametrize("change", [{"seq": "1"}, {"seq": True}, {"kind": "marker"}, {"payload": None}, {"payload": b"{}"}, {"sha256": None},
                                    {"sha256": "1" * 64 + "\n"}])
def test_each_field_has_its_form(change):
    row = {"seq": 1, "kind": "tick", "payload": "{}", "prev_sha256": "0" * 64, "sha256": "1" * 64}
    assert command._event(types.SimpleNamespace(**row)) == row
    with pytest.raises(shared.Refused, match="stored_value_refused"):
        command._event(types.SimpleNamespace(**{**row, **change}))


@pytest.mark.parametrize("payload", [b"marker", 7])
def test_a_malformed_state_is_refused_without_its_value(scanned, tmp_path, capsys, monkeypatch, payload):
    """SQLite keeps a value of another type in a text column; the read is replaced where the suite runs on PostgreSQL."""
    factory, engine = scanned
    if engine.dialect.name == "sqlite" and isinstance(payload, bytes):
        with factory() as db:
            db.execute(text("UPDATE ranking_states SET payload = :value WHERE state_key = :key"), {"value": payload, "key": STATE_KEY})
            db.commit()
    else:
        rows = types.SimpleNamespace(one_or_none=lambda: types.SimpleNamespace(payload=payload))
        real = command.stored_state
        monkeypatch.setattr(command, "stored_state", lambda db: real(types.SimpleNamespace(execute=lambda query: rows)))
    assert export(engine, tmp_path) == (1, None)
    said = capsys.readouterr()
    assert said.out == "" and said.err == f"refused: stored_value_refused: {command.REFUSALS['stored_value_refused'][1]}\n"


def test_stored_text_is_copied_word_for_word_and_not_redacted(scanned, tmp_path, capsys):
    """The boundary of the privacy claim: the ranking code stores no question, and this command does not look for one."""
    factory, engine = scanned
    body, state = '{"at":"x","question":"synthetic marker"}', '{"question":"synthetic marker"}'
    with factory() as db:
        db.execute(insert(RankingEvent).values(kind="tick", payload=body, prev_sha256="0" * 64, sha256="1" * 64, observed_at=NOW))
        db.get(RankingState, STATE_KEY).payload = state
        db.commit()
    code, data = export(engine, tmp_path)
    value = json.loads(data)
    assert code == 0 and value["events"][-1]["payload"] == body and value["stored_state"] == state and capsys.readouterr() == ("", "")
    assert "it copies the stored text word for word" in " ".join(command.__doc__.split())


def test_only_the_controller_state_is_exported(scanned, tmp_path):
    factory, engine = scanned
    before = export(engine, tmp_path)
    with factory() as db:
        db.add(RankingState(state_key="_marker", payload="marker", sha256="2" * 64, updated_event_seq=1))
        db.commit()
        kept = db.get(RankingState, STATE_KEY).payload
    after = export(engine, tmp_path, "again.json")
    assert after == before and json.loads(after[1])["stored_state"] == kept


def test_a_row_written_during_the_export_is_not_in_it(tmp_path, monkeypatch):
    """The state must belong to the log: both come from one snapshot."""
    engine = create_engine(f"sqlite:///{(tmp_path / 'ranking.db').as_posix()}")
    try:
        with engine.connect() as connection:
            connection.exec_driver_sql("PRAGMA journal_mode=WAL")
        Base.metadata.create_all(engine)
        factory = sessionmaker(bind=engine)
        with factory() as db:
            db.add(RankingState(state_key=STATE_KEY, payload="old", sha256="2" * 64, updated_event_seq=0))
            db.commit()
        real = command.events

        def events(db, target):
            real(db, target)
            with factory() as other:
                other.get(RankingState, STATE_KEY).payload = "new"
                other.execute(insert(RankingEvent).values(kind="tick", payload="{}", prev_sha256="0" * 64, sha256="1" * 64, observed_at=NOW))
                other.commit()

        monkeypatch.setattr(command, "events", events)
        value = json.loads(export(engine, tmp_path)[1])
        assert value["events"] == [] and value["stored_state"] == "old"
        monkeypatch.setattr(command, "events", real)
        value = json.loads(export(engine, tmp_path, "after.json")[1])
        assert len(value["events"]) == 1 and value["stored_state"] == "new"
    finally:
        engine.dispose()


def test_every_statement_only_reads(scanned, tmp_path):
    engine, seen = scanned[1], []
    listener = lambda conn, cursor, statement, *rest: seen.append(" ".join(statement.split()))  # noqa: E731
    event.listen(engine, "before_cursor_execute", listener)
    try:
        assert export(engine, tmp_path)[0] == 0
    finally:
        event.remove(engine, "before_cursor_execute", listener)
    rest = [statement for statement in seen if not statement.startswith("PRAGMA query_only") and statement != "BEGIN"]
    assert len(rest) >= 3 and all(statement.startswith("SELECT ") and "FOR UPDATE" not in statement for statement in rest), rest


def test_the_log_is_never_printed(capsys):
    for arguments in (["--environment", "development"], ["--output", "x"], ["--environment", "development", "--output"]):
        with pytest.raises(SystemExit) as stopped:
            command.main(arguments, engine=object())
        assert stopped.value.code == 2 and capsys.readouterr().out == ""


def test_the_help_offers_no_standard_output(capsys):
    from scripts import export_citation_spans

    said = []
    for module in (command, export_citation_spans):
        with pytest.raises(SystemExit) as stopped:
            module.main(["--help"], engine=object())
        assert stopped.value.code == 0
        said.append(" ".join(capsys.readouterr().out.split()))
    own, other = said
    assert " --output OUTPUT " in own.split("Export the", 1)[0] + " " and "[--output" not in own
    assert "a new private file outside any Git checkout" in own and "default: standard output" not in own
    assert "[--output OUTPUT]" in other and "(default: standard output)" in other


def test_an_existing_file_or_one_in_a_checkout_stops_before_the_database(tmp_path, monkeypatch, capsys):
    path = tmp_path / "log.json"
    path.write_bytes(b"kept")
    assert export(object(), tmp_path) == (2, b"kept")
    monkeypatch.setattr(shared, "REPO_ROOT", tmp_path)
    assert export(object(), tmp_path, "new.json") == (2, None)
    said = capsys.readouterr().err.splitlines()
    assert [line.split(":")[1].strip() for line in said] == ["output_exists", "output_not_allowed"]


def test_the_size_limit_leaves_no_file(scanned, tmp_path, monkeypatch, capsys):
    size = len(export(scanned[1], tmp_path)[1])
    monkeypatch.setattr(shared, "MAX_BYTES", size - 1)
    assert export(scanned[1], tmp_path, "small.json") == (1, None)
    assert capsys.readouterr().err.startswith("refused: export_too_large: ")


def test_the_script_names_no_write_and_its_docstring_names_every_refusal():
    source = (REPO_ROOT / "scripts" / "export_ranking_log.py").read_text(encoding="utf-8")
    calls = {node.func.attr for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)}
    assert not calls & {"commit", "merge", "add_all", "delete", "begin_nested", "flush"}
    refused, rest = command.__doc__.split("Exit codes: ", 1)[1].split("; 2 wrong arguments", 1)
    for code, (exit_code, _) in command.REFUSALS.items():
        assert (code in refused, code in rest) == ((True, False) if exit_code == 1 else (False, True)), code


def test_the_runbook_names_the_command():
    book = (REPO_ROOT / "infra" / "cloudrun" / "deployment.md").read_text(encoding="utf-8")
    assert "`python scripts/export_ranking_log.py --environment production --output <new file>`" in book


def test_the_database_itself_refuses_a_write(scanned):
    from sqlalchemy.exc import DBAPIError

    with pytest.raises(DBAPIError):
        with shared.read_only_session(scanned[1]) as db:
            db.execute(text("UPDATE ranking_states SET payload = 'x'"))
