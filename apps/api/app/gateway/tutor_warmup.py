"""Start-up preparation of the grounded Claude tutor (P2-12-D-18).

The first Claude turn of an API instance used to import the Anthropic SDK (about 3,500 modules), build its client (a TLS
context) and index the lessons inside the turn's own 40 s deadline. start() begins that work when the API starts and
finish() waits for it, so a turn finds it done. Only when gates 1-6 of claude_tutor are open (claude_tutor.closed_reason);
otherwise nothing is imported, no thread starts and nothing is logged. Nothing is sent: no request, no name lookup. The
key only builds the client object a turn would build (claude_tutor.default_client); neither it nor any text is logged.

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

    def _timed(self, name: str, step: Callable[..., None], *args: Any) -> None:
        began = time.monotonic()
        try:
            step(*args)
        finally:
            self._phases[name] = int((time.monotonic() - began) * 1000)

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
        _log(self._phases, error, "failed" if error is not None else "ready" if indexed else "incomplete")


def _log(phases: dict[str, int], error: str | None, status: str) -> None:
    """One line per prepared process: whether every step ran (status "ready"; "incomplete" when the course store never
    arrived, so the lesson index was not built; "failed" with the failure's class), the steps' total time (the wait for
    the store left out) and each step's. The staged release reads status "ready"."""
    fields: dict[str, Any] = {"event": "claude_tutor.warmup", "status": status, "latency_ms": sum(phases.values()),
                              "import_ms": phases.get("import", 0), "client_ms": phases.get("client", 0),
                              "index_ms": phases.get("index", 0)}
    if error is not None:
        fields["error"] = error
    message = "Claude tutor prepared at start-up" if status == "ready" else "Claude tutor preparation incomplete"
    LOGGER.info(message, extra={FIELDS: fields})


def start(settings: Any, claude: ClaudeTutorSettings | None = None, *, secrets: SecretStore | None = None) -> _Warmup | None:
    """Begin the preparation when a turn could call Claude now, else None. Never raises."""
    try:
        secrets = secrets or EnvironmentSecretStore()
        if claude_tutor.closed_reason(settings, claude, secrets=secrets) is not None:
            return None
        warmup = _Warmup(secrets.get(claude_tutor.SECRET_REF) or "")
        warmup.start()
        return warmup
    except Exception:  # noqa: BLE001 - never stops start-up
        return None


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
