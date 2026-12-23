"""A session whose connection has died closes without an error, and a file is sent without a session (LIVE-01).

On 2026-12-21 the API logged nine http.unhandled_error lines on GET /source-assets/by-id/{asset_id}, none with a status
of 500: the access check's session stayed open until the file had been sent, its socket was dead by then, and the
rollback in Session.close() raised in get_db after the response had started. These tests use a real QueuePool over a
SQLite file. Its DBAPI connection fails as pg8000, the production driver, fails on a dead socket: through pg8000's own
_write and _read, so each error has the chain production logged, and SQLAlchemy classes it with its pg8000 dialect's
is_disconnect.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from contextlib import contextmanager
from types import MethodType, SimpleNamespace

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.testclient import TestClient
import pg8000.core
import pg8000.dbapi
import pytest
from sqlalchemy import create_engine, event, exc as sa_exc, text
from sqlalchemy.dialects.postgresql.pg8000 import PGDialect_pg8000
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import QueuePool

from app.api.routes import assets
from app.core import db as db_module
from app.core.after_commit import log_after_commit
from app.core.db import AppSession, Base, SessionLocal, filter_dead_connection_closes, get_db
from app.core.log_events import EVENTS
from app.core.structured_logging import FIELDS
from app.db_models import LearnerSubject, UserAccount, UserSession
from app.main import app
from app.services.local_accounts import AUTH_SESSION_COOKIE_NAME

DEAD = "db.session.dead_connection"
CLOSE_FAILED = "db.session.close_failed"


class _DeadSocket:
    """What pg8000 writes to and reads from once the peer is gone: a reset socket, or one the server has closed."""

    def __init__(self, *, reset: bool) -> None:
        self.reset = reset

    def write(self, _data) -> None:
        if self.reset:
            raise ConnectionResetError(104, "Connection reset by peer")

    def read(self, _size) -> bytes:
        return b""


class _DeadCursor:
    description = None

    def __init__(self, connection) -> None:
        self.connection = connection

    def execute(self, *_args) -> None:
        self.connection.talk()

    def close(self) -> None:
        pass


class _Connection:
    """A SQLite connection that can lose its peer (`socket`) or fail its rollback in another way (`failure`)."""

    def __init__(self, path) -> None:
        self._real = sqlite3.connect(path, check_same_thread=False)
        self.socket: _DeadSocket | None = None
        self.failure: Exception | None = None

    def talk(self) -> None:
        """One request and its reply on the dead socket, by pg8000's own functions."""
        pg8000.core._write(self.socket, b"Q")
        pg8000.core._read(self.socket, 5)

    def cursor(self, *args):
        return self._real.cursor(*args) if self.socket is None else _DeadCursor(self)

    def commit(self) -> None:
        self._real.commit() if self.socket is None else self.talk()

    def rollback(self) -> None:
        if self.failure is not None:
            raise self.failure
        self._real.rollback() if self.socket is None else self.talk()

    def close(self) -> None:
        self._real.close()
        if self.socket is not None:
            pg8000.core._write(self.socket, b"X")  # pg8000 says goodbye and waits for no reply

    def __getattr__(self, name):
        return getattr(self._real, name)


@pytest.fixture
def pool(tmp_path):
    """The application's sessions over a pool of one connection, which the next request needs back."""
    path = str(tmp_path / "pool.db")
    created: list[_Connection] = []

    def creator():
        created.append(_Connection(path))
        return created[-1]

    driver = SimpleNamespace(**{**vars(sqlite3), "Error": pg8000.dbapi.Error, "InterfaceError": pg8000.dbapi.InterfaceError})
    engine = create_engine("sqlite://", module=driver, creator=creator, poolclass=QueuePool, pool_size=1, max_overflow=0,
                           pool_timeout=0.2, pool_pre_ping=True)
    engine.dialect.is_disconnect = MethodType(PGDialect_pg8000.is_disconnect, engine.dialect)
    filter_dead_connection_closes(engine)
    Base.metadata.create_all(engine, tables=[UserAccount.__table__, UserSession.__table__, LearnerSubject.__table__])
    sessions = sessionmaker(bind=engine, class_=AppSession, autoflush=False)
    try:
        # get_db reads SessionLocal for each request. A context of its own puts it back with this fixture: the test's
        # monkeypatch may be older than conftest's guards, which count rows through SessionLocal after the test. It is
        # whenever evaluation/tests runs in the same process, as in CI (its conftest's autouse fixture asks for it). A
        # test that replaces SessionLocal again does so in the same context (pool.patch).
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(db_module, "SessionLocal", sessions)
            yield SimpleNamespace(engine=engine, created=created, sessions=sessions, patch=patch,
                                  kill=lambda reset=True: setattr(created[-1], "socket", _DeadSocket(reset=reset)),
                                  fail=lambda error: setattr(created[-1], "failure", error))
    finally:
        engine.dispose()
        for connection in created:
            connection._real.close()


def _events(caplog, *names) -> list[dict]:
    return [fields for record in caplog.records if (fields := getattr(record, FIELDS, {})).get("event") in names]


def _errors(caplog) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR]


def _pool_is_usable(pool) -> bool:
    """The dead connection is gone: none is checked out, and the next session gets a new one that works."""
    before = len(pool.created)
    assert pool.engine.pool.checkedout() == 0
    with pool.sessions() as db:
        assert db.execute(text("SELECT 1")).scalar_one() == 1
    return len(pool.created) == before + 1 and pool.engine.pool.checkedout() == 0


# --- the session ------------------------------------------------------------------------------------------------------


def test_a_plain_session_raises_production_s_error_chain_from_close(pool):
    # The defect as it was, and the proof that the stand-in raises what production logged.
    db = Session(pool.engine)
    db.execute(text("SELECT 1"))
    pool.kill()
    with pytest.raises(sa_exc.InterfaceError, match="network error") as raised:
        db.close()
    assert raised.value.connection_invalidated and isinstance(raised.value.orig, pg8000.dbapi.InterfaceError)
    assert isinstance(raised.value.orig.__cause__, ConnectionResetError)


@pytest.mark.parametrize(("reset", "cause"), [(True, "ConnectionResetError"), (False, "InterfaceError")], ids=["reset", "closed-by-server"])
def test_a_session_closes_on_a_dead_connection_with_one_warning(pool, caplog, reset, cause):
    db = pool.sessions()
    db.execute(text("SELECT 1"))
    pool.kill(reset)
    with caplog.at_level(logging.WARNING):
        db.close()
    assert _events(caplog, DEAD) == [{"event": DEAD, "error": "InterfaceError", "cause": cause}]
    assert EVENTS[DEAD] == {"error", "cause"} and EVENTS[CLOSE_FAILED] == {"error"}
    assert not _errors(caplog), caplog.text
    assert db.get_transaction() is None and _pool_is_usable(pool)


def test_a_session_with_an_open_savepoint_ends_completely_on_a_dead_connection(pool, caplog):
    ended = []
    db = pool.sessions()
    event.listen(db, "after_transaction_end", lambda _session, transaction: ended.append(transaction.parent is None))
    log_after_commit(db, logging.getLogger("qcai.db"), logging.WARNING, "Never committed", {"event": "test.never_committed"})
    db.execute(text("SELECT 1"))
    db.begin_nested()
    db.execute(text("SELECT 1"))
    pool.kill()
    with caplog.at_level(logging.WARNING):
        db.close()
    assert len(_events(caplog, DEAD)) == 1 and not _errors(caplog), caplog.text
    # The root transaction ended, so a line held for its commit is dropped and is not logged by a later one.
    assert ended == [True] and db.get_transaction() is None
    db.execute(text("SELECT 1"))
    db.commit()
    db.close()
    assert "Never committed" not in caplog.text and pool.engine.pool.checkedout() == 0


@pytest.mark.parametrize("block", [False, True], ids=["close", "end-of-block"])
@pytest.mark.parametrize("failure", [
    pg8000.dbapi.DatabaseError({"S": "ERROR", "C": "XX000", "M": "test"}), ValueError("test"),
], ids=["server-error", "other-error"])
def test_any_other_error_of_close_still_raises(pool, caplog, failure, block):
    with caplog.at_level(logging.WARNING), pytest.raises((sa_exc.DBAPIError, ValueError)) as raised:
        db = pool.sessions()
        db.execute(text("SELECT 1"))
        pool.fail(failure)
        if block:
            with db:
                pass
        else:
            db.close()
    assert getattr(raised.value, "orig", raised.value) is failure
    assert _events(caplog, DEAD, CLOSE_FAILED) == []


@pytest.mark.parametrize("begin", [False, True], ids=["commit", "begin-block"])
def test_a_commit_on_a_dead_connection_is_never_taken_for_done(pool, caplog, begin):
    # The application commits in both ways: Session.commit(), and the end of a `with SessionLocal.begin()` block.
    account = {"email": "learner@example.invalid", "password_hash": "unused", "role": "learner"}
    with caplog.at_level(logging.WARNING), pytest.raises(sa_exc.InterfaceError, match="network error"):
        with pool.sessions.begin() if begin else pool.sessions() as db:
            db.add(UserAccount(user_id="acct-commit", **account))
            db.flush()
            pool.kill()
            if not begin:
                db.commit()
    # The commit's own error is the one raised; closing afterwards had nothing left to do.
    assert _events(caplog, DEAD, CLOSE_FAILED) == [] and _pool_is_usable(pool)
    # Work that was never committed is lost, as it is with a live connection.
    with pool.sessions() as db:
        db.add(UserAccount(user_id="acct-flush", **account))
        db.flush()
        pool.kill()
    with pool.sessions() as db:
        assert db.query(UserAccount).count() == 0


def test_a_begin_block_that_failed_raises_the_error_of_its_failed_rollback(pool, caplog):
    # The limit of the next section's rule: SQLAlchemy's transaction block rolls back before the session closes, and the
    # error of that rollback replaces the block's own.
    own = LookupError("the block's own error")
    with caplog.at_level(logging.WARNING), pytest.raises(sa_exc.InterfaceError, match="network error") as raised:
        with pool.sessions.begin() as db:
            db.execute(text("SELECT 1"))
            pool.kill()
            raise own
    contexts = [error := raised.value]
    while error := error.__context__:
        contexts.append(error)
    assert own in contexts
    assert _events(caplog, DEAD, CLOSE_FAILED) == [] and _pool_is_usable(pool)


# --- get_db -----------------------------------------------------------------------------------------------------------


def test_the_application_s_sessions_and_get_db_use_the_session_that_tolerates_a_dead_connection(pool):
    assert issubclass(SessionLocal.class_, AppSession)
    with contextmanager(get_db)() as db:
        assert isinstance(db, AppSession) and db.bind is pool.engine


@pytest.mark.parametrize("own", [
    HTTPException(404, "Not found."), OSError("the request's own error"),
    sa_exc.IntegrityError("INSERT INTO messages VALUES (:content)", {"content": "a learner's private question"}, ValueError("duplicate")),
], ids=["http", "os-error", "database-error"])
@pytest.mark.parametrize("dead", [True, False], ids=["dead-connection", "other-close-error"])
def test_the_request_s_own_error_stays_the_visible_one(pool, caplog, own, dead):
    with caplog.at_level(logging.WARNING), pytest.raises(type(own)) as raised:
        with contextmanager(get_db)() as db:
            db.execute(text("SELECT 1"))
            pool.kill() if dead else pool.fail(ValueError("close failed"))
            raise own
    assert raised.value is own
    expected = {"event": DEAD, "error": "InterfaceError", "cause": "ConnectionResetError"} if dead else {"event": CLOSE_FAILED, "error": "ValueError"}
    assert _events(caplog, DEAD, CLOSE_FAILED) == [expected]
    # The line names classes only. A traceback would name the request's own error, which is reported where it is caught.
    assert not any(record.exc_info for record in caplog.records) and str(own) not in caplog.text
    assert "private question" not in caplog.text and "Traceback" not in caplog.text
    assert len(_errors(caplog)) == (0 if dead else 1)


def _small_app(pool, tmp_path) -> FastAPI:
    """Routes that hold their session until the response is sent, with an error handler for a DBAPI error like main's."""
    small = FastAPI()
    path = tmp_path / "file.txt"
    path.write_bytes(b"0123456789")

    @small.exception_handler(sa_exc.DBAPIError)
    def database_error(_request, _exc):
        raise AssertionError("the closing error reached the request")

    @small.get("/file")
    def file(db: Session = Depends(get_db)):
        db.execute(text("SELECT 1"))
        pool.kill()
        return FileResponse(path)

    @small.get("/file-async")
    async def file_async(db: Session = Depends(get_db)):
        db.execute(text("SELECT 1"))
        pool.kill()
        return FileResponse(path)

    @small.get("/stream")
    def stream(db: Session = Depends(get_db)):
        def rows():
            yield db.execute(text("SELECT '01234'")).scalar_one()
            pool.kill()  # the response has started
            yield "56789"

        return StreamingResponse(rows())

    @small.get("/missing")
    def missing(db: Session = Depends(get_db)):
        db.execute(text("SELECT 1"))
        pool.kill()
        raise HTTPException(404, "Not found.")

    return small


@pytest.mark.parametrize(("path", "status", "body"), [
    ("/file", 200, "0123456789"), ("/file-async", 200, "0123456789"), ("/stream", 200, "0123456789"),
    ("/missing", 404, '{"detail":"Not found."}'),
])
def test_a_request_whose_connection_dies_ends_as_it_would_have(pool, caplog, tmp_path, path, status, body):
    with TestClient(_small_app(pool, tmp_path)) as client, caplog.at_level(logging.WARNING):
        response = client.get(path)
        assert (response.status_code, response.text) == (status, body)
        assert len(_events(caplog, DEAD)) == 1 and not _errors(caplog), caplog.text
        assert _pool_is_usable(pool)


@pytest.mark.parametrize("path", ["/file", "/file-async", "/stream"])
def test_without_the_fix_the_same_request_fails_after_its_response_has_started(pool, tmp_path, path):
    pool.patch.setattr(db_module, "SessionLocal", sessionmaker(bind=pool.engine))
    with TestClient(_small_app(pool, tmp_path)) as client, pytest.raises(RuntimeError, match="response already started"):
        client.get(path)


# --- the source assets ------------------------------------------------------------------------------------------------


def _sent(path: str, observe, headers: dict[str, str]) -> list[tuple[str, int]]:
    """Each ASGI message the application sends for one GET, with observe() at that moment; the status with the first."""
    sent: list[tuple[str, int]] = []
    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"}, "http_version": "1.1", "method": "GET", "scheme": "http",
        "path": path, "raw_path": path.encode(), "root_path": "", "query_string": b"", "client": ("testclient", 1), "server": ("testserver", 80),
        "headers": [(b"host", b"testserver"), *((name.encode(), value.encode()) for name, value in headers.items())],
    }

    async def run() -> None:
        requested = False
        finished = asyncio.Event()

        async def receive():
            nonlocal requested
            if requested:
                await finished.wait()
                return {"type": "http.disconnect"}
            requested = True
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message) -> None:
            kind = message["type"]
            sent.append((f"start {message['status']}" if kind == "http.response.start" else f"body {len(message.get('body', b''))}", observe()))
            if kind == "http.response.body" and not message.get("more_body"):
                finished.set()

        await app(scope, receive, send)

    asyncio.run(run())
    return sent


@pytest.mark.parametrize(("name", "extra", "status"), [
    ("lesson.pdf", {}, 200), ("lesson.mp4", {}, 200), ("lesson.mp4", {"range": "bytes=0-"}, 206),
], ids=["file", "video", "video-range"])
@pytest.mark.parametrize("dies", [False, True], ids=["live", "dead-connection"])
def test_a_source_asset_is_sent_with_no_database_connection_held(pool, caplog, monkeypatch, tmp_path, name, extra, status, dies):
    content = tmp_path / name
    content.write_bytes(b"x" * (3 * 1024 * 1024))
    held = []

    def resolve(_asset_id):
        held.append(pool.engine.pool.checkedout())
        if dies:
            pool.kill()
        return content, name, None

    monkeypatch.setattr(assets, "_resolve_asset_path_by_id", resolve)
    # An unknown session cookie makes the access check read the database before it accepts the demo principal.
    headers = {"cookie": f"{AUTH_SESSION_COOKIE_NAME}=unknown", "x-demo-user": "close-learner", "x-demo-role": "learner", **extra}
    with caplog.at_level(logging.WARNING):
        sent = _sent("/source-assets/by-id/any", pool.engine.pool.checkedout, headers)
    assert held == [1], "the access check used the pool's connection"
    assert sent[0] == (f"start {status}", 0) and all(checked_out == 0 for _, checked_out in sent), sent[:3]
    bodies = [int(kind.removeprefix("body ")) for kind, _ in sent[1:]]
    assert sum(bodies) == 3 * 1024 * 1024 and len(bodies) > 2
    assert len(_events(caplog, DEAD)) == (1 if dies else 0) and _events(caplog, "http.unhandled_error") == []
    assert not _errors(caplog), caplog.text
