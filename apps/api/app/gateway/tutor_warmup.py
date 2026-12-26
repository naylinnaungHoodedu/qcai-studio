"""Start-up preparation of the grounded Claude tutor (P2-12-D-18).

The first Claude turn of an API instance used to import the Anthropic SDK (about 3,500 modules), build its client (a TLS
context) and index the lessons inside the turn's own 40 s deadline. start() begins that work when the API starts and
finish() waits for it, so a turn finds it done. Only when gates 1-6 of claude_tutor are open (claude_tutor.closed_reason);
otherwise nothing is imported and no thread starts. After the database step, report_gate() names an operator-repairable
gate once (claude_tutor.gate_closed, DI-433). Preparation makes no request or name lookup. Only the client object a turn
would build uses the key (claude_tutor.default_client). The log excludes its value and all learner text.

Where it runs. Cloud Run gives a container CPU while it starts (before it listens) and, by default, next to none outside
requests afterwards, so a thread left for after start-up may not progress. uvicorn opens its socket only after the
lifespan's start-up, so the work runs in a thread begun before the database step (whose waits it overlaps) and the end of
start-up waits for it, at most until STARTUP_WAIT_SECONDS after start(): the time the other steps took is not waited again.
The bound limits what a cold start costs every other page: the whole cold start (container, application import and
start-up) must fit the web proxy's default 8 s, and one attempt of its /ready 6.5 s, so a slow import is never waited out
here. It limits the wait, not all of the preparation's effect: both threads share the CPU, and a main-thread import waits
on Python's global import lock while the preparation looks a module up on disk (reading a module found does not hold it).
Work unfinished at the bound goes on in the thread while requests give it CPU; a turn that needs the SDK before then waits
for what is left of it, and one whose deadline passes in that wait sends nothing (claude_tutor._call).

The startup probe (LIVE-02). Without requests that rest took minutes: 250 s on 2026-12-23, most likely for want of CPU. By
Google's documentation a container has CPU while it starts and gets no request before its startup probe passes, so GET
/startup (app.main) answers 503 while holds_probe() is true. It reads this module's state and starts nothing. It changes
nothing until the service's probe is set to that route (infra/cloudrun/deployment.md, "The startup probe").

A failure leaves the process as it was: a failed import or client is not cached, so the turn does the work itself and
fails, or not, exactly as before. /health and /ready never read this module.
"""

from __future__ import annotations

from collections.abc import Callable
import logging
import threading
import time
from typing import Any

from app.core.claude_tutor_settings import ClaudeTutorSettings
from app.core.structured_logging import FIELDS
from app.gateway import claude_tutor
from app.gateway.secrets import EnvironmentSecretStore, SecretStore

LOGGER = logging.getLogger("qcai.gateway")

EVENT = "claude_tutor.warmup"
# The preparation's time at start-up, counted from start(): under half of the shortest wait a cold-start page has.
STARTUP_WAIT_SECONDS = 3.0
# How long the startup probe may be held, counted from start(): about twice the longest gap a first turn had while its own
# request gave the whole import its CPU (33 s, before this preparation existed), and well inside the probe's 240 s, after
# which Cloud Run stops the container.
PROBE_HOLD_SECONDS = 60.0
# How long the thread waits for the course store: a start-up that stops on the way never gives it one.
_STORE_WAIT_SECONDS = 120.0


def _import_sdk() -> None:
    import anthropic  # noqa: F401
    import httpx2  # noqa: F401

    claude_tutor.quiet_sdk_loggers()


def _build_client(key: str) -> None:
    claude_tutor.default_client(key)


def _build_index(store: Any) -> None:
    from app.services.tutor_passages import lesson_index

    lesson_index(store)


class _Warmup(threading.Thread):
    def __init__(self, key: str) -> None:
        super().__init__(name="claude-tutor-warmup", daemon=True)
        self._key = key
        self._began = time.monotonic()
        self.store: Any = None
        self.store_ready = threading.Event()
        self._phases: dict[str, int] = {}
        self._cpu: dict[str, int] = {}

    def _timed(self, name: str, step: Callable[..., None], *args: Any) -> None:
        began, cpu = time.monotonic(), time.thread_time()
        try:
            step(*args)
        finally:
            self._phases[name] = int((time.monotonic() - began) * 1000)
            self._cpu[name] = int((time.thread_time() - cpu) * 1000)

    def remaining(self, bound: float) -> float:
        """What is left of bound seconds counted from the preparation's start."""
        return max(self._began + bound - time.monotonic(), 0.0)

    def run(self) -> None:
        error: str | None = None
        indexed = False
        try:
            self._timed("import", _import_sdk)
            self._timed("client", _build_client, self._key)
            if self.store_ready.wait(_STORE_WAIT_SECONDS) and self.store is not None:
                self._timed("index", _build_index, self.store)
                indexed = True
        except Exception as exc:  # noqa: BLE001 - the turn does the work itself, as without this module
            error = type(exc).__name__
        status = "failed" if error is not None else "ready" if indexed else "incomplete"
        _log(self._phases, self._cpu.get("import", 0), error, status)


def _log(phases: dict[str, int], import_cpu_ms: int, error: str | None, status: str) -> None:
    """One line per prepared process: whether every step ran (status "ready"; "incomplete" when the course store never
    arrived, so the lesson index was not built; "failed" with the failure's class), the steps' total time (the wait for
    the store left out) and each step's. import_cpu_ms is the CPU time the thread itself used in the import: far below
    import_ms, the import waited (no CPU given, or files read), it did not compute. The staged release reads status
    "ready"."""
    fields: dict[str, Any] = {"event": "claude_tutor.warmup", "status": status, "latency_ms": sum(phases.values()),
                              "import_ms": phases.get("import", 0), "import_cpu_ms": import_cpu_ms,
                              "client_ms": phases.get("client", 0), "index_ms": phases.get("index", 0)}
    if error is not None:
        fields["error"] = error
    message = "Claude tutor prepared at start-up" if status == "ready" else "Claude tutor preparation incomplete"
    LOGGER.info(message, extra={FIELDS: fields})


# This process's preparation, for holds_probe: None before start() and whenever start() prepares nothing.
_current: _Warmup | None = None


def start(settings: Any, claude: ClaudeTutorSettings | None = None, *, secrets: SecretStore | None = None) -> _Warmup | None:
    """Begin the preparation when a turn could call Claude now, else None. Never raises."""
    global _current
    _current = None
    try:
        secrets = secrets or EnvironmentSecretStore()
        if claude_tutor.closed_reason(settings, claude, secrets=secrets) is not None:
            return None
        warmup = _Warmup(secrets.get(claude_tutor.SECRET_REF) or "")
        warmup.start()
        _current = warmup
        return warmup
    except Exception:  # noqa: BLE001 - never stops start-up
        return None


def report_gate(settings: Any, claude: ClaudeTutorSettings | None = None, *, secrets: SecretStore | None = None) -> None:
    """Observe the gate after database initialization has read the stored cutover (DI-433)."""
    try:
        claude_tutor.observed_closed_reason(settings, claude, secrets=secrets)
    except Exception:  # noqa: BLE001 - reporting must never stop startup
        return


def finish(warmup: _Warmup | None, store: Any, *, bound: float = STARTUP_WAIT_SECONDS) -> None:
    """Hand over the course store and wait for the preparation, at most until bound seconds after it began. Never
    raises."""
    if warmup is None:
        return
    try:
        warmup.store = store
        warmup.store_ready.set()
        warmup.join(warmup.remaining(bound))
    except Exception:  # noqa: BLE001 - never stops start-up
        return


def holds_probe(*, bound: float = PROBE_HOLD_SECONDS) -> bool:
    """Whether the startup probe must wait: this process's preparation runs and bound seconds have not passed since it
    began. Every end of it (ready, incomplete or failed) lets the probe pass, so no failure keeps an instance from
    serving."""
    warmup = _current
    return warmup is not None and warmup.is_alive() and warmup.remaining(bound) > 0
