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
    assert set(line) == {"event", "status", "latency_ms", "import_ms", "import_cpu_ms", "client_ms", "index_ms"}
    assert line["status"] == "ready"
    assert all(isinstance(value, int) and value >= 0 for name, value in line.items() if name not in ("event", "status"))
    assert set(line) - {"event"} <= log_events.EVENTS[tutor_warmup.EVENT]
    assert FAKE_KEY not in caplog.text
    assert not warmup.is_alive()


@pytest.mark.parametrize("overrides", [
    {"claude": ClaudeTutorSettings(mode="off")},
    {"claude": ClaudeTutorSettings(mode="grounded", expires_at=claude_tutor._utc_now() - timedelta(days=1))},
    {"settings": SimpleNamespace(**{**vars(OPEN), "model_gateway_kill_switch": "all"})},
    {"settings": SimpleNamespace(**{**vars(OPEN), "retrieval_kill_switch": "abstain_only"})},
    {"settings": SimpleNamespace(**{**vars(OPEN), "model_gateway_disabled_adapters": ["claude-tutor"]})},
    {"settings": SimpleNamespace(**{**vars(OPEN), "model_egress_providers": []})},
    {"secrets": Secrets(None)},
], ids=["off", "expired", "kill_switch", "retrieval_kill_switch", "disabled", "egress", "no_key"])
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
    assert line["status"] == "failed" and line["error"] == "RuntimeError" and FAKE_KEY not in caplog.text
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
    assert on["/health"] == failed["/health"] and on["/ready"] == failed["/ready"]
    assert on["/ready"][0] == off["/ready"][0] == 200
    assert "claude_tutor_identity" not in off["/ready"][1]
    assert on["/ready"][1] == sorted([*off["/ready"][1], "claude_tutor_identity"])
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
        self.given_back: list[str] = []

    def reserve_charge(self, cost):
        self.reserved.append(cost)
        return "day"

    def release(self, cost, _charge):
        self.released.append(cost)

    def available(self, *_args):
        return True

    take = available

    def give_back(self, principal, _now, _token=None):
        self.given_back.append(principal)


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
    """F2: the turn's give-up is read between the client and the request, not only inside the opened stream, and the one
    dispatch settles which of the two came first."""
    opened: list = []
    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(stream=lambda **_kwargs: opened.append(1))))
    dispatch = claude_tutor._Dispatch()

    def slow_factory(_key):
        assert dispatch.cancel() is False  # the waiting turn gave up while the client was being built: nothing is open
        return client

    holder: dict = {}
    claude_tutor._stream_final(slow_factory, FAKE_KEY, {}, dispatch, holder)
    assert opened == [] and isinstance(holder["error"], claude_tutor._DeadlinePassed) and "message" not in holder
    assert dispatch.open() is False and dispatch.cancel() is False  # a given-up dispatch never opens later

    first = claude_tutor._Dispatch()
    assert first.open() is True and first.cancel() is True and first.cancelled.is_set()  # the request came first


def _b1_answer(factory, counters, **kwargs):
    return claude_tutor.answer(
        "Why does routing depth matter?", [PASSAGE], principal="p", settings=OPEN, claude=_open_at(), secrets=Secrets(),
        client_factory=factory, budget=counters, turns=counters, **kwargs)


def test_a_turn_whose_deadline_passes_in_the_client_build_gives_its_reservation_back(monkeypatch, caplog):
    """B-1: the stream is proved unopened, now and later, so the whole reservation goes back exactly once."""
    import anthropic  # noqa: F401 - imported here so that only the client build takes time

    monkeypatch.setattr(claude_tutor, "STREAM_DEADLINE_SECONDS", 0.5)
    building, finish = threading.Event(), threading.Event()
    opened: list = []
    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(stream=lambda **_kwargs: opened.append(1))))

    def slow_factory(_key):
        building.set()
        assert finish.wait(30)
        return client

    counters = _Counters()
    try:
        with caplog.at_level(logging.INFO, logger="qcai.gateway"):
            assert _b1_answer(slow_factory, counters) is None
        assert building.is_set()
        workers = [thread for thread in threading.enumerate() if thread.name == "claude-tutor-call"]
    finally:
        finish.set()
    for worker in workers:
        worker.join(10)
    assert opened == []
    assert len(counters.reserved) == 1 and counters.released == counters.reserved
    (line,) = _lines(caplog, "claude_tutor.call")
    assert (line["decision"], line["reason"]) == ("none", "deadline") and "error" not in line
    assert line["latency_ms"] >= 0 and set(line) - {"event"} <= log_events.EVENTS["claude_tutor.call"]


def test_a_failed_client_build_gives_its_reservation_back_and_a_failed_open_keeps_it(caplog):
    """B-1: the same proof for a factory that raises; once the stream is opened nothing is proved, so it is kept."""
    counters = _Counters()

    def broken(_key):
        raise RuntimeError("no client")

    with caplog.at_level(logging.INFO, logger="qcai.gateway"):
        assert _b1_answer(broken, counters) is None
    assert len(counters.reserved) == 1 and counters.released == counters.reserved
    (line,) = _lines(caplog, "claude_tutor.call")
    assert (line["decision"], line["reason"], line["error"]) == ("none", "error", "unexpected")

    kept = _Counters()

    def fails(**_kwargs):
        raise RuntimeError("after the dispatch")

    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(stream=fails)))
    assert _b1_answer(lambda _key: client, kept) is None
    assert len(kept.reserved) == 1 and kept.released == []


def test_a_turn_whose_deadline_passes_after_the_stream_opened_keeps_its_reservation(monkeypatch):
    """B-1: an open request may be billed, also when it is still connecting at the deadline."""
    import anthropic  # noqa: F401

    monkeypatch.setattr(claude_tutor, "STREAM_DEADLINE_SECONDS", 0.5)
    connecting, finish = threading.Event(), threading.Event()

    def stream(**_kwargs):
        connecting.set()
        finish.wait(30)
        raise RuntimeError("late")

    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(stream=stream)))
    counters = _Counters()
    try:
        assert _b1_answer(lambda _key: client, counters) is None
    finally:
        finish.set()
    assert connecting.is_set() and len(counters.reserved) == 1 and counters.released == []


def test_the_operator_text_says_what_the_bound_costs_a_cold_start():
    text = (API_ROOT.parents[1] / "infra" / "cloudrun" / "deployment.md").read_text(encoding="utf-8")
    paragraph = next(row for row in text.splitlines() if row.startswith("**Start-up preparation"))
    assert f"{tutor_warmup.STARTUP_WAIT_SECONDS:g} s" in paragraph and "10 s" not in paragraph
    for part in ("504", "8 s", "6.5 s", "import lock", "counted from the thread's start", "**Measured cost:**"):
        assert part in paragraph, part


def test_the_operator_text_states_the_measured_first_turn_wait_and_the_smoke_checks_it():
    """W-1: the Cloud Run measurements replace the inference and are qualified by their sample and threshold. The staged
    release submits a public smoke request right after the API reaches 100% and checks what it can observe; the order of
    the steps reserves no instance for it, so a learner may reach a cold instance first."""
    text = (API_ROOT.parents[1] / "infra" / "cloudrun" / "deployment.md").read_text(encoding="utf-8")
    paragraph = next(row for row in text.splitlines() if row.startswith("**Start-up preparation"))
    assert "**Inferred, not proven:**" not in paragraph
    for part in ("**Measured on Cloud Run (W-1, 2026-12-02 to 2026-12-04).**", "`run.googleapis.com/startup-cpu-boost`",
                 "`import_ms` 56,769 to 332,877", "4 of the 78 `claude_tutor.call` lines", "`sdk_ms` 4,772 to 26,857",
                 f"inside the {claude_tutor.STREAM_DEADLINE_SECONDS:g} s deadline",
                 "In that sample", "no learner turn waited more than 1 s",
                 "cannot establish the order of future requests or the absence of shorter learner waits",
                 "a learner may reach a cold instance first", "a cloud write and a standing cost, the owner's",
                 "A longer bound is not the fix"):
        assert part in paragraph, part
    for claim in ("sends that first turn itself", "because the always-on instance"):
        assert claim not in paragraph, claim
    staged = text.split("### Staged release with the tutor on (P2-12-D-29)", 1)[1].split("**Stop.**", 1)[0]
    (step,) = [row for row in staged.splitlines() if row.startswith("5. **API to 100%**")]
    for part in ("immediately after promotion submit one public smoke request through the public frontend path",
                 "`/api/backend/assistant/chat`",
                 f"verify the serving revision, its cited response and the {claude_tutor.STREAM_DEADLINE_SECONDS:g} s deadline",
                 "record any delay or failure", "A learner may reach a cold instance first",
                 "reserves no instance for the smoke", "The checks of step 4 and **Stop** stay in force",
                 "then the record (section 3)"):
        assert part in step, part
    assert "so that turn is the release's, not a learner's" not in step


# --- together with the rebuilt selector and the earlier question (P2-12-D-23, P2-12-D-27) -------------------------------

EARLIER = "What is a barren plateau? My address is learner-27@example.invalid"


def test_a_follow_up_whose_deadline_passes_in_the_import_gives_back_the_earlier_questions_part_too(monkeypatch, caplog):
    """The deadline re-check with a P2-12-D-27 request: what was reserved for both questions is given back, nothing is
    sent, and no line holds either text."""
    import anthropic

    hook = _SlowSdk(0.6)
    hook.module = anthropic
    spec = anthropic.__spec__
    built: list = []
    counters = _Counters()
    request = claude_tutor.build_request("Why?", [PASSAGE], _open_at(), EARLIER)
    assert "Previous question: What is a barren plateau?" in json.dumps(request) and "example.invalid" not in json.dumps(request)
    alone = claude_tutor.reservation_micro_usd(claude_tutor.build_request("Why?", [PASSAGE], _open_at()))
    with monkeypatch.context() as patched:
        patched.delitem(sys.modules, "anthropic")
        patched.setattr(sys, "meta_path", [hook, *sys.meta_path])
        patched.setattr(claude_tutor, "quiet_sdk_loggers", lambda: None)
        try:
            with caplog.at_level(logging.INFO, logger="qcai.gateway"):
                assert claude_tutor.answer(
                    "Why?", [PASSAGE], principal="p", settings=OPEN, claude=_open_at(), secrets=Secrets(),
                    client_factory=built.append, budget=counters, turns=counters, earlier=EARLIER,
                    started=time.monotonic() - claude_tutor.STREAM_DEADLINE_SECONDS + 0.4) is None
        finally:
            anthropic.__spec__ = spec
    (line,) = _lines(caplog, "claude_tutor.call")
    assert built == [] and (line["decision"], line["reason"]) == ("none", "deadline")
    assert counters.reserved == counters.released == [claude_tutor.reservation_micro_usd(request)] and counters.reserved[0] > alone
    assert set(line) - {"event"} <= log_events.EVENTS["claude_tutor.call"]
    logged = caplog.text + json.dumps([getattr(record, FIELDS, {}) for record in caplog.records], default=str)
    assert "barren plateau" not in logged and "example.invalid" not in logged and FAKE_KEY not in logged


def test_a_follow_up_within_its_time_after_a_slow_import_is_sent_once_with_the_earlier_question(monkeypatch):
    import anthropic
    import test_claude_tutor as tutor_tests

    hook = _SlowSdk(0.3)
    hook.module = anthropic
    spec = anthropic.__spec__
    counters = _Counters()
    client = tutor_tests.FakeAnthropicClient(tutor_tests.final_message(tutor_tests.answer_payload("S1")))
    with monkeypatch.context() as patched:
        patched.delitem(sys.modules, "anthropic")
        patched.setattr(sys, "meta_path", [hook, *sys.meta_path])
        patched.setattr(claude_tutor, "quiet_sdk_loggers", lambda: None)
        try:
            outcome = claude_tutor.answer(
                "Why?", [PASSAGE], principal="p", settings=OPEN, claude=_open_at(), secrets=Secrets(),
                client_factory=client.factory, budget=counters, turns=counters, earlier=EARLIER, started=time.monotonic())
        finally:
            anthropic.__spec__ = spec
    assert outcome is not None and outcome.decision == "answer" and len(client.calls) == 1
    sent = client.calls[0]["messages"][0]["content"][1]["text"]
    assert sent.endswith("Previous question: What is a barren plateau? My address is [email removed]\nFollow-up question: Why?")
    assert counters.reserved == [claude_tutor.reservation_micro_usd(client.calls[0])]


def test_the_prepared_index_is_the_rebuilt_selectors_and_turns_never_build_it_again(monkeypatch):
    """The preparation builds the P2-12-D-23 index of the store start-up hands over; the turns after it, follow-ups with
    the earlier question included, read that one."""
    import test_claude_tutor as tutor_tests
    from app.services import tutor_passages

    store = tutor_tests._service().retrieval_engine.store  # the one tutor_tests._earlier's turns read
    tutor_passages._indexes.pop(store, None)
    built: list = []
    real = tutor_passages.LessonPassageIndex
    monkeypatch.setattr(tutor_passages, "LessonPassageIndex", lambda given: built.append(given) or real(given))
    try:
        tutor_warmup.finish(_start(), store, bound=60)
        assert built == [store]
        index = tutor_passages._indexes[store]
        assert index.lessons and index.earlier_question("Does noise make it worse?", None, [tutor_tests.TOPIC]) == tutor_tests.TOPIC
        assert tutor_tests._earlier([tutor_tests.TOPIC], "Does noise make it worse?") == tutor_tests.TOPIC
        assert built == [store] and tutor_passages._indexes[store] is index
    finally:
        claude_tutor.reset_client_cache()


def test_a_turn_during_the_preparation_shares_its_index_and_a_rebuilt_store_gets_its_own(monkeypatch):
    """One cache, one build per store: a turn that arrives while the preparation is building the index waits for it."""
    from app.services import tutor_passages

    class Store:
        pass

    entered, release = threading.Event(), threading.Event()
    built: list = []

    def build(store):
        built.append(store)
        if len(built) == 1:
            entered.set()
            assert release.wait(30)
        return object()

    monkeypatch.setattr(tutor_warmup, "_import_sdk", lambda: None)
    monkeypatch.setattr(tutor_warmup, "_build_client", lambda key: None)
    monkeypatch.setattr(tutor_passages, "LessonPassageIndex", build)
    store, rebuilt, seen = Store(), Store(), []
    warmup = _start()
    tutor_warmup.finish(warmup, store, bound=0.0)
    turn = threading.Thread(target=lambda: seen.append(tutor_passages.lesson_index(store)), daemon=True)
    try:
        assert entered.wait(10)
        turn.start()
        turn.join(0.2)
        assert turn.is_alive() and built == [store]
    finally:
        release.set()
    warmup.join(10)
    turn.join(10)
    assert built == [store] and seen == [tutor_passages.lesson_index(store)]
    assert tutor_passages.lesson_index(rebuilt) is not seen[0] and built == [store, rebuilt]


def test_the_start_up_store_is_the_one_a_turns_engine_reads():
    """main.lifespan hands over get_course_store(); the engine of a turn is built from the same cached store, so the index
    prepared at start-up is found under the same key (a fresh process: another test may hold its own engine here)."""
    code = ("from app.services import store as s\n"
            "print('SAME', s.get_course_store() is s.get_retrieval_engine().store is s.get_teaching_assistant().retrieval_engine.store)")
    env = {name: value for name, value in os.environ.items() if not name.startswith(("TUTOR_CLAUDE_", "MODEL_", "ANTHROPIC_"))}
    env.update({"PYTHONPATH": str(API_ROOT), "DATABASE_URL": "sqlite:///:memory:", "ENVIRONMENT": "development"})
    result = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=300)
    assert result.returncode == 0 and "SAME True" in result.stdout, result.stderr[-2000:]


def test_the_operator_text_states_the_always_on_instance_the_combined_settings_and_the_staged_release():
    """P2-12-D-25 and P2-12-D-29, with the numbers the code and the settings hold."""
    text = (API_ROOT.parents[1] / "infra" / "cloudrun" / "deployment.md").read_text(encoding="utf-8")
    section = text.split("\n## Claude Teaching Assistant", 1)[1].split("\n## ", 1)[0]
    rows = {name: next(row for row in section.splitlines() if row.startswith(f"**{name}"))
            for name in ("One instance is always running", "Combined settings of the tutor release")}
    assert "P2-12-D-25" in rows["One instance is always running"] and "`--min=1`" in rows["One instance is always running"]
    assert "`--min=0`" in rows["One instance is always running"] and "one minimum instance (cloud writes" not in section
    claude = ClaudeTutorSettings()
    combined = rows["Combined settings of the tutor release"]
    for part in (f"USD {claude.daily_usd_cap:g} per UTC day", f"{claude.principal_daily_turns} turns per learner",
                 f"{claude.expires_at:%Y-%m-%d}", f"{claude_tutor.STREAM_DEADLINE_SECONDS:g} s",
                 f"{tutor_warmup.STARTUP_WAIT_SECONDS:g} s", f"{claude_tutor.MAX_PASSAGES} lessons",
                 f"{claude_tutor.MAX_PASSAGE_CHARS} characters", f"{claude_tutor.MAX_EARLIER_QUESTION_CHARS} characters"):
        assert part in combined, part
    staged = section.split("### Staged release with the tutor on (P2-12-D-29)", 1)[1]
    order = [staged.index(step) for step in ("mixed-version ledger check", "No traffic", "API to 10%", "Go on only if", "API to 100%",
                                             "Stop")]
    assert order == sorted(order)
    for part in ("at least 30 minutes", "Frontend to 100%", "v9", "v10", "claude_tutor.warmup", "TUTOR_CLAUDE_MODE=off",
                 "verify_ledger.py"):
        assert part in staged, part
    # DOC-1, DOC-2: the privacy text in service describes what the serving API revision sends, also after a stop.
    stop = next(row for row in staged.splitlines() if row.startswith("**Stop."))
    for part in ("then return the frontend to its recorded previous revision", "does not describe the previous revision's length rule",
                 "may stay only while the tutor is off"):
        assert part in stop, part
    assert stop.index("return API traffic") < stop.index("then return the frontend")
    for wrong in ("covers both", "so nothing else is needed", "; During"):
        assert wrong not in staged, wrong
    rollback = next(row for row in section.splitlines() if row.startswith("**Rollback."))
    assert "P2-12-D-29" in rollback and "needs nothing else" not in rollback


# --- Codex review of 7e6226f (2026-12-03) -------------------------------------------------------------------------------


def _answer_with(factory, counters, *, settings=OPEN, claude=None):
    return claude_tutor.answer(
        "Why does routing depth matter?", [PASSAGE], principal="p", settings=settings, claude=claude or _open_at(),
        secrets=Secrets(), client_factory=factory, budget=counters, turns=counters)


def _client(opened: list):
    return SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(stream=lambda **_kwargs: opened.append(1))))


def test_authorisation_that_expires_while_the_client_is_built_opens_no_stream():
    """Blocker 2: the worker reads gates 1-6 again after the client is built, immediately before the stream."""
    opened, counters = [], _Counters()
    claude = ClaudeTutorSettings(mode="grounded", expires_at=claude_tutor._utc_now() + timedelta(seconds=0.3))

    def slow_factory(_key):
        time.sleep(0.5)
        return _client(opened)

    assert _answer_with(slow_factory, counters, claude=claude) is None
    assert opened == [] and len(counters.reserved) == 1 and counters.released == counters.reserved
    assert counters.given_back == ["p"]


def test_a_kill_switch_set_while_the_client_is_built_opens_no_stream():
    opened, counters = [], _Counters()
    settings = SimpleNamespace(**vars(OPEN))

    def factory(_key):
        settings.model_gateway_kill_switch = "all"
        return _client(opened)

    assert _answer_with(factory, counters, settings=settings) is None
    assert opened == [] and counters.released == counters.reserved and counters.given_back == ["p"]


def _late_waiter(monkeypatch, delay: float) -> None:
    """The waiting thread wakes delay seconds after the deadline (a scheduling delay)."""
    real = claude_tutor._wait

    def late(worker, timeout):
        time.sleep(timeout + delay)
        real(worker, 0.0)

    monkeypatch.setattr(claude_tutor, "_wait", late)


def test_a_worker_whose_client_is_ready_after_the_deadline_never_opens_although_the_turn_still_waits(monkeypatch):
    """Blocker 2: the absolute deadline is the worker's own check, not only the waiting turn's cancel."""
    monkeypatch.setattr(claude_tutor, "STREAM_DEADLINE_SECONDS", 0.3)
    _late_waiter(monkeypatch, 0.6)
    opened, counters = [], _Counters()

    def slow_factory(_key):
        time.sleep(0.5)
        return _client(opened)

    assert _answer_with(slow_factory, counters) is None
    assert opened == [] and counters.released == counters.reserved


def test_a_completion_after_the_deadline_is_discarded_and_its_reservation_kept(monkeypatch):
    """Blocker 2: an answer the stream finishes after the deadline is never delivered, whenever the turn wakes."""
    monkeypatch.setattr(claude_tutor, "STREAM_DEADLINE_SECONDS", 0.3)
    _late_waiter(monkeypatch, 0.6)
    counters = _Counters()

    class LateStream:
        def __enter__(self):
            time.sleep(0.5)
            return self

        def __exit__(self, *_exc):
            return False

        def __iter__(self):
            return iter(())

        def get_final_message(self):
            return SimpleNamespace(stop_reason="end_turn", model="claude-opus-5-5", usage=None, content=[SimpleNamespace(
                type="text", text=json.dumps({"decision": "answer", "answer": "late", "cited_span_ids": ["S1"]}))])

    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(stream=lambda **_kwargs: LateStream())))
    assert _answer_with(lambda _key: client, counters) is None
    assert len(counters.reserved) == 1 and counters.released == [] and counters.given_back == []


def test_a_dispatch_never_opens_at_or_after_its_deadline():
    assert claude_tutor._Dispatch(time.monotonic() - 0.001).open() is False
    assert claude_tutor._Dispatch(time.monotonic() + 60).open() is True


def test_a_start_up_whose_store_never_arrives_logs_an_incomplete_preparation(steps, monkeypatch, caplog):
    """Minor: the line says the index was not built, so the staged release's check can read it."""
    monkeypatch.setattr(tutor_warmup, "_STORE_WAIT_SECONDS", 0.05)
    with caplog.at_level(logging.INFO, logger="qcai.gateway"):
        warmup = _start()
        warmup.join(10)
    (line,) = _lines(caplog)
    assert steps == ["import", "client"] and line["status"] == "incomplete" and line["index_ms"] == 0
    assert set(line) - {"event"} <= log_events.EVENTS[tutor_warmup.EVENT]
    text = (API_ROOT.parents[1] / "infra" / "cloudrun" / "deployment.md").read_text(encoding="utf-8")
    staged = text.split("### Staged release with the tutor on (P2-12-D-29)", 1)[1]
    assert '"status": "ready"' in staged.split("**Go on only if**", 1)[0] and '"status": "ready"' in staged
