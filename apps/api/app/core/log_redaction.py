"""Scrub credentials and exception text from every log record (plan Action 24, AC-1-8; design E18, DI-153).

Installed as the log-record factory, so it applies to every logger (httpx included) and to exception tracebacks, whatever
handlers uvicorn or a worker configures. It masks key-like URL parameters, credential headers and the literal values of
configured secrets. Only a record that is filled after it was made passes the factory empty (logging.makeLogRecord, for
records sent between processes), and a message that cuts a text itself ("%.9s") can show the start of a secret; nothing in
the API or its libraries does either.

The factory also drops the text of every exception (core/exception_text.py): it formats a record's traceback and stack
itself, so a handler with a standard formatter prints those and formats none, and it cuts the text out of the library
messages that carry it.

Of a message's arguments and of the JSON formatter's fields a line shows only what this module knows (by_class): text,
numbers, dates, paths, ids, and Python's own containers of these, item by item. An exception appears as its class. So does
any other object, except those of the few library classes in _WRITTEN_BY_NAME, because only its own code knows what its text
prints, and that can be an exception which the object holds, reaches or makes at that moment. A class made from text or from
a container is such an object too: its own text can hide what is in it, as the text of a database address hides the
password. A line is made of values read once, so nothing that changes meanwhile gets into it.
install_log_redaction also replaces what Python itself prints to stderr for an exception, so an entry point (app.main,
app.workers, alembic/env.py) calls it before its other imports. The API and the workers call it again with their secrets
once the settings are read.

A secret may be registered with an owner (install_log_redaction(values, owner="gateway")), and an owner may register a
listener (add_secret_listener): whenever a record holds an owned secret's literal value, in what its line masks or in what
it leaves out, an exception's text or an object's, the owner's listeners are called with the owner's name: once for the
message with its arguments and its traceback, and once for the JSON fields. Code that hands a secret to a logging call is
the fault, whatever is left of it in the line. A listener runs inside the logging call that made the record, so it only
sets a flag; it never logs, raises or touches a database (the model gateway stops at its next call; Phase 5 spec 4.3, 4.5).
"""

from collections import Counter, OrderedDict, defaultdict, deque
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager, suppress
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from functools import partial
from itertools import islice
import json
import logging
from numbers import Integral, Real
from pathlib import PosixPath, PurePosixPath, PureWindowsPath, WindowsPath
import re
import threading
from typing import Any
from uuid import UUID
import weakref

from app.core.exception_text import (
    WITHHELD, class_name, class_names, describe_exception, every_exception, format_exception, format_stack, install_exception_hooks, message_text,
    refusal_reasons, write_line,
)

REDACTED = "[REDACTED]"
NAME_WITHHELD = "[withheld: another entry has the same name]"
_MIN_SECRET_LENGTH = 8
_MAX_REFUSAL = 4000
_QUERY_SECRET = re.compile(r"(?i)([?&](?:key|api_key|apikey|access_token|token)=)[^&\s'\"]+")
_CREDENTIAL_HEADERS = ("x-goog-api-key", "x-api-key", "authorization")
_HEADER_SECRET = re.compile(
    rf"(?i)((?:{'|'.join(_CREDENTIAL_HEADERS)})['\"]?\s*[:=]\s*(?:b?['\"])?(?:(?:bearer|basic)\s+)?)[^\s'\",}}]+"
)
_secrets: set[str] = set()
# secret value -> owner, and owner -> listeners (callables, or weak references to them, taking the owner's name).
_owners: dict[str, str] = {}
_listeners: dict[str, list[Any]] = {}
# The objects whose texts report reads in this thread, one inside the other. Their code can log: such a line searches its own
# values as any other does, except an object that is in this list, and none when the list is this long.
_printing = threading.local()
_MOST_NESTED = 3
# Uvicorn's access formatter unpacks the record's arguments (client, method, path, version, status), so its
# records keep their argument tuple, each string in it masked. Flattened like every other record, each
# access line became a "--- Logging error ---" traceback instead (found on the Release R1 tagged revision).
_ARGUMENT_TUPLE_LOGGERS = frozenset({"uvicorn.access"})
# Classes by identity, because comparing or hashing one would run the code of its metaclass.
# Shown as they are: values of exactly these classes, which hold no other object.
_PLAIN = frozenset(map(id, (str, int, float, bool, type(None), bytes, complex, Decimal)))
# Shown item by item, as the plain container beside each: also exactly these classes.
_CONTAINERS = {id(kind): plain for kind, plain in (
    (dict, dict), (OrderedDict, dict), (defaultdict, dict), (Counter, dict),
    (list, list), (tuple, tuple), (set, set), (frozenset, frozenset),
)}
# Shown by their text: values of exactly these classes, and of the library classes named here, whose text an operator needs
# and which print names and numbers only (a migration's step, a rate limit, a request's retries left).
_WRITTEN = frozenset(map(id, (datetime, date, time, timedelta, UUID, PosixPath, WindowsPath, PurePosixPath, PureWindowsPath)))
_WRITTEN_BY_NAME = frozenset({
    ("alembic.runtime.migration", "RevisionStep"), ("alembic.runtime.migration", "StampStep"), ("urllib3.util.retry", "Retry"),
    *(("limits.limits", f"RateLimitItemPer{span}") for span in ("Second", "Minute", "Hour", "Day", "Month", "Year")),
})
# Bounds of one value: how many items it shows in all and how many containers deep, so that a value which repeats its parts
# ends. They do not bound its characters: a line with long texts can exceed the 256 KB that Cloud Logging takes.
_MOST_ITEMS = 10_000
_DEEPEST = 20
# How many parts of what a line leaves out are searched for a secret.
_MOST_SEARCHED = 100_000


def add_secret_listener(owner: str, callback: Any) -> None:
    """Register a listener for an owner's secrets: a callable, or a weakref.WeakMethod to one (dead ones are dropped)."""
    alive = [item for item in _listeners.get(owner, ()) if not (isinstance(item, weakref.WeakMethod) and item() is None)]
    _listeners[owner] = [*alive, callback]


def _notify(owners: set[str]) -> None:
    for owner in owners:
        for listener in _listeners.get(owner, ()):
            callback = listener() if isinstance(listener, weakref.WeakMethod) else listener
            if callback is not None:
                with suppress(Exception):  # a listener never breaks logging
                    callback(owner)


def _report_secrets(text: str) -> None:
    if _listeners:
        # From a copy, here and in mask: the gateway registers a key when it reads one, which can be in another thread.
        seen = {owner for secret, owner in [*_owners.items()] if owner in _listeners and secret in text}
        if seen:
            _notify(seen)


def report(left_out: Iterable[Any], texts: Iterable[str] = ()) -> None:
    """Tell each owner whose secret is in the texts of a line, as they were before the masking, or in those of the values
    that the line leaves out. Once each, however often it is there. Never raises."""
    if not _listeners or not _owners:
        return
    searched = [*texts]
    with suppress(Exception):  # whatever ends the search, what it has read is reported
        for text in _hidden_texts(left_out):
            searched.append(text)
    _report_secrets("\n".join(searched))


def _hidden_texts(values: Iterable[Any]) -> Iterator[str]:
    """The texts that a line leaves out: of an exception, those it came from and their notes, and of any other object. The
    values' own code makes them, so no line ever shows one, and what cannot be read is passed over."""
    errors: list[BaseException] = []
    for part in _parts(values):
        if issubclass(type(part), BaseException):
            errors.append(part)
        else:
            yield from _texts(part)
    for error in every_exception(errors):
        yield from _texts(error)
        with suppress(Exception):
            for note in _parts([error.__notes__]):
                yield from _texts(note)


def _parts(values: Iterable[Any]) -> Iterator[Any]:
    """The values, and what is in those that are containers, each once and read without its own code."""
    seen: dict[int, Any] = {}
    waiting = deque(values)
    for _ in range(_MOST_SEARCHED):
        if not waiting:
            return
        value = waiting.popleft()
        if id(value) in seen:
            continue
        seen[id(value)] = value
        kind = type(value)
        base = next((base for base in (dict, list, tuple, set, frozenset) if issubclass(kind, base)), None)
        if not _prints_only_items(kind, base):
            yield value
        room = max(0, _MOST_SEARCHED - len(waiting))
        with suppress(Exception):  # another thread changes it at this moment
            if base is dict:
                waiting.extend(part for item in [*islice(dict.items(value), room)] for part in item)
            elif base is not None:
                waiting.extend([*islice(base.__iter__(value), room)])


def _prints_only_items(kind: type, base: type | None) -> bool:
    """Whether a container's text is that of its base: its items, which are searched after it."""
    with suppress(Exception):  # the class answers with the code of its metaclass
        return base is not None and kind.__repr__ is base.__repr__ and kind.__str__ is object.__str__
    return False


def _repeats(value: Any) -> bool:
    """Whether an exception's repr is long and adds nothing: a group's has the texts of its members, which are searched on
    their own, and a coding error's its whole input."""
    kind = type(value)
    return issubclass(kind, BaseExceptionGroup) or issubclass(kind, UnicodeError) and len(getattr(value, "object", "")) > _MOST_SEARCHED


def _texts(value: Any) -> list[str]:
    """Both texts of a value, of which a message prints one."""
    around = _printing.__dict__.setdefault("values", [])
    texts: list[str] = []
    if len(around) == _MOST_NESTED or any(value is other for other in around):
        return texts
    depth = len(around)
    try:
        around.append(value)
        for written in (str, repr):
            with suppress(BaseException):  # an exit too, as where Python itself prints an exception
                if written is str or not _repeats(value):
                    texts.append(written(value))
    finally:
        del around[depth:]
    return texts


def mask(text: str) -> str:
    """The text with the credentials in it masked. Tells no owner: report does."""
    for secret in sorted((secret for secret in [*_secrets] if secret in text), key=len, reverse=True):
        text = text.replace(secret, REDACTED)
    if "=" in text or ":" in text:  # neither of the two matches without one of these
        text = _QUERY_SECRET.sub(rf"\1{REDACTED}", text)
        text = _HEADER_SECRET.sub(rf"\1{REDACTED}", text)
    return text


def redact(text: str) -> str:
    _report_secrets(text)
    return mask(text)


def by_name(pairs: Iterable[tuple[Any, Any]]) -> dict[Any, Any]:
    """The pairs as a dict. Where two have the same key neither value is shown: none takes the place of another unsaid."""
    named: dict[Any, Any] = {}
    for key, value in pairs:
        named[key] = NAME_WITHHELD if key in named else value
    return named


def withheld(value: Any, why: str) -> str:
    """What a line shows in place of a value that it cannot hold."""
    return f"[{class_name(type(value))} withheld: {why}]"


def _own_text(name: Any) -> str:
    """A name's text, also where its class is only made from text (HTTP libraries have such names), read without its code."""
    kind = type(name)
    if issubclass(kind, str):
        return str.__str__(name)
    return next((base.decode(name, "latin-1") for base in (bytes, bytearray) if issubclass(kind, base)), "")


class _Shown:
    """One value on its way into a line. left_out receives what the line does not show of it."""

    def __init__(self, left_out: list[Any]) -> None:
        self.left_out = left_out
        self.room = _MOST_ITEMS

    def show(self, value: Any, around: tuple[int, ...] = ()) -> Any:
        """What a line shows for the value: a new one, made of plain values only. around: the containers that it is in."""
        if id(type(value)) in _PLAIN:
            return value
        try:
            return self._known(value, type(value), around)
        except Exception:  # noqa: BLE001 - its own code, or that of its class, failed
            return self._instead(value, f"<{class_name(type(value))} object>")

    def entry(self, name: Any, item: Any, around: tuple[int, ...] = ()) -> tuple[Any, Any]:
        """A name with its value, which stays out where the name is a credential header's."""
        a_header = _own_text(name).rstrip("'\"").lower().endswith(_CREDENTIAL_HEADERS)
        name = self.show(name, around)
        if a_header and item is not None and type(item) is not bool:
            return name, self._instead(item, REDACTED)
        return name, self.show(item, around)

    def _instead(self, value: Any, shown: Any) -> Any:
        self.left_out.append(value)
        return shown

    def _known(self, value: Any, kind: type, around: tuple[int, ...]) -> Any:
        plain = _CONTAINERS.get(id(kind))
        if plain is not None:
            return self._items(value, plain, around)
        if issubclass(kind, BaseException):
            return self._instead(value, describe_exception(value))
        if issubclass(kind, type):
            return self._instead(value, f"<class '{class_name(value)}'>")
        if issubclass(kind, Integral):  # an enumeration's, or a library's
            return self._instead(value, int(value))
        if issubclass(kind, Real):
            return self._instead(value, float(value))
        names = class_names(kind)
        if id(kind) in _WRITTEN or all(type(name) is str for name in names) and names in _WRITTEN_BY_NAME:
            return self._instead(value, str.__str__(str(value)))  # its other text can say more: a time's has its zone
        return self._instead(value, f"<{class_name(kind)} object>")

    def _items(self, value: Any, plain: type, around: tuple[int, ...]) -> Any:
        """A container item by item, read at once."""
        if id(value) in around:
            return withheld(value, "it is inside itself")
        if len(around) == _DEEPEST:
            return self._instead(value, withheld(value, "it lies too deep"))
        if len(value) > self.room:
            return self._instead(value, withheld(value, "it has too many items"))
        items = [*value.items()] if plain is dict else [*value]
        self.room -= len(items)
        around = (*around, id(value))
        if plain is dict:
            named = by_name(self.entry(*item, around) for item in items)
            if len(named) < len(items):  # it withholds plain values
                self.left_out.append(value)
            return named
        if plain is tuple and len(items) == 2:  # a header can come as a pair
            return self.entry(*items, around)
        return plain(self.show(item, around) for item in items)


def by_class(value: Any, left_out: list[Any]) -> Any:
    """What a line shows of a value: a plain one as it is, a container item by item, an exception as its class, and any
    other object as its class only. The result holds plain values and nothing of the value itself. Never raises. left_out
    receives what it does not show, for report."""
    return _Shown(left_out).show(value)


def fields_by_class(fields: dict, left_out: list[Any]) -> Iterator[tuple[Any, Any]]:
    """The same for each of a record's JSON fields on its own, so that one which holds too much leaves the others."""
    return (_Shown(left_out).entry(name, value) for name, value in [*dict.items(fields)])


class _ByName:
    """The arguments of a message that takes them by name. Each is shown when the message asks for it, because a mapping can
    supply more than it lists (a default)."""

    def __init__(self, items: Mapping[str, Any], left_out: list[Any]) -> None:
        self._items, self._left_out, self._all = items, left_out, by_class(items, left_out)

    def __getitem__(self, name: str) -> Any:
        return _Shown(self._left_out).entry(name, self._items[name])[1]

    def __str__(self) -> str:
        return str(self._all)

    __repr__ = __str__


def _traceback(exc_info: tuple, left_out: list[Any], texts: list[str]) -> str:
    kind, error, trace = exc_info
    if error is not None:
        left_out.append(error)
    texts.append(format_exception(error, kind, trace))
    return mask(texts[-1])


def traceback_text(exc_info: tuple) -> str:
    """A record's traceback without exception text, masked."""
    left_out: list[Any] = []
    texts: list[str] = []
    try:
        return _traceback(exc_info, left_out, texts)
    finally:
        report(left_out, texts)


def _set_traceback(record: logging.LogRecord, left_out: list[Any], texts: list[str]) -> None:
    stack = record.stack_info
    # Set before anything below can fail: a handler formats the traceback itself, with its text, when exc_text is empty.
    record.exc_text, record.stack_info = WITHHELD if record.exc_info else None, WITHHELD if stack else None
    if record.exc_info:
        record.exc_text = _traceback(record.exc_info, left_out, texts)
    if stack:
        record.stack_info = format_stack(stack)


def _set_message(record: logging.LogRecord, message: Any, args: Any, left_out: list[Any], texts: list[str]) -> None:
    """The record's message as one text, or for uvicorn's access log with its arguments, all of it shown by by_class."""
    values = args if isinstance(args, tuple) else (args,) if args else ()
    by_names = False
    with suppress(Exception):  # an object says with its own code what it is
        by_names = len(values) == 1 and isinstance(values[0], Mapping)
    record.msg = by_class(message, left_out)
    if by_names:
        left_out.append(values[0])  # the message may not use all of its items
    record.args = _ByName(values[0], left_out) if by_names else tuple(by_class(value, left_out) for value in values)
    if record.name in _ARGUMENT_TUPLE_LOGGERS and not by_names:
        written = [str(value) for value in (record.msg, *record.args)]
        texts += written
        record.msg, *masked = map(mask, written)
        record.args = tuple(value if text == before else text for value, before, text in zip(record.args, written[1:], masked))
        return
    texts.append(record.getMessage())
    record.msg, record.args = mask(message_text(record.name or "", texts[-1])), None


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


def _forms(secret: str) -> set[str]:
    """The secret, and as Python writes it in a container, for %r and %a, as bytes and in JSON: with a backslash before some
    characters. Before a single quotation mark there is one when the same text holds a double one too."""
    raw = secret.encode("utf-8", "surrogatepass")
    texts = {write(secret + more)[1:-1 - len(more)] for write in (repr, ascii) for more in ("", '"')}
    return {secret, json.dumps(secret)[1:-1], *texts, *(repr(raw + more)[2:-1 - len(more)] for more in (b"", b'"'))}


def install_log_redaction(secret_values: Iterable[str | None] = (), *, owner: str | None = None) -> None:
    """Register secret values to mask (each with its owner, when one is named) and install the redacting record
    factory and the exception hooks (idempotent)."""
    values = {form for value in secret_values if value and len(value.strip()) >= _MIN_SECRET_LENGTH for form in _forms(value.strip())}
    _secrets.update(values)
    if owner is not None:
        _owners.update((value, owner) for value in values)
    install_exception_hooks()
    previous = logging.getLogRecordFactory()
    if getattr(previous, "redacts_credentials", False):
        return

    def factory(name, level, pathname, lineno, msg, args, exc_info, func=None, sinfo=None, **kwargs) -> logging.LogRecord:
        # Made without the message: LogRecord asks an only argument whether it is a mapping and empty, which runs its code.
        record = previous(name, level, pathname, lineno, "", (), exc_info, func, sinfo, **kwargs)
        left_out: list[Any] = []
        texts: list[str] = []
        try:
            _set_traceback(record, left_out, texts)
            _set_message(record, msg, args, left_out, texts)
        except Exception:  # noqa: BLE001 - never let redaction break logging itself
            record.msg, record.args = "[log message withheld: redaction failed]", None
            left_out += [msg, args]
        report(left_out, texts)
        return record

    factory.redacts_credentials = True
    logging.setLogRecordFactory(factory)
