"""No test reaches the code of an excepted advisory (P2-12-D-46; apps/api/audit-exceptions.json). Not a test module.

The pip-audit steps ignore four orjson 3.13.0 advisories (PYSEC-2026-4403 to PYSEC-2026-4406: orjson.loads and
orjson.dumps) because no API path calls orjson. That argument has two halves: scripts/check_audit_exceptions.py shows
that no module of the API image or the scripts imports orjson, langsmith, langgraph_sdk, langgraph, langchain or
langchain_openai, or names ORJSONResponse; this guard shows that nothing the suite exercises calls orjson indirectly
(fastapi.responses imports it optionally; langsmith's client, through its shared JSON encoder, and langgraph-sdk call
it).

Both conftest.py files (apps/api/tests and evaluation/tests) install this before the application is imported, so every
later `from orjson import dumps` and every `orjson.dumps(...)` attribute call gets the guard, and install() rebinds the
copies that modules loaded earlier (pytest plugins included) already hold. A call is recorded and raises
AdvisoryReached, and each conftest's autouse fixture fails the test that made it, even when the code under test caught
the exception. A call recorded outside a test (collection, application start-up in a conftest, a teardown, the end of
the session) fails the next test's setup or the session itself; nothing recorded is ever discarded unreported. With
orjson not installed the guard does nothing.
"""

from __future__ import annotations

import sys
import threading

GUARDED = ("dumps", "loads")
_reached: list[str] = []
_lock = threading.Lock()
_installed = False
_original: dict[str, object] = {}


class AdvisoryReached(RuntimeError):
    """A test reached orjson.dumps or orjson.loads, the code of an excepted advisory (P2-12-D-46)."""


def take_reached() -> list[str]:
    """The calls refused since the last call (the autouse fixture reads and clears them)."""
    with _lock:
        taken = list(_reached)
        _reached.clear()
    return taken


def pending_failure(when: str) -> str | None:
    """Take the recorded calls and return the failure message for them, or None when there were none.

    The fixtures call this on entry as well as at teardown, and the session hook at its end, so a call recorded during
    collection, while a conftest imports and initializes the application, in a fixture's teardown or after the last
    test is reported instead of discarded (R82-01)."""
    reached = take_reached()
    if not reached:
        return None
    return f"the code of an excepted advisory (P2-12-D-46) was reached {when}: {reached[:3]}"


def _guard(name: str):
    def refused(*args, **kwargs):
        with _lock:
            _reached.append(f"orjson.{name}")
        raise AdvisoryReached(f"orjson.{name} was called: the P2-12-D-46 exception assumes no API path reaches it")

    refused.__name__ = name
    return refused


def install() -> bool:
    """Patch orjson.dumps and orjson.loads; return whether orjson is installed and now guarded."""
    global _installed
    if _installed:
        return True
    try:
        import orjson
    except ImportError:
        return False
    _installed = True
    for name in GUARDED:
        _original[name] = getattr(orjson, name)
        setattr(orjson, name, _guard(name))
    rebind_loaded()
    return True


def rebind_loaded() -> list[str]:
    """Replace every module attribute already bound to an original orjson function with its guard, and return where.

    A module imported before install() (langsmith's pytest plugin loads langsmith._internal._orjson, which runs `from
    orjson import dumps, loads`, before any conftest) holds its own references that patching the orjson module does not
    reach."""
    if not _original:
        return []
    guards = {id(function): getattr(__import__("orjson"), name) for name, function in _original.items()}
    rebound = []
    for module_name, module in list(sys.modules.items()):
        namespace = getattr(module, "__dict__", None)
        if module_name == "orjson" or module_name.startswith("orjson.") or not isinstance(namespace, dict):
            continue
        for attribute, value in list(namespace.items()):
            guard = guards.get(id(value))
            if guard is not None and any(value is function for function in _original.values()):
                try:
                    setattr(module, attribute, guard)
                except (AttributeError, TypeError):
                    continue
                rebound.append(f"{module_name}.{attribute}")
    return rebound


def original(name: str):
    """The unguarded function, for the guard's own tests only."""
    return _original[name]
