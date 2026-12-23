"""Scrub credentials and exception text from every log record (plan Action 24, AC-1-8; design E18, DI-153).

Installed as the log-record factory, so it applies to every logger (httpx included) and to exception
tracebacks, whatever handlers uvicorn or a worker configures. It masks key-like URL parameters,
credential headers and the literal values of configured secrets.

The factory also drops the text of every exception (core/exception_text.py): it formats a record's traceback and stack
itself, so a handler with a standard formatter prints those and formats none, it names an exception handed over as the
message or an argument, or held by one, by its class, and it cuts the text out of the library messages that carry it.
install_log_redaction also replaces what Python itself prints to stderr for an exception, so an entry point (app.main,
app.workers, alembic/env.py) calls it before its other imports, and again with its secrets once the settings are read.

A secret may be registered with an owner (install_log_redaction(values, owner="gateway")), and an owner may register a
listener (add_secret_listener): whenever redaction masks an owned secret's literal value, or drops an exception text
that holds it, it calls the owner's listeners with the owner's name: code that hands a secret to a logging call is the
fault, whatever is left of it in the line. A listener runs inside the logging call that made the record, so it only sets a flag; it never
logs, raises or touches a database (the model gateway stops at its next call; Phase 5 spec 4.3, 4.5).
"""

from collections import deque
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager, suppress
import gc
import logging
import re
from traceback import TracebackException
from types import (
    AsyncGeneratorType, BuiltinFunctionType, CodeType, CoroutineType, FrameType, FunctionType, GeneratorType, ModuleType, TracebackType,
)
from typing import Any
import weakref

from app.core.exception_text import (
    WITHHELD, class_name, describe_exception, every_exception, format_exception, format_stack, install_exception_hooks, message_text,
    refusal_reasons, write_line,
)

REDACTED = "[REDACTED]"
NAME_WITHHELD = "[withheld: another entry has the same name]"
_MIN_SECRET_LENGTH = 8
_MAX_REFUSAL = 4000
_QUERY_SECRET = re.compile(r"(?i)([?&](?:key|api_key|apikey|access_token|token)=)[^&\s'\"]+")
_HEADER_SECRET = re.compile(
    r"(?i)((?:x-goog-api-key|x-api-key|authorization)['\"]?\s*[:=]\s*['\"]?(?:bearer\s+)?)[^\s'\",}]+"
)
_secrets: set[str] = set()
# secret value -> owner, and owner -> listeners (callables, or weak references to them, taking the owner's name).
_owners: dict[str, str] = {}
_listeners: dict[str, list[Any]] = {}
# Uvicorn's access formatter unpacks the record's arguments (client, method, path, version, status), so its
# records keep their argument tuple, each string in it masked. Flattened like every other record, each
# access line became a "--- Logging error ---" traceback instead (found on the Release R1 tagged revision).
_ARGUMENT_TUPLE_LOGGERS = frozenset({"uvicorn.access"})
# An exception, or Python's own copy of its text.
_ERRORS = (BaseException, TracebackException)
# Values that hold nothing else.
_PLAIN = frozenset({str, int, float, bool, bytes, type(None)})
# Not looked into: the text of these never shows what they hold, and a function or a logger leads to all the rest.
_OPAQUE = (type, ModuleType, FunctionType, BuiltinFunctionType, CodeType, FrameType, TracebackType, GeneratorType, CoroutineType,
           AsyncGeneratorType, logging.Logger)
# The containers that hold their items and nothing else, besides dict, and what each becomes when it held an exception: a
# list for a set, in which two exceptions of one class would become one element.
_CONTAINERS = {list: list, tuple: tuple, deque: deque, set: list, frozenset: list, type({}.keys()): list, type({}.values()): list,
               type({}.items()): list}
_MOST_HELD = 10_000


class TooMuchToLookThrough(Exception):
    """Named in place of the exceptions of a value that holds more than _MOST_HELD other objects."""


def add_secret_listener(owner: str, callback: Any) -> None:
    """Register a listener for an owner's secrets: a callable, or a weakref.WeakMethod to one (dead ones are dropped)."""
    alive = [item for item in _listeners.get(owner, ()) if not (isinstance(item, weakref.WeakMethod) and item() is None)]
    _listeners[owner] = [*alive, callback]


def _notify(owners: set[str]) -> None:
    for owner in owners:
        alive = []
        for listener in _listeners.get(owner, ()):
            callback = listener() if isinstance(listener, weakref.WeakMethod) else listener
            if callback is None:
                continue
            alive.append(listener)
            try:
                callback(owner)
            except Exception:  # noqa: BLE001 - a listener never breaks logging
                pass
        _listeners[owner] = alive


def _report_secrets(text: str) -> None:
    if _listeners:
        seen = {owner for secret, owner in _owners.items() if owner in _listeners and secret in text}
        if seen:
            _notify(seen)


def _report_dropped(error: BaseException | TracebackException) -> None:
    """Look for owned secrets in the texts and notes that are dropped with an exception. The texts go nowhere else."""
    if not _listeners or not _owners:
        return
    with suppress(Exception):  # what cannot be read cannot be searched
        for item in every_exception(error):
            for text in (item, *(getattr(item, "__notes__", None) or ())):
                with suppress(Exception):
                    _report_secrets(str(text))


def redact(text: str) -> str:
    _report_secrets(text)
    for secret in sorted(_secrets, key=len, reverse=True):
        text = text.replace(secret, REDACTED)
    text = _QUERY_SECRET.sub(rf"\1{REDACTED}", text)
    return _HEADER_SECRET.sub(rf"\1{REDACTED}", text)


def by_name(pairs: Iterable[tuple[Any, Any]]) -> dict[Any, Any]:
    """The pairs as a dict. Where two have the same key neither value is shown: none takes the place of another unsaid."""
    named: dict[Any, Any] = {}
    for key, value in pairs:
        named[key] = NAME_WITHHELD if key in named else value
    return named


def _held(value: Any) -> list[BaseException | TracebackException]:
    """The exceptions that a value holds, at any depth. The items of a value do not say what its text prints (an attribute, a
    covered layer of a ChainMap, the arguments of a partial), so this follows the references that the garbage collector sees."""
    held: list[BaseException | TracebackException] = []
    seen, waiting = {id(value): value}, [value]
    while waiting:
        for item in gc.get_referents(waiting.pop()):
            if type(item) in _PLAIN or id(item) in seen or isinstance(item, _OPAQUE):
                continue
            seen[id(item)] = item
            (held if isinstance(item, _ERRORS) else waiting).append(item)
        if len(seen) > _MOST_HELD:
            return [*held, TooMuchToLookThrough()]
    return held


def by_class(value: Any) -> Any:
    """An exception as its class, also inside a list, tuple, set, deque or dict. Any other object that holds one, at any
    depth, is withheld as a whole and named with it, because only its own code knows what its text prints. A value
    without an exception comes back as it is. A key that is or holds an exception becomes a text, in which two different
    keys can read the same (by_name)."""
    kind = type(value)
    if kind in _PLAIN:
        return value
    if isinstance(value, _ERRORS):
        _report_dropped(value)
        return describe_exception(value)
    if isinstance(value, _OPAQUE) or (kind.__repr__ is object.__repr__ and kind.__str__ is object.__str__):
        return value  # its text is its class and its address
    held = _held(value)
    if not held:
        return value
    if kind is dict:
        return by_name((key if (named := by_class(key)) is key else str(named), by_class(item)) for key, item in value.items())
    if kind in _CONTAINERS:
        return _CONTAINERS[kind](map(by_class, value))
    for error in held:
        _report_dropped(error)
    return f"[{class_name(kind)} withheld: it holds {', '.join(sorted({describe_exception(error) for error in held}))}]"


def traceback_text(exc_info: tuple) -> str:
    """A record's traceback without exception text, masked."""
    kind, error, trace = exc_info
    if error is not None:
        _report_dropped(error)
    return redact(format_exception(error, kind, trace))


def _drop_exception_text(record: logging.LogRecord) -> None:
    stack = record.stack_info
    # Set before anything below can fail: a handler formats the traceback itself, with its text, when exc_text is empty.
    record.exc_text, record.stack_info = WITHHELD if record.exc_info else None, WITHHELD if stack else None
    if record.exc_info:
        record.exc_text = traceback_text(record.exc_info)
    if stack:
        record.stack_info = format_stack(stack)
    record.msg = by_class(record.msg)
    if isinstance(record.args, tuple):
        record.args = tuple(by_class(value) for value in record.args)
    elif isinstance(record.args, Mapping):
        named = by_class(record.args)
        if isinstance(named, str) and "%(" in str(record.msg):  # withheld, but the message takes its items by name
            named = by_class(dict(record.args.items()))
        # Without an exception it stays the same mapping, which may supply more than it lists (a default).
        record.args = named if isinstance(named, Mapping) else (named,)


@contextmanager
def refusal_printed(*kinds: type[Exception]) -> Iterator[None]:
    """Around a start-up check that reads no table: a refusal of one of these classes prints its reason on stderr, masked
    and on one line, and goes on unchanged, so its traceback follows without the text. Only for checks of the
    configuration, the package, the manifest and the course files, whose texts our own code writes (P2-12-D-52)."""
    try:
        yield
    except kinds as refusal:
        with suppress(Exception):  # the refusal itself always goes on
            for reason in refusal_reasons(refusal):
                write_line(f"Start-up refused: {' '.join(redact(reason).split())[:_MAX_REFUSAL]}")
        raise


def install_log_redaction(secret_values: Iterable[str | None] = (), *, owner: str | None = None) -> None:
    """Register secret values to mask (each with its owner, when one is named) and install the redacting record
    factory and the exception hooks (idempotent)."""
    values = [value.strip() for value in secret_values if value and len(value.strip()) >= _MIN_SECRET_LENGTH]
    _secrets.update(values)
    if owner is not None:
        _owners.update((value, owner) for value in values)
    install_exception_hooks()
    previous = logging.getLogRecordFactory()
    if getattr(previous, "redacts_credentials", False):
        return

    def factory(*args, **kwargs) -> logging.LogRecord:
        record = previous(*args, **kwargs)
        try:
            _drop_exception_text(record)
            if record.name in _ARGUMENT_TUPLE_LOGGERS and isinstance(record.args, tuple):
                record.msg = redact(str(record.msg))
                record.args = tuple(redact(value) if isinstance(value, str) else value for value in record.args)
            else:
                message = record.getMessage()
                record.msg, record.args = message_text(record.name, message), None
                if record.msg != message:
                    _report_secrets(message)
                record.msg = redact(record.msg)
        except Exception:  # never let redaction break logging itself
            record.msg, record.args = "[log message withheld: redaction failed]", None
        return record

    factory.redacts_credentials = True
    logging.setLogRecordFactory(factory)
