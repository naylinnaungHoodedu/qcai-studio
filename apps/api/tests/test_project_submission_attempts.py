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


@pytest.mark.parametrize("expiry", [False, True], ids=["erasure", "guest-retention"])
def test_review_cannot_enter_between_child_and_parent_deletes(studio, expiry):
    sessions, engine = studio
    if engine.dialect.name != "postgresql":
        pytest.skip("SQLite already holds the write lock at the first delete")
    cutoff = datetime.now(UTC) - timedelta(days=365)
    owner = "guest-expired" if expiry else "project-writer"
    with sessions() as db:
        saved = submit_once(db, owner, [str(uuid4())], ProjectSubmissionCreate(**BODY))
        db.get(ProjectSubmission, saved.id).created_at = cutoff - timedelta(days=1)
        db.commit()
        project_studio.submit_peer_review(db, "earlier", saved.id, {"clarity": 4}, "Review before the deletion.")

    def review():
        return TestClient(app).post("/projects/reviews", headers={"x-demo-user": "later"}, json={
            "submission_id": saved.id, "rubric_scores": {"clarity": 5}, "feedback": "Review during the deletion.",
        })

    replies = []
    with sessions() as db:
        @event.listens_for(db.connection(), "after_cursor_execute")
        def between(conn, cursor, statement, parameters, context, executemany):
            if statement.lower().startswith("delete from peer_reviews"):
                # A separate connection can commit a new child here unless the parent is locked.
                replies.append(review())

        counts = erase_stale_guest_rows(db, cutoff) if expiry else erase_user(db, owner)
        db.commit()

    assert [(r.status_code, r.headers.get("Retry-After")) for r in replies] == [(503, "1")]
    assert counts["peer_reviews"] == counts["project_submissions"] == 1
    assert review().status_code == 404
    with sessions() as db:
        assert db.scalar(select(PeerReview)) is None
        assert db.scalar(select(ProjectSubmission)) is None


def test_erasure_just_after_review_commit_does_not_break_the_reply(studio):
    sessions, _ = studio
    with sessions() as writer:
        saved = submit_once(writer, "owner", [str(uuid4())], ProjectSubmissionCreate(**BODY))

        @event.listens_for(writer, "after_commit", once=True)
        def erase_after_commit(session):
            with sessions() as eraser:
                counts = erase_user(eraser, "owner")
                eraser.commit()
                assert counts["project_submissions"] == counts["peer_reviews"] == 1

        answer = project_studio.submit_peer_review(writer, "peer", saved.id, {"clarity": 4}, "Before erasure.")
        assert answer.submission_id == saved.id and answer.overall_score == 4
    with sessions() as db:
        assert db.scalar(select(ProjectSubmission)) is None
        assert db.scalar(select(PeerReview)) is None


def test_erasure_with_waiting_project_writers_and_guest_claim(studio, monkeypatch):
    """Compatibility check for guarded writers after all deletes have run, before commit."""
    from types import SimpleNamespace

    from app.core.config import Settings
    from app.services import learner_record_identity as identity

    sessions, engine = studio
    if engine.dialect.name != "postgresql":
        pytest.skip("Requires independent row locks")
    owner, guest = "project-writer", "guest-reviewer"
    settings = Settings(_env_file=None, learner_identity="on")
    monkeypatch.setattr(identity, "verify_guest_token", lambda *_: SimpleNamespace(guest_id=guest, csrf="test"))
    with sessions() as db:
        saved = submit_once(db, owner, [str(uuid4())], ProjectSubmissionCreate(**BODY))
        project_studio.submit_peer_review(db, guest, saved.id, {"clarity": 4}, "Review before deletion.")

    # Pause each writer at the statement that contends with the deleting transaction.
    ready = Barrier(5, timeout=10)

    def compete(action):
        with sessions() as db:
            if action in {"submit", "retract"}:
                guard_request_writes(db, LearnerWriter("local", owner))

            @event.listens_for(db.connection(), "before_cursor_execute")
            def arriving(conn, cursor, statement, parameters, context, executemany):
                sql = statement.lower()
                if ((action == "claim" and sql.startswith("update peer_reviews"))
                        or (action == "review" and "for update" in sql)
                        or (action in {"submit", "retract"} and sql.startswith("insert into learner_write_guards"))):
                    ready.wait()

            if action == "claim":
                moved = identity.claim_guest(db, "local", "recipient", "test", "test", settings)
                db.commit()
                assert "peer_reviews" not in moved
            elif action == "review":
                with pytest.raises(LookupError, match="Submission not found"):
                    project_studio.submit_peer_review(db, "peer", saved.id, {"clarity": 5}, "Late review.")
            else:
                with pytest.raises(HTTPException) as refused:
                    if action == "submit":
                        submit_once(db, owner, [str(uuid4())], ProjectSubmissionCreate(**BODY))
                    else:
                        project_studio.retract_project_submission(db, owner, saved.id)
                assert refused.value.status_code == 409

    with ThreadPoolExecutor(max_workers=4) as pool:
        with sessions() as db:
            identity.mark_erased_subjects(db, "local", owner)
            counts = erase_user(db, owner)
            waiting = [pool.submit(compete, action) for action in ("submit", "review", "claim", "retract")]
            ready.wait()
            db.commit()
        for writer in waiting:
            writer.result(timeout=10)
    assert counts["peer_reviews"] == counts["project_submissions"] == 1
    with sessions() as db:
        assert db.scalar(select(ProjectSubmission)) is None
        assert db.scalar(select(PeerReview)) is None


@pytest.mark.parametrize("retract", [False, True])
def test_erasure_after_submission_or_retraction_commit_preserves_the_reply(studio, retract):
    sessions, _ = studio
    with sessions() as db:
        payload = ProjectSubmissionCreate(**BODY)
        if retract:
            saved = submit_once(db, "owner", [str(uuid4())], payload)

        @event.listens_for(db, "after_commit", once=True)
        def erase_after_commit(session):
            with sessions() as eraser:
                assert erase_user(eraser, "owner")["project_submissions"] == 1
                eraser.commit()

        if retract:
            result = project_studio.retract_project_submission(db, "owner", saved.id)
        else:
            result = project_studio.create_project_submission(db, "owner", payload)
        assert result.status == ("retracted" if retract else "submitted")
        assert db.scalar(select(ProjectSubmission)) is None


@pytest.mark.parametrize("method,path", [("DELETE", "/auth/account"), ("POST", "/auth/learner-erasure")])
def test_aborted_erasure_requests_are_retryable_only_for_transient_sqlstates(studio, monkeypatch, method, path):
    from app.api.routes import auth
    from app.core.auth import AuthUser

    user = AuthUser(user_id="writer", email=None, role="learner", provider="local" if method == "DELETE" else "auth0")
    monkeypatch.setitem(app.dependency_overrides, auth.get_current_user, lambda: user)
    monkeypatch.setitem(app.dependency_overrides, auth.require_verified_principal, lambda: user)
    monkeypatch.setitem(app.dependency_overrides, auth.require_privacy_enabled, lambda: None)
    monkeypatch.setattr(auth, "validate_request_origin", lambda *_: None)
    events = []
    expected = "account.delete" if method == "DELETE" else "learner.erasure"
    monkeypatch.setattr(auth, "record_security_event", lambda name, result, **kw: events.append((name, result, kw.get("details"))))
    client = TestClient(app, raise_server_exceptions=False)
    for code in ("40P01", "pg8000-40001", "legacy-55P03", "23503"):
        def abort(*args):
            raise _fault(code)

        monkeypatch.setattr(auth, "delete_local_account" if method == "DELETE" else "erase_subject_with_counts", abort)
        events.clear()
        reply = client.request(method, path, json={"password": "synthetic"})
        assert "set-cookie" not in reply.headers
        if code == "23503":
            assert not events
            assert reply.status_code == 500 and "retry-after" not in reply.headers
        else:
            assert reply.status_code == 503 and reply.headers.get("retry-after") == "1"
            assert reply.json() == {"detail": "Nothing was deleted. Please try again."}
            assert events == [(expected, "failure", {"status": 503})]


def _wait_for_writers(conn, jobs):
    """Wait until each other session is blocked by this transaction or has already finished."""
    from time import sleep

    deadline = monotonic() + 8
    while monotonic() < deadline:
        blocked = conn.exec_driver_sql(
            "SELECT count(DISTINCT pid) FROM pg_locks WHERE NOT granted "
            "AND pg_backend_pid() = ANY(pg_blocking_pids(pid))"
        ).scalar_one()
        if blocked + sum(job.done() for job in jobs) >= len(jobs):
            return
        sleep(0.01)
    pytest.fail("The project writers did not reach the contested rows")


def test_local_project_writers_wait_for_deletion_without_the_learner_guard(studio, monkeypatch):
    from app.core.auth import AuthUser
    from app.core.config import get_settings
    from app.db_models import UserAccount
    from app.services import local_accounts

    sessions, engine = studio
    if engine.dialect.name != "postgresql":
        pytest.skip("Requires independent row locks")
    for flag in ("learner_sync", "learner_identity", "learner_privacy", "learner_planner"):
        monkeypatch.setattr(get_settings(), flag, "off")
    monkeypatch.setattr(local_accounts, "verify_password", lambda *_: True)
    user = AuthUser(user_id="owner", email=None, role="learner", provider="local")
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: user)
    with sessions() as db:
        db.add(UserAccount(user_id=user.user_id, email="synthetic", password_hash="test"))
        db.commit()
        other = submit_once(db, "peer", [str(uuid4())], ProjectSubmissionCreate(**BODY))
    own = submit(None).json()["id"]

    # A second session has authenticated before deletion.
    def call(action):
        client = TestClient(app)
        if action == "review":
            return client.post("/projects/reviews", json={
                "submission_id": other.id, "rubric_scores": {"clarity": 5}, "feedback": "A competing review of the other submission.",
            })
        if action == "retract":
            return client.delete(f"{URL}/{own}")
        return submit(str(uuid4()) if action == "keyed" else None)

    with ThreadPoolExecutor(max_workers=4) as pool, sessions() as db:
        waiting = []

        @event.listens_for(db.connection(), "after_cursor_execute")
        def between(conn, cursor, sql, params, context, executemany):
            if sql.lower().startswith("delete from peer_reviews"):
                waiting.extend(pool.submit(call, action) for action in ("keyed", "plain", "review", "retract"))
                _wait_for_writers(conn, waiting)

        local_accounts.delete_local_account(db, user.user_id, "test")
        assert [job.result(timeout=10).status_code for job in waiting] == [401, 401, 401, 404]
    with sessions() as db:
        assert db.get(UserAccount, user.user_id) is None
        assert db.scalars(select(ProjectSubmission.id)).all() == [other.id]
        assert db.scalar(select(PeerReview)) is None


@pytest.mark.parametrize("guest,expiry_first", [(False, False), (True, False), (True, True)])
def test_replay_expiry_and_erasure_lock_the_link_before_the_parent(studio, guest, expiry_first):
    from app.db_models import TutorProviderReplayLink, TutorTurnIdempotency
    from app.services.retention import run_retention_cleanup

    sessions, engine = studio
    if engine.dialect.name != "postgresql":
        pytest.skip("Requires independent row locks")
    now = datetime.now(UTC)
    owner = "guest-expired" if guest else "account"
    with sessions() as db:
        if guest:
            saved = submit_once(db, owner, [str(uuid4())], ProjectSubmissionCreate(**BODY))
            db.get(ProjectSubmission, saved.id).created_at = now - timedelta(days=370)
        row = TutorTurnIdempotency(user_id=owner, key_sha256="a" * 64, request_sha256="b" * 64, created_at=now)
        db.add(row)
        db.flush()
        db.add(TutorProviderReplayLink(replay_id=row.id, principal_provider="guest" if guest else "local",
                                       route="/assistant/chat", expires_at=now - timedelta(hours=1)))
        db.commit()

    def run(db, expire):
        if expire:
            return run_retention_cleanup(db, now)
        counts = erase_user(db, owner)
        db.commit()
        return counts

    def compete():
        with sessions() as db:
            return run(db, not expiry_first)

    with ThreadPoolExecutor(max_workers=1) as pool, sessions() as db:
        waiting = []
        pause_at = "tutor_turn_idempotency" if expiry_first else "tutor_provider_replay_links"
        ordered = []

        @event.listens_for(db.connection(), "after_cursor_execute")
        def between(conn, cursor, sql, params, context, executemany):
            statement = " ".join(sql.lower().split())
            if statement.startswith("select tutor_provider_replay_links.replay_id from tutor_provider_replay_links "):
                ordered.append(statement.endswith("order by tutor_provider_replay_links.replay_id for update"))
            if not waiting and sql.lower().startswith("delete from " + pause_at):
                assert any(ordered)
                waiting.append(pool.submit(compete))
                _wait_for_writers(conn, waiting)

        first = run(db, expiry_first)
        assert first["tutor_turn_idempotency"] == 1
        if expiry_first:
            assert first["project_submissions"] == 1
        else:
            assert first["tutor_provider_replay_links"] == 1
        assert len(waiting) == 1
        waiting[0].result(timeout=10)
    with sessions() as db:
        assert db.scalar(select(TutorProviderReplayLink)) is None
        assert db.scalar(select(TutorTurnIdempotency)) is None
        assert db.scalar(select(ProjectSubmission)) is None


@pytest.mark.parametrize("long_hold", [False, True])
def test_paid_publication_and_expiry_take_the_link_before_the_body(studio, long_hold):
    from time import sleep
    from app.services import provider_attempts as pa
    from app.services.retention import run_retention_cleanup

    sessions, engine = studio
    if engine.dialect.name != "postgresql":
        pytest.skip("Requires independent row locks")
    now = datetime.now(UTC)
    expires = now + timedelta(minutes=1)
    token, attempt_id = uuid4().hex, str(uuid4())
    with sessions.begin() as db:
        row = pa.Replay(user_id="writer", key_sha256="a" * 64, request_sha256="b" * 64, created_at=now, claim_token=token)
        db.add_all([row, pa.Attempt(
            id=attempt_id, state="settled", generation=1, lease_until=now + pa.LEASE, accounting_day=now.date(),
            reserved_micro_usd=10, reported_micro_usd=7, slot_state="counted", settlement_state="actual",
        )])
        db.flush()
        replay_id = row.id
        db.add(pa.Link(replay_id=replay_id, principal_provider="demo", route="/assistant/chat",
                       attempt_id=attempt_id, expires_at=expires, lease_until=now + pa.LEASE))

    def expire():
        with sessions() as db:
            return run_retention_cleanup(db, expires + timedelta(seconds=1))

    with ThreadPoolExecutor(max_workers=1) as pool, sessions() as db:
        owner = pa.Submission(replay_id, token, LearnerWriter("demo", "writer"), expires, attempt_id)
        conn = db.connection()
        delay = int(conn.exec_driver_sql("SELECT setting FROM pg_settings WHERE name = 'deadlock_timeout'").scalar_one()) / 1000
        owner.publish(db, "turn", "{}", "synthetic")
        waiting = pool.submit(expire)
        _wait_for_writers(conn, [waiting])
        assert not waiting.done()
        # Cross the detector's first wake-up in one order only. Either victim loses work.
        sleep(delay * (1.3 if long_hold else 0.05))
        db.commit()
        assert waiting.result(timeout=10)["tutor_turn_idempotency"] == 1
    with sessions() as db:
        assert db.get(pa.Replay, replay_id) is None and db.get(pa.Link, replay_id) is None
        paid = db.get(pa.Attempt, attempt_id)
        assert (paid.state, paid.reported_micro_usd) == ("completed", 7)


def test_expired_claim_flushes_the_link_before_changing_the_token(studio):
    from types import SimpleNamespace
    from app.core.auth import AuthUser
    from app.schemas import AssistantChatRequest
    from app.services import provider_attempts as pa

    sessions, _ = studio
    now = datetime.now(UTC)
    settings = SimpleNamespace(tutor_provider_attempts_enabled=True, tutor_provider_attempts_cutover=None)
    user = AuthUser(user_id="writer", provider="demo", role="learner", email=None)
    args = (user, str(uuid4()), now, "/assistant/chat", AssistantChatRequest(message="synthetic"), None)
    with sessions() as db:
        first = pa.claim(db, *args, now, settings)
    flushes = []
    with sessions() as db:
        @event.listens_for(db, "after_flush")
        def track(session, context):
            flushes.append({type(row) for row in session.dirty if isinstance(row, (pa.Link, pa.Replay))})

        second = pa.claim(db, *args, now + pa.LEASE + timedelta(seconds=1), settings)
    assert second.replay_id == first.replay_id and second.token != first.token
    assert [batch for batch in flushes if batch] == [{pa.Link}, {pa.Replay}]


def test_sign_in_that_loses_the_account_during_the_insert_is_refused(studio, monkeypatch):
    from app.api.routes import auth
    from app.core.config import get_settings
    from app.db_models import UserAccount, UserSession
    from app.services import local_accounts

    sessions, engine = studio
    if engine.dialect.name != "postgresql":
        pytest.skip("Requires PostgreSQL foreign key arbitration")
    for flag in ("learner_sync", "learner_identity", "learner_privacy", "learner_planner"):
        monkeypatch.setattr(get_settings(), flag, "off")
    monkeypatch.setattr(local_accounts, "verify_password", lambda *_: True)
    address = uuid4().hex + chr(64) + "example.invalid"
    with sessions.begin() as db:
        db.add(UserAccount(user_id="owner", email=address, password_hash="test"))
    events = []
    monkeypatch.setattr(auth, "record_security_event", lambda name, result, **kw: events.append((name, result, kw.get("details"))))
    with ThreadPoolExecutor(max_workers=1) as pool, sessions() as db:
        # The account still exists for the password read. The session's FK waits for this transaction.
        db.scalar(select(UserAccount).where(UserAccount.user_id == "owner").with_for_update())
        login = pool.submit(TestClient(app, raise_server_exceptions=False).post, "/auth/login",
                            json={"email": address, "password": "synthetic"})
        _wait_for_writers(db.connection(), [login])
        assert not login.done()
        erase_user(db, "owner")
        db.commit()
        reply = login.result(timeout=10)
    assert reply.status_code == 401 and reply.json() == {"detail": "Invalid email or password."}
    assert "set-cookie" not in reply.headers
    assert events == [("auth.login", "failure", {"status": 401})]
    with sessions() as db:
        assert db.scalar(select(UserSession)) is None


def test_session_creation_does_not_mask_other_integrity_errors(studio, monkeypatch):
    from app.services import learner_record_lock
    from app.services.local_accounts import create_local_session

    monkeypatch.setattr(learner_record_lock, "phase8_writes_enabled", lambda settings: False)
    sessions, _ = studio
    for code, table in (("23505", "user_sessions"), ("23503", "another_table")):
        with sessions() as db:
            error = IntegrityError(f"INSERT INTO {table} (id) VALUES (1)", {}, _fault(code).orig)
            def fail(*args, **kwargs):
                raise error

            monkeypatch.setattr(db, "flush", fail)
            with pytest.raises(IntegrityError) as raised:
                create_local_session(db, "owner")
            assert raised.value is error


def test_stalled_account_and_retraction_are_bounded_and_retryable(studio, monkeypatch):
    from app.core.auth import AuthUser
    from app.db_models import UserAccount

    sessions, engine = studio
    if engine.dialect.name != "postgresql":
        pytest.skip("Requires independent row locks")
    user = AuthUser(user_id="owner", email=None, role="learner", provider="local")
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: user)
    with sessions() as db:
        db.add(UserAccount(user_id="owner", email="synthetic", password_hash="test"))
        db.commit()
        other = submit_once(db, "peer", [str(uuid4())], ProjectSubmissionCreate(**BODY))
    own = submit(None).json()["id"]
    with ThreadPoolExecutor(max_workers=4) as pool, sessions() as holder:
        holder.scalar(select(UserAccount).where(UserAccount.user_id == "owner").with_for_update())
        holder.scalar(select(ProjectSubmission).where(ProjectSubmission.id == own).with_for_update())
        start = monotonic()
        jobs = [
            pool.submit(submit, None), pool.submit(submit, str(uuid4())),
            pool.submit(TestClient(app).post, "/projects/reviews", json={
                "submission_id": other.id, "rubric_scores": {"clarity": 4}, "feedback": "Add a routing diagram, please.",
            }),
            pool.submit(TestClient(app).delete, f"{URL}/{own}"),
        ]
        replies = [job.result(timeout=6) for job in jobs]
        assert 1.8 <= monotonic() - start < 6
        assert [(r.status_code, r.headers.get("Retry-After")) for r in replies] == [(503, "1")] * 4
    with sessions() as db:
        assert db.scalars(select(ProjectSubmission.id).where(ProjectSubmission.user_id == "owner")).all() == [own]
        assert not db.get(ProjectSubmission, own).is_deleted
        assert db.scalar(select(PeerReview)) is None
    assert TestClient(app).delete(f"{URL}/{own}").status_code == 200


@pytest.mark.parametrize("retract", [False, True])
def test_sqlite_takes_the_writer_slot_before_the_project_read(studio, monkeypatch, retract):
    from threading import Event
    from app.core.auth import AuthUser
    from app.db_models import UserAccount

    sessions, engine = studio
    if engine.dialect.name != "sqlite":
        pytest.skip("SQLite writer slot")
    user = AuthUser(user_id="owner", email=None, role="learner", provider="local")
    monkeypatch.setitem(app.dependency_overrides, get_current_user, lambda: user)
    with sessions.begin() as db:
        db.add(UserAccount(user_id="owner", email="synthetic", password_hash="test"))
    own = submit(None).json()["id"]
    reached, statements = Event(), []
    with ThreadPoolExecutor(max_workers=1) as pool, engine.begin() as holder:
        holder.exec_driver_sql("BEGIN IMMEDIATE")

        @event.listens_for(engine, "before_cursor_execute")
        def observe(conn, cursor, sql, params, context, executemany):
            if conn is not holder:
                statements.append(sql)
                reached.set()

        if retract:
            job = pool.submit(TestClient(app).delete, f"{URL}/{own}")
        else:
            job = pool.submit(submit, None)
        assert reached.wait(4)
        assert statements == ["BEGIN IMMEDIATE"]
        assert not job.done()
        # Release the slot only after changing the row the other session will read.
        if retract:
            holder.exec_driver_sql("DELETE FROM project_submissions")
        else:
            holder.exec_driver_sql("DELETE FROM user_accounts")
    assert job.result().status_code == (404 if retract else 401)
    with sessions() as db:
        assert db.scalars(select(ProjectSubmission.id)).all() == ([] if retract else [own])
