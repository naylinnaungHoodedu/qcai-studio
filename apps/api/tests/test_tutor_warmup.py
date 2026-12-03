"""The grounded Claude tutor's start-up preparation (app.gateway.tutor_warmup; P2-12-D-18).

No test reaches the network or Anthropic (conftest's network guard stays on, and the fresh processes record and refuse
every connection and name lookup); the key is a fake value.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
import importlib.machinery
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
import textwrap
import threading
import time
from types import SimpleNamespace

import pytest

from app import main as main_module
from app.core import log_events
from app.core.claude_tutor_settings import ClaudeTutorSettings
from app.core.structured_logging import FIELDS
from app.gateway import claude_tutor, tutor_warmup

API_ROOT = Path(__file__).resolve().parents[1]
FAKE_KEY = "fake-test-key-0123456789abcdef"
OPEN = SimpleNamespace(model_egress_providers=["anthropic"], model_gateway_kill_switch="none", model_gateway_disabled_adapters=[])
STORE = object()


class Secrets:
    def __init__(self, key: str | None = FAKE_KEY) -> None:
        self.key = key

    def get(self, ref: str) -> str | None:
        assert ref == claude_tutor.SECRET_REF
        return self.key


@pytest.fixture
def steps(monkeypatch):
    """The three preparation steps replaced by recorders."""
    done: list = []
    monkeypatch.setattr(tutor_warmup, "_import_sdk", lambda: done.append("import"))
    monkeypatch.setattr(tutor_warmup, "_build_client", lambda key: done.append("client"))
    monkeypatch.setattr(tutor_warmup, "_build_index", lambda store: done.append(("index", store)))
    return done


def _lines(caplog, event: str = "claude_tutor.warmup") -> list[dict]:
    found = [getattr(record, FIELDS, None) or {} for record in caplog.records]
    return [fields for fields in found if fields.get("event") == event]


def _open_at() -> ClaudeTutorSettings:
    # Never past its expiry, whatever day the suite runs.
    return ClaudeTutorSettings(mode="grounded", expires_at=claude_tutor._utc_now() + timedelta(days=1))


def _start(**overrides):
    return tutor_warmup.start(overrides.pop("settings", OPEN), overrides.pop("claude", None) or _open_at(),
                              secrets=overrides.pop("secrets", None) or Secrets())


def test_the_grounded_tutor_is_prepared_and_one_line_holds_durations_only(steps, caplog):
    with caplog.at_level(logging.INFO, logger="qcai.gateway"):
        warmup = _start()
        tutor_warmup.finish(warmup, STORE)
    assert steps == ["import", "client", ("index", STORE)]
    (line,) = _lines(caplog)
    assert set(line) == {"event", "latency_ms", "import_ms", "client_ms", "index_ms"}
    assert all(isinstance(value, int) and value >= 0 for name, value in line.items() if name != "event")
    assert set(line) - {"event"} <= log_events.EVENTS[tutor_warmup.EVENT]
    assert FAKE_KEY not in caplog.text
    assert not warmup.is_alive()


@pytest.mark.parametrize("overrides", [
    {"claude": ClaudeTutorSettings(mode="off")},
    {"claude": ClaudeTutorSettings(mode="grounded", expires_at=claude_tutor._utc_now() - timedelta(days=1))},
    {"settings": SimpleNamespace(**{**vars(OPEN), "model_gateway_kill_switch": "all"})},
    {"settings": SimpleNamespace(**{**vars(OPEN), "model_gateway_disabled_adapters": ["claude-tutor"]})},
    {"settings": SimpleNamespace(**{**vars(OPEN), "model_egress_providers": []})},
    {"secrets": Secrets(None)},
], ids=["off", "expired", "kill_switch", "disabled", "egress", "no_key"])
def test_a_closed_gate_prepares_nothing_and_logs_nothing(steps, caplog, overrides):
    with caplog.at_level(logging.INFO, logger="qcai.gateway"):
        warmup = _start(**overrides)
        tutor_warmup.finish(warmup, STORE)
    assert warmup is None and steps == [] and _lines(caplog) == []
    assert not any(thread.name == "claude-tutor-warmup" for thread in threading.enumerate())


@pytest.mark.parametrize("step", ["_import_sdk", "_build_client", "_build_index"])
def test_a_failed_step_is_logged_by_class_and_never_raises(steps, monkeypatch, caplog, step):
    def fail(*_args):
        raise RuntimeError(f"refused {FAKE_KEY}")

    monkeypatch.setattr(tutor_warmup, step, fail)
    with caplog.at_level(logging.INFO, logger="qcai.gateway"):
        tutor_warmup.finish(_start(), STORE)
    (line,) = _lines(caplog)
    assert line["error"] == "RuntimeError" and FAKE_KEY not in caplog.text
    assert steps == {"_import_sdk": [], "_build_client": ["import"], "_build_index": ["import", "client"]}[step]


def test_a_failure_to_start_or_finish_never_raises(steps, monkeypatch):
    class Unstartable:
        def start(self):
            raise RuntimeError("no new thread")

    monkeypatch.setattr(tutor_warmup, "_Warmup", lambda key: Unstartable())
    assert _start() is None

    def broken(*_args, **_kwargs):
        raise ValueError("broken gate")

    monkeypatch.setattr(claude_tutor, "closed_reason", broken)
    assert _start() is None
    tutor_warmup.finish(SimpleNamespace(), STORE)  # no join, no event: swallowed


def test_start_up_waits_at_most_the_bound_and_the_work_goes_on(steps, monkeypatch, caplog):
    release = threading.Event()
    monkeypatch.setattr(tutor_warmup, "_import_sdk", lambda: release.wait(30))
    with caplog.at_level(logging.INFO, logger="qcai.gateway"):
        warmup = _start()
        began = time.monotonic()
        tutor_warmup.finish(warmup, STORE, bound=0.2)
        assert time.monotonic() - began < 5
        assert warmup.daemon and warmup.is_alive() and steps == []
        release.set()
        warmup.join(10)
    assert steps == ["client", ("index", STORE)] and len(_lines(caplog)) == 1


def test_a_start_up_that_never_builds_the_store_leaves_no_index(steps, monkeypatch):
    monkeypatch.setattr(tutor_warmup, "_STORE_WAIT_SECONDS", 0.05)
    warmup = _start()
    warmup.join(10)
    assert not warmup.is_alive() and steps == ["import", "client"]


def _milliseconds(source: str, name: str) -> int:
    text = (API_ROOT.parents[1] / "apps" / "frontend" / "src" / source).read_text(encoding="utf-8")
    found = re.findall(rf"^(?:export )?const {name} = (\d+);", text, re.MULTILINE)
    assert len(found) == 1, f"{source} no longer holds one {name}"
    return int(found[0])


def test_the_bound_is_at_most_half_of_every_wait_a_cold_start_page_has():
    """F1: the web proxy's default wait and one /ready attempt cover the whole cold start, of which this is one part."""
    waits = [_milliseconds("app/api/backend/[...path]/route.ts", "DEFAULT_UPSTREAM_TIMEOUT_MS"),
             _milliseconds("app/ready/route.ts", "API_READY_TIMEOUT_MS")]
    assert 0 < tutor_warmup.STARTUP_WAIT_SECONDS * 1000 <= min(waits) / 2
    assert tutor_warmup.STARTUP_WAIT_SECONDS < claude_tutor.STREAM_DEADLINE_SECONDS


def test_the_bound_counts_from_the_start_of_the_preparation(steps, monkeypatch):
    """F3: time the rest of start-up takes, or waits behind the preparation's imports, is not added to the wait."""
    release = threading.Event()
    monkeypatch.setattr(tutor_warmup, "_import_sdk", lambda: release.wait(30))
    waits: list[float] = []
    try:
        warmup = _start()
        real_join = warmup.join
        monkeypatch.setattr(warmup, "join", lambda timeout=None: waits.append(timeout))
        time.sleep(0.3)
        tutor_warmup.finish(warmup, STORE, bound=10)
        tutor_warmup.finish(warmup, STORE, bound=0.1)
    finally:
        release.set()
        real_join(10)
    assert 0 < waits[0] <= 9.75 and waits[1] == 0.0


def test_the_prepared_client_and_index_are_the_ones_a_turn_uses():
    from app.services import tutor_passages
    from app.services.store import get_retrieval_engine

    claude_tutor.reset_client_cache()
    try:
        # get_retrieval_engine's store may be a test's own; a turn reads the engine's.
        store = get_retrieval_engine().store
        tutor_passages._indexes.pop(store, None)
        tutor_warmup.finish(_start(), store, bound=60)
        prepared, index = claude_tutor._client_cache[FAKE_KEY], tutor_passages._indexes[store]
        assert claude_tutor.default_client(FAKE_KEY) is prepared and prepared.max_retries == 0
        assert tutor_passages.lesson_index(get_retrieval_engine().store) is index
    finally:
        claude_tutor.reset_client_cache()


def test_the_lifespan_starts_before_the_database_and_finishes_before_serving(monkeypatch):
    order: list = []
    handle = object()
    for name in ("require_guest_token_secret", "_warn_retired_provider_settings", "_record_configuration_overrides",
                 "_warn_semantic_inactive"):
        monkeypatch.setattr(main_module, name, lambda *_a: None)
    monkeypatch.setattr(main_module, "_initialize_database", lambda: order.append("database"))
    monkeypatch.setattr(main_module, "get_course_store", lambda: STORE)
    monkeypatch.setattr(main_module, "_build_fields", lambda: {})
    monkeypatch.setattr(main_module.tutor_warmup, "start", lambda settings: order.append("start") or handle)
    monkeypatch.setattr(main_module.tutor_warmup, "finish",
                        lambda warmup, store: order.append(("finish", warmup is handle, store is STORE)))

    async def run():
        async with main_module.lifespan(main_module.app):
            order.append("serving")

    asyncio.run(run())
    assert order == ["start", "database", ("finish", True, True), "serving"]


FRESH = textwrap.dedent('''
    import asyncio, json, os, socket, sys, threading
    attempts = []

    def refuse(*args, **kwargs):
        attempts.append(repr(args)[:80])
        raise OSError("no network in this test")

    real_connect = socket.socket.connect

    def connect(self, address):
        if isinstance(address, tuple) and address and address[0] in ("127.0.0.1", "::1"):
            return real_connect(self, address)  # the event loop's own socket pair on Windows
        return refuse(address)

    socket.socket.connect = connect
    socket.getaddrinfo = refuse
    if os.environ.get("BREAK_SDK"):
        sys.modules["anthropic"] = None  # import anthropic then raises ImportError
    from app import main
    from app.gateway import claude_tutor
    out = {"before": bool(sys.modules.get("anthropic"))}

    async def serve():
        async with main.lifespan(main.app):
            from app.services import tutor_passages
            # Start-up's wait is bounded, and a slow machine's import outlasts it: let the preparation end first.
            for thread in threading.enumerate():
                if thread.name == "claude-tutor-warmup":
                    thread.join(120)
            out["modules"] = [name for name in ("anthropic", "httpx2") if sys.modules.get(name)]
            out["clients"] = len(claude_tutor._client_cache)
            out["indexes"] = len(tutor_passages._indexes)
            import httpx
            transport = httpx.ASGITransport(app=main.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
                for path in ("/health", "/ready"):
                    reply = await client.get(path)
                    out[path] = [reply.status_code, sorted(reply.json())]

    asyncio.run(serve())
    out["attempts"] = attempts
    print("RESULT " + json.dumps(out))
''')


def _fresh(tmp_path: Path, **env: str) -> tuple[dict, str]:
    base = {name: value for name, value in os.environ.items()
            if not name.startswith(("TUTOR_CLAUDE_", "MODEL_", "ANTHROPIC_")) and name != "TEST_DATABASE_URL"}
    base.update({"PYTHONPATH": str(API_ROOT), "PYTHONDONTWRITEBYTECODE": "1", "DATABASE_URL": "sqlite:///:memory:",
                 "ENVIRONMENT": "development", **env})
    result = subprocess.run([sys.executable, "-c", FRESH], cwd=tmp_path, env=base, capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stderr[-2000:]
    line = next(row for row in result.stdout.splitlines() if row.startswith("RESULT "))
    return json.loads(line[len("RESULT "):]), result.stdout + result.stderr


ON = {"TUTOR_CLAUDE_MODE": "grounded", "MODEL_EGRESS_PROVIDERS": '["anthropic"]', "ANTHROPIC_API_KEY": FAKE_KEY,
      "TUTOR_CLAUDE_EXPIRES_AT": "2099-01-01T00:00:00Z"}


def test_a_fresh_process_is_unchanged_off_prepared_grounded_and_healthy_when_the_preparation_fails(tmp_path):
    off, off_output = _fresh(tmp_path, ANTHROPIC_API_KEY=FAKE_KEY)
    assert (off["modules"], off["clients"], off["indexes"], off["attempts"]) == ([], 0, 0, [])
    assert tutor_warmup.EVENT not in off_output

    on, on_output = _fresh(tmp_path, **ON)
    assert on["before"] is False
    assert (on["modules"], on["clients"], on["indexes"], on["attempts"]) == (["anthropic", "httpx2"], 1, 1, [])
    assert on_output.count(tutor_warmup.EVENT) == 1 and FAKE_KEY not in on_output

    failed, failed_output = _fresh(tmp_path, BREAK_SDK="1", **ON)
    assert failed["clients"] == 0 and failed["attempts"] == [] and "anthropic" not in failed["modules"]
    assert failed_output.count(tutor_warmup.EVENT) == 1 and FAKE_KEY not in failed_output
    # Nothing /health or /ready reports comes from the preparation; /health only adds its existing grounded field.
    assert on["/health"] == failed["/health"] and on["/ready"] == failed["/ready"] == off["/ready"]
    assert set(on["/health"][1]) - set(off["/health"][1]) == {"claude_tutor"} and on["/health"][0] == off["/health"][0] == 200


def test_the_call_line_tells_where_the_time_before_the_call_went(caplog):
    assert {"before_gates_ms", "budget_ms", "sdk_ms"} <= log_events.EVENTS["claude_tutor.call"]

    class Budget:
        def reserve_charge(self, cost):
            return "day"

        def release(self, *_args):
            return None

    class Turns:
        def available(self, *_args):
            time.sleep(0.05)
            return True

        take = available

    def factory(_key):
        raise RuntimeError("stop before the call")

    passage = claude_tutor.EvidencePassage("S1", "span", "Course", "Lesson", "Routing depth adds SWAP layers.")
    with caplog.at_level(logging.INFO, logger="qcai.gateway"):
        assert claude_tutor.answer("Why does routing depth matter?", [passage], principal="p", settings=OPEN, claude=_open_at(),
                                   secrets=Secrets(), client_factory=factory, budget=Budget(), turns=Turns(),
                                   started=time.monotonic() - 2) is None
    (line,) = _lines(caplog, "claude_tutor.call")
    assert 2000 <= line["before_gates_ms"] < 10_000 and 80 <= line["budget_ms"] < 10_000 and line["sdk_ms"] >= 0


class _Counters:
    """A budget and a principal's turns that record what was reserved and given back."""

    def __init__(self) -> None:
        self.reserved: list[int] = []
        self.released: list[int] = []

    def reserve_charge(self, cost):
        self.reserved.append(cost)
        return "day"

    def release(self, cost, _charge):
        self.released.append(cost)

    def available(self, *_args):
        return True

    take = available


PASSAGE = claude_tutor.EvidencePassage("S1", "span", "Course", "Lesson", "Routing depth adds SWAP layers.")


class _SlowSdk:
    """An import hook under which `import anthropic` takes a while, as behind a preparation still importing it."""

    def __init__(self, seconds: float) -> None:
        self.seconds = seconds

    def find_spec(self, name, *_args):
        if name == "anthropic":
            time.sleep(self.seconds)
            return importlib.machinery.ModuleSpec("anthropic", self)
        return None

    def create_module(self, _spec):
        return self.module

    def exec_module(self, _module):
        return None


def test_a_turn_whose_deadline_passes_in_the_sdk_import_sends_nothing_and_pays_nothing(monkeypatch, caplog):
    """F2: the deadline is read again after the import: no worker starts and the reservation is given back."""
    import anthropic

    hook = _SlowSdk(0.6)
    hook.module = anthropic
    spec = anthropic.__spec__
    built: list = []
    counters = _Counters()
    monkeypatch.delitem(sys.modules, "anthropic")
    monkeypatch.setattr(sys, "meta_path", [hook, *sys.meta_path])
    monkeypatch.setattr(claude_tutor, "quiet_sdk_loggers", lambda: None)
    try:
        with caplog.at_level(logging.INFO, logger="qcai.gateway"):
            assert claude_tutor.answer(
                "Why does routing depth matter?", [PASSAGE], principal="p", settings=OPEN, claude=_open_at(),
                secrets=Secrets(), client_factory=built.append, budget=counters, turns=counters,
                started=time.monotonic() - claude_tutor.STREAM_DEADLINE_SECONDS + 0.4) is None
    finally:
        anthropic.__spec__ = spec
    (line,) = _lines(caplog, "claude_tutor.call")
    assert built == []
    assert len(counters.reserved) == 1 and counters.released == counters.reserved
    assert (line["decision"], line["reason"]) == ("none", "deadline") and "error" not in line
    assert line["sdk_ms"] >= 400 and set(line) - {"event"} <= log_events.EVENTS["claude_tutor.call"]


def test_a_worker_past_the_deadline_when_its_client_is_ready_never_opens_the_stream():
    """F2: cancelled is read between the client and the request, not only inside the opened stream."""
    cancelled = threading.Event()
    opened: list = []
    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(stream=lambda **_kwargs: opened.append(1))))

    def slow_factory(_key):
        cancelled.set()  # the waiting turn gave up while the client was being built
        return client

    holder: dict = {}
    claude_tutor._stream_final(slow_factory, FAKE_KEY, {}, cancelled, holder)
    assert opened == [] and isinstance(holder["error"], claude_tutor._DeadlinePassed) and "message" not in holder


def test_the_operator_text_says_what_the_bound_costs_a_cold_start():
    text = (API_ROOT.parents[1] / "infra" / "cloudrun" / "deployment.md").read_text(encoding="utf-8")
    paragraph = next(row for row in text.splitlines() if row.startswith("**Start-up preparation"))
    assert f"{tutor_warmup.STARTUP_WAIT_SECONDS:g} s" in paragraph and "10 s" not in paragraph
    for part in ("504", "8 s", "6.5 s", "import lock", "counted from the thread's start", "**Measured cost:**"):
        assert part in paragraph, part
