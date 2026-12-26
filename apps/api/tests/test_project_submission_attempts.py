"""Project submissions use a single row for both the work and its retry receipt."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import json
import logging
from threading import Barrier
from time import monotonic
from uuid import uuid4

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import event, select
from sqlalchemy.exc import DataError, IntegrityError, OperationalError, TimeoutError as PoolTimeout

from app.core.auth import get_current_user
from app.core.db import ConnectTimeout, get_db
from app.core.structured_logging import FIELDS
from app.db_models import PeerReview, ProjectSubmission
from app.main import app
from app.schemas import ProjectSubmissionCreate
from app.services import project_studio
from app.services.learner_record_identity import _transfer
from app.services.project_submission_attempts import submit_once
from app.services.erasure import erase_stale_guest_rows, erase_user
from app.services.learner_record_lock import guard_request_writes, LearnerWriter
from app.services.learner_record_privacy import iter_export
from test_response_ledger_migrations import fresh_sessions


URL = "/projects/submissions"
HEADER = "Idempotency-Key"
BODY = {
    "project_slug": "routing-rescue-playbook",
    "title": "Private proposal marker",
    "solution_summary": "A synthetic routing proposal for comparing architectures and tracking the baseline cost.",
    "implementation_notes": "Track circuit depth and repeat the measurement.",
}


@pytest.fixture
def studio(fresh_database_url, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="qcai")
    sessions, engine = fresh_sessions(fresh_database_url)

    def database():
        with sessions() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_db, database)
    try:
        yield sessions, engine
    finally:
        engine.dispose()


def submit(key, body=BODY, user="project-writer"):
    headers = [("x-demo-user", user)]
    if key is not None:
        headers.extend((HEADER, value) for value in (key if isinstance(key, list) else [key]))
    return TestClient(app).post(URL, headers=headers, json=body)


def captured(caplog):
    events = [getattr(record, FIELDS, {}) for record in caplog.records]
    assert any(e.get("event") == "http.request" and e.get("route") == URL for e in events)
    return caplog.text + repr(events)


def test_same_validated_body_has_one_id_and_private_receipt(studio, caplog):
    sessions, _ = studio
    key = str(uuid4())
    first = submit(key)
    assert first.status_code == 200
    again = submit(key, dict(reversed(list(BODY.items())), confidence_level=3))
    assert again.status_code == 200 and again.json() == first.json()
    with sessions() as db:
        row = db.scalars(select(ProjectSubmission)).one()
        digests = (row.request_key_sha256, row.request_body_sha256)
        assert all(len(d) == 64 and int(d, 16) for d in digests)
        exported = "".join(iter_export(db, "local", row.user_id))
        assert any(json.loads(line).get("record", {}).get("title") == BODY["title"] for line in exported.splitlines())
        assert all(value not in captured(caplog) for value in BODY.values())
        for marker in (key, *digests, "request_key_sha256", "request_body_sha256"):
            assert marker not in first.text + again.text + exported + captured(caplog)
        assert key not in repr(vars(row))
        assert erase_user(db, row.user_id)["project_submissions"] == 1
        db.commit()
        assert db.scalar(select(ProjectSubmission)) is None


def test_key_conflicts_compare_all_fields_before_cleaning_and_catalogue(studio, caplog):
    key = str(uuid4())
    assert submit(key).status_code == 200
    for change in (
        {"project_slug": "retired-project"}, {"title": BODY["title"] + " "},
        {"solution_summary": BODY["solution_summary"] + " "},
        {"implementation_notes": BODY["implementation_notes"] + "\n"}, {"confidence_level": 5},
    ):
        response = submit(key, BODY | change)
        assert response.status_code == 422
        assert response.json()["detail"]["code"] == "project_submission_key_conflict"
        for marker in (key, *list(BODY.values())[1:]):
            assert marker not in response.text + captured(caplog)
    assert submit(str(uuid4()), BODY | {"project_slug": "retired-project"}).status_code == 404


def test_replay_rebuilds_the_present_view_after_review_retraction_and_retirement(studio, monkeypatch):
    key = str(uuid4())
    original = submit(key).json()
    with studio[0]() as db:
        db.add(PeerReview(submission_id=original["id"], reviewer_user_id="reviewer", rubric_scores={},
                          overall_score=4, feedback="feedback"))
        db.commit()
    reviewed = submit(key).json()
    assert reviewed["review_count"] == 1 and reviewed["average_peer_score"] == 4
    result = TestClient(app).delete(f"{URL}/{original['id']}", headers={"x-demo-user": "project-writer"})
    assert result.status_code == 200
    monkeypatch.delitem(project_studio._PROJECT_INDEX, BODY["project_slug"])
    replay = submit(key)
    assert replay.status_code == 200
    assert replay.json() == reviewed | {"status": "retracted", "project_title": BODY["project_slug"]}
    with studio[0]() as db:
        assert db.scalars(select(ProjectSubmission)).one().is_deleted


def test_separate_owners_deliberate_repeats_and_legacy_clients(studio):
    key = str(uuid4())
    replies = [submit(key), submit(key, user="other"), submit(str(uuid4())), submit(None), submit(None)]
    assert all(r.status_code == 200 for r in replies)
    assert len({r.json()["id"] for r in replies}) == len(replies)
    assert submit(key, user="other").json() == replies[1].json()
    with studio[0]() as db:
        rows = db.scalars(select(ProjectSubmission).order_by(ProjectSubmission.id)).all()
        assert rows[0].request_key_sha256 != rows[1].request_key_sha256
        assert all(row.request_key_sha256 is None and row.request_body_sha256 is None for row in rows[-2:])


def test_invalid_repeated_and_noncanonical_keys_never_write(studio, caplog):
    key = str(uuid4())
    for bad in ("", "private-invalid-marker", " " + key, "A" + key[1:], key[:14] + "7" + key[15:],
                key[:19] + "0" + key[20:], [key, key], [key, str(uuid4())], key + "," + key):
        result = submit(bad)
        assert result.status_code == 422
        assert result.json()["detail"]["code"] == "invalid_project_submission_key"
        assert key not in result.text + captured(caplog) and "private-invalid-marker" not in result.text + captured(caplog)
    with studio[0]() as db:
        assert db.scalar(select(ProjectSubmission)) is None


def test_replay_cannot_bypass_authentication_csrf_validation_or_erasure(studio, monkeypatch):
    key = str(uuid4())
    assert submit(key).status_code == 200
    invalid = submit(key, BODY | {"title": ""})
    assert invalid.status_code == 422 and isinstance(invalid.json()["detail"], list)
    headers = {"cookie": "qcai_session_token=" + "a" * 32, HEADER: key}
    assert TestClient(app).post(URL, json=BODY, headers=headers).status_code == 403

    def deny():
        raise HTTPException(401, "Authentication required.")

    with monkeypatch.context() as patch:
        patch.setitem(app.dependency_overrides, get_current_user, deny)
        assert submit(key).status_code == 401

    def deleted_user():
        with studio[0]() as db:
            guard_request_writes(db, LearnerWriter("local", "project-writer"))
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_db, deleted_user)
    assert submit(key).status_code == 401
    assert submit(str(uuid4())).status_code == 401


def test_guest_cleanup_removes_only_expired_receipts(studio):
    now = datetime.now(UTC)
    for owner in ("guest-expired", "durable"):
        with studio[0]() as db:
            saved = submit_once(db, owner, [str(uuid4())], ProjectSubmissionCreate(**BODY))
            row = db.get(ProjectSubmission, saved.id)
            row.created_at = now - timedelta(days=370)
            db.commit()
    with studio[0]() as db:
        assert erase_stale_guest_rows(db, now - timedelta(days=365))["project_submissions"] == 1
        db.commit()
        assert db.scalars(select(ProjectSubmission)).one().user_id == "durable"


@pytest.mark.parametrize("different", [False, True])
def test_concurrent_inserts_arbitrate_on_owner_and_key(studio, different):
    sessions, engine = studio
    key = str(uuid4())
    ready = Barrier(2, timeout=10)

    @event.listens_for(engine, "before_cursor_execute")
    def meet(conn, cursor, statement, parameters, context, executemany):
        if statement.lower().startswith("insert into project_submissions"):
            ready.wait()

    bodies = [BODY, BODY | {"confidence_level": 4 if different else 3}]
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(lambda body: submit(key, body), bodies))
    assert sorted(r.status_code for r in replies) == [200, 422 if different else 200]
    with sessions() as db:
        row = db.scalars(select(ProjectSubmission)).one()
        for body, reply in zip(bodies, replies):
            if reply.status_code == 200:
                assert reply.json()["id"] == row.id
                assert row.confidence_level == body.get("confidence_level", 3)
            else:
                assert reply.json()["detail"]["code"] == "project_submission_key_conflict"


@pytest.mark.parametrize("event_name,expected", [("before_commit", 0), ("after_commit", 1)])
def test_lost_confirmation_either_side_of_commit(studio, event_name, expected, caplog):
    sessions, _ = studio
    key = str(uuid4())

    def fail_once(db):
        raise IntegrityError("synthetic", [key, BODY["title"]], Exception("synthetic"))

    event.listen(sessions, event_name, fail_once, once=True)
    lost = submit(key)
    assert lost.status_code == 500 and lost.json()["error"] == "internal"
    assert key not in lost.text + captured(caplog) and BODY["title"] not in lost.text + captured(caplog)
    with sessions() as db:
        rows = db.scalars(select(ProjectSubmission)).all()
        assert len(rows) == expected
        winner = rows[0].id if rows else None
    answer = submit(key)
    assert answer.status_code == 200
    with sessions() as db:
        saved = db.scalars(select(ProjectSubmission)).one()
        assert saved.id == answer.json()["id"]
        assert winner is None or winner == saved.id


def assert_busy_warning(caplog, response, cause):
    fields = [(r.levelname, getattr(r, FIELDS)) for r in caplog.records
              if getattr(r, FIELDS, {}).get("event") == "db.submission_busy"]
    assert fields == [("WARNING", {
        "event": "db.submission_busy", "route": URL, "request_id": response.headers["x-request-id"], "cause": cause,
    })]


def test_contended_insert_rolls_back_and_can_retry(studio, caplog):
    sessions, engine = studio
    key = str(uuid4())
    with engine.begin() as blocker:
        if engine.dialect.name == "postgresql":
            blocker.exec_driver_sql("LOCK TABLE project_submissions IN SHARE MODE")
        else:
            blocker.exec_driver_sql("BEGIN IMMEDIATE")
        busy = submit(key)
        assert busy.status_code == 503 and busy.headers["retry-after"] == "1"
        assert_busy_warning(caplog, busy, "55P03" if engine.dialect.name == "postgresql" else "OperationalError")
        assert key not in busy.text + captured(caplog) and BODY["title"] not in busy.text + captured(caplog)
    with sessions() as db:
        assert db.scalar(select(ProjectSubmission)) is None
    assert submit(key).status_code == 200


def test_guest_claim_transfers_work_without_transferring_receipts(studio):
    key = str(uuid4())
    with studio[0]() as db:
        guest = submit_once(db, "guest-source", [key], ProjectSubmissionCreate(**BODY))
        owner = submit_once(db, "account", [key], ProjectSubmissionCreate(**BODY, confidence_level=4))
        assert _transfer(db, "guest-source", "account", learner_only=False)["project_submissions"] == 1
        db.commit()
        moved = db.get(ProjectSubmission, guest.id)
        assert moved.user_id == "account" and moved.title == BODY["title"]
        assert moved.request_key_sha256 is None and moved.request_body_sha256 is None
        assert submit_once(db, "account", [key], ProjectSubmissionCreate(**BODY, confidence_level=4)) == owner

        # After a claim a retry as the new principal is a new send. Show the list first.
        guest_only = str(uuid4())
        original = submit_once(db, "guest-new", [guest_only], ProjectSubmissionCreate(**BODY))
        assert _transfer(db, "guest-new", "account", learner_only=False)["project_submissions"] == 1
        db.commit()
        listed = project_studio.list_user_submissions(db, "account")
        assert original.id in {row.id for row in listed}
        duplicate = submit_once(db, "account", [guest_only], ProjectSubmissionCreate(**BODY))
        assert duplicate.id != original.id
        assert len(project_studio.list_user_submissions(db, "account")) == len(listed) + 1


def test_a_competing_sender_succeeds_after_the_first_rolls_back(studio):
    sessions, engine = studio
    key = str(uuid4())
    started = Barrier(2, timeout=10)
    inserted = Barrier(2, timeout=10)

    def abandon(db):
        inserted.wait()
        started.wait()
        raise IntegrityError("synthetic", [], Exception("synthetic"))

    @event.listens_for(engine, "before_cursor_execute")
    def signal(conn, cursor, statement, parameters, context, executemany):
        if statement.lower().startswith("insert into project_submissions") and not conn.info.get("first"):
            started.wait()

    def first():
        with sessions() as db:
            db.connection().info["first"] = True
            event.listen(db, "before_commit", abandon)
            with pytest.raises(IntegrityError):
                submit_once(db, "project-writer", [key], ProjectSubmissionCreate(**BODY, confidence_level=1))

    with ThreadPoolExecutor(max_workers=1) as pool:
        task = pool.submit(first)
        inserted.wait()
        result = submit(key)
        task.result()
    assert result.status_code == 200
    with sessions() as db:
        assert db.scalars(select(ProjectSubmission)).one().confidence_level == 3


def test_busy_authentication_cannot_turn_a_keyed_retry_into_an_unhandled_error(studio, monkeypatch, caplog):
    key = str(uuid4())

    def busy_auth():
        # Authentication can hit a busy database before the route gets the session.
        raise OperationalError("synthetic", [key, BODY["title"]], Exception({"C": "55P03"}))

    monkeypatch.setitem(app.dependency_overrides, get_current_user, busy_auth)
    response = submit(key)
    assert response.status_code == 503 and response.headers["retry-after"] == "1"
    assert key not in response.text + captured(caplog) and BODY["title"] not in response.text + captured(caplog)


def test_unrelated_insert_failure_cannot_replay_as_success(studio, caplog):
    sessions, engine = studio
    key = str(uuid4())

    @event.listens_for(engine, "before_cursor_execute")
    def fail(conn, cursor, statement, parameters, context, executemany):
        if statement.lower().startswith("insert into project_submissions"):
            raise IntegrityError(statement, parameters, Exception("synthetic"))

    response = submit(key)
    assert response.status_code == 500 and response.json()["error"] == "internal"
    assert key not in response.text + captured(caplog) and BODY["title"] not in response.text + captured(caplog)
    with sessions() as db:
        assert db.scalar(select(ProjectSubmission)) is None


def test_digest_field_inventory_and_compatibility():
    from hashlib import sha256

    from app.services import project_submission_attempts as attempts

    assert set(ProjectSubmissionCreate.model_fields) == set(attempts.BODY_FIELDS)
    payload = ProjectSubmissionCreate(**BODY)
    key = str(uuid4())
    key_hash, body_hash = attempts._fingerprints("writer", [key], payload)
    wire_key = json.dumps(["writer", key], separators=(",", ":")).encode("ascii")
    wire_body = json.dumps(
        [payload.project_slug, payload.title, payload.solution_summary, payload.implementation_notes, 3],
        separators=(",", ":"), ensure_ascii=True,
    ).encode("ascii")
    assert key_hash == sha256(b"qcai-project-key-v1:" + wire_key).hexdigest()
    assert body_hash == sha256(b"qcai-project-body-v1:" + wire_body).hexdigest()


def _fault(kind):
    if kind == "pool":
        return PoolTimeout("synthetic failure marker")
    if kind == "raw-connect":
        return ConnectTimeout("synthetic failure marker")
    error = Exception("synthetic failure marker")
    if kind == "connect":
        error = ConnectTimeout("synthetic failure marker")
    elif kind == "invalidated":
        return OperationalError("test", {}, error, connection_invalidated=True)
    elif kind.startswith("pg8000-"):
        error = Exception({"C": kind[7:], "M": "synthetic failure marker"})
    elif kind.startswith("legacy-"):
        error.pgcode = kind[7:]
    elif kind == "bad-value":
        return DataError("test", {}, error)
    else:
        error.sqlstate = kind
    return OperationalError("test", {}, error)


@pytest.mark.parametrize("kind", [
    "pool", "raw-connect", "connect", "invalidated", "53300", "pg8000-53300", "57P03", "pg8000-57P03",
    "legacy-55P03", "40001", "40P01",
])
def test_only_keyed_submissions_retry_busy_authentication(monkeypatch, caplog, kind):
    def busy():
        raise _fault(kind)

    monkeypatch.setitem(app.dependency_overrides, get_current_user, busy)
    with caplog.at_level(logging.INFO, logger="qcai"):
        client = TestClient(app, raise_server_exceptions=False)
        key = str(uuid4())
        busy_result = client.post(URL, headers={HEADER: key}, json=BODY)
        assert busy_result.status_code == 503 and busy_result.headers["retry-after"] == "1"
        assert busy_result.json() == {"detail": "Retry this submission with the same key."}
        assert not any(getattr(r, FIELDS, {}).get("event") == "http.unhandled_error" for r in caplog.records)
        for ordinary in (client.post(URL, json=BODY), client.get("/projects/my-submissions", headers={HEADER: key})):
            assert ordinary.status_code == 500 and "retry-after" not in ordinary.headers
            assert ordinary.json() == {"error": "internal", "detail": "Unexpected server error."}
        assert sum(getattr(r, FIELDS, {}).get("event") == "http.unhandled_error" for r in caplog.records) == 2
        cause = {"pool": "TimeoutError", "raw-connect": "ConnectTimeout", "connect": "ConnectTimeout",
                 "invalidated": "OperationalError"}.get(kind, kind.split("-")[-1])
        assert_busy_warning(caplog, busy_result, cause)
        assert all(v not in captured(caplog) for v in ("synthetic failure marker", key, BODY["title"]))


@pytest.mark.parametrize("kind,status,logged", [
    ("bad-value", 422, "db.value_refused"), ("pg8000-22001", 422, "db.value_refused"),
    ("23505", 500, "http.unhandled_error"), ("57P01", 500, "http.unhandled_error"),
])
def test_unrelated_database_failures_use_the_same_response_and_log(studio, kind, status, logged, caplog):
    @event.listens_for(studio[1], "before_cursor_execute")
    def refuse_insert(conn, cursor, statement, parameters, context, executemany):
        if statement.lower().startswith("insert into project_submissions"):
            raise _fault(kind)

    key = str(uuid4())
    plain = submit(None)
    keyed = submit(key)
    assert plain.status_code == keyed.status_code == status
    assert plain.content == keyed.content
    assert "retry-after" not in keyed.headers
    assert sum(getattr(r, FIELDS, {}).get("event") == logged for r in caplog.records) == 2
    for marker in (key, BODY["title"], "synthetic failure marker"):
        assert marker not in captured(caplog) + keyed.text


def test_missing_receipt_has_one_busy_warning_and_no_committed_row(studio, monkeypatch, caplog):
    sessions, _ = studio

    def temporarily_invisible():
        with sessions() as db:
            db.scalar = lambda *args, **kwargs: None
            yield db

    from app.core.auth import AuthUser
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: AuthUser(
        user_id="writer", email=None, role="learner", provider="demo",
    ))
    monkeypatch.setitem(app.dependency_overrides, get_db, temporarily_invisible)
    key = str(uuid4())
    response = submit(key)
    assert response.status_code == 503 and response.headers["retry-after"] == "1"
    assert_busy_warning(caplog, response, "ReceiptUnavailable")
    assert all(v not in captured(caplog) for v in (key, BODY["title"]))
    with sessions() as db:
        assert db.scalar(select(ProjectSubmission)) is None


def test_close_failure_preserves_retry_of_the_first_database_error(studio, monkeypatch, caplog):
    from app.core import db as database

    closed = []

    class BrokenSession(database.AppSession):
        def scalar(self, *args, **kwargs):
            raise _fault("pg8000-55P03")

        def close(self):
            closed.append(True)
            super().close()
            if len(closed) == 1:
                raise _fault("23505")

    # Let the real request dependency handle cleanup. Only the first close fails.
    monkeypatch.delitem(app.dependency_overrides, get_db)
    # Avoid an earlier principal lookup on this deliberately broken session.
    from app.core.auth import AuthUser
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: AuthUser(
        user_id="writer", email=None, role="learner", provider="demo",
    ))
    # Only for this request: the shared fixtures read the real factory when they clean up.
    with monkeypatch.context() as patched:
        patched.setattr(database, "SessionLocal", lambda: BrokenSession(bind=studio[1]))
        response = submit(str(uuid4()))
    assert closed == [True]
    assert response.status_code == 503 and response.headers["retry-after"] == "1"
    assert_busy_warning(caplog, response, "55P03")
    assert sum(getattr(r, FIELDS, {}).get("event") == "db.session.close_failed" for r in caplog.records) == 1
    assert "synthetic failure marker" not in captured(caplog)


def test_a_review_does_not_wait_for_a_stalled_writer(studio):
    sessions, engine = studio
    if engine.dialect.name != "postgresql":
        pytest.skip("Only PostgreSQL locks one row")
    submission_id = submit(str(uuid4())).json()["id"]

    def send(reviewer="peer"):
        return TestClient(app).post("/projects/reviews", headers={"x-demo-user": reviewer}, json={
            "submission_id": submission_id, "rubric_scores": {"clarity": 4}, "feedback": "Add a routing diagram, please.",
        })

    with sessions() as holder:
        holder.scalar(select(ProjectSubmission).where(ProjectSubmission.id == submission_id).with_for_update())
        started = monotonic()
        replies = [send(), send("project-writer")]
        assert monotonic() - started < 9
    assert [(r.status_code, r.headers.get("Retry-After"), r.json()) for r in replies] == [
        (503, "1", {"detail": "This submission is busy. Try again."})] * 2
    with sessions() as db:
        assert db.scalars(select(PeerReview)).all() == []
    assert send().status_code == 200


def test_a_review_reads_the_submission_again_and_joins_an_open_transaction(studio):
    sessions, _ = studio
    submission_id = submit(str(uuid4())).json()["id"]
    review = (submission_id, {"clarity": 4}, "Add a routing diagram, please.")
    with sessions() as db:
        # A caller that has already written: the check and the insert join its transaction.
        db.add(PeerReview(submission_id=submission_id, reviewer_user_id="earlier", rubric_scores={"clarity": 3},
                          overall_score=3.0, feedback="Written before in the same transaction."))
        db.flush()
        project_studio.submit_peer_review(db, "peer", *review)
    with sessions() as db:
        assert set(db.scalars(select(PeerReview.reviewer_user_id))) == {"earlier", "peer"}
        # A copy loaded before the retraction must not decide.
        kept = db.get(ProjectSubmission, submission_id)
        db.commit()
        with sessions() as other:
            other.get(ProjectSubmission, submission_id).is_deleted = True
            other.commit()
        assert kept is db.identity_map.get(db.identity_key(ProjectSubmission, submission_id))
        with pytest.raises(LookupError):
            project_studio.submit_peer_review(db, "late", *review)


def test_two_overlapping_reviews_from_one_reviewer_share_one_decision(studio):
    from itertools import count
    from threading import BrokenBarrierError

    sessions, engine = studio
    submission_id = submit(str(uuid4())).json()["id"]
    arrivals = count()
    start = Barrier(2, timeout=10)
    checked = Barrier(2, timeout=1)
    queries = []

    def send(score, reviewer="peer"):
        return TestClient(app).post("/projects/reviews", headers={"x-demo-user": reviewer}, json={
            "submission_id": submission_id, "rubric_scores": {"clarity": score},
            "feedback": "Include a diagram of the proposed routing.",
        })

    def begin(conn):
        # Both HTTP requests own a connection before either checks the submission.
        if next(arrivals) < 2:
            start.wait()

    def after_read(conn, cursor, statement, parameters, context, executemany):
        sql = " ".join(statement.lower().split())
        if sql.startswith("select ") and " from project_submissions " in sql:
            queries.append(sql)
        if sql.startswith("select ") and " from peer_reviews " in sql and "reviewer_user_id =" in sql:
            # Without serialization both SELECTs see no prior review. With it, only the
            # winner can reach this point until it commits. Bound the overlap either way.
            try:
                checked.wait()
            except BrokenBarrierError:
                pass

    event.listen(engine, "begin", begin)
    event.listen(engine, "after_cursor_execute", after_read)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(send, [3, 5]))
    finally:
        event.remove(engine, "after_cursor_execute", after_read)
        event.remove(engine, "begin", begin)

    with sessions() as db:
        rows = db.execute(select(PeerReview.id, PeerReview.overall_score)).all()
    assert len(rows) < 2
    assert sorted(r.status_code for r in replies) == [200, 400]
    won, refused = sorted(replies, key=lambda r: r.status_code)
    assert refused.json() == {"detail": "You have already reviewed this submission."}
    if engine.dialect.name == "postgresql":
        assert len(queries) == 2 and all("for update" in sql for sql in queries)
    assert rows == [(won.json()["id"], won.json()["overall_score"])]
    assert send(4).json() == refused.json()
    assert send(4, "other-peer").status_code == 200
    assert send(4, "project-writer").status_code == 400
    assert TestClient(app).delete(f"{URL}/{submission_id}", headers={"x-demo-user": "project-writer"}).status_code == 200
    assert send(4, "late-peer").status_code == 404
