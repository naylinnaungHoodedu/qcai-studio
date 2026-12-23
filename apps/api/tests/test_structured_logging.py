"""Application logs reach the platform as JSON lines; the Phase 1 SLIs are built from them (plan Phase 1, item I)."""

from collections.abc import Iterator
from contextlib import contextmanager
import io
import json
import logging
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select

import app.main as main_module
from app.api.routes import assistant as assistant_route
from app.core.config import DEVELOPMENT_GUEST_TOKEN_SECRET
from app.core import db as db_module, structured_logging
from app.core.db import DeadConnectionCloseFilter, SessionLocal, filter_dead_connection_closes, pool_logger_name
from app.core.guest_tokens import GUEST_TOKEN_COOKIE
from app.core.log_events import unregistered_fields
from app.core.log_redaction import install_log_redaction
from app.core.structured_logging import FIELDS, JsonLineFormatter, JsonLineHandler, configure_logging
from app.db_models import SecurityEvent
from app.main import app
from app.services import local_accounts, security_log
from app.services.security_log import keyed_digest, record_security_event

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parents[1]
SECRET = "structured-logging-test-secret-0123456789"
ORIGIN = {"origin": "http://localhost:3000"}


@pytest.fixture(autouse=True)
def fresh_caps(monkeypatch):
    monkeypatch.setattr(security_log, "_caps", security_log._Caps())


@contextmanager
def _formatted(name: str) -> Iterator[tuple[logging.Logger, io.StringIO]]:
    buffer = io.StringIO()
    handler = logging.StreamHandler(buffer)
    handler.setFormatter(JsonLineFormatter())
    logger = logging.getLogger(name)
    saved = (logger.level, logger.propagate)
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    try:
        yield logger, buffer
    finally:
        logger.removeHandler(handler)
        logger.setLevel(saved[0])
        logger.propagate = saved[1]


def _entries(buffer: io.StringIO) -> list[dict]:
    return [json.loads(line) for line in buffer.getvalue().splitlines()]


# --- The line format ---


def test_each_record_is_one_json_line_with_severity_and_fields():
    with _formatted("qcai.test.format") as (logger, buffer):
        logger.debug("debug")
        logger.info("info %s", "argument", extra={FIELDS: {"event": "startup", "count": 3, "severity": "DEBUG"}})
        logger.warning("warning")
        logger.error("error")
        logger.critical("critical")

    entries = _entries(buffer)
    assert [entry["severity"] for entry in entries] == ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
    info = entries[1]
    assert (info["message"], info["logger"], info["event"], info["count"]) == ("info argument", "qcai.test.format", "startup", 3)
    assert info["time"].endswith("Z") and "T" in info["time"]
    assert all(entry["severity"] != "DEBUG" for entry in entries[1:]), "a field must not override the record's severity"


def test_a_traceback_stays_inside_one_entry():
    with _formatted("qcai.test.traceback") as (logger, buffer):
        try:
            raise RuntimeError("database went away")
        except RuntimeError:
            logger.exception("Unhandled server error", extra={FIELDS: {"route": "/auth/me"}})

    assert buffer.getvalue().count("\n") == 1
    (entry,) = _entries(buffer)
    assert entry["severity"] == "ERROR" and entry["route"] == "/auth/me"
    assert entry["message"].startswith("Unhandled server error\nTraceback") and entry["message"].endswith("\nRuntimeError")
    assert "database went away" not in buffer.getvalue()  # the class and the frames, never the text (DI-153)


def test_secrets_are_masked_in_the_message_the_fields_and_the_traceback():
    install_log_redaction([SECRET])
    with _formatted("qcai.test.redaction") as (logger, buffer):
        try:
            raise ValueError(f"provider said no to {SECRET}")
        except ValueError:
            logger.exception(
                "call with %s failed", SECRET, extra={FIELDS: {"url": "https://example.test/v1?key=AIzaFakeKey123", "secret": SECRET}}
            )

    output = buffer.getvalue()
    assert SECRET not in output and "AIzaFakeKey123" not in output
    # Masked in the message and in both fields; the traceback has no exception text to mask (DI-153).
    assert output.count("[REDACTED]") == 3 and "provider said no" not in output and "ValueError" in output


class _StrictHandler(logging.StreamHandler):
    """A formatting failure raises here, instead of becoming a "--- Logging error ---" block on stderr."""

    def handleError(self, record):
        raise


def test_uvicorn_access_lines_format_and_are_masked():
    from uvicorn.logging import AccessFormatter

    install_log_redaction([SECRET])
    buffer = io.StringIO()
    handler = _StrictHandler(buffer)
    handler.setFormatter(AccessFormatter('%(client_addr)s - "%(request_line)s" %(status_code)s', use_colors=False))
    logger = logging.getLogger("uvicorn.access")
    saved = (logger.level, logger.propagate, list(logger.handlers))
    logger.handlers = [handler]
    logger.setLevel(logging.INFO)
    logger.propagate = False
    try:
        # The call uvicorn makes for each response (uvicorn/protocols/http/*_impl.py).
        logger.info('%s - "%s %s HTTP/%s" %d', "203.0.113.7:5902", "GET", "/health?token=leaked-access-token", "1.1", 200)
        logger.info('%s - "%s %s HTTP/%s" %d', "203.0.113.7:5902", "GET", f"/content/course?key={SECRET}", "1.1", 404)
    finally:
        logger.handlers = saved[2]
        logger.setLevel(saved[0])
        logger.propagate = saved[1]

    lines = buffer.getvalue().splitlines()
    assert len(lines) == 2
    assert lines[0].startswith('203.0.113.7:5902 - "GET /health?token=[REDACTED] HTTP/1.1" 200')
    assert lines[1].startswith('203.0.113.7:5902 - "GET /content/course?key=[REDACTED] HTTP/1.1" 404')
    assert "leaked-access-token" not in buffer.getvalue() and SECRET not in buffer.getvalue()


# --- The configuration ---


def test_logging_is_configured_once_on_the_root_with_application_loggers_at_info():
    buffer = io.StringIO()
    try:
        configure_logging(buffer)
        configure_logging(buffer)
        root = logging.getLogger()
        assert sum(1 for handler in root.handlers if isinstance(handler, JsonLineHandler)) == 1

        logging.getLogger("qcai.test.levels").info("application info")
        logging.getLogger("app.services.test_levels").info("module info")
        logging.getLogger("httpx").info("HTTP Request: GET https://example.test")
        logging.getLogger("httpx").warning("library warning")
    finally:
        configure_logging()

    messages = [entry["message"] for entry in _entries(buffer)]
    assert messages == ["application info", "module info", "library warning"]


def test_the_api_configures_it_at_import():
    assert any(isinstance(handler, JsonLineHandler) for handler in logging.getLogger().handlers)
    assert logging.getLogger("qcai.api").getEffectiveLevel() == logging.INFO


# --- What the SLIs and alerts are built from ---


def _security_records(caplog) -> list[logging.LogRecord]:
    return [record for record in caplog.records if record.name == "qcai.security" and hasattr(record, FIELDS)]


def test_each_recorded_security_event_is_mirrored_without_digests(caplog):
    subject = f"acct-{uuid4().hex}"
    with caplog.at_level(logging.INFO, logger="qcai.security"):
        record_security_event("auth.login", "success", actor_role="learner", subject=subject)
        record_security_event("auth.login", "failure", details={"status": 401})

    success, failure = (getattr(record, FIELDS) for record in _security_records(caplog))
    with SessionLocal() as db:
        stored = db.get(SecurityEvent, success["seq"])
    assert (success["event_type"], success["outcome"], success["actor_role"], success["hash"]) == ("auth.login", "success", "learner", stored.hash)
    assert (failure["outcome"], failure["details"]) == ("failure", {"status": 401})
    assert [record.levelname for record in _security_records(caplog)] == ["INFO", "WARNING"]
    mirrored = json.dumps([success, failure])
    assert subject not in mirrored and keyed_digest(subject, "subject") not in mirrored and "digest" not in mirrored


def test_events_dropped_by_the_cap_are_not_mirrored(caplog, monkeypatch):
    # The per-type cap also bounds the log volume an anonymous client can cause.
    monkeypatch.setattr(security_log, "CAPPED_EVENTS_PER_MINUTE", 1)
    monkeypatch.setattr(security_log, "_caps", security_log._Caps())
    with caplog.at_level(logging.INFO, logger="qcai.security"):
        for _ in range(3):
            record_security_event("request.forbidden", "denied", details={"reason": "test"})

    assert len(_security_records(caplog)) == 1


def test_an_unrecorded_event_is_still_counted_in_the_logs(caplog, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(security_log, "append_security_event", broken)
    with caplog.at_level(logging.INFO, logger="qcai.security"):
        record_security_event("auth.login", "failure")

    (record,) = _security_records(caplog)
    assert record.levelname == "ERROR"
    assert getattr(record, FIELDS) == {"event_type": "auth.login", "outcome": "failure", "recorded": False}


def test_a_configuration_override_is_logged_for_the_alert(caplog, monkeypatch):
    monkeypatch.setattr(main_module, "IS_PRODUCTION", True)
    monkeypatch.setattr(main_module.settings, "enable_demo_auth", True)
    with caplog.at_level(logging.INFO, logger="qcai.security"):
        main_module._record_configuration_overrides()

    (record,) = _security_records(caplog)
    fields = getattr(record, FIELDS)
    assert (record.levelname, fields["event_type"], fields["details"]["demo_auth_enabled"]) == ("WARNING", "config.override", True)


def test_account_deletion_reports_how_long_the_erasure_took(caplog):
    email = f"erasure-time-{uuid4().hex[:8]}@example.com"
    password = "S3cureQuantumPath"
    # A distinct client address keeps this test's requests apart from the per-address rate limits.
    headers = {**ORIGIN, "x-forwarded-for": f"10.0.0.1, 198.51.100.{uuid4().hex[:8]}"}
    with TestClient(app) as browser, caplog.at_level(logging.INFO, logger="qcai.security"):
        assert browser.post("/auth/register", json={"email": email, "password": password}, headers=headers).status_code == 201
        deleted = browser.request(
            "DELETE",
            "/auth/account",
            headers={**headers, "x-qcai-csrf": browser.cookies.get("qcai_auth_csrf")},
            json={"password": password},
        )

    assert deleted.status_code == 200
    (fields,) = [getattr(record, FIELDS) for record in _security_records(caplog) if getattr(record, FIELDS)["event_type"] == "account.delete"]
    assert isinstance(fields["details"]["duration_ms"], int) and fields["details"]["duration_ms"] >= 0
    assert fields["details"]["rows"] >= 1, "at least the account row"
    with SessionLocal() as db:
        stored = db.scalars(select(SecurityEvent).where(SecurityEvent.seq == fields["seq"])).one()
    assert stored.details == fields["details"]


def test_erasure_time_covers_the_erase_and_its_commit_but_not_the_password_check(monkeypatch):
    # A fake clock: the password check takes 5 s, the erase 7 ms and its commit 3 ms, so the SLI reads 10.
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "learner_privacy", "off")
    clock = {"now": 100.0}

    def taking(seconds: float, call):
        def timed(*args, **kwargs):
            clock["now"] += seconds
            return call(*args, **kwargs)

        return timed

    password = "S3cureQuantumPath"
    with SessionLocal() as db:
        account = local_accounts.register_local_account(db, f"erasure-clock-{uuid4().hex[:8]}@example.com", password)
        monkeypatch.setattr(local_accounts, "time", SimpleNamespace(monotonic=lambda: clock["now"]))
        monkeypatch.setattr(local_accounts, "verify_password", taking(5.0, local_accounts.verify_password))
        monkeypatch.setattr(local_accounts, "erase_user", taking(0.007, local_accounts.erase_user))
        monkeypatch.setattr(db, "commit", taking(0.003, db.commit))
        erasure = local_accounts.delete_local_account(db, account.user_id, password)

    assert erasure.duration_ms == 10
    assert erasure.rows["user_accounts"] == 1


def test_startup_logs_what_the_instance_started_with(caplog):
    with caplog.at_level(logging.INFO, logger="qcai.api"), TestClient(app):
        pass

    (fields,) = [getattr(record, FIELDS) for record in caplog.records if record.name == "qcai.api" and hasattr(record, FIELDS)]
    assert fields == {"event": "startup", "environment": main_module.settings.environment, **main_module._build_fields()}
    assert set(fields) >= {"governance_enforced", "corpus_version", "commit"}


# --- Phase 11 (design E18): versions on every line, one request line, a bounded request id, DI-21, no access log ---


def _expected_versions() -> dict:
    from app.core.config_package import get_config_package
    from app.core.corpus_governance import get_corpus_registry
    from app.services.ledger import SCHEMA_REVISION

    package = get_config_package(main_module.settings)
    return {
        "commit": main_module.settings.git_sha,
        "cloud_run_revision": "qcai-api-00042-abc",
        "schema_revision": SCHEMA_REVISION,
        "config_package_version": package.package_version,
        "config_package_sha256": package.sha256,
        "corpus_version": get_corpus_registry(main_module.settings).corpus_version,
    }


def test_every_json_line_carries_versions(monkeypatch):
    # Start-up sets the versions (main._check_corpus_before_any_table); every line after it carries them, whatever its
    # logger. cloud_run_revision is K_REVISION (an operations field); schema_revision is the Alembic revision (plan 13.5).
    from app.services.ledger import SCHEMA_REVISION

    monkeypatch.setattr(structured_logging, "_versions", None)
    monkeypatch.setattr(main_module.settings, "k_revision", "qcai-api-00042-abc")
    buffer = io.StringIO()
    try:
        configure_logging(buffer)
        # Before start-up: the commit and the Cloud Run revision, the rest null (workers and jobs set the versions when they
        # import app.workers.common: test_worker_and_job_lines_carry_every_version).
        logging.getLogger("qcai.test.before").warning("before start-up")
        with TestClient(app) as client:
            assert client.get("/health").status_code == 200
            ready = client.get("/ready").json()
            # A field cannot replace the versions object.
            logging.getLogger("qcai.test.after").warning("an application line", extra={FIELDS: {"versions": "forged"}})
            logging.getLogger("sqlalchemy.engine").warning("a library line")
    finally:
        configure_logging()

    expected = _expected_versions()
    before, *after = _entries(buffer)
    assert before["message"] == "before start-up"
    assert before["versions"] == {key: None for key in expected} | {"commit": expected["commit"], "cloud_run_revision": "qcai-api-00042-abc"}
    assert {entry.get("event") for entry in after} >= {"startup", "http.request"} and len(after) >= 5
    assert all(entry["versions"] == expected for entry in after), [entry["versions"] for entry in after]
    assert expected["schema_revision"] == SCHEMA_REVISION and expected["cloud_run_revision"] != SCHEMA_REVISION
    # The startup line's own fields are unchanged (test_startup_logs_what_the_instance_started_with); /ready and the
    # startup line name the Cloud Run revision `revision` (design E15).
    (startup,) = [entry for entry in after if entry.get("event") == "startup"]
    assert "versions" not in main_module._build_fields() and startup["revision"] == ready["revision"] == "qcai-api-00042-abc"


def test_worker_and_job_lines_carry_every_version(fresh_database_url):
    # A worker or job process never runs the API's start-up; app.workers.common, which every worker and job imports, sets
    # the same versions object. Run as the job runs (python -m), in its own process, so no in-process start-up has set
    # them first: the response-ledger job's usage refusal logs one line before any database work.
    env = {**os.environ, "DATABASE_URL": fresh_database_url, "K_REVISION": "qcai-api-00042-abc", "PYTHONUNBUFFERED": "1"}
    env.pop("TEST_DATABASE_URL", None)
    result = subprocess.run([sys.executable, "-m", "app.workers.response_ledger", "--coverage-horizon-s", "-1"], cwd=API_ROOT,
                            env=env, capture_output=True, text=True, encoding="utf-8", timeout=120)

    assert result.returncode == 2, result.stderr[-2000:]
    entries = [json.loads(line) for line in result.stderr.splitlines() if line.startswith("{")]
    (refusal,) = [entry for entry in entries if entry.get("job") == "response_ledger"]
    assert refusal["status"] == "usage" and refusal["error"] == "ValueError"
    expected = _expected_versions()
    assert all(value is not None for value in expected.values()), expected
    assert refusal["versions"] == expected and all(entry["versions"] == expected for entry in entries), entries
    assert not [entry for entry in entries if entry.get("event") == "worker.log_versions_incomplete"], entries


def test_a_worker_whose_package_does_not_load_still_carries_the_other_versions(fresh_database_url, tmp_path):
    # A worker never failed closed on the configuration package and still does not: only the fields that need the
    # package (its two, and the corpus version, which the manifest reads through it) are null, one registered warning
    # per part; the commit, the Cloud Run revision and the Alembic revision stay.
    env = {**os.environ, "DATABASE_URL": fresh_database_url, "K_REVISION": "qcai-api-00042-abc", "PYTHONUNBUFFERED": "1",
           "CONFIG_PACKAGE_PATH": str(tmp_path / "missing-package.json")}
    env.pop("TEST_DATABASE_URL", None)
    result = subprocess.run([sys.executable, "-m", "app.workers.response_ledger", "--coverage-horizon-s", "-1"], cwd=API_ROOT,
                            env=env, capture_output=True, text=True, encoding="utf-8", timeout=120)

    assert result.returncode == 2, result.stderr[-2000:]
    entries = [json.loads(line) for line in result.stderr.splitlines() if line.startswith("{")]
    warnings = [entry for entry in entries if entry.get("event") == "worker.log_versions_incomplete"]
    fields = [{key: value for key, value in entry.items() if key not in ("logger", "message", "severity", "time", "versions")}
              for entry in warnings]
    assert [entry["severity"] for entry in warnings] == ["WARNING", "WARNING"]
    assert fields == [{"event": "worker.log_versions_incomplete", "part": part, "error": "ConfigPackageError"} for part in ("config_package", "corpus")]
    assert all(unregistered_fields(entry) == [] for entry in fields)
    (refusal,) = [entry for entry in entries if entry.get("job") == "response_ledger"]
    expected = _expected_versions() | {"config_package_version": None, "config_package_sha256": None, "corpus_version": None}
    assert refusal["versions"] == expected and expected["schema_revision"] is not None and expected["commit"] is not None


def _http_lines(caplog) -> list[dict]:
    return [getattr(record, FIELDS) for record in caplog.records if getattr(record, FIELDS, {}).get("event") == "http.request"]


class _FailingOrchestrator:
    def read_thread(self, db, user, thread_id):
        raise RuntimeError("forced failure (test)")


def test_one_http_request_line_per_request_with_the_route_template(caplog, monkeypatch):
    sentinel = f"sentinel{uuid4().hex}"
    buffer = io.StringIO()
    client = TestClient(app)
    # A route that raises: its one request line has the status the unhandled-error handler returns, 500, which the
    # 5xx SLI and its alerts count (infra/cloudrun/observability.md).
    raising = TestClient(app, raise_server_exceptions=False)
    learner = {**ORIGIN, "x-demo-user": f"logging-user-{uuid4().hex[:12]}", "x-demo-role": "learner"}
    monkeypatch.setattr(assistant_route, "get_tutor_orchestrator", lambda: _FailingOrchestrator())
    try:
        configure_logging(buffer)
        with caplog.at_level(logging.INFO):
            searched = client.get("/search", params={"query": f"qubit {sentinel}"}, headers={"x-request-id": f"req-{sentinel[:20]}"})
            missing = client.get(f"/no-such-route/{sentinel}?token={sentinel}")
            failed = raising.get(f"/assistant/threads/{sentinel}", headers=learner)
    finally:
        configure_logging()

    assert searched.status_code == 200 and missing.status_code == 404 and failed.status_code == 500
    lines = _http_lines(caplog)
    assert [(line["method"], line["route"], line["status"]) for line in lines] == [
        ("GET", "/search", 200), ("GET", "unmatched", 404), ("GET", "/assistant/threads/{thread_id}", 500)]
    assert all(set(line) == {"event", "method", "route", "status", "latency_ms"} and unregistered_fields(line) == [] for line in lines)
    assert all(isinstance(line["latency_ms"], float) and line["latency_ms"] >= 0 for line in lines)
    # No raw path, query string or request id reaches any line, in the records or in the JSON output. The test client's
    # own request line (its httpx logger, in this process only) is not the API's.
    api_records = [record for record in caplog.records if not record.name.startswith("httpx")]
    api_lines = [line for line in buffer.getvalue().splitlines() if not json.loads(line)["logger"].startswith("httpx")]
    assert len(api_records) >= 3 and len(api_lines) >= 3
    captured = "\n".join(api_lines) + json.dumps([[record.getMessage(), getattr(record, FIELDS, {})] for record in api_records], default=str)
    assert sentinel not in captured and sentinel[:20] not in captured


def test_a_10kb_request_id_is_replaced():
    client = TestClient(app)
    oversized = client.get("/health", headers={"x-request-id": "a" * 10240})
    unsafe = client.get("/health", headers={"x-request-id": "learner/path?x=1"})
    too_long = client.get("/health", headers={"x-request-id": "c" * 65})
    kept = client.get("/health", headers={"x-request-id": "req-0123-ABCdef"})
    longest = client.get("/health", headers={"x-request-id": "b" * 64})

    for response in (oversized, unsafe, too_long):
        replaced = response.headers["x-request-id"]
        assert len(replaced) == 32 and int(replaced, 16) >= 0, replaced
    assert kept.headers["x-request-id"] == "req-0123-ABCdef" and longest.headers["x-request-id"] == "b" * 64


def _pool_engine(tmp_path):
    # A real QueuePool: the session's PostgreSQL database when TEST_DATABASE_URL names one, else a SQLite file.
    url = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{(tmp_path / 'pool.db').as_posix()}"
    engine = create_engine(url, pool_size=1, max_overflow=0)
    filter_dead_connection_closes(engine)
    return engine


def _invalidate_with_a_close_failure(engine, monkeypatch, failure) -> None:
    connection = engine.connect()
    raw = connection.connection.dbapi_connection
    if failure is None:
        # The real thing on pg8000 (the production driver): the socket is gone, so the close writes to a dead socket.
        raw._usock.shutdown(socket.SHUT_RDWR)
    else:
        real = engine.dialect.do_terminate

        def terminate(dbapi_connection):
            real(dbapi_connection)
            raise failure

        monkeypatch.setattr(engine.dialect, "do_terminate", terminate)
    # What the pool does after a pre-ping finds the socket dead: invalidate, which hard-closes the connection.
    connection.invalidate()
    connection.close()


def _dead_socket_failure() -> BaseException:
    # pg8000's own error on a dead socket (core._write and _flush): InterfaceError "network error" from the OSError.
    import pg8000.dbapi

    try:
        try:
            raise BrokenPipeError(32, "Broken pipe")
        except BrokenPipeError as cause:
            raise pg8000.dbapi.InterfaceError("network error") from cause
    except pg8000.dbapi.InterfaceError as error:
        return error


def test_dead_socket_close_logs_no_error_and_one_warning(caplog, monkeypatch, tmp_path):
    # DI-21: the pool's ERROR on closing a dead connection becomes one db.pool.dead_connection_closed WARNING. On the
    # pg8000 leg the socket really dies; on SQLite and psycopg the driver's close raises pg8000's dead-socket error.
    engine = _pool_engine(tmp_path)
    try:
        assert pool_logger_name(engine) == "sqlalchemy.pool.impl.QueuePool"
        with caplog.at_level(logging.WARNING):
            _invalidate_with_a_close_failure(engine, monkeypatch, None if engine.dialect.driver == "pg8000" else _dead_socket_failure())
    finally:
        engine.dispose()

    assert not [record for record in caplog.records if record.levelno >= logging.ERROR], caplog.text
    (warning,) = [getattr(record, FIELDS) for record in caplog.records if getattr(record, FIELDS, {}).get("event") == "db.pool.dead_connection_closed"]
    assert warning["error"] == "InterfaceError" and warning["cause"].endswith("Error") and unregistered_fields(warning) == []
    # The application's own engine has the filter on its pool's logger (core/db.py installs it for every engine).
    assert any(isinstance(item, DeadConnectionCloseFilter) for item in logging.getLogger(pool_logger_name(db_module.engine)).filters)


def test_a_close_failure_that_is_not_a_dead_socket_keeps_its_error(caplog, monkeypatch, tmp_path):
    engine = _pool_engine(tmp_path)
    try:
        with caplog.at_level(logging.WARNING):
            _invalidate_with_a_close_failure(engine, monkeypatch, ValueError("a close failure with no socket error"))
    finally:
        engine.dispose()

    (error,) = [record for record in caplog.records if record.levelno >= logging.ERROR]
    assert error.name == "sqlalchemy.pool.impl.QueuePool" and error.getMessage().startswith("Exception terminating connection")
    assert not [record for record in caplog.records if getattr(record, FIELDS, {}).get("event") == "db.pool.dead_connection_closed"]


def test_api_cmd_disables_the_access_log():
    # uvicorn's access line carries the raw path and query string; the image's CMD turns it off, and uvicorn's own command
    # line (0.40.0, requirements.txt) accepts the flag, parsed here; the image build in CI runs the same Dockerfile.
    from uvicorn.main import main as uvicorn_command

    lines = (REPO_ROOT / "apps" / "api" / "Dockerfile").read_text(encoding="utf-8").splitlines()
    (cmd,) = [line for line in lines if line.startswith("CMD ")]
    command = json.loads(cmd[len("CMD "):])
    assert command[:2] == ["uvicorn", "app.main:app"] and "--no-access-log" in command
    context = uvicorn_command.make_context("uvicorn", command[1:])
    assert context.params["access_log"] is False and context.params["app"] == "app.main:app" and context.params["port"] == 8000


# --- A real API process: the lines reach its output stream under uvicorn's own logging setup ---


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _stop(process: subprocess.Popen) -> None:
    if sys.platform == "win32":
        # A virtualenv's python.exe starts a child interpreter, so stop the whole tree.
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True)
    else:
        process.terminate()
    try:
        process.wait(timeout=20)
    except subprocess.TimeoutExpired:
        process.kill()


def test_a_real_api_process_writes_json_lines_for_startup_and_security_events(fresh_database_url, tmp_path):
    port = _free_port()
    env = {**os.environ, "DATABASE_URL": fresh_database_url, "ENVIRONMENT": "development", "PYTHONUNBUFFERED": "1"}
    env.pop("TEST_DATABASE_URL", None)
    output = tmp_path / "api.log"
    with output.open("w", encoding="utf-8") as stream:
        process = subprocess.Popen(
            # At info with uvicorn's access logger on, as a local run has it (the image's CMD turns it off since Phase 11:
            # test_api_cmd_disables_the_access_log), so an access line still runs through the redacting record factory.
            [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port), "--log-level", "info"],
            cwd=API_ROOT,
            env=env,
            stdout=stream,
            stderr=subprocess.STDOUT,
        )
        base = f"http://127.0.0.1:{port}"
        try:
            deadline = time.monotonic() + 90
            while True:
                try:
                    if httpx.get(f"{base}/health", timeout=2).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                if process.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("The API process did not start.")
                time.sleep(0.3)
            forged = httpx.get(f"{base}/auth/me", cookies={GUEST_TOKEN_COOKIE: "g1.guest-00000000.1.not-a-mac"}, timeout=10)
            probed = httpx.get(f"{base}/health?token=leaked-access-token", timeout=10)
        finally:
            _stop(process)

    assert forged.status_code == 401 and probed.status_code == 200
    text = output.read_text(encoding="utf-8")
    assert "Logging error" not in text, "every access line must format"
    assert '"GET /health?token=[REDACTED] HTTP/1.1" 200' in text and "leaked-access-token" not in text
    entries = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines() if line.startswith("{")]
    # Phase 11 (design E18): the API's own request line names the route template only, and every line has versions.
    requests = [entry for entry in entries if entry.get("event") == "http.request"]
    assert ("/health", 200) in [(entry["route"], entry["status"]) for entry in requests]
    assert all("token" not in json.dumps(entry) for entry in requests) and all("versions" in entry for entry in entries)
    startup = [entry for entry in entries if entry.get("event") == "startup"]
    rejected = [entry for entry in entries if entry.get("event_type") == "auth.credential_rejected"]
    assert len(startup) == 1 and startup[0]["severity"] == "INFO" and "governance_enforced" in startup[0]
    assert len(rejected) == 1 and rejected[0]["severity"] == "WARNING" and rejected[0]["details"]["reason"] == "invalid"
    assert DEVELOPMENT_GUEST_TOKEN_SECRET not in output.read_text(encoding="utf-8")
