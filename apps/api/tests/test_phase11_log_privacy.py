"""No learner identifier, digest or learner text reaches a log line (Phase 11 design E18; plan Phase 11 H, L1774-1775).

The paths that carry one: registration and account deletion (an email, an account id), a tutor thread (a thread id,
a demo user id), a search (the query text), a forced 500 on a route with an id in its path, guest revocation and a
legacy guest upgrade (a guest id, which the logs used to carry as an unsalted digest), and a semantic retrieval
failure whose exception echoes the query. Every logger is captured at the levels the API configures, uvicorn's
included, in process and in a real API process run with the image's command line.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api.routes import assistant as assistant_route, search as search_route
from app.core.client_identity import keyed_digest
from app.core.config import Settings, get_settings
from app.core.db import SessionLocal
from app.core.log_events import unregistered_fields
from app.core.structured_logging import FIELDS, JsonLineFormatter
from app.main import app
from app.services import guest_sessions, security_log
from app.services.retrieval_engine import RetrievalEngine
from app.services.store import get_course_store

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parents[1]
ORIGIN = {"origin": "http://localhost:3000"}
PASSWORD = "S3cureQuantumPath"
UVICORN_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access")


class _Capture(logging.Handler):
    """Every record a logger emits at its configured level: the formatted JSON line, the message and the fields."""

    def __init__(self) -> None:
        super().__init__(logging.NOTSET)
        self.records: list[logging.LogRecord] = []
        self.lines: list[str] = []
        self._format = JsonLineFormatter()

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)
        self.lines.append(self._format.format(record))
        self.lines.append(record.getMessage())
        self.lines.append(json.dumps(getattr(record, FIELDS, None), default=str))


@pytest.fixture
def captured():
    capture = _Capture()
    loggers = [logging.getLogger(), *(logging.getLogger(name) for name in UVICORN_LOGGERS)]
    for logger in loggers:
        logger.addHandler(capture)
    try:
        yield capture
    finally:
        for logger in loggers:
            logger.removeHandler(capture)


@pytest.fixture(autouse=True)
def fresh_caps(monkeypatch):
    monkeypatch.setattr(security_log, "_caps", security_log._Caps())


def _address() -> dict[str, str]:
    return {"x-forwarded-for": f"10.0.0.1, 198.51.100.{uuid4().hex[:8]}"}


class _FailingSemanticBackend:
    """A semantic backend whose provider error echoes the query (as a provider's 4xx body can)."""

    enabled = True
    aligned = True

    def search(self, query: str, lesson_slug: str | None = None, top_k: int = 8):
        raise RuntimeError(f"embedding provider refused the input {query!r}")


class _FailingOrchestrator:
    def read_thread(self, db, user, thread_id):
        raise RuntimeError("forced failure (test)")


def test_no_learner_identifier_reaches_any_log_line(captured, monkeypatch):
    token = uuid4().hex
    email = f"privacy-{token}@example.com"
    demo_user = f"privacy-user-{token[:12]}"
    query_text = f"qubit sentinel{token}"
    path_id = f"sentinel-path-{token}"
    guest_id = f"guest-{uuid4()}"
    legacy_id = f"guest-{uuid4()}"
    client = TestClient(app, raise_server_exceptions=False)

    # Registration and account deletion: an email and an account id.
    with TestClient(app) as browser:
        headers = {**ORIGIN, **_address()}
        registered = browser.post("/auth/register", json={"email": email, "password": PASSWORD}, headers=headers)
        assert registered.status_code == 201, registered.text
        account_id = registered.json()["user"]["user_id"]
        deleted = browser.request("DELETE", "/auth/account", headers={**headers, "x-qcai-csrf": browser.cookies.get("qcai_auth_csrf")},
                                  json={"password": PASSWORD})
        assert deleted.status_code == 200, deleted.text

    # A tutor thread: its id and the demo user's id.
    learner = {**ORIGIN, **_address(), "x-demo-user": demo_user, "x-demo-role": "learner"}
    thread = client.post("/assistant/threads", json={}, headers=learner)
    assert thread.status_code == 201, thread.text
    thread_id = thread.json()["id"]
    assert client.get(f"/assistant/threads/{thread_id}", headers=learner).status_code == 200

    # A search with learner text, and the same search when semantic retrieval fails with the query in its error.
    assert client.get("/search", params={"query": query_text}, headers=_address()).status_code == 200
    engine = RetrievalEngine(get_course_store(), Settings(semantic_retrieval_enabled=True))
    engine._semantic_backend = _FailingSemanticBackend()
    monkeypatch.setattr(search_route, "get_retrieval_engine", lambda: engine)
    fallback = client.get("/search", params={"query": query_text}, headers=_address())
    assert fallback.status_code == 200 and fallback.headers["x-retrieval-mode"] == "lexical-fallback"

    # A forced 500 on a route whose path carries an id.
    monkeypatch.setattr(assistant_route, "get_tutor_orchestrator", lambda: _FailingOrchestrator())
    failed = client.get(f"/assistant/threads/{path_id}", headers=learner)
    assert failed.status_code == 500

    # Guest revocation and a legacy guest upgrade: a guest id, and the unsalted digest the logs used to carry.
    with SessionLocal() as db:
        guest_sessions.revoke_guest(db, guest_id, "test")
    window = Settings(guest_legacy_upgrade_until=datetime.now(timezone.utc) + timedelta(days=1))
    app.dependency_overrides[get_settings] = lambda: window
    try:
        upgraded = client.post("/auth/guest-upgrade", headers=_address(),
                               json={"legacy_guest_id": legacy_id, "legacy_csrf": "3b1f2f40-7132-4778-8df5-44c1c5cf6bb0"})
    finally:
        app.dependency_overrides.pop(get_settings, None)
    assert upgraded.status_code == 200 and upgraded.json()["upgraded"] is True

    events = {getattr(record, FIELDS, {}).get("event") or getattr(record, FIELDS, {}).get("event_type") for record in captured.records}
    assert {"http.request", "http.unhandled_error", "retrieval.semantic_failed", "guest.session_revoked", "guest.legacy_upgraded",
            "auth.register", "account.delete"} <= events, events
    sentinels = {
        "email": email, "email local part": email.split("@")[0], "account id": account_id, "demo user": demo_user,
        "thread id": thread_id, "query text": token, "path id": path_id, "guest id": guest_id, "legacy guest id": legacy_id,
        "subject digest": keyed_digest(account_id, "subject"), "demo subject digest": keyed_digest(demo_user, "subject"),
        "guest credential digest": guest_sessions.guest_credential_digest(guest_id),
        "guest ref": hashlib.sha256(guest_id.encode("utf-8")).hexdigest()[:12],
        "legacy guest ref": hashlib.sha256(legacy_id.encode("utf-8")).hexdigest()[:12],
    }
    text = "\n".join(captured.lines)
    leaked = {name: value for name, value in sentinels.items() if value in text}
    assert leaked == {}, leaked
    # Every line the paths logged carries only registered fields.
    unregistered = {(record.name, record.getMessage()): unregistered_fields(getattr(record, FIELDS))
                    for record in captured.records if isinstance(getattr(record, FIELDS, None), dict) and unregistered_fields(getattr(record, FIELDS))}
    assert unregistered == {}, unregistered


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _stop(process: subprocess.Popen) -> None:
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True)
    else:
        process.terminate()
    try:
        process.wait(timeout=20)
    except subprocess.TimeoutExpired:
        process.kill()


def _image_command(port: int) -> list[str]:
    """The API image's CMD (apps/api/Dockerfile) with this test's host and port: --no-access-log included."""
    (cmd,) = [line for line in (REPO_ROOT / "apps" / "api" / "Dockerfile").read_text(encoding="utf-8").splitlines() if line.startswith("CMD ")]
    command = json.loads(cmd[len("CMD "):])
    for flag, value in (("--host", "127.0.0.1"), ("--port", str(port))):
        command[command.index(flag) + 1] = value
    return [sys.executable, "-m", *command, "--log-level", "info"]


def test_no_learner_identifier_reaches_a_real_api_process_s_output(fresh_database_url, tmp_path):
    # uvicorn's own loggers under its own logging setup, with the image's command line.
    token = uuid4().hex
    email = f"privacy-{token}@example.com"
    port = _free_port()
    env = {**os.environ, "DATABASE_URL": fresh_database_url, "ENVIRONMENT": "development", "PYTHONUNBUFFERED": "1"}
    env.pop("TEST_DATABASE_URL", None)
    output = tmp_path / "api.log"
    with output.open("w", encoding="utf-8") as stream:
        process = subprocess.Popen(_image_command(port), cwd=API_ROOT, env=env, stdout=stream, stderr=subprocess.STDOUT)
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
            headers = {**ORIGIN, "x-forwarded-for": f"198.51.100.{uuid4().hex[:8]}"}
            searched = httpx.get(f"{base}/search", params={"query": f"qubit sentinel{token}"}, headers=headers, timeout=20)
            missing = httpx.get(f"{base}/no-such-route/sentinel-{token}", headers=headers, timeout=10)
            registered = httpx.post(f"{base}/auth/register", json={"email": email, "password": PASSWORD}, headers=headers, timeout=20)
            thread = httpx.get(f"{base}/assistant/threads/sentinel-{token}", timeout=10,
                               headers={**headers, "x-demo-user": f"privacy-user-{token[:12]}", "x-demo-role": "learner"})
        finally:
            _stop(process)

    assert searched.status_code == 200 and missing.status_code == 404 and registered.status_code == 201 and thread.status_code == 404
    text = output.read_text(encoding="utf-8")
    assert token not in text and token[:12] not in text and email not in text
    entries = [json.loads(line) for line in text.splitlines() if line.startswith("{")]
    routes = [(entry["route"], entry["status"]) for entry in entries if entry.get("event") == "http.request"]
    assert ("/search", 200) in routes and ("unmatched", 404) in routes and ("/assistant/threads/{thread_id}", 404) in routes
    assert '"GET /' not in text, "the image's command line turns uvicorn's access log off"
