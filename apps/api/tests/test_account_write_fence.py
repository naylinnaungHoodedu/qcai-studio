"""The local account is the last write barrier even before a learner has a guard."""

import re
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

from fastapi import HTTPException
import pytest
from sqlalchemy import event, select, text
from sqlalchemy.orm import sessionmaker

from app.core.db import AppSession, Base
from app.db_models import Note, PublicHandle, UserAccount
from app.services.erasure import USER_KEY_COLUMNS, erase_user
from test_response_ledger_migrations import fresh_sessions


@pytest.fixture
def accounts(fresh_database_url):
    _, engine = fresh_sessions(fresh_database_url)
    sessions = sessionmaker(bind=engine, class_=AppSession, autoflush=False)
    event.listen(sessions.class_, "after_begin", _audit_account_inserts)
    owner = f"acct-{uuid4()}"
    with sessions.begin() as db:
        db.add(UserAccount(user_id=owner, email=owner, password_hash="synthetic"))
    try:
        yield sessions, owner
    finally:
        event.remove(sessions.class_, "after_begin", _audit_account_inserts)
        engine.dispose()


def _note(owner):
    return Note(user_id=owner, lesson_slug="example", body="synthetic")


@pytest.mark.parametrize("erase_first", [True, False])
def test_account_lock_serializes_both_commit_orders(accounts, erase_first):
    sessions, owner = accounts
    attempted = Event()

    def other():
        with sessions() as db:
            # Signal as the second transaction starts SQL, not when a worker is scheduled.
            event.listen(db.connection(), "before_cursor_execute", lambda *args: attempted.set())
            if not erase_first:
                erase_user(db, owner)
            else:
                db.add(_note(owner))
            db.commit()

    with ThreadPoolExecutor(max_workers=1) as pool, sessions() as first:
        if erase_first:
            erase_user(first, owner)
        else:
            first.add(_note(owner))
            first.flush()
        pending = pool.submit(other)
        assert attempted.wait(5)
        try:
            with pytest.raises(TimeoutError):
                pending.result(timeout=0.15)
        finally:
            first.commit()
        if erase_first:
            with pytest.raises(HTTPException) as refusal:
                pending.result(timeout=10)
            assert refusal.value.status_code == 401
        else:
            pending.result(timeout=10)
    with sessions() as db:
        assert db.get(UserAccount, owner) is None
        assert db.scalar(select(Note.id)) is None


@pytest.mark.parametrize("end", ["commit", "rollback", "savepoint"])
def test_late_writer_rechecks_after_transaction_boundary(accounts, end):
    sessions, owner = accounts
    with sessions() as late:
        if end == "savepoint":
            nested = late.begin_nested()
        late.add(_note(owner))
        late.flush()
        if end == "savepoint":
            nested.rollback()
            # End SQLite's enclosing writer transaction so erasure can proceed.
            if late.get_bind().dialect.name == "sqlite":
                late.rollback()
        else:
            getattr(late, end)()
        with sessions.begin() as db:
            erase_user(db, owner)
        late.add_all([_note("guest-probe"), PublicHandle(user_id=owner, handle="synthetic")])
        with pytest.raises(HTTPException) as refusal:
            late.commit()
        assert (refusal.value.status_code, refusal.value.detail) == (401, "Authentication required.")
        late.rollback()
    with sessions() as db:
        assert db.get(PublicHandle, owner) is None
        assert db.scalar(select(Note.id)) is None


def test_account_query_is_ordered_batched_and_not_paid_by_guests(accounts):
    sessions, owner = accounts
    second = f"acct-{uuid4()}"
    with sessions.begin() as db:
        db.add(UserAccount(user_id=second, email=second, password_hash="synthetic"))
    statements = []
    with sessions.begin() as db:
        def count(conn, cursor, statement, *args):
            if "FROM user_accounts" in statement:
                statements.append(statement)

        event.listen(db.connection(), "before_cursor_execute", count)
        db.add_all([_note("demo-owner"), _note("guest-owner"), _note("subj-owner")])
        db.flush()
        assert not statements
        db.add_all([_note(second), _note(owner), _note(second)])
        db.flush()
        db.add(_note(owner))
        db.flush()
        assert len(statements) == 1
        assert "ORDER BY user_accounts.user_id" in statements[0]
        if db.get_bind().dialect.name == "postgresql":
            assert "FOR KEY SHARE" in statements[0]


def test_changed_owner_cannot_write_under_a_deleted_account(accounts):
    sessions, owner = accounts
    with sessions.begin() as db:
        db.add(_note("guest-owner"))
        db.flush()
        erase_user(db, owner)
    with sessions() as db:
        row = db.scalar(select(Note))
        row.user_id = owner
        with pytest.raises(HTTPException) as refusal:
            db.flush()
        assert refusal.value.status_code == 401
    with sessions() as db:
        assert db.scalar(select(Note.user_id)) == "guest-owner"


def test_late_http_flush_refuses_the_request_and_rolls_back_earlier_sql(accounts, monkeypatch):
    from fastapi.testclient import TestClient
    from app.core.auth import AuthUser, get_current_user
    from app.core.db import get_db
    from app.main import app

    sessions, owner = accounts
    user = AuthUser(user_id=owner, provider="local", email=None, role="learner")

    def database():
        with sessions() as db:
            db.add(_note("guest-before-refusal"))
            db.flush()
            yield db

    with sessions.begin() as db:
        erase_user(db, owner)
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: user)
    monkeypatch.setitem(app.dependency_overrides, get_db, database)
    response = TestClient(app).post("/content/lessons/example/notes", json={"body": "synthetic"})
    assert response.status_code == 401
    assert owner not in response.text
    with sessions() as db:
        assert db.scalar(select(Note.id)) is None


def test_tutor_retrieves_before_the_account_lock_and_refuses_a_late_answer(accounts):
    from app.core.auth import AuthUser
    from app.core.config import get_settings
    from app.db_models import TutorThread
    from app.schemas import AssistantChatRequest, AssistantChatResponse
    from app.services.tutor_orchestrator import TutorOrchestrator

    sessions, owner = accounts
    user = AuthUser(user_id=owner, provider="local", email=None, role="learner")
    queries = []

    class Assistant:
        def chat(self, *args, **kwargs):
            assert not any("FROM user_accounts" in sql or "INSERT INTO tutor_threads" in sql for sql in queries)
            with sessions.begin() as other:
                erase_user(other, owner)
            return AssistantChatResponse(answer="", citations=[], retrieval_mode="fixture", provider="none", model="fixture")

    tutor = TutorOrchestrator(Assistant(), get_settings())
    with sessions() as db:
        event.listen(db.connection(), "before_cursor_execute", lambda conn, cur, sql, *args: queries.append(sql))
        with pytest.raises(HTTPException) as refusal:
            tutor.chat(db, user, AssistantChatRequest(message="test"), allow_generation=False)
        assert refusal.value.status_code == 401
        assert any("FROM user_accounts" in sql for sql in queries)
    with sessions() as db:
        assert db.scalar(select(TutorThread.id)) is None


def test_learner_guard_precedes_account_and_missing_projection_owner_drops_batch(accounts):
    from app.services.learner_record_lock import LearnerWriter, guard_request_writes
    from app.services.public_handles import public_handles

    sessions, owner = accounts
    queries = []
    with sessions.begin() as db:
        guard_request_writes(db, LearnerWriter("local", owner))
        event.listen(db.connection(), "before_cursor_execute", lambda conn, cur, sql, *args: queries.append(sql))
        db.add(_note(owner))
        db.flush()
    guard = next(i for i, sql in enumerate(queries) if "INSERT INTO learner_write_guards" in sql)
    account = next(i for i, sql in enumerate(queries) if "FROM user_accounts" in sql)
    child = next(i for i, sql in enumerate(queries) if "INSERT INTO notes" in sql)
    assert guard < account < child
    with sessions() as db, pytest.raises(HTTPException) as refusal:
        # Fail before constructing the batch, even for a direct service call.
        @event.listens_for(db.connection(), "before_cursor_execute")
        def reject_batch(conn, cursor, sql, *args):
            assert "INSERT INTO public_handles" not in sql

        public_handles(db, [owner, f"acct-{uuid4()}"])
    assert refusal.value.status_code == 401
    with sessions() as db:
        assert db.scalar(select(PublicHandle.handle)) is None


def test_late_arena_result_is_discarded_if_one_player_was_erased(accounts, monkeypatch):
    from types import SimpleNamespace
    from app.services import arena_engine

    sessions, owner = accounts
    monkeypatch.setattr(arena_engine, "SessionLocal", sessions)
    players = {name: SimpleNamespace(player_id=name, writer=None, is_bot=False) for name in (owner, f"acct-{uuid4()}")}
    assert arena_engine.ArenaService()._persist_results(SimpleNamespace(players=players), set()) == []


def _viewer(sessions, monkeypatch, identifier="guest-viewer"):
    from fastapi.testclient import TestClient
    from app.core.auth import AuthUser, get_current_user
    from app.core.db import get_db
    from app.main import app
    from app.services import arena_engine

    def database():
        with sessions() as db:
            yield db

    viewer = AuthUser(user_id=identifier, provider="local" if identifier.startswith("acct-") else "guest",
                      email=None, role="learner")
    monkeypatch.setitem(app.dependency_overrides, get_db, database)
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: viewer)
    monkeypatch.setattr(arena_engine, "SessionLocal", sessions)
    return TestClient(app)


@pytest.mark.parametrize("path,label", [
    ("/builder/feed", "caption"), ("/projects/review-queue", "title"), ("/arena/leaderboard", "display_name"),
])
@pytest.mark.parametrize("case", ["orphan", "orphan_with_handle", "erased_guard", "between_reads"])
def test_projection_omits_unavailable_authors_without_refusing_the_reader(accounts, monkeypatch, path, label, case):
    from app.db_models import ArenaProfile, BuilderShare, ProjectSubmission
    from app.services import arena_engine, microlearning, project_studio, public_handles
    from app.services.learner_record_lock import lock_learner_write

    sessions, owner = accounts
    lost = f"acct-{uuid4()}"
    client = _viewer(sessions, monkeypatch)
    # Model rows left by an older writer, outside the application's write path.
    with sessions.kw["bind"].begin() as conn:
        for identifier, value in [(lost, "Unavailable"), (owner, "Available")]:
            conn.execute(BuilderShare.__table__.insert().values(
                user_id=identifier, scenario_slug="qcai-hybrid-loop", caption=value,
                completion_percent=100, map_snapshot={}))
            conn.execute(ArenaProfile.__table__.insert().values(player_id=identifier, display_name=value))
            conn.execute(ProjectSubmission.__table__.insert().values(
                user_id=identifier, project_slug="routing-rescue-playbook", title=value,
                solution_summary="Synthetic summary", implementation_notes="Synthetic notes", status="submitted"))
        if case == "orphan_with_handle":
            conn.execute(PublicHandle.__table__.insert().values(user_id=lost, handle="former"))
    if case in ("erased_guard", "between_reads"):
        with sessions.begin() as db:
            db.add(UserAccount(user_id=lost, email=lost, password_hash="synthetic"))
            if case == "erased_guard":
                lock_learner_write(db, lost, erase=True)
    monkeypatch.setattr(public_handles, "phase8_writes_enabled", lambda _: case == "erased_guard")
    if case == "between_reads":
        def after_list(db, ids, **kwargs):
            users = list(ids)
            assert set(users) == {owner, lost}
            with sessions.begin() as other:
                erase_user(other, lost)
            return public_handles.public_handles(db, users, **kwargs)

        for service in (arena_engine, microlearning, project_studio):
            monkeypatch.setattr(service, "public_handles", after_list)
    reply = client.get(path)
    assert reply.status_code == 200
    assert [item[label] for item in reply.json()] == ["Available"]
    with sessions() as db:
        assert db.scalar(select(PublicHandle.handle).where(PublicHandle.user_id == owner))
        if case != "orphan_with_handle":
            assert db.get(PublicHandle, lost) is None


def test_deleted_ranked_player_does_not_block_the_queue_without_sync(accounts, monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock
    from app.services import arena_engine
    from test_arena_socket import _ServerSocket

    sessions, owner = accounts
    monkeypatch.setattr(arena_engine, "SessionLocal", sessions)
    monkeypatch.setattr(arena_engine, "phase8_writes_enabled", lambda _: False)

    async def play():
        service = arena_engine.ArenaService()
        monkeypatch.setattr(service, "_schedule_next_round", AsyncMock())
        stale = _ServerSocket()
        await service.connect(stale, owner, "Former", "ranked")
        with sessions.begin() as db:
            erase_user(db, owner)
        for player in ("guest-next", "guest-third"):
            await service.connect(_ServerSocket(), player, "Player", "ranked")
        assert stale.close_code == 4403
        assert not service._queued_player_ids()
        assert set(service._player_match) == {"guest-next", "guest-third"}
        assert len(service._matches) == 1

    asyncio.run(play())


@pytest.mark.parametrize("row", ["guard", "account"])
def test_project_wait_is_bounded_for_guard_and_account(accounts, monkeypatch, row):
    from app.core.db import get_db
    from app.main import app
    from app.services.learner_record_lock import guard_request_writes, LearnerWriter, lock_learner_write
    from test_project_submission_attempts import BODY

    sessions, owner = accounts
    if sessions.kw["bind"].dialect.name != "postgresql":
        pytest.skip("Requires PostgreSQL row locks")
    client = _viewer(sessions, monkeypatch, owner)

    def database():
        with sessions() as db:
            guard_request_writes(db, LearnerWriter("local", owner))
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_db, database)
    with ThreadPoolExecutor(max_workers=1) as pool, sessions() as db:
        if row == "guard":
            lock_learner_write(db, owner)
        else:
            db.scalar(select(UserAccount).where(UserAccount.user_id == owner).with_for_update())
        request = pool.submit(client.post, "/projects/submissions", json=BODY)
        try:
            reply = request.result(timeout=5)
            assert (reply.status_code, reply.headers.get("Retry-After")) == (503, "1")
        finally:
            db.rollback()
    assert client.post("/projects/submissions", json=BODY).status_code == 200


@pytest.mark.parametrize("action", ["note", "quiz", "profile", "check-in", "share", "login"])
def test_reply_survives_erasure_immediately_after_commit(accounts, monkeypatch, action):
    from types import SimpleNamespace
    from app.api.routes import content
    from app.core.auth import AuthUser
    from app.core.db import get_db
    from app.db_models import BuilderRun
    from app.main import app
    from app.schemas import NoteCreate, QuizAttemptCreate
    from app.services import learning_intelligence, local_accounts, microlearning

    sessions, owner = accounts
    address = uuid4().hex + chr(64) + "example.invalid"
    slug = "qcai-hybrid-loop"
    if action == "share":
        with sessions.begin() as seed:
            seed.add(BuilderRun(user_id=owner, scenario_slug=slug, status="completed", placements={}, completion_percent=100))
    if action == "login":
        with sessions.begin() as seed:
            seed.get(UserAccount, owner).email = address
        monkeypatch.setattr(local_accounts, "verify_password", lambda *_: True)
    with sessions() as db:
        commit = db.commit

        def commit_and_erase():
            commit()
            with sessions.begin() as eraser:
                erase_user(eraser, owner)

        monkeypatch.setattr(db, "commit", commit_and_erase)
        user = AuthUser(user_id=owner, provider="local", email=None, role="learner")
        if action == "note":
            assert content.create_note("sample", NoteCreate(body="example"), db, user).body == "example"
        elif action == "quiz":
            lesson = "ai4qc-routing-and-optimization"
            responses = {q.id: q.answer for q in content.get_course_store().quiz_keys.for_lesson(lesson)}
            payload = QuizAttemptCreate(lesson_slug=lesson, responses=responses)
            assert content.record_quiz_attempt(SimpleNamespace(state=SimpleNamespace()), payload, db, user).attempt_id
        elif action == "profile":
            assert learning_intelligence.update_learner_profile(db, owner, "role", 6, "balanced", None, {}).weekly_goal_hours == 6
        elif action == "check-in":
            assert learning_intelligence.record_learning_pulse(db, owner, 3, 4, 3, 25, None, None).session_minutes == 25
        elif action == "share":
            shared = microlearning.share_builder_map(db, owner, slug, "example", {})
            assert shared.caption == "example" and shared.public_handle.startswith("learner-")
        else:
            client = _viewer(sessions, monkeypatch)
            monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db)
            reply = client.post("/auth/login", json={"email": address, "password": "synthetic"})
            assert reply.status_code == 200 and reply.json()["user"]["user_id"] == owner
    with sessions() as check:
        assert check.get(UserAccount, owner) is None


def _local_browser(sessions, monkeypatch, *, guarded=True):
    from fastapi.testclient import TestClient
    from app.core.config import get_settings
    from app.core.db import get_db
    from app.main import app

    def database():
        with sessions() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_db, database)
    for field in ("learner_identity", "learner_planner"):
        monkeypatch.setattr(get_settings(), field, "off")
    for field in ("learner_sync", "learner_privacy"):
        monkeypatch.setattr(get_settings(), field, "on" if guarded else "off")
    browser = TestClient(app, client=(f"2001:db8::{uuid4().hex[:4]}:{uuid4().hex[:4]}", 50000))
    browser.headers.update({"origin": "http://localhost:3000"})
    login = {"email": uuid4().hex + chr(64) + "example.invalid", "password": "fixture-" + uuid4().hex}
    registered = browser.post("/auth/register", json=login)
    assert registered.status_code == 201
    browser.headers.update({"x-qcai-csrf": browser.cookies["qcai_auth_csrf"]})
    return browser, login, registered.json()["user"]["user_id"]


@pytest.mark.parametrize("guarded", [False, True])
def test_fence_refusal_during_sign_in_is_an_ordinary_failed_login(accounts, monkeypatch, guarded):
    from fastapi.testclient import TestClient
    from app.api.routes import auth
    from app.core import rate_limit_storage
    from app.core.config import get_settings
    from app.db_models import UserSession
    from app.main import app

    sessions, _ = accounts
    browser, login, owner = _local_browser(sessions, monkeypatch, guarded=guarded)
    # The failure counter uses a different connection to the same database.
    monkeypatch.setattr(rate_limit_storage, "_engine", lambda: sessions.kw["bind"])
    monkeypatch.setattr(get_settings(), "rate_limit_storage", "database")
    events = []
    issue = auth.create_local_session

    def erase_then_issue(db, account_id):
        assert account_id == owner
        deleted = browser.request("DELETE", "/auth/account", json={"password": login["password"]})
        assert deleted.status_code == 200
        return issue(db, owner)

    monkeypatch.setattr(auth, "create_local_session", erase_then_issue)
    monkeypatch.setattr(auth, "record_security_event", lambda name, result, **kw: events.append((name, result, kw.get("details"))))
    reply = TestClient(app).post("/auth/login", json=login)
    assert reply.status_code == 401
    assert reply.json() == {"detail": "Invalid email or password."}
    assert "set-cookie" not in reply.headers
    assert [e for e in events if e[0] == "auth.login"] == [("auth.login", "failure", {"status": 401})]
    with sessions() as db:
        assert db.get(UserAccount, owner) is None
        assert db.scalar(select(UserSession)) is None


def test_login_does_not_mask_unrelated_conflicts(accounts, monkeypatch):
    from app.api.routes import auth

    def conflict(*args):
        raise HTTPException(409, "Unrelated conflict")

    monkeypatch.setattr(auth, "authenticate_local_account", conflict)
    login = {"email": uuid4().hex + chr(64) + "example.invalid", "password": "synthetic"}
    assert _viewer(accounts[0], monkeypatch).post("/auth/login", json=login).status_code == 409


def test_existing_chat_locks_the_account_before_the_thread(accounts):
    from app.core.auth import AuthUser
    from app.core.config import get_settings
    from app.db_models import TutorThread
    from app.schemas import AssistantChatRequest, AssistantChatResponse
    from app.services.tutor_orchestrator import TutorOrchestrator

    sessions, owner = accounts
    user = AuthUser(user_id=owner, provider="local", email=None, role="learner")
    thread = "thread-" + str(uuid4())
    with sessions.begin() as seed:
        seed.add(TutorThread(id=thread, user_id=owner, title="Example"))
    queries = []

    class Assistant:
        def chat(self, *args, **kwargs):
            assert not any("FROM user_accounts" in sql for sql in queries)
            return AssistantChatResponse(answer="", citations=[], retrieval_mode="fixture", provider="none", model="fixture")

    with sessions() as db:
        event.listen(db.connection(), "before_cursor_execute", lambda conn, cur, sql, *args: queries.append(sql))
        tutor = TutorOrchestrator(Assistant(), get_settings())
        tutor.chat(db, user, AssistantChatRequest(message="test", thread_id=thread), allow_generation=False)
        owner_read = next(i for i, q in enumerate(queries) if "FROM user_accounts" in q)
        thread_lock = next(i for i, q in enumerate(queries) if " ".join(q.split()).startswith("SELECT tutor_threads.id FROM tutor_threads"))
        assert owner_read < thread_lock
        if db.get_bind().dialect.name == "postgresql":
            assert "FOR KEY SHARE" in queries[owner_read] and "FOR UPDATE" in queries[thread_lock]


@pytest.mark.parametrize("action", ["review", "retract", "keyed"])
def test_direct_project_services_lock_the_owner_before_the_submission(accounts, action):
    from app.services import project_studio
    from app.services.project_submission_attempts import submit_once
    from app.schemas import ProjectSubmissionCreate
    from test_project_submission_attempts import BODY

    sessions, owner = accounts
    payload = ProjectSubmissionCreate(**BODY)
    with sessions() as db:
        saved = submit_once(db, "other" if action == "review" else owner, [str(uuid4())], payload)
    queries = []
    with sessions() as db:
        event.listen(db.connection(), "before_cursor_execute", lambda conn, cur, sql, *args: queries.append(sql))
        if action == "review":
            project_studio.submit_peer_review(db, owner, saved.id, {"clarity": 4}, "Synthetic review.")
        elif action == "retract":
            project_studio.retract_project_submission(db, owner, saved.id)
        else:
            submit_once(db, owner, [str(uuid4())], payload)
        account = next(i for i, q in enumerate(queries) if "FROM user_accounts" in q)
        submission = next(i for i, q in enumerate(queries) if "FROM project_submissions" in q)
        assert account < submission


def _audit_account_inserts(db, transaction, connection):
    """Check real bound insert values in this suite, on the very session doing the write."""
    if transaction.nested:
        return  # The outer listener also sees savepoints on this connection.

    @event.listens_for(connection, "before_cursor_execute")
    def check(conn, cursor, statement, parameters, context, many):
        match = re.match(r'\s*INSERT(?: OR \w+)? INTO (?:\w+\.)?"?(\w+)"?\s*\(([^)]*)\)', statement, re.I)
        if not match or match[1] == "user_accounts":
            return
        table = Base.metadata.tables.get(match[1])
        if table is None or not any(name in table.c for name in USER_KEY_COLUMNS):
            return
        columns = [s.strip().strip('"') for s in match[2].split(",")]
        keys = {name for name in USER_KEY_COLUMNS if name in columns}
        if not keys:
            return
        locked_in, held = db.info.get("account_write_locks", (None, set()))
        current = db.get_nested_transaction() or db.get_transaction()
        rows = getattr(context, "compiled_parameters", None) or (parameters if many else [parameters])
        for row in rows:
            # ORM and Core normally name their binds after the columns. Textual
            # SQL can alias them or use positional binds, including quoted names.
            if isinstance(row, dict) and keys <= row.keys():
                owners = [row[name] for name in keys]
            else:
                values = list(row.values()) if isinstance(row, dict) else row
                owners = [v for v in values if isinstance(v, str) and v.startswith("acct-")]
            for owner in owners:
                if isinstance(owner, str) and owner.startswith("acct-"):
                    assert locked_in is current and owner in held, "insert without the owner's account lock"


def test_runtime_audit_needs_the_right_owner_in_the_writing_transaction(accounts):
    from app.services.account_write_fence import lock_local_accounts

    sessions, owner = accounts
    statement = Note.__table__.insert().values(user_id=owner, lesson_slug="sample", body="example")
    with sessions() as db:
        lock_local_accounts(db, owner)
        db.execute(statement)
        db.rollback()
        with pytest.raises(AssertionError, match="account lock"):
            db.execute(statement)
    with sessions.begin() as seed:
        second = f"acct-{uuid4()}"
        seed.add(UserAccount(user_id=second, email=second, password_hash="synthetic"))
    with sessions() as db:
        from sqlalchemy import text

        lock_local_accounts(db, second)
        with pytest.raises(AssertionError, match="account lock"):
            db.execute(text('INSERT INTO "notes" ("user_id", lesson_slug, body) VALUES (:person, :lesson, :body)'),
                       {"person": owner, "lesson": "sample", "body": "example"})
    with sessions() as db, sessions() as other:
        lock_local_accounts(other, owner)
        with pytest.raises(AssertionError, match="account lock"):
            db.execute(statement)


def test_erase_invalidates_even_an_in_transaction_account_lock(accounts):
    sessions, owner = accounts
    with sessions() as db:
        db.add(_note(owner))
        db.flush()
        erase_user(db, owner)
        db.add(_note(owner))
        with pytest.raises(HTTPException) as exc:
            db.flush()
        assert exc.value.status_code == 401


def test_projection_does_not_lock_the_viewer_and_cannot_hide_own_refusal(accounts, monkeypatch):
    from types import SimpleNamespace
    from app.services import public_handles as service

    sessions, owner = accounts
    gone = f"acct-{uuid4()}"
    with sessions() as db:
        db.info["local_account_id"] = "older-local-id"
        db.add(_note("older-local-id"))
        with pytest.raises(HTTPException) as exc:
            db.flush()
        assert exc.value.status_code == 401
    with sessions() as db:
        db.info["local_account_id"] = gone
        with pytest.raises(HTTPException) as exc:
            service.public_handles(db, [gone], omit_unavailable=True)
        assert exc.value.status_code == 401

    def refuse(*args):
        raise HTTPException(409, "No longer available")

    monkeypatch.setattr(service, "phase8_writes_enabled", lambda _: True)
    with sessions() as db:
        db.info["learner_writer"] = SimpleNamespace(identifier=gone, lock=refuse)
        assert owner in service.public_handles(db, [owner], omit_unavailable=True)
    with sessions() as db:
        monkeypatch.setattr(service, "_lock_projection", refuse)
        assert service.public_handles(db, ["guest-absent"], omit_unavailable=True) == {}
        with pytest.raises(HTTPException) as exc:
            service.public_handle(db, "guest-absent")
        assert exc.value.status_code == 409


def test_projection_rechecks_author_after_the_initial_account_read(accounts, monkeypatch):
    from app.services import public_handles as service

    sessions, owner = accounts
    monkeypatch.setattr(service, "phase8_writes_enabled", lambda _: False)
    with sessions() as db:
        @event.listens_for(db.connection(), "before_cursor_execute")
        def erase_on_handle_read(conn, cur, statement, *args):
            if "FROM public_handles" in statement:
                with sessions.begin() as other:
                    erase_user(other, owner)

        assert service.public_handles(db, [owner], omit_unavailable=True) == {}
    with sessions() as db:
        assert not db.get(PublicHandle, owner)


def test_core_writers_refuse_an_absent_account_before_dependent_writes(accounts, monkeypatch):
    from datetime import UTC, datetime
    from types import SimpleNamespace
    from app.services import learner_record_identity, learner_record_privacy, learner_record_sync, turn_idempotency
    from app.services.v3 import feedback, queue

    sessions, _ = accounts
    absent = f"acct-{uuid4()}"
    now = datetime.now(UTC)
    settings = SimpleNamespace(environment="development")
    package = SimpleNamespace(v3=SimpleNamespace(lease_s=60))
    principal = dict(user_id=absent, now=now, package=package)
    claim = turn_idempotency.new_claim(user_id=absent, key_digest="a" * 64, request_digest="b" * 64, now=now)
    monkeypatch.setattr(feedback.v3, "require_on", lambda *_: None)
    # Hold the subject mapping fixed to model erasure after resolution.
    monkeypatch.setattr(learner_record_privacy, "write_subject", lambda *a, **kw: absent)
    calls = (
        lambda db: learner_record_identity._transfer(db, "guest-before", absent, learner_only=False),
        lambda db: learner_record_identity.bind_subject(db, "local", absent),
        lambda db: learner_record_privacy.set_consent(db, "local", absent, "research", False, settings),
        lambda db: learner_record_sync.lock_learner_record(db, absent),
        lambda db: turn_idempotency.fill(db, claim, turn_id="turn", response_body="{}"),
        lambda db: feedback.record_flag(db, settings=settings, response_id="response", **principal),
        lambda db: queue.claim_item(db, "item", store=object(), corpus_registry=object(), **principal),
        lambda db: queue.adjudicate(db, "item", None, store=object(), corpus_registry=object(), **principal),
    )
    def reject_child(conn, cursor, sql, parameters, context, many):
        # A later owner check in _transfer cannot excuse inserting a subject first.
        if context.isinsert or context.isupdate or context.isdelete:
            assert context.compiled.statement.table.name == "learner_write_guards"

    for call in calls:
        with sessions() as db, pytest.raises(HTTPException) as exc:
            event.listen(db.connection(), "before_cursor_execute", reject_child)
            call(db)
        assert exc.value.status_code == 401


def test_protected_claim_takes_owner_before_key_and_again_after_legacy_commit(accounts):
    from datetime import UTC, datetime
    from types import SimpleNamespace
    from app.core.auth import AuthUser
    from app.schemas import AssistantChatRequest
    from app.services import provider_attempts as attempts, turn_idempotency as legacy

    sessions, owner = accounts
    now, key = datetime.now(UTC), str(uuid4())
    user = AuthUser(user_id=owner, provider="local", role="learner", email=None)
    with sessions.begin() as db:
        db.add(legacy.new_claim(user_id=owner, key_digest=legacy.key_sha256(key), request_digest="a" * 64, now=now))
    seen = []
    with sessions() as db:
        @event.listens_for(db, "after_begin")
        def observe(session, tx, conn):
            @event.listens_for(conn, "before_cursor_execute")
            def check(connection, cursor, sql, *args):
                if attempts.Key.__tablename__ in sql or attempts.Replay.__tablename__ in sql:
                    locked_in, owners = session.info["account_write_locks"]
                    assert locked_in is tx and owner in owners
                    seen.append(tx)

        with pytest.raises(HTTPException) as exc:
            attempts.claim(db, user, key, now, "/assistant/chat", AssistantChatRequest(message="sample"), None,
                           now, SimpleNamespace(tutor_provider_attempts_enabled=True))
        assert exc.value.status_code == 503
        assert len(set(seen)) == 2


def test_registration_survives_erasure_immediately_after_commit(accounts, monkeypatch):
    from app.services.local_accounts import register_local_account

    sessions, _ = accounts
    email = uuid4().hex + chr(64) + "example.invalid"
    with sessions() as db:
        commit = db.commit

        def commit_then_erase():
            commit()
            with sessions.begin() as other:
                erase_user(other, other.scalar(select(UserAccount.user_id).where(UserAccount.email == email)))

        monkeypatch.setattr(db, "commit", commit_then_erase)
        account = register_local_account(db, email, uuid4().hex)
        assert account.email == email and account.user_id.startswith("acct-")
        assert db.get(UserAccount, account.user_id) is None


def test_legacy_turn_claim_survives_erasure_immediately_after_commit(accounts, monkeypatch):
    from app.core.config import get_settings
    from app.core.db import get_db
    from app.db_models import TutorTurnIdempotency
    from app.gateway import claude_tutor
    from app.main import app

    sessions, owner = accounts
    client = _viewer(sessions, monkeypatch, owner)
    monkeypatch.setattr(claude_tutor, "mode_enabled", lambda *a, **kw: False)
    monkeypatch.setattr(get_settings(), "tutor_provider_attempts_enabled", False)
    with sessions() as db:
        commit = db.commit

        def commit_then_erase():
            commit()
            monkeypatch.setattr(db, "commit", commit)
            with sessions.begin() as other:
                assert other.scalar(select(TutorTurnIdempotency.user_id)) == owner
                erase_user(other, owner)

        monkeypatch.setattr(db, "commit", commit_then_erase)
        monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db)
        result = client.post("/tutor/turns", json={"message": "Explain routing."}, headers={"Idempotency-Key": str(uuid4())})
        assert result.status_code == 401
    with sessions() as check:
        assert check.get(UserAccount, owner) is None
        assert check.scalar(select(TutorTurnIdempotency)) is None


def test_overlapping_handle_batches_keep_the_winners_without_retry(accounts, monkeypatch):
    from app.services import public_handles

    sessions, _ = accounts
    monkeypatch.setattr(public_handles, "phase8_writes_enabled", lambda _: False)
    authors = ["guest-third", "guest-first", "guest-second"]
    with sessions() as db:
        seen = []
        # Two lists discover the same gaps. Force the other list to win the
        # overlap after the initial read, even on single-writer SQLite.
        @event.listens_for(db.connection(), "before_cursor_execute")
        def concurrent_insert(conn, cursor, sql, *args):
            if "INSERT INTO public_handles" in sql and not seen:
                seen.append(True)
                conn.execute(PublicHandle.__table__.insert(), [{"user_id": name, "handle": "won-" + name} for name in authors[:2]])

        event.listen(db, "after_rollback", lambda *_: pytest.fail("lost the first insert and rolled back"))
        assigned = public_handles.public_handles(db, authors)
        assert seen and all(assigned[name] == "won-" + name for name in authors[:2])
        assert assigned[authors[2]].startswith("learner-")
    with sessions() as check:
        assert dict(check.execute(select(PublicHandle.user_id, PublicHandle.handle)).all()) == assigned


@pytest.mark.parametrize("guarded", [False, True])
def test_living_authors_fill_the_page_after_a_run_of_unavailable_rows(accounts, monkeypatch, guarded):
    from app.db_models import ArenaProfile, BuilderShare, ProjectSubmission
    from app.services import public_handles
    from app.services.learner_record_lock import lock_learner_write

    sessions, owner = accounts
    client = _viewer(sessions, monkeypatch)
    monkeypatch.setattr(public_handles, "phase8_writes_enabled", lambda _: guarded)
    lost = [f"guest-{uuid4()}" if guarded else f"acct-{uuid4()}" for _ in range(30)]
    if guarded:
        with sessions.begin() as db:
            for name in lost:
                lock_learner_write(db, name, erase=True)
    with sessions.kw["bind"].begin() as conn:
        for i, name in enumerate(["guest-first", owner, *lost]):
            label = f"Entry {i}"
            conn.execute(ArenaProfile.__table__.insert().values(player_id=name, display_name=label, xp=i))
            conn.execute(BuilderShare.__table__.insert().values(
                user_id=name, scenario_slug="qcai-hybrid-loop", caption=label, completion_percent=100, map_snapshot={}))
            conn.execute(ProjectSubmission.__table__.insert().values(
                user_id=name, project_slug="routing-rescue-playbook", title=label, status="submitted",
                solution_summary="Synthetic summary", implementation_notes="Synthetic notes"))
    for path, field in [("/builder/feed", "caption"), ("/projects/review-queue", "title"), ("/arena/leaderboard", "display_name")]:
        assert [row[field] for row in client.get(path).json()] == ["Entry 1", "Entry 0"]
        if path != "/arena/leaderboard":
            assert [row[field] for row in client.get(path, params={"limit": 1, "offset": 1}).json()] == ["Entry 0"]
    with sessions() as db:
        assert set(db.scalars(select(PublicHandle.user_id))) == {"guest-first", owner}


def test_account_inserts_on_writing_routes_with_a_real_local_session(accounts, monkeypatch):
    from app.core.config import get_settings
    from app.db_models import AnalyticsEvent
    from app.gateway import claude_tutor
    from app.services.store import get_course_store
    from test_phase8_routes import batch
    from test_project_submission_attempts import BODY

    sessions, _ = accounts
    monkeypatch.setattr(claude_tutor, "mode_enabled", lambda *a, **kw: False)
    monkeypatch.setattr(get_settings(), "tutor_provider_attempts_enabled", False)
    browser, login, owner = _local_browser(sessions, monkeypatch)
    assert browser.get("/auth/me").json()["user_id"] == owner

    def send(path, body=None, *, method="POST", keyed=False):
        headers = {"Idempotency-Key": str(uuid4())} if keyed else {}
        reply = browser.request(method, path, json=body, headers=headers)
        assert reply.status_code in (200, 201), (path, reply.status_code)
        return reply.json()

    lesson = "ai4qc-routing-and-optimization"
    answers = {q.id: q.answer for q in get_course_store().quiz_keys.for_lesson(lesson)}
    send(f"/content/lessons/{lesson}/notes", {"body": "Example note"})
    send("/content/quiz-attempts", {"lesson_slug": lesson, "responses": answers})
    send("/auth/learner-consent", {"consent_class": "analytics", "granted": True}, method="PUT")
    send("/analytics/events", {"event_type": "lesson_viewed", "lesson_slug": lesson, "payload": {}})
    with sessions() as db:
        assert db.scalar(select(AnalyticsEvent.user_id)) == owner
    send("/insights/profile", {"target_role": "Analyst", "weekly_goal_hours": 6, "preferred_pace": "balanced",
                               "self_ratings": {"optimization": 2}}, method="PUT")
    send("/insights/check-ins", {"motivation_level": 4, "focus_level": 3, "energy_level": 4, "session_minutes": 25})
    send("/insights/realtime-feedback", {"context_type": "project_submission", "project_slug": BODY["project_slug"],
                                         "content": BODY["solution_summary"]})
    question = "Why does routing depth matter?"
    send("/qa/ask", {"question": question})
    send("/assistant/threads", {"title": "Example"})
    send("/assistant/chat", {"message": question})
    send("/tutor/turns", {"message": question}, keyed=True)
    builder = {"scenario_slug": "qcai-hybrid-loop", "placements": {
        "slot-ingest": "data-ingest", "slot-bottleneck": "feature-bottleneck", "slot-quantum": "quantum-routine",
        "slot-measurement": "measurement", "slot-postprocess": "classical-postprocess",
    }}
    send("/builder/submit", builder)
    send("/builder/share", {**builder, "caption": "Completed the hybrid loop."})
    submission = send("/projects/submissions", BODY)
    send("/projects/submissions", BODY, keyed=True)
    peer, _, _ = _local_browser(sessions, monkeypatch)
    assert peer.post("/projects/submissions", json=BODY).status_code == 200
    item, = browser.get("/projects/review-queue").json()
    send("/projects/reviews", {"submission_id": item["submission_id"], "feedback": BODY["solution_summary"],
                               "rubric_scores": {criterion["id"]: 4 for criterion in item["rubric"]}})
    send(f"/projects/submissions/{submission['id']}", method="DELETE")
    replica = send("/learner-record/replicas")["replica_id"]
    version = browser.get("/learner-record").json()["record_version"]
    send("/learner-record/operations", batch(replica, 1, "fixture", version))
    send("/auth/logout")
    assert send("/auth/login", login)["user"]["user_id"] == owner
    browser.headers.update({"x-qcai-csrf": browser.cookies["qcai_auth_csrf"]})
    send("/auth/account", {"password": login["password"]}, method="DELETE")
    with sessions() as db:
        assert db.get(UserAccount, owner) is None


def test_projection_takes_guest_guards_before_account_guards_like_claim(accounts, monkeypatch):
    from app.services import public_handles

    sessions, owner = accounts
    seen = []
    lock = public_handles._lock_projection

    def observe(db, identifier):
        seen.append(identifier)
        lock(db, identifier)

    monkeypatch.setattr(public_handles, "phase8_writes_enabled", lambda _: True)
    monkeypatch.setattr(public_handles, "_lock_projection", observe)
    guest = f"guest-{uuid4()}"
    with sessions() as db:
        public_handles.public_handles(db, [owner, guest], omit_unavailable=True)
    assert seen == [guest, owner]


def test_an_arena_result_takes_the_guards_in_the_order_of_the_lists(accounts, monkeypatch):
    from types import SimpleNamespace
    from app.services import arena_engine

    sessions, owner = accounts
    monkeypatch.setattr(arena_engine, "SessionLocal", sessions)
    guest, external = f"guest-{uuid4()}", "auth0|fixture"
    seen = []

    class Writer:
        def __init__(self, identifier):
            self.identifier = identifier

        def lock(self, db):
            seen.append(self.identifier)
            if len(seen) == 3:
                raise HTTPException(401)  # The order is known; the result itself is not under test.

    players = {name: SimpleNamespace(player_id=name, is_bot=False, writer=Writer(name)) for name in (external, owner, guest)}
    assert arena_engine.ArenaService()._persist_results(SimpleNamespace(players=players), set()) == []
    assert seen == [guest, owner, external]


def test_the_clean_up_leaves_a_guard_in_use_to_the_next_pass(accounts):
    from datetime import UTC, datetime, timedelta

    from app.core import phase8_settings
    from app.db_models import LearnerWriteGuard
    from app.services.retention import run_retention_cleanup

    sessions, _ = accounts
    now = datetime.now(UTC)
    old = now - timedelta(days=phase8_settings.GUARD_RETENTION_DAYS + 1)
    in_use, stale, fresh = (f"{digit}" * 64 for digit in "123")
    with sessions.begin() as db:
        db.add_all(LearnerWriteGuard(key_digest=key, last_used_at=used) for key, used in ((stale, old), (in_use, old), (fresh, now)))

    def left():
        with sessions() as db:
            return set(db.scalars(select(LearnerWriteGuard.key_digest)))

    with sessions() as holder:
        if holder.get_bind().dialect.name == "postgresql":
            holder.scalar(select(LearnerWriteGuard).where(LearnerWriteGuard.key_digest == in_use).with_for_update())
            with sessions() as db:
                db.execute(text("SET lock_timeout = '3s'"))
                run_retention_cleanup(db)
            assert left() == {in_use, fresh}
    with sessions() as db:
        run_retention_cleanup(db)
    assert left() == {fresh}
