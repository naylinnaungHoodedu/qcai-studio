"""GET /startup, the route for Cloud Run's startup probe, and the CPU time of the preparation's import (LIVE-02).

By Google's documentation an instance has CPU while it starts, and its startup probe says when that ends, so the route
answers 503 while the Claude tutor's preparation (app.gateway.tutor_warmup) runs. No test reaches the network: the
preparation's steps are replaced.
"""

from __future__ import annotations

from datetime import timedelta
import logging
from pathlib import Path
import re
import threading
import time
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from app import main as main_module
from app.core.claude_tutor_settings import ClaudeTutorSettings
from app.core.structured_logging import FIELDS
from app.gateway import claude_tutor, tutor_warmup

REPO_ROOT = Path(__file__).resolve().parents[3]
DEPLOYMENT = REPO_ROOT / "infra" / "cloudrun" / "deployment.md"
OPEN = SimpleNamespace(model_egress_providers=["anthropic"], model_gateway_kill_switch="none", model_gateway_disabled_adapters=[])
STARTING, STARTED = (503, {"status": "starting"}), (200, {"status": "started"})


def _start(mode: str = "grounded"):
    claude = ClaudeTutorSettings(mode=mode, expires_at=claude_tutor._utc_now() + timedelta(days=1))
    return tutor_warmup.start(OPEN, claude, secrets=SimpleNamespace(get=lambda _ref: "fake-test-key-0123456789abcdef"))


@pytest.fixture
def release(monkeypatch):
    """A preparation whose import runs until the event is set; its other steps do nothing."""
    event = threading.Event()
    monkeypatch.setattr(tutor_warmup, "_current", None)
    monkeypatch.setattr(tutor_warmup, "_import_sdk", lambda: event.wait(30))
    monkeypatch.setattr(tutor_warmup, "_build_client", lambda _key: None)
    monkeypatch.setattr(tutor_warmup, "_build_index", lambda _store: None)
    yield event
    event.set()


def _probe() -> tuple[int, dict]:
    response = TestClient(main_module.app).get("/startup")
    return response.status_code, response.json()


def _end(warmup, release) -> None:
    tutor_warmup.finish(warmup, object(), bound=0)
    release.set()
    warmup.join(10)
    assert not warmup.is_alive()


def test_the_probe_is_held_until_the_preparation_ends(release):
    warmup = _start()
    assert _probe() == STARTING and _probe() == STARTING
    _end(warmup, release)
    assert _probe() == STARTED


@pytest.mark.parametrize("step", ["_import_sdk", "_build_client", "_build_index"])
def test_a_failed_preparation_lets_the_probe_pass(release, monkeypatch, step):
    """A failure must cost one instance its prepared tutor, never the instance."""
    def fail(*_args):
        assert release.wait(30)
        raise RuntimeError("refused")

    monkeypatch.setattr(tutor_warmup, step, fail)
    warmup = _start()
    assert _probe() == STARTING
    _end(warmup, release)
    assert _probe() == STARTED


def test_the_probe_passes_at_the_bound_while_the_work_goes_on(release, monkeypatch):
    warmup = _start()
    assert tutor_warmup.holds_probe(bound=60) is True and tutor_warmup.holds_probe(bound=0) is False
    monkeypatch.setattr(warmup, "_began", time.monotonic() - tutor_warmup.PROBE_HOLD_SECONDS + 5)
    assert _probe() == STARTING
    monkeypatch.setattr(warmup, "_began", time.monotonic() - tutor_warmup.PROBE_HOLD_SECONDS)
    assert _probe() == STARTED and warmup.is_alive()
    _end(warmup, release)


def test_with_the_tutor_off_the_probe_passes_at_once_and_starts_nothing(release):
    """A process that never prepares, and one whose newer start-up found the tutor switched off."""
    assert _probe() == STARTED
    warmup = _start()
    assert _probe() == STARTING
    assert _start(mode="off") is None and _probe() == STARTED
    _end(warmup, release)
    before = set(threading.enumerate())
    assert _probe() == STARTED
    assert not [thread for thread in set(threading.enumerate()) - before if thread.name == warmup.name]


def test_only_the_probes_not_yet_answer_has_no_request_line(release, monkeypatch, caplog):
    """The availability objective and the release guard count every http.request line with a status of 500 or more, so
    another route's 503 keeps its line, also while the preparation runs."""
    def no_database():
        raise RuntimeError("the database is unavailable")

    monkeypatch.setattr(main_module, "SessionLocal", no_database)
    warmup = _start()
    with caplog.at_level(logging.INFO, logger="qcai.http"):
        assert _probe() == STARTING
        assert TestClient(main_module.app).get("/ready").status_code == 503
        _end(warmup, release)
        assert _probe() == STARTED
    lines = [getattr(record, FIELDS, None) or {} for record in caplog.records]
    requests = [(line["route"], line["status"]) for line in lines if line.get("event") == "http.request"]
    assert requests == [("/ready", 503), ("/startup", 200)]


def test_every_text_that_promises_one_line_per_response_names_the_exception():
    for path in ("apps/api/Dockerfile", "docs/architecture/phase11-implementation-spec.md", "infra/cloudrun/observability.md"):
        promises = re.findall(r"(?i)\bone .{0,20}line per response[^.]*", (REPO_ROOT / path).read_text(encoding="utf-8"))
        assert promises and all("startup probe's 503" in promise for promise in promises), path


def test_the_import_line_tells_waiting_from_computing(release, monkeypatch, caplog):
    def compute():
        until = time.thread_time() + 0.3
        while time.thread_time() < until:
            pass

    for step, enough in ((lambda: time.sleep(0.5), lambda cpu: cpu < 250), (compute, lambda cpu: cpu >= 250)):
        caplog.clear()
        monkeypatch.setattr(tutor_warmup, "_import_sdk", step)
        with caplog.at_level(logging.INFO, logger="qcai.gateway"):
            tutor_warmup.finish(_start(), object(), bound=30)
        lines = [getattr(record, FIELDS, None) or {} for record in caplog.records]
        (line,) = [fields for fields in lines if fields.get("event") == tutor_warmup.EVENT]
        assert line["import_ms"] >= 250 and enough(line["import_cpu_ms"]), line


def _probe_section(text: str) -> str:
    return text.split("\n**The startup probe (LIVE-02).**", 1)[1].split("\n**One instance is always running", 1)[0]


def test_the_documented_probe_calls_this_route_and_outlasts_the_hold():
    """Cloud Run stops a container whose startup probe has not passed within periodSeconds x failureThreshold."""
    text = DEPLOYMENT.read_text(encoding="utf-8")
    (http,) = set(re.findall(r"--startup-probe=(httpGet\.[^\s`]+)", text))
    values = dict(part.split("=") for part in http.split(","))
    assert values["httpGet.path"] == main_module.STARTUP_PROBE_PATH and values["httpGet.port"] == "8000"
    window = int(values["periodSeconds"]) * int(values["failureThreshold"])
    assert window == 240 and tutor_warmup.PROBE_HOLD_SECONDS <= window / 2
    assert int(values["timeoutSeconds"]) <= int(values["periodSeconds"])
    section = _probe_section(text)
    assert f"{tutor_warmup.PROBE_HOLD_SECONDS:g} s (`PROBE_HOLD_SECONDS`)" in section
    # An image from before this route answers the probe 404 and never starts, so the way back is written beside the way in.
    assert "answers it 404" in section and "--startup-probe=tcpSocket.port=8000," in section


@pytest.mark.parametrize("needed", [
    # The cause is a reading of Google's documentation until a tagged revision has shown it.
    "inferred from Google's documentation",
    # One page of that documentation asks for a billing mode this service does not have.
    "instance-based billing",
    # A request waits for a starting instance only so long, and the release tools for /health only so long.
    "3.5 times the average start-up time", "`/health` and `/ready` 20 s",
])
def test_the_probe_section_names_the_limits_an_operator_meets(needed):
    assert needed in _probe_section(DEPLOYMENT.read_text(encoding="utf-8"))


@pytest.mark.parametrize(("start", "end"), [("\n## Rollback\n", "\n## "), ("\n**Rollback by digest (plan G, 13.6).**", "\n\n")])
def test_both_rollback_sections_name_the_step_the_printed_plan_lacks(start, end):
    """Under the new probe an image from before GET /startup never starts, and rollback_by_digest.py prints no step for it."""
    section = DEPLOYMENT.read_text(encoding="utf-8").split(start, 1)[1].split(end, 1)[0]
    for needed in ("startup probe is `GET /startup`", "first set the TCP probe again", "by revision name"):
        assert needed in section, needed
