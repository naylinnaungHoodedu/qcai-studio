"""Exceptions without their text, for every log line and for stderr (Phase 11 design E18; DI-153).

An exception's text can hold data: a database error quotes its statement and parameters (a learner's question or
answer among them), a KeyError its key, a validation error the input. So no line this process writes carries that
text. format_exception, the one place that formats an exception, names the chain of exceptions by class
(module-qualified, with the SQLSTATE of a database error, the name of an operating-system error's number and the names
of the settings a start-up refused) and gives each one's frames (file, line number, function). It leaves out the
texts, the notes (add_note), the source lines and the variables. It reads no text to filter it, so nothing has to be
recognised as data, and what it cannot read it leaves out: it never raises and never falls back to the text.

The record factory (core/log_redaction.py) uses it for every log record, whatever its logger or handler, and
message_text for the few messages that carry the text themselves. install_exception_hooks covers what Python writes to
stderr past the loggers: an uncaught exception, one in a thread, one Python ignores (a finaliser, an atexit callback),
a warning, and an error inside a log handler.

Two things stay with the caller, because nothing marks the text there: a text taken out of an exception (str(exc),
exc.args), and SystemExit("text"), which Python prints itself, past every hook. The application does neither
(tests/test_log_events.py, tests/test_exception_text.py).

One reason is printed on purpose: a refused configuration at start-up says why, in a line of its own (P2-12-D-52;
refusal_reasons here, refusal_printed in core/log_redaction.py). It gives the rule, or the place of the fault in a file and
not what the file holds there. A migration that refuses does the same (alembic/env.py).

This module imports nothing from the application: it has to work before any other import, which can fail too.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import suppress
from errno import errorcode
from itertools import islice
import json
import logging
import re
import sys
import threading
from types import FunctionType, TracebackType
from typing import Any
import warnings

from pydantic_core import ValidationError

HEADER = "Traceback (most recent call last):"
WITHHELD = "[traceback withheld: it could not be formatted]"
_CAUSE = "The above exception was the direct cause of the following exception:"
_CONTEXT = "During handling of the above exception, another exception occurred:"
# Bounds, so that a recursion error, a long chain or a large group stays one log entry (Cloud Logging splits a line above
# 256 KB, which breaks its JSON). What is left out is in the middle, and one line says how much.
_MAX_NAME = 200
_MAX_FRAMES = 60
_MAX_CHAIN = 16
_MAX_MEMBERS = 20
_MAX_LINES = 400
# How many exceptions are read of a chain or a group, before its middle is left out: a class can make them without an end.
_MOST_READ = 100_000
_SQLSTATE = re.compile(r"[0-9A-Z]{5}")
# The application's settings classes, which read the environment, and the module of each.
_SETTINGS = {"Settings": "app.core.config", "ClaudeTutorSettings": "app.core.claude_tutor_settings"}
# One frame of traceback.format_stack, which the logging module writes into stack_info with its source line below it.
_STACK_FRAME = re.compile(r'^  File "([^"\n]+)", line (\d+), in ([^\n]+)$', re.MULTILINE)


class SettingRefused(ValueError):
    """A rule of the application's settings refused a setting. The text is for the operator and is printed when start-up
    stops, so it names settings and the code's own words (a switch's state among them), never another value that
    somebody set. A plain ValueError is not printed: a library's can quote the value (int("...") does)."""


# --- One exception, by class ---

_MODULE, _NAME = type.__dict__["__module__"], type.__dict__["__qualname__"]


def _clean(text: object) -> str:
    """A file, function or class name on one line, bounded."""
    text = str(text)[:_MAX_NAME]
    return text if text.isprintable() else "".join(char if char.isprintable() else "?" for char in text)


def class_names(kind: type) -> tuple[Any, Any]:
    """The module and the name of a class, read without the code of its metaclass."""
    return _MODULE.__get__(kind), _NAME.__get__(kind)


def class_name(kind: type) -> str:
    """A class as a traceback names it: module-qualified, a built-in one without its module. Never raises."""
    try:
        module, name = class_names(kind)
        if type(module) is str and type(name) is str:  # a class can have any object as its module
            return _clean(name if module in ("builtins", "__main__") else f"{module}.{name}")
    except Exception:  # noqa: BLE001 - a class whose names cannot be read
        pass
    return "[unknown class]"


def sqlstate(error: BaseException) -> str | None:
    """The SQLSTATE of a database error, or of the SQLAlchemy error around it: psycopg's sqlstate or pgcode, or field "C" of
    pg8000's error. Only a five-character code is one."""
    original = getattr(error, "orig", None)
    original = error if original is None else original
    codes = [getattr(original, "sqlstate", None), getattr(original, "pgcode", None)]
    codes += [fields.get("C") for fields in getattr(original, "args", ())[:1] if isinstance(fields, dict)]
    return next((code for code in codes if type(code) is str and _SQLSTATE.fullmatch(code)), None)


def describe_exception(error: BaseException) -> str:
    """The exception's class, and its code where the class alone does not name the fault: a database error's SQLSTATE, or
    the name of a plain OSError's number (its subclasses, such as FileNotFoundError, name theirs). Never its text; never
    raises."""
    name = class_name(type(error))
    try:
        if (code := sqlstate(error)) is not None:
            return f"{name} [SQLSTATE {code}]"
        if type(error) is OSError and type(error.errno) is int and error.errno in errorcode:
            return f"{name} [{errorcode[error.errno]}]"
    except Exception:  # noqa: BLE001 - an attribute that raises
        pass
    return name


# --- A traceback ---


def _shorten(items: list, limit: int) -> tuple[list, int, list]:
    """The start of a long list, how many items are left out, and its end: the end is two thirds of what stays."""
    if len(items) <= limit:
        return items, 0, []
    start = limit // 3
    return items[:start], len(items) - limit, items[start - limit:]


def _frames(trace: TracebackType | None) -> Iterator[str]:
    frames = []
    while trace is not None:
        frames.append(trace)
        trace = trace.tb_next
    first, left_out, last = _shorten(frames, _MAX_FRAMES)
    for part in (first, last):
        if part is last and left_out:
            yield f"  [{left_out} frames left out]"
        for item in part:
            code = item.tb_frame.f_code
            yield f'  File "{_clean(code.co_filename)}", line {item.tb_lineno}, in {_clean(code.co_name)}'


def _chain(error: BaseException, seen: set[int]) -> list[tuple[BaseException, str | None]]:
    """The exception and those it came from, the earliest first, as Python prints them (a suppressed context is left
    out), each with the sentence that leads to the next one. A cycle ends where it closes."""
    links: list[tuple[BaseException, str | None]] = []
    link: BaseException | None = error
    sentence = None
    while link is not None and id(link) not in seen and len(links) < _MOST_READ:
        seen.add(id(link))
        links.append((link, sentence))
        if link.__cause__ is not None:
            link, sentence = link.__cause__, _CAUSE
        else:
            link, sentence = None if link.__suppress_context__ else link.__context__, _CONTEXT
    return links[::-1]


def _members(error: BaseException) -> list[BaseException]:
    """The exceptions inside this one: a group's, and those a validator raised inside a pydantic ValidationError (it has
    no other sign of which rule refused, for example a setting at start-up)."""
    try:
        if isinstance(error, BaseExceptionGroup):
            return [*islice(error.exceptions, _MOST_READ)]
        if isinstance(error, ValidationError) and error.error_count() <= _MAX_MEMBERS:
            details = error.errors(include_url=False, include_input=False)
            raised = [detail.get("ctx", {}).get("error") for detail in details]
            return [item for item in raised if isinstance(item, BaseException)]
    except Exception:  # noqa: BLE001 - without them the exception itself is still named
        pass
    return []


def every_exception(errors: Iterable[BaseException]) -> Iterator[BaseException]:
    """The exceptions, those they came from and those inside a group: the ones whose text a standard traceback prints.
    Each once. Never raises: one that cannot be read hides only what it leads to."""
    seen: dict[int, BaseException] = {}  # the exceptions too: an id is given again once its object is gone
    waiting: list[BaseException | None] = [*errors]
    while waiting and len(seen) < _MOST_READ:
        error = waiting.pop()
        if error is None or id(error) in seen:
            continue
        seen[id(error)] = error
        yield error
        with suppress(Exception):
            cause = error.__cause__
            waiting.append(cause if cause is not None else None if error.__suppress_context__ else error.__context__)
            waiting.extend(islice(error.exceptions, _MOST_READ) if issubclass(type(error), BaseExceptionGroup) else ())


def _refused_settings(error: BaseException) -> list[str]:
    """The settings a start-up refused, by environment variable, each with pydantic's name for the reason. A value of the
    wrong kind has no inner exception, so the frames alone would not say which setting it is. Both are words of the code,
    never the value: only a name the settings class declares is given, and no other model's location, which can hold a
    key of the data."""
    try:
        if not isinstance(error, ValidationError) or error.title not in _SETTINGS:
            return []
        settings = getattr(sys.modules[_SETTINGS[error.title]], error.title)
        prefix = settings.model_config.get("env_prefix", "")
        details = error.errors(include_url=False, include_context=False, include_input=False)
        refused = [(detail["loc"][0], detail["type"]) for detail in details if detail["loc"]]
        return [f"  setting {(prefix + name).upper()}: {_clean(reason)}" for name, reason in dict.fromkeys(refused) if name in settings.model_fields]
    except Exception:  # noqa: BLE001 - without them the exception itself is still named
        return []


def read_problem(error: OSError | ValueError) -> str:
    """Why a file could not be read, for the text of a refusal: the kind of the error and its place in the file. Never
    the library's own text, which can repeat the path, a setting's value, or a part of the file."""
    if isinstance(error, json.JSONDecodeError):
        return f"no JSON at line {error.lineno}, column {error.colno}"
    if isinstance(error, UnicodeDecodeError):
        return f"no UTF-8 text at byte {error.start}"
    return type(error).__name__


def refusal_reasons(error: Exception) -> list[str]:
    """What a refused start-up check says to the operator. Of a refused setting only the texts of the settings' own rules
    (SettingRefused), each with its setting when the rule belongs to one, and never pydantic's text, which quotes the
    value; of any other error the class and the text, so the caller names the classes it trusts."""
    if not isinstance(error, ValidationError):
        return [f"{type(error).__name__}: {error}"]
    reasons = []
    for detail in error.errors(include_url=False, include_input=False):
        rule = detail.get("ctx", {}).get("error")
        if isinstance(rule, SettingRefused):
            reasons.append(f"{str(detail['loc'][0]).upper()}: {rule}" if detail["loc"] else str(rule))
    return list(dict.fromkeys(reasons))


def _lines(error: BaseException, seen: set[int], members_left: list[int], trace: TracebackType | None = None) -> Iterator[str]:
    first, left_out, last = _shorten(_chain(error, seen), _MAX_CHAIN)
    for part in (first, last):
        if part is last and left_out:
            yield from (f"[{left_out} exceptions left out]", "")
        for link, sentence in part:
            shown = trace if link is error and link.__traceback__ is None else link.__traceback__
            if shown is not None:
                yield HEADER
                yield from _frames(shown)
            yield describe_exception(link)
            yield from _refused_settings(link)
            members = _members(link)
            for number, member in enumerate(members, 1):
                if members_left[0] <= 0:
                    yield f"  [{len(members) - number + 1} exceptions inside left out]"
                    break
                members_left[0] -= 1
                yield f"  +-- exception {number} of {len(members)} inside:"
                if id(member) in seen:
                    # Each middleware puts a failed request's exception into one more group, and the exception itself
                    # follows them: once with its frames is enough.
                    yield f"  | {describe_exception(member)} [already in this traceback]"
                else:
                    yield from (f"  | {line}" for line in _lines(member, seen, members_left))
            if sentence is not None:
                yield from ("", sentence, "")


def format_exception(error: BaseException | None, kind: type | None = None, trace: TracebackType | None = None) -> str:
    """The exception as a traceback without any exception text or source line. Never empty; never raises. kind names the
    class when Python hands over no exception object, and trace gives the frames of one that carries none itself."""
    if error is None:
        return "NoneType: None" if kind is None else class_name(kind)  # the first as Python prints it
    try:
        first, left_out, last = _shorten(list(_lines(error, set(), [_MAX_MEMBERS], trace)), _MAX_LINES)
        return "\n".join([*first, f"[{left_out} lines left out]", *last] if left_out else first)
    except Exception:  # noqa: BLE001 - the text is never the fallback
        return WITHHELD


def format_stack(stack: str) -> str:
    """A record's stack_info without its source lines."""
    frames = [f'  File "{_clean(name)}", line {line}, in {_clean(function)}' for name, line, function in _STACK_FRAME.findall(stack)]
    first, left_out, last = _shorten(frames, _MAX_FRAMES)
    return "\n".join(["Stack (most recent call last):", *first, *([f"  [{left_out} frames left out]"] if left_out else []), *last])


# --- A message that carries the text itself ---

# Loggers whose messages have an exception's text already merged in, and where that text can start. asyncio's error
# handler (uvloop's too) prints the repr of a task or future, with its exception or result, and of a callback with its
# arguments; what comes before (the message, the coroutine's name and place) stays. The others put it behind a colon.
# Every other library in requirements.lock hands its exception over as an argument, which the record factory names by class.
# Two merge a text that stays: uvicorn's import error and alembic's usage errors hold only what the operator typed.
_MERGED_TEXT = (
    ("asyncio", re.compile(r"\bexception=|\bresult=|\bwait_for=|\bcb=\[|\((?!\))")),
    ("google.auth._refresh_worker", re.compile(r":")),
    ("pinecone", re.compile(r":")),
    ("pinecone_plugin_interface", re.compile(r":")),
    ("websockets", re.compile(r"(?<=failed to write message):")),
)
# logging.captureWarnings: "<file>:<line>: <category>: <text>", then the source line. A warning is an exception too.
_WARNINGS_LOGGER = "py.warnings"
_WARNING = re.compile(r"(.+?:\d+: \w+):")


def message_text(logger: str, message: str) -> str:
    """A record's message without the exception text that some library loggers put into it."""
    if logger == _WARNINGS_LOGGER:
        found = _WARNING.match(message)
        return found.group(1) if found else "[warning text withheld]"
    for name, start in _MERGED_TEXT:
        if logger == name or logger.startswith(f"{name}."):
            message = start.split(message, maxsplit=1)[0].rstrip()
    if HEADER in message:
        # A traceback formatted by the caller: Starlette formats a failed start-up while it handles the exception and
        # uvicorn logs that text, so the exception is still at hand here.
        before = re.split(r"(?:  \+ Exception Group )?" + re.escape(HEADER), message, maxsplit=1)[0].rstrip()
        error = sys.exception()
        message = "\n".join(part for part in (before, WITHHELD if error is None else format_exception(error)) if part)
    return message


# --- What Python writes to stderr itself ---


def write_line(text: str) -> None:
    try:
        sys.stderr.write(f"{text}\n")
        sys.stderr.flush()
    except BaseException:  # noqa: BLE001 - no stderr, or a closed one; Python prints the original text when its hook raises
        pass


def _uncaught(kind: type[BaseException], error: BaseException | None, trace: TracebackType | None) -> None:
    write_line(format_exception(error, kind, trace))


def _uncaught_in_thread(args: Any) -> None:
    if args.exc_type is not SystemExit:  # Python ignores it too: it ends the thread
        thread = "?" if args.thread is None else _clean(args.thread.name)
        write_line(f"Exception in thread {thread}:\n{format_exception(args.exc_value, args.exc_type, args.exc_traceback)}")


def _ignored(unraisable: Any) -> None:
    # Neither err_msg nor the object's repr: both can hold data.
    place = "" if unraisable.object is None else f" in {class_name(type(unraisable.object))}"
    write_line(f"Exception ignored{place}:\n{format_exception(unraisable.exc_value, unraisable.exc_type, unraisable.exc_traceback)}")


def _warning(message: Warning | str, category: type[Warning], filename: str, lineno: int, file: Any = None, line: Any = None) -> None:
    write_line(f"{_clean(filename)}:{lineno}: {class_name(category)}")


def _handler_error(_: logging.Handler, record: logging.LogRecord) -> None:
    # The standard report prints the record's message and arguments as well as the traceback.
    if logging.raiseExceptions:
        write_line(f"--- Logging error ---\n{format_exception(sys.exception())}\n"
               f'Logged by {_clean(record.name)} from "{_clean(record.pathname)}", line {record.lineno}')


def install_exception_hooks() -> None:
    """Replace Python's own printers of exceptions (idempotent). A hook that something else has set, such as a test
    runner's, stays, and so does an open recorder of warnings; nothing in the API image sets one."""
    if sys.excepthook is sys.__excepthook__:
        sys.excepthook = _uncaught
    if threading.excepthook is threading.__excepthook__:
        threading.excepthook = _uncaught_in_thread
    if sys.unraisablehook is sys.__unraisablehook__:
        sys.unraisablehook = _ignored
    # warnings.catch_warnings(record=True) puts Python's own function back and its list behind it.
    recorded = not isinstance(getattr(warnings, "_showwarnmsg_impl", None), FunctionType)
    if warnings.showwarning is getattr(warnings, "_showwarning_orig", None) and not recorded:
        warnings.showwarning = _warning  # until configure_logging sends warnings to the log
    if logging.Handler.handleError.__module__ == "logging":
        logging.Handler.handleError = _handler_error  # type: ignore[method-assign]
