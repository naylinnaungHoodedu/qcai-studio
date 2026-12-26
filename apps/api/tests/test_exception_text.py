"""No exception text reaches the output of the API, its workers or its jobs (Phase 11 design E18; DI-153).

An exception's text can hold data: a database error quotes its statement and parameters, a learner's question among
them. Each test puts a marker where that text would be, sends it down one path to stdout or stderr, and requires that
the marker is gone while the class chain, the frames, the SQLSTATE and the name of a refused setting are there:

- a record's traceback, for every kind of exception and every formatter in use (the JSON lines, uvicorn's own and the
  standard one, which alembic and any library handler use);
- a message or a field that carries an exception or its text (asyncio, Starlette through uvicorn, captured warnings), in
  a container, as a key, or anywhere in an object that holds it, whatever the shape of the value: the line goes out and
  the caller goes on;
- a record's stack, an error inside a handler, and an error inside the formatting itself;
- real processes: the API under uvicorn (a request, a thread, a task, a finaliser, a warning, start-up, shutdown, the
  end of the process), a refused setting, package and secret, a job that logs its failure, a job that does not catch it,
  a migration.

A secret inside a dropped text still tells its owner, so the model gateway's stop on a secret in the logs keeps working.

One text is printed on purpose: the reason of a refused start-up, which the application's own code writes (P2-12-D-52).
It names a place in a refused file and never what stands there: the marker is put into every place of each file.
"""

from __future__ import annotations

import ast
import asyncio
from collections import ChainMap, Counter, OrderedDict, UserDict, UserList, defaultdict, deque, namedtuple
from collections.abc import Callable, Iterator, Mapping
from contextlib import redirect_stderr, suppress
import copy
import dataclasses
from datetime import UTC, datetime, timedelta, tzinfo
from decimal import Decimal
import errno
from fractions import Fraction
import functools
import gc
from http import HTTPStatus
import importlib.metadata
import io
import json
import logging
from numbers import Integral
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
from random import Random
import re
import shutil
import socket
import ssl
import subprocess
import sys
import textwrap
import threading
import time
import traceback
from types import MappingProxyType, SimpleNamespace
from typing import Any
from uuid import UUID
import weakref

from alembic.runtime.migration import RevisionStep, StampStep
import limits
import pg8000.dbapi
import pg8000.exceptions
import pytest
from pydantic import BaseModel, create_model, field_validator, model_validator
from pydantic_core import PydanticCustomError, ValidationError
from sqlalchemy import create_engine, exc as sa_exc, make_url, text
from sqlalchemy.orm import Session
from urllib3.util.retry import Retry
from uvicorn.logging import DefaultFormatter

from app.core import exception_text, log_redaction, media_store, structured_logging, withdrawals
from app.core.claude_tutor_settings import ClaudeTutorSettings
from app.core.config import Settings, get_settings
from app.core.config_package import (
    DEFAULT_PACKAGE_PATH, ConfigPackageError, canonical_sha256, load_config_package, misconception_library_sha256, parse_config_package,
)
from app.core.corpus_governance import CorpusGovernanceError, CorpusRegistry
from app.core.db import Base, SessionLocal
from app.core.exception_text import WITHHELD, SettingRefused, describe_exception, every_exception, format_exception, format_stack, message_text
from app.core.manifest_v2 import compute_corpus_version
from app.core.media_store import MediaStore, object_path
from app.core.source_assets import source_asset_id
from app.core.structured_logging import FIELDS, JsonLineFormatter, JsonLineHandler
from app.gateway.package_check import check_gateway_package
from app.services.ehmf import library
from app.services.ehmf.package_check import check_ehmf_package
from app.services.ranking.package_check import check_ranking_package
from app.services.spans import SpanBuildError, check_library_versions
from app.services.tutor_pipeline.package_check import check_tutor_pipeline_package
from app.services.v1_checks.package_check import check_v1_package
from app.services.v3.package_check import check_v3_package

API_ROOT = Path(__file__).resolve().parents[1]
APP_ROOT = API_ROOT / "app"
REPO_ROOT = API_ROOT.parents[1]
MARKER = "why-does-my-qubit-decohere"
CAUSE = "The above exception was the direct cause of the following exception:"
CONTEXT = "During handling of the above exception, another exception occurred:"


# --- Exceptions whose text holds the marker ---


class _Answer(BaseModel):
    score: int

    @field_validator("score")
    @classmethod
    def refuse(cls, value):
        raise ValueError(f"{MARKER} is not a score")


class _DriverError(Exception):
    """As psycopg's error: the SQLSTATE is an attribute."""

    sqlstate = "23505"


def _raise_plain():
    raise RuntimeError(MARKER)


def _raise(error):
    raise error


def _raise_key():
    {}[MARKER]


def _raise_unicode():
    (MARKER.encode() + b"\xff").decode("utf-8")


def _raise_validation_input():
    _Answer(score=MARKER)


def _raise_validator():
    _Answer(score=3)


def _raise_syntax():
    compile(f"{MARKER} = = 1", MARKER.replace("-", "\n"), "exec")


def _raise_file():
    open(f"{MARKER}/no-such-directory/file")


def _raise_database():
    # A real one: SQLAlchemy's text holds the statement and its parameters.
    with SessionLocal() as db:
        db.execute(text("INSERT INTO no_such_table_di153 (answer) VALUES (:answer)"), {"answer": MARKER})


def _raise_pg8000():
    # The shape on a postgresql+pg8000:// URL (CI's pg8000 leg): the legacy cursor raises its PEP 249 class while it
    # handles the core's error, and both carry the server's fields.
    fields = {"S": "ERROR", "C": "23505", "M": MARKER, "D": MARKER}
    try:
        try:
            raise pg8000.exceptions.DatabaseError(fields)
        except pg8000.exceptions.DatabaseError:
            raise pg8000.dbapi.IntegrityError(fields)
    except pg8000.dbapi.IntegrityError as error:
        raise sa_exc.IntegrityError("INSERT INTO messages VALUES (:question)", {"question": MARKER}, error) from error


def _raise_cause():
    try:
        _raise_key()
    except KeyError as error:
        raise LookupError(MARKER) from error


def _raise_context():
    try:
        _raise_key()
    except KeyError:
        raise LookupError(MARKER)


def _raise_suppressed():
    try:
        _raise_key()
    except KeyError:
        raise LookupError(MARKER) from None


def _raise_notes():
    error = RuntimeError("no marker here")
    error.add_note(f"the question was {MARKER}")
    raise error


def _raise_group():
    try:
        _raise_cause()
    except LookupError as error:
        raise ExceptionGroup(MARKER, [error, ExceptionGroup(MARKER, [ValueError(MARKER)])])


def _raise_with_locals_and_source():
    question = f"local {MARKER}"
    raise RuntimeError(question or "why-does-my-qubit-decohere, in the source line")


class _TextRaises(Exception):
    def __str__(self):
        raise ValueError(MARKER)

    __repr__ = __str__


def _raise_text_raises():
    raise _TextRaises(MARKER)


# The function that raises -> the classes its traceback names, in the order Python prints them.
RAISERS = {
    _raise_plain: ["RuntimeError"],
    _raise_key: ["KeyError"],
    _raise_unicode: ["UnicodeDecodeError"],
    _raise_validation_input: ["pydantic_core._pydantic_core.ValidationError"],
    _raise_validator: ["pydantic_core._pydantic_core.ValidationError", "  | ValueError"],
    _raise_syntax: ["SyntaxError"],
    _raise_file: ["FileNotFoundError"],
    _raise_pg8000: ["pg8000.exceptions.DatabaseError [SQLSTATE 23505]", CONTEXT, "pg8000.dbapi.IntegrityError [SQLSTATE 23505]", CAUSE,
                    "sqlalchemy.exc.IntegrityError [SQLSTATE 23505]"],
    _raise_cause: ["KeyError", CAUSE, "LookupError"],
    _raise_context: ["KeyError", CONTEXT, "LookupError"],
    _raise_suppressed: ["LookupError"],
    _raise_notes: ["RuntimeError"],
    _raise_group: ["KeyError", CAUSE, "LookupError", CONTEXT, "ExceptionGroup", "  | LookupError [already in this traceback]",
                   "  | ExceptionGroup", "  |   | ValueError"],
    _raise_with_locals_and_source: ["RuntimeError"],
    _raise_text_raises: [f"{__name__}._TextRaises"],
}


def _chained(outer: Exception, cause: Exception) -> Exception:
    outer.__cause__ = cause
    return outer


def _noted(note: str) -> Exception:
    error = ValueError()
    error.add_note(note)
    return error


def _caught(raiser) -> BaseException:
    try:
        raiser()
    except Exception as error:  # noqa: BLE001 - the exception is the test's input
        return error
    raise AssertionError(f"{raiser.__name__} raised nothing")


def _outputs(emit, name: str = "qcai.test.exceptions") -> list[str]:
    """What each formatter in use writes for the records `emit(logger)` logs, the standard one first: like uvicorn's
    handlers, it formats a traceback itself unless the record already has one."""
    logger = logging.getLogger(name)
    buffers = [io.StringIO(), io.StringIO(), io.StringIO()]
    handlers = [logging.StreamHandler(buffer) for buffer in buffers]
    for handler, formatter in zip(handlers, (logging.Formatter("%(levelname)s [%(name)s] %(message)s"),
                                             DefaultFormatter("%(levelprefix)s %(message)s", use_colors=False), JsonLineFormatter())):
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    saved = (logger.level, logger.disabled)
    logger.setLevel(logging.WARNING)
    logger.disabled = False
    try:
        emit(logger)
    finally:
        logger.setLevel(saved[0])
        logger.disabled = saved[1]
        for handler in handlers:
            logger.removeHandler(handler)
    return [buffer.getvalue() for buffer in buffers]


def _message(outputs: list[str]) -> str:
    """The message of the one JSON line, after a check that no output holds the marker or a source line."""
    for output in outputs:
        assert MARKER not in output and MARKER[:12] not in output, output
        assert "raise " not in output and "^^" not in output, output
    (line,) = outputs[-1].splitlines()
    return json.loads(line)["message"]


def _named(message: str) -> list[str]:
    """The lines of a traceback other than its headers, frames and blank lines."""
    kept = [line for line in message.splitlines()[1:] if line.strip(" |")]
    return [line for line in kept if not re.search(r'Traceback \(most recent call last\):$|File "[^"]+", line \d+, in |\+-- exception', line)]


# --- A record's traceback ---


@pytest.mark.parametrize("raiser", RAISERS, ids=lambda raiser: raiser.__name__.removeprefix("_raise_"))
def test_a_logged_exception_is_named_by_class_and_frames_without_its_text(raiser):
    def emit(logger):
        try:
            raiser()
        except Exception:  # noqa: BLE001 - as the application's own handlers
            logger.exception("Job failed")

    message = _message(_outputs(emit))
    lines = message.splitlines()
    assert lines[:2] == ["Job failed", "Traceback (most recent call last):"]
    assert _named(message) == RAISERS[raiser]
    here = raiser.__code__
    assert any(re.fullmatch(rf'  File "{re.escape(here.co_filename)}", line \d+, in {here.co_name}', line) for line in lines), message


def test_a_traceback_reads_as_python_prints_it_minus_the_text_and_the_source():
    error = _caught(_raise_cause)
    # Python's own rendering, less its source lines and the text after each class.
    printed = [line for line in "".join(traceback.format_exception(error)).splitlines() if not line.startswith("    ")]
    expected = [line.split(": ", 1)[0] if line.startswith(("KeyError", "LookupError")) else line for line in printed]
    assert MARKER in "".join(printed) and format_exception(error).splitlines() == expected


def test_a_database_error_names_its_sqlstate_and_never_its_statement_or_parameters():
    error = _caught(_raise_database)
    assert MARKER in str(error) and "INSERT INTO" in str(error)
    message = _message(_outputs(lambda logger: logger.error("Job failed", exc_info=error)))
    named = _named(message)
    assert "INSERT" not in message and "no_such_table" not in message
    if get_settings().database_url.startswith("sqlite"):
        assert named == ["sqlite3.OperationalError", CAUSE, "sqlalchemy.exc.OperationalError"]
    else:  # 42P01, undefined_table: one driver error from psycopg, two from pg8000 (_raise_pg8000)
        classes = [line for line in named if line not in (CAUSE, CONTEXT)]
        assert named[-2] == CAUSE and named[-1].startswith("sqlalchemy.exc.") and len(classes) >= 2
        assert all(line.endswith(" [SQLSTATE 42P01]") for line in classes), named


@pytest.mark.parametrize(("error", "named"), [
    (_DriverError(MARKER), f"{__name__}._DriverError [SQLSTATE 23505]"),
    (sa_exc.IntegrityError("INSERT", {"answer": MARKER}, _DriverError(MARKER)), "sqlalchemy.exc.IntegrityError [SQLSTATE 23505]"),
    (sa_exc.DataError("INSERT", {}, ValueError({"C": "22P02", "M": MARKER, "D": MARKER})), "sqlalchemy.exc.DataError [SQLSTATE 22P02]"),
    # Not a code: nothing of it is printed.
    (ValueError({"C": MARKER}), "ValueError"), (ValueError({"C": "22p02"}), "ValueError"), (ValueError({"C": 22}), "ValueError"),
    (ValueError({"C": "2250"}), "ValueError"), (ValueError({"C": "225050"}), "ValueError"),
    (ValueError({"C": "ALICESSECRETANSWER42"}), "ValueError"), (ValueError({"C": "23505\n"}), "ValueError"),
], ids=["psycopg", "sqlalchemy-psycopg", "sqlalchemy-pg8000", "text", "lower-case", "number", "short", "long", "long-text", "line-end"])
def test_the_sqlstate_is_the_only_detail_a_class_line_adds(error, named):
    assert describe_exception(error) == named


def test_a_plain_system_error_is_named_with_its_number_and_no_other_error_is():
    for number in (errno.EIO, errno.ENOSPC, errno.EMFILE, errno.EADDRINUSE):  # the media mount, a full disk, a port in use
        assert describe_exception(OSError(number, MARKER, f"/mnt/{MARKER}")) == f"OSError [{errno.errorcode[number]}]"
    changed = [OSError(errno.EIO, MARKER) for _ in range(3)]
    changed[0].errno, changed[1].errno, changed[2].errno = MARKER, True, float(errno.EIO)
    # A subclass names its fault, or its number is of another kind: OpenSSL's 1 and a resolver's 2 are no EPERM and no ENOENT.
    for error, name in ((OSError(errno.ENOENT, MARKER), "FileNotFoundError"), (ssl.SSLError(1, MARKER), "ssl.SSLError"),
                        (socket.herror(2, MARKER), "socket.herror"), (OSError(MARKER), "OSError"), (OSError(987654, MARKER), "OSError"),
                        *((error, "OSError") for error in changed)):
        assert describe_exception(error) == name


def test_configured_secrets_are_still_masked_in_a_traceback(monkeypatch):
    # What is left of a traceback goes through the same masking as before, a file or function name included.
    monkeypatch.setattr(log_redaction, "_secrets", {"_raise_plain"})
    outputs = _outputs(lambda logger: logger.error("Job failed", exc_info=_caught(_raise_plain)))
    _message(outputs)
    # In every formatter's output: the JSON one masks its whole line once more, the others do not.
    assert all("_raise_plain" not in output and "in [REDACTED]" in output for output in outputs), outputs


SECRET = "fixture-gateway-key-0001"


def _with_secret(**attributes) -> Exception:
    error = RuntimeError(f"GET /models?key={SECRET}")
    for name, value in attributes.items():
        setattr(error, name, value)
    return error


@pytest.mark.parametrize("emit", [
    lambda logger: logger.error("Call failed", exc_info=_with_secret()),
    lambda logger: logger.error("Call failed", exc_info=_with_secret(__cause__=ValueError())),
    lambda logger: logger.error("Call failed", exc_info=_chained(ValueError(), _with_secret())),
    lambda logger: logger.error("Call failed", exc_info=ExceptionGroup("", [ValueError(), ExceptionGroup("", [_with_secret()])])),
    lambda logger: logger.error("Call failed", exc_info=_noted(SECRET)),
    # A text that cannot be read does not hide the next one (the cause is read first).
    lambda logger: logger.error("Call failed", exc_info=_with_secret(__cause__=_TextRaises())),
    lambda logger: logger.error("Call failed: %s", _with_secret()),
    lambda logger: logger.error("Calls failed: %s", [None, _with_secret()]),
    lambda logger: logger.error(_with_secret()),
    lambda logger: logger.error("Call failed", extra={FIELDS: {"error": _with_secret()}}),
    lambda logger: logging.getLogger("google.auth._refresh_worker").error(f"Background refresh failed due to: {_with_secret()}"),
], ids=["traceback", "outer", "cause", "group", "note", "unreadable", "argument", "list", "message", "field", "library"])
def test_a_secret_in_a_dropped_text_still_tells_its_owner(monkeypatch, emit):
    # The model gateway stops on a secret that code hands to a logging call (secret_in_logs, Phase 5 spec 4.5). The text
    # that held it is no longer in the line, so nothing is left to mask, and the stop must not depend on that.
    told = []
    monkeypatch.setattr(log_redaction, "_secrets", {SECRET})
    monkeypatch.setattr(log_redaction, "_owners", {SECRET: "fixture"})
    monkeypatch.setattr(log_redaction, "_listeners", {"fixture": [told.append]})
    outputs = _outputs(lambda logger: logger.error("No secret: %s", ValueError(MARKER), exc_info=_caught(_raise_group)))
    assert told == []
    outputs += _outputs(emit)
    assert set(told) == {"fixture"} and not any(SECRET in output for output in outputs), outputs


# --- Sizes ---


def _frame_lines(rendered: str) -> int:
    return len(re.findall(r'^[ |]*File "', rendered, re.MULTILINE))


def test_a_very_deep_chain_keeps_its_two_ends():
    error: BaseException = KeyError(MARKER)
    for _ in range(5000):
        outer = RuntimeError(MARKER)
        outer.__cause__ = error
        error = outer
    last = LookupError(MARKER)
    last.__cause__ = error
    rendered = format_exception(last).splitlines()
    assert (rendered[0], rendered[-1]) == ("KeyError", "LookupError") and len(rendered) < 100 and not any(MARKER in line for line in rendered)
    assert [line for line in rendered if "left out" in line] == ["[4986 exceptions left out]"]  # 5,002 less the 16 shown
    short = KeyError(MARKER)
    short.__cause__ = ValueError(MARKER)
    assert format_exception(short).splitlines() == ["ValueError", "", CAUSE, "", "KeyError"]


def test_a_cycle_ends():
    first, second = KeyError(MARKER), ValueError(MARKER)
    first.__context__, second.__context__ = second, first
    assert format_exception(first).splitlines() == ["ValueError", "", CONTEXT, "", "KeyError"]
    first.__cause__ = first
    assert format_exception(first) == "KeyError"
    group = ExceptionGroup(MARKER, [first])
    first.__cause__ = group
    assert format_exception(group).splitlines() == ["ExceptionGroup", "  +-- exception 1 of 1 inside:", "  | KeyError"]


def test_a_recursion_error_and_a_large_group_stay_one_short_entry():
    def recurse(depth):
        return recurse(depth + 1)

    rendered = format_exception(_caught(lambda: recurse(0)))
    assert rendered.endswith("\nRecursionError") and _frame_lines(rendered) == 60 and re.search(r"\[\d+ frames left out\]", rendered)
    # More of the end stays than of the start: that is where the exception was raised.
    assert exception_text._shorten(list(range(100)), 60) == (list(range(20)), 40, list(range(60, 100)))

    group = ExceptionGroup(MARKER, [_caught(_raise_cause) for _ in range(2000)])
    rendered = format_exception(group)
    assert rendered.count("inside:") == 20 and "[1980 exceptions inside left out]" in rendered and MARKER not in rendered
    nested: Exception = ValueError(MARKER)
    for _ in range(500):
        nested = ExceptionGroup(MARKER, [nested])
    assert format_exception(nested).count("ExceptionGroup") == 21
    # The bound over all of it: far below the 256 KB at which Cloud Logging splits a line.
    heavy = ExceptionGroup(MARKER, [_caught(lambda: recurse(0)) for _ in range(20)])
    rendered = format_exception(heavy)
    assert len(rendered.splitlines()) == 401 and "lines left out]" in rendered and len(rendered) < 200_000


# --- Formatting that fails ---


class _Unreadable(type):
    @property
    def __module__(cls):
        raise RuntimeError(MARKER)


class _Silent(type):
    def __getattribute__(cls, name):
        raise RuntimeError(MARKER)


def test_an_exception_that_cannot_be_read_never_raises_and_never_shows_its_text(monkeypatch):
    class Hostile(Exception):
        @property
        def orig(self):
            raise RuntimeError(MARKER)

    unreadable = _Unreadable("Unreadable", (Exception,), {})
    assert format_exception(Hostile(MARKER)).endswith("Hostile")
    assert format_exception(unreadable(MARKER)) == f"{__name__}.Unreadable"  # its names are read past the metaclass

    def broken(*args):
        raise RuntimeError(MARKER)

    # The whole formatter failing, and then the factory: the record still leaves, without any text, from each formatter.
    def emit(logger):
        try:
            _raise_plain()
        except RuntimeError as error:
            logger.error("Job failed for %s", error, exc_info=True, stack_info=True)

    with monkeypatch.context() as patch:
        patch.setattr(exception_text, "_lines", broken)
        assert _message(_outputs(emit)) == f"Job failed for RuntimeError\n{WITHHELD}"
    for name in ("format_exception", "format_stack", "message_text", "mask"):
        with monkeypatch.context() as patch:
            patch.setattr(log_redaction, name, broken)
            outputs = _outputs(emit)
        assert all("[log message withheld: redaction failed]" in output and MARKER not in output for output in outputs), name
        assert not any("raise " in output or "stack_info=True" in output for output in outputs), name


def test_a_name_stays_on_one_line_and_short():
    # A class made at run time can have any name.
    assert format_exception(type("Two\nlines\x1b[31m", (Exception,), {"__module__": "builtins"})()) == "Two?lines?[31m"
    assert format_exception(type("A" * 5000, (Exception,), {"__module__": "builtins"})()) == "A" * 200


def test_a_traceback_handed_over_apart_from_its_exception_gives_the_frames():
    error = _caught(_raise_cause)
    trace, error.__traceback__ = error.__traceback__, None
    message = _message(_outputs(lambda logger: logger.error("Job failed", exc_info=(LookupError, error, trace))))
    assert _named(message) == RAISERS[_raise_cause] and re.search(r"in _raise_cause\nLookupError$", message)
    assert re.search(r"in _raise_key\nKeyError$", message, re.MULTILINE)  # its cause keeps its own frames


def test_a_record_that_got_its_exception_after_the_factory_is_formatted_without_text():
    record = logging.LogRecord("qcai.test", logging.ERROR, __file__, 1, "Job failed", None, None)
    error = _caught(_raise_plain)
    record.exc_info = (RuntimeError, error, error.__traceback__)
    entry = json.loads(JsonLineFormatter().format(record))
    assert MARKER not in json.dumps(entry) and entry["message"].endswith("\nRuntimeError")


# --- Messages, fields and stacks that carry an exception or its text ---


def test_an_exception_as_the_message_an_argument_or_a_field_is_named_by_class():
    error = _caught(_raise_key)
    # uvicorn logs a failed bind as logger.error(exc); google-auth, urllib3 and psycopg pass one as an argument.
    assert _message(_outputs(lambda logger: logger.error(error), "uvicorn.error")) == "KeyError"
    assert _message(_outputs(lambda logger: logger.warning("rollback on %s failed: %r", 7, error), "psycopg")) == "rollback on 7 failed: 'KeyError'"
    assert _message(_outputs(lambda logger: logger.warning("failed: %(error)s", {"error": error}))) == "failed: KeyError"
    outputs = _outputs(lambda logger: logger.error("Job failed", extra={FIELDS: {"event": "fixture", "error": error, "path": Path("x")}}))
    _message(outputs)
    assert (json.loads(outputs[-1])["error"], json.loads(outputs[-1])["path"]) == ("KeyError", "x")


class _Defaults(Mapping):
    """A mapping that supplies a value for a key it does not list."""

    def __getitem__(self, key):
        return {"a": 1}.get(key, "default")

    def __iter__(self):
        return iter(["a"])

    def __len__(self):
        return 1


@pytest.fixture
def told(monkeypatch) -> list[str]:
    """The owner of SECRET, once for a message with its arguments and traceback, and once for the fields, that hold it."""
    owners: list[str] = []
    monkeypatch.setattr(log_redaction, "_secrets", {SECRET})
    monkeypatch.setattr(log_redaction, "_owners", {SECRET: "fixture"})
    monkeypatch.setattr(log_redaction, "_listeners", {"fixture": [owners.append]})
    return owners


def _fields(fields: dict) -> dict:
    """What one JSON line holds of a record's fields, next to its own keys."""
    line = JsonLineFormatter().format(logging.makeLogRecord({"name": "qcai.test", "levelno": logging.ERROR, "msg": "Job failed", FIELDS: fields}))
    assert MARKER not in line and SECRET not in line
    entry = json.loads(line)
    assert (entry.pop("severity"), entry.pop("message"), entry.pop("logger")) == ("ERROR", "Job failed", "qcai.test")
    assert entry.pop("time") and entry.pop("versions")
    return entry


def _written(emit) -> list[dict[str, Any]]:
    """The lines of a logger with the handler and the formatter of the API. Nothing goes to stderr instead."""
    stream, stderr = io.StringIO(), io.StringIO()
    logger, handler = logging.Logger("qcai.test"), JsonLineHandler(stream)
    handler.setFormatter(JsonLineFormatter())
    logger.addHandler(handler)
    with redirect_stderr(stderr):
        emit(logger)
    assert stderr.getvalue() == "" and MARKER not in stream.getvalue() and SECRET not in stream.getvalue()
    return [json.loads(line) for line in stream.getvalue().splitlines()]


def _ways(value: Any) -> dict[str, Callable[[logging.Logger], None]]:
    """Every way of a value into a line."""
    return {
        "argument": lambda logger: logger.error("case %s", value),
        "one of two": lambda logger: logger.error("case %s %s", value, 1),
        "by name": lambda logger: logger.error("case %(value)s", {"value": value}),
        "message": lambda logger: logger.error(value),
        "field": lambda logger: logger.error("case", extra={FIELDS: {"held": value, "a": 1}}),
    }


_SAME = log_redaction.NAME_WITHHELD
# A container of one or two exceptions, what a message shows of it, and what a field does where that is not the same.
HELD = {
    "list-in-tuple": (lambda one, two: ([1, one], two), ([1, "KeyError"], "KeyError"), None),
    "value": (lambda one, two: {"a": one, "b": 2}, {"a": "KeyError", "b": 2}, None),
    "key": (lambda one, two: {one: 1, "b": 2}, {"KeyError": 1, "b": 2}, None),
    "key-and-value": (lambda one, two: {"a": [{one: (two,)}]}, {"a": [{"KeyError": ("KeyError",)}]}, None),
    "key-in-tuple": (lambda one, two: {(1, one): 2}, {(1, "KeyError"): 2}, {'[1, "KeyError"]': 2}),
    "set": (lambda one, two: {one}, {"KeyError"}, "{'KeyError'}"),
    "frozenset": (lambda one, two: [frozenset([one, two])], [frozenset(["KeyError"])], ["frozenset({'KeyError'})"]),
    "ordered-dict": (lambda one, two: OrderedDict([(one, 1)]), {"KeyError": 1}, None),
    "default-dict": (lambda one, two: defaultdict(int, {"a": one}), {"a": "KeyError"}, None),
    "counter": (lambda one, two: Counter([one]), {"KeyError": 1}, None),
    # Two keys that read the same: neither value takes the place of the other, and the rest stays.
    "two-keys": (lambda one, two: {one: 1, two: 2, "c": 3}, {"KeyError": _SAME, "c": 3}, None),
    "key-and-its-name": (lambda one, two: {"KeyError": 1, one: 2}, {"KeyError": _SAME}, None),
}


@pytest.mark.parametrize(("hold", "shown", "field"), HELD.values(), ids=HELD)
def test_an_exception_in_a_container_or_as_a_key_is_named_by_class_and_tells_its_owner(hold, shown, field, told):
    value = hold(KeyError(f"{MARKER} {SECRET}"), KeyError(f"{SECRET} {MARKER}"))
    assert _message(_outputs(lambda logger: logger.warning("failed: %s", value))) == f"failed: {shown}" and told == ["fixture"]
    told.clear()
    assert _message(_outputs(lambda logger: logger.warning("failed: %(value)r", {"value": value}))) == f"failed: {shown!r}" and told == ["fixture"]
    told.clear()
    field = json.loads(json.dumps(shown)) if field is None else field
    assert _fields({"event": "fixture", "held": value}) == {"event": "fixture", "held": field} and told == ["fixture"]


_Pair = namedtuple("_Pair", "left right")


@dataclasses.dataclass(frozen=True)
class _Outcome:
    error: Exception


class _Listed(dict):
    """A dict whose text shows what its items do not."""

    note: Any = None

    def __repr__(self) -> str:
        return f"_Listed({self.note!r})"


class _Text(str):
    """A text that prints another one."""

    note: Any = None

    def __repr__(self) -> str:
        return f"_Text({self.note!r})"

    __str__ = __repr__


class _Items(dict):
    """A dict with the text of a bare object: only its items show what it holds, and JSON would write them."""

    __repr__ = object.__repr__


class _Fault(Exception):
    """An exception that a weak reference can point to; a built-in one cannot be."""


class _ByAddress:
    """An object with Python's own text, which is its class and its address."""

    def __init__(self, held: Any) -> None:
        self.held = held


class _Spoken(_ByAddress):
    """Only its __str__ prints what it holds."""

    def __str__(self) -> str:
        return f"spoken: {self.held}"


class _Reaches(_ByAddress):
    """Its text prints what a call gives at that moment."""

    def __repr__(self) -> str:
        return f"_Reaches({self.held()!r})"


class _Time(datetime):
    """A time that prints another text."""

    note: Any = None

    def __str__(self) -> str:
        return f"_Time({self.note})"


class _Posing(str):
    """A module's name that says it is any other one."""

    __hash__ = lambda self: hash("urllib3.util.retry")  # type: ignore[assignment]  # noqa: E731
    __eq__ = lambda self, other: True  # type: ignore[assignment]  # noqa: E731


class _Reference(weakref.ref):
    def __repr__(self) -> str:
        return f"_Reference({self()!r})"


def _with(value: Any, **attributes: Any) -> Any:
    for name, attribute in attributes.items():
        setattr(value, name, attribute)
    return value


async def _failed_task(error: Exception) -> asyncio.Task:
    async def fail():
        raise error

    task = asyncio.create_task(fail())
    await asyncio.wait([task])
    assert task.exception() is error
    return task


async def _queue(error: Exception) -> asyncio.Queue:
    queue: asyncio.Queue = asyncio.Queue()
    queue.put_nowait(error)
    return queue


# An object whose own text prints the text of an exception, which it holds, reaches through its class, a function or a
# weak reference, or makes only then; and its class as a line names it.
OBJECTS = {
    "deque": (lambda error: deque([error]), "collections.deque"),
    "values": (lambda error: {"a": error}.values(), "dict_values"),
    "items": (lambda error: {"a": [error]}.items(), "dict_items"),
    "chain-map-covered": (lambda error: ChainMap({"a": 1}, {"a": error}), "collections.ChainMap"),
    "user-list": (lambda error: UserList([error]), "collections.UserList"),
    "user-dict": (lambda error: UserDict(a=error), "collections.UserDict"),
    "mapping-proxy": (lambda error: MappingProxyType({"a": error}), "mappingproxy"),
    "named-tuple": (lambda error: _Pair(1, error), f"{__name__}._Pair"),
    "dict-subclass": (lambda error: _with(_Listed(a=1), note=error), f"{__name__}._Listed"),
    "text-subclass": (lambda error: _with(_Text("a"), note=error), f"{__name__}._Text"),
    "time-subclass": (lambda error: _with(_Time(2026, 12, 23), note=error), f"{__name__}._Time"),
    "posing-class": (lambda error: type("Retry", (_Spoken,), {"__module__": _Posing("a")})(error), "[unknown class]"),
    "name-of-a-library's-class": (lambda error: type("Retry", (_Spoken,), {})(error), f"{__name__}.Retry"),
    "namespace": (lambda error: SimpleNamespace(error=error), "types.SimpleNamespace"),
    "dataclass": (_Outcome, f"{__name__}._Outcome"),
    "own-str": (_Spoken, f"{__name__}._Spoken"),
    "partial": (lambda error: functools.partial(print, error), "functools.partial"),
    "bound-method": (lambda error: UserList([error]).copy, "method"),
    "slice": (lambda error: slice(error), "slice"),
    "task": (lambda error: asyncio.run(_failed_task(error)), "_asyncio.Task"),
    "queue": (lambda error: asyncio.run(_queue(error)), "asyncio.queues.Queue"),
    "record": (lambda error: logging.LogRecord("n", 40, "p", 1, error, None, None), "logging.LogRecord"),
    "traceback": (traceback.TracebackException.from_exception, "traceback.TracebackException"),
    "closure": (lambda error: _Reaches(lambda: error), f"{__name__}._Reaches"),
    "weak-reference": (lambda error: _Reaches(weakref.ref(error)), f"{__name__}._Reaches"),
    "weak-reference-subclass": (_Reference, f"{__name__}._Reference"),
    "weak-proxy": (weakref.proxy, "weakref.ProxyType"),
    "made-when-printed": (lambda error: _Reaches(functools.partial(type(error), *error.args)), f"{__name__}._Reaches"),
    "attribute-of-its-class": (lambda error: type("Last", (_Outcome,), {"__init__": lambda self: None, "error": error})(), f"{__name__}.Last"),
    "default-of-its-class": (lambda error: dataclasses.make_dataclass("Row", [("error", Any, error)], module=__name__)(), f"{__name__}.Row"),
}


@pytest.mark.parametrize(("make", "kind"), OBJECTS.values(), ids=OBJECTS)
def test_an_object_is_shown_as_its_class_whatever_its_text_prints_and_tells_the_owner_of_a_secret(make, kind, told):
    error = _Fault(f"{MARKER} {SECRET}")
    value, shown = make(error), f"<{kind} object>"
    assert MARKER in f"{value!r} {value}"  # what a handler would print of it
    lines = {"argument": f"case {shown}", "one of two": f"case {shown} 1", "by name": f"case {shown}", "message": shown, "field": "case"}
    for way, emit in _ways(value).items():
        told.clear()
        (line,) = _written(emit)
        assert line["message"] == lines[way] and line.get("held", shown) == shown and told == ["fixture"], way
    # In a container, and as a name where it can be one.
    assert _message(_outputs(lambda logger: logger.warning("%s", [{"a": (value,)}]))) == str([{"a": (shown,)}])
    with suppress(TypeError):
        assert _fields({value: 1}) == {shown: 1}


def test_a_value_that_hides_a_part_of_itself_in_its_text_is_not_opened():
    # Each is made from a container or a text, and its own text leaves out what a look at its parts would show.
    address = make_url(f"postgresql+psycopg://qcai:{MARKER}@db/qcai")
    assert isinstance(address, tuple) and MARKER in tuple(address) and MARKER not in f"{address} {address!r}"
    masked = type("Masked", (str,), {"__str__": lambda self: "***", "__repr__": lambda self: "***"})(MARKER)
    for value, kind in ((address, "sqlalchemy.engine.url.URL"), (masked, f"{__name__}.Masked"), (_Items(a=MARKER), f"{__name__}._Items")):
        for emit in _ways(value).values():
            assert f"<{kind} object>" in json.dumps(_written(emit))


class _Fails:
    """An object of which nothing can be read: each of its own methods fails."""

    def _fail(self, *_: Any) -> Any:
        raise ValueError(MARKER)

    __str__ = __repr__ = __len__ = __bool__ = __eq__ = __iter__ = __getitem__ = _fail
    __class__ = property(_fail)  # type: ignore[assignment]
    __hash__ = object.__hash__


class _NoHash(type):
    """The class of classes that can be neither hashed nor compared."""

    __hash__ = None  # type: ignore[assignment]

    def __eq__(cls, other: object) -> bool:
        raise ValueError(MARKER)


class _FailingMapping(UserDict):
    def __len__(self) -> int:
        raise ValueError(MARKER)


def _gone() -> Any:
    proxy = weakref.proxy(UserList())
    gc.collect()
    return proxy


FAILING = {
    "every-method": (_Fails, f"{__name__}._Fails"),
    "class-without-hash": (_NoHash("Odd", (), {}), f"{__name__}.Odd"),
    "class-without-names": (_Unreadable("Unreadable", (), {}), f"{__name__}.Unreadable"),
    "class-that-answers-nothing": (_Silent("Silent", (list,), {}), f"{__name__}.Silent"),
    "mapping-without-length": (lambda: _FailingMapping.__new__(_FailingMapping), f"{__name__}._FailingMapping"),
    "dead-weak-proxy": (_gone, "weakref.ProxyType"),
}


@pytest.mark.parametrize(("make", "kind"), FAILING.values(), ids=FAILING)
def test_a_value_that_cannot_be_read_costs_neither_the_line_nor_the_caller(make, kind, told):
    value, shown = make(), f"<{kind} object>"
    error = KeyError(f"{MARKER} {SECRET}")
    for held, expected in ((value, shown), ([value, error, 2], [shown, "KeyError", 2])):
        for way, emit in _ways(held).items():
            told.clear()
            (line,) = _written(emit)
            text = json.dumps(line["held"]) if way == "field" else line["message"]
            assert (json.dumps(expected) if way == "field" else str(expected)) in text and told == ["fixture"] * (held is not value), way


def test_a_class_is_shown_by_its_name(told):
    speaks = type("Speaks", (type,), {"__repr__": lambda cls: f"{MARKER} {SECRET}"})
    kind = speaks("Kind", (), {})
    assert _message(_outputs(lambda logger: logger.warning("%s %s", kind, KeyError))) == f"<class '{__name__}.Kind'> <class 'KeyError'>"
    assert told == ["fixture"]
    # A metaclass that answers with another name is not asked, and a module that is not a text is left out with its own text.
    lies = type("Lies", (type,), {"__getattribute__": lambda cls, name: MARKER if name in ("__module__", "__qualname__") else type.__getattribute__(cls, name)})
    kind = lies("Kind", (), {})
    assert _fields({"held": [kind, kind()]}) == {"held": [f"<class '{__name__}.Kind'>", f"<{__name__}.Kind object>"]}
    odd = type("Odd", (), {"__module__": KeyError(MARKER)})
    assert _fields({"held": [odd, odd()]}) == {"held": ["<class '[unknown class]'>", "<[unknown class] object>"]}


def test_a_line_shows_the_values_that_it_knows(told):
    class Loud(int):
        def __repr__(self) -> str:
            return f"{MARKER} {SECRET}"

        __str__ = __repr__

    class Part(Fraction):
        __str__ = __repr__ = Loud.__repr__

    @Integral.register
    class Count:
        """A whole number of a library's own kind."""

        def __int__(self) -> int:
            return 8

    @Integral.register
    class NoNumber:
        """One that cannot be read."""

        def __int__(self) -> int:
            raise ValueError(MARKER)

        __str__ = Loud.__repr__

    def upgrade() -> None:
        """The function of a migration, which its step names."""

    revision = SimpleNamespace(module=SimpleNamespace(upgrade=upgrade), revision="0002", _versioned_down_revisions=("0001",), doc="ledger")
    day = datetime(2026, 12, 23, 15, 30, tzinfo=UTC)
    plain = ["text", 1, 1.5, True, None, b"raw", 2j, Decimal("1.50"), [1, (2, {"a": {3}})], {1: "one", (1, 2): frozenset([4])}]
    left_out: list[Any] = []
    shown = log_redaction.by_class(plain, left_out)
    assert shown == plain and shown is not plain and left_out == []
    for value, expected in (
        (day, "2026-12-23 15:30:00+00:00"), (day.date(), "2026-12-23"), (day.time(), "15:30:00"), (timedelta(minutes=90), "1:30:00"),
        (UUID(int=1), "00000000-0000-0000-0000-000000000001"), (PurePosixPath("a/b"), "a/b"), (PureWindowsPath("a"), "a"), (Path("a"), "a"),
        (HTTPStatus.NOT_FOUND, 404), (Loud(7), 7), (Count(), 8), (Fraction(1, 4), 0.25),
        # The texts of a library that an operator needs: a rate limit, the retries of a request and a migration's step.
        *((limits.parse(f"30/{span}"), f"30 per 1 {span}") for span in ("second", "minute", "hour", "day", "month", "year")),
        (Retry(total=2), "Retry(total=2, connect=None, read=None, redirect=None, status=None)"),
        (StampStep(None, "0001", True, True, None), "stamp_revision  -> 0001"), (RevisionStep(None, revision, True), "upgrade 0001 -> 0002, ledger"),
    ):
        result = log_redaction.by_class(value, [])
        assert result == expected and type(result) is type(expected), value
    # A number whose own text holds a secret shows its value, or its class where it has none, and the owner is told.
    for value, expected in ((Loud(7), 7), (Part(1, 4), 0.25), (NoNumber(), f"<{__name__}.{NoNumber.__qualname__} object>")):
        told.clear()
        assert _fields({"held": value}) == {"held": expected} and told == ["fixture"], value
    assert _message(_outputs(lambda logger: logger.warning("%d of %s", Loud(7), HTTPStatus.NOT_FOUND))) == "7 of 404"


def test_of_a_library_only_the_named_classes_show_their_text(told):
    # Beside its retries urllib3 keeps each failed try, whose text prints the address and the exception.
    retries = Retry(total=2).increment("GET", f"/{MARKER}", error=KeyError(f"{MARKER} {SECRET}"))
    assert MARKER in repr(retries.history)
    line = _message(_outputs(lambda logger: logger.warning("%s after %s", retries, retries.history)))
    assert line == f"{retries} after {('<urllib3.util.retry.RequestHistory object>',)}" and told == ["fixture"]
    # Each named class is one of its library's, so an update that moves or renames one is seen here.
    for module, name in log_redaction._WRITTEN_BY_NAME:
        kind = getattr(importlib.import_module(module), name)
        assert (kind.__module__, kind.__qualname__) == (module, name)


def test_a_value_that_another_thread_changes_meanwhile_costs_no_line(told, monkeypatch):
    def changed(*_: Any) -> Any:
        raise RuntimeError("dictionary changed size during iteration")

    monkeypatch.setattr(log_redaction, "islice", changed)
    for value, kind in ((_Listed(a=1), "_Listed"), (_Pair(1, 2), "_Pair")):
        told.clear()  # what comes after it is still searched
        (line,) = _written(lambda logger: logger.error("case %s", [value, KeyError(SECRET)]))
        assert line["message"] == f"case {[f'<{__name__}.{kind} object>', 'KeyError']}" and told == ["fixture"]


def test_a_message_takes_from_a_mapping_the_items_it_names(told):
    error = KeyError(f"{MARKER} {SECRET}")
    for arguments, whole in (
        ({"a": 1, "b": error}, "{'a': 1, 'b': 'KeyError'}"), (ChainMap({"a": 1}, {"a": error}), "<collections.ChainMap object>"),
        (UserDict({"a": 1, error: 2}), "<collections.UserDict object>"), (defaultdict(int, a=1, b=error), "{'a': 1, 'b': 'KeyError'}"),
    ):
        told.clear()
        assert _message(_outputs(lambda logger: logger.warning("%(a)s of 2", arguments))) == "1 of 2" and told == ["fixture"]
        # A message can print the mapping itself as well.
        assert _message(_outputs(lambda logger: logger.warning("%s: %(a)s", arguments))) == f"{whole}: 1"
    fault = _Fault(MARKER)
    for arguments, shown in ((ChainMap({"b": [error]}), "['KeyError']"), (_Items(b=error), "KeyError"),
                             (weakref.WeakValueDictionary(b=fault), f"{__name__}._Fault")):
        assert _message(_outputs(lambda logger: logger.warning("%(b)s", arguments))) == shown
    assert _message(_outputs(lambda logger: logger.warning("%(a)s %(b)s", _Defaults()))) == "1 default"
    # A mapping handed over with the record itself, and an empty one.
    record = logging.Logger("qcai.test").makeRecord("qcai.test", logging.ERROR, __file__, 1, "%(a)s", {"a": error}, None)
    assert record.getMessage() == "KeyError" and _message(_outputs(lambda logger: logger.warning("%s", {}))) == "{}"
    # What the message asks for is not there: the message is lost, the notice to the owner is not.
    told.clear()
    for message, argument in (("%(c)s", {"a": error}), ("%d", SECRET), (f"{SECRET} %d", "a")):
        told.clear()
        assert _message(_outputs(lambda logger: logger.warning(message, argument))) == "[log message withheld: redaction failed]"
        assert told == ["fixture"], message


def test_a_record_tells_an_owner_once_for_its_message_and_once_for_its_fields(told):
    cause = KeyError(f"{MARKER} {SECRET}")
    error = _chained(RuntimeError(f"{MARKER} {SECRET}"), cause)
    held = [error, cause, {"a": (error, UserList([cause]))}, SECRET]
    shown = ["RuntimeError", "KeyError", {"a": ["RuntimeError", "<collections.UserList object>"]}, log_redaction.REDACTED]
    trace = (RuntimeError, error, None)
    (line,) = _written(lambda logger: logger.error("%s %s", held, f"key {SECRET}", exc_info=trace))
    assert line["message"].startswith("['RuntimeError', 'KeyError', ") and line["message"].endswith("\nRuntimeError") and told == ["fixture"]
    told.clear()
    (line,) = _written(lambda logger: logger.error("case", extra={FIELDS: {"held": held, "again": held, "text": SECRET}}))
    assert (line["held"], line["again"], line["text"]) == (shown, shown, log_redaction.REDACTED) and told == ["fixture"]
    told.clear()
    _written(lambda logger: logger.error("%s", held, exc_info=trace, extra={FIELDS: {"held": held}}))
    assert told == ["fixture"] * 2
    # Wherever the text is: a note, another exception's argument, a text that only repr prints, or next to an exception
    # that cannot be read.
    # The value of a credential header, which a line replaces, counts as well.
    failing = type("Failing", (Exception,), {"__str__": lambda self: self.missing})(SECRET)
    unreadable = type("Unreadable", (Exception,), dict.fromkeys(("__cause__", "__context__", "__notes__", "__str__", "__repr__"), property(lambda self: _raise(ValueError(MARKER)))))()
    hides = {"__iter__": _raise, "items": _raise, "__repr__": object.__repr__}
    for value in ({"x-api-key": SECRET}, type("Rows", (list,), hides)([SECRET]), type("Row", (dict,), hides)(a=SECRET), _noted(SECRET),
                  _with(KeyError(), __notes__=[_Fails(), SECRET]), RuntimeError(ExceptionGroup("a", [KeyError(SECRET)])), failing, ExceptionGroup("a", [_chained(ValueError(), cause)]),
                  [unreadable, KeyError(SECRET)], [KeyError(SECRET), unreadable], ExceptionGroup("a", [unreadable, _chained(ValueError(), cause)])):
        told.clear()
        assert _written(lambda logger: logger.error("case %s", value)) and told == ["fixture"], value
    context, hidden = KeyError(), KeyError()
    context.__context__ = hidden.__context__ = KeyError(SECRET)
    hidden.__suppress_context__ = True
    empty = type("Empty", (Exception,), {"__len__": lambda self: 0})(SECRET)
    for value, owners in ((context, ["fixture"]), (hidden, []), (_chained(KeyError(), empty), ["fixture"])):
        told.clear()
        assert _written(lambda logger: logger.error("case %s", value)) and told == owners
    # A record that another factory made: its traceback is formatted with the line.
    told.clear()
    assert log_redaction.traceback_text((KeyError, KeyError(f"{MARKER} {SECRET}"), None)) == "KeyError" and told == ["fixture"]
    # A listener that fails stops neither the line nor the others.
    log_redaction._listeners["fixture"].insert(0, _raise_plain)
    told.clear()
    assert _written(lambda logger: logger.error("case %s", SECRET)) and told == ["fixture"]
    # A call that names no value keeps its owner uninformed.
    told.clear()
    assert _written(lambda logger: logger.error("case %s", [_ByAddress(cause), "KeyError"])) and told == []


def test_a_listener_held_weakly_is_told_while_its_object_lives(told):
    # The gateway registers a method of its own in this way (app/gateway/gateway.py).
    class Holder:
        def __init__(self) -> None:
            self.owners: list[str] = []

        def notice(self, owner: str) -> None:
            self.owners.append(owner)

    holder = Holder()
    log_redaction.add_secret_listener("fixture", weakref.WeakMethod(holder.notice))
    assert _written(lambda logger: logger.error("case %s", SECRET)) and holder.owners == told == ["fixture"]
    # Its object is gone: the others are still told, and the next registration drops it.
    del holder
    gc.collect()
    told.clear()
    assert _written(lambda logger: logger.error("case %s", SECRET)) and told == ["fixture"]
    log_redaction.add_secret_listener("fixture", told.append)
    assert len(log_redaction._listeners["fixture"]) == 2


def test_an_access_line_tells_the_owner_and_masks_its_message_and_arguments(told):
    # Uvicorn's access log keeps its arguments, so its lines take a way of their own through the record factory.
    path = f"/content/course?key={SECRET}"
    for message, arguments, shown in (
        ('%s - "%s"', ("203.0.113.7", path), ('%s - "%s"', ("203.0.113.7", "/content/course?key=[REDACTED]"))),
        (f'%s - "%s" {SECRET}', ("203.0.113.7", "/health"), ('%s - "%s" [REDACTED]', ("203.0.113.7", "/health"))),
    ):
        told.clear()
        record = logging.Logger("uvicorn.access").makeRecord("uvicorn.access", logging.INFO, __file__, 1, message, arguments, None)
        assert (record.msg, record.args) == shown and told == ["fixture"]


def test_an_object_that_logs_itself_when_it_is_printed_gives_two_lines(told):
    logger = logging.Logger("qcai.test")

    class Logs:
        def __str__(self) -> str:
            logger.error("printed %s", self)
            return f"{MARKER} {SECRET}"

    stream = io.StringIO()
    logger.addHandler(_with(JsonLineHandler(stream), formatter=JsonLineFormatter()))
    logger.error("case %s", Logs())
    shown = f"<{__name__}.{Logs.__qualname__} object>"
    assert [json.loads(line)["message"] for line in stream.getvalue().splitlines()] == [f"printed {shown}", f"case {shown}"] and told == ["fixture"]


def test_a_line_that_an_object_s_own_text_logs_tells_the_owner_as_any_other_does(told):
    logger = logging.Logger("qcai.test")
    logger.addHandler(_with(JsonLineHandler(stream := io.StringIO()), formatter=JsonLineFormatter()))

    class Client:
        def __repr__(self) -> str:
            return f"Client({SECRET})"

    class Loads:
        def __repr__(self) -> str:
            logger.warning("client %s", Client())
            return "loaded"

    class Endless(Client):
        def __repr__(self) -> str:
            logger.warning("next %s", Endless())
            return "printed"

    logger.warning("case %s", Loads())
    # Both texts of the object are read, and each logs its line.
    assert told == ["fixture"] * 2 and len(stream.getvalue().splitlines()) == 3
    told.clear()
    logger.warning("case %s", Endless())
    assert told == [] and len(stream.getvalue().splitlines()) == 3 + 1 + 2 + 4 + 8
    logger.warning("case %s", Client())
    assert told == ["fixture"]


def test_what_a_search_has_read_is_told_whatever_ends_it(told, monkeypatch):
    def hidden(values: Any) -> Any:
        for _ in values:
            yield f"{MARKER} {SECRET}"
            raise RuntimeError(MARKER)

    monkeypatch.setattr(log_redaction, "_hidden_texts", hidden)
    (line,) = _written(lambda logger: logger.error("case %s", object()))
    assert line["message"] == "case <object object>" and told == ["fixture"]


def test_no_object_is_printed_for_the_search_when_nobody_listens(told):
    log_redaction._listeners.clear()
    printed: list[int] = []
    quiet = type("Quiet", (), {"__str__": lambda self: printed.append(1) or "a"})
    assert _written(lambda logger: logger.error("case %s", quiet())) and printed == [] and told == []


def test_a_search_copies_no_more_of_a_value_than_it_reads():
    # In a process of its own: a tracer that already runs would count the large value itself, and is not this test's to stop.
    code = """
import tracemalloc
from app.core import log_redaction
log_redaction._MOST_SEARCHED = 50
held = [None] * 2_000_000
tracemalloc.stop()
tracemalloc.start()
parts = [*log_redaction._parts([held])]
print(parts == [None], tracemalloc.get_traced_memory()[1] < 5_000_000)
"""
    assert _run(["-c", code], _environment("sqlite://", PYTHONPATH=str(API_ROOT))) == (0, "True True\n")


def _in_itself(held: Any) -> list[Any]:
    value: list[Any] = [held]
    value.insert(0, value)
    return value


def _named_in_itself(held: Any) -> dict[str, Any]:
    value = {"first": None, "second": held}
    value["first"] = value
    return value


def _in_each_other(held: Any) -> list[Any]:
    value: list[Any] = []
    value.append((value, held))
    return value


def _shared(held: Any) -> list[Any]:
    child = [held]
    return [child, child, {"a": child}]


def _nested(held: Any, depth: int) -> list[Any]:
    for _ in range(depth):
        held = [held]
    return held


# A value whose parts lead back to it, and what a line shows of it. One that only repeats a part is shown in full.
IN_THEMSELVES = {
    "list": (_in_itself, lambda held: ["[list withheld: it is inside itself]", held]),
    "dict": (_named_in_itself, lambda held: {"first": "[dict withheld: it is inside itself]", "second": held}),
    "two": (_in_each_other, lambda held: [("[list withheld: it is inside itself]", held)]),
    "shared": (_shared, _shared),
}


@pytest.mark.parametrize(("hold", "show"), IN_THEMSELVES.values(), ids=IN_THEMSELVES)
def test_a_container_inside_itself_costs_neither_the_line_nor_the_caller(hold, show, told):
    for held, named in ((KeyError(f"{MARKER} {SECRET}"), "KeyError"), (1, 1)):
        value, shown, owners = hold(held), show(named), ["fixture"] * (named != 1)
        for way, emit in _ways(value).items():
            told.clear()
            (line,) = _written(emit)
            expected = {"argument": f"case {shown}", "one of two": f"case {shown} 1", "by name": f"case {shown}", "message": str(shown), "field": "case"}
            assert line["message"] == expected[way] and told == owners, way
        assert (line["held"], line["a"]) == (json.loads(json.dumps(shown)), 1)


def test_a_value_is_bounded_whatever_its_shape(monkeypatch, told):
    error, much = KeyError(f"{MARKER} {SECRET}"), "it has too many items]"
    assert _fields({"a": [*range(10_000)], "b": [*range(10_001)]}) == {"a": [*range(10_000)], "b": f"[list withheld: {much}"}
    monkeypatch.setattr(log_redaction, "_MOST_ITEMS", 500)
    # Shared parts, which a text repeats: this one would name the exception 262,144 times.
    value: Any = [error]
    for _ in range(18):
        value = [value, value]
    text = json.dumps(_fields({"held": value}))
    assert told == ["fixture"] and 100 < text.count("KeyError") < 500 and text.count(much) < 500
    # Each field, and each argument, has its own room, and so has the rest of a container.
    few, many = [*range(400)], [*range(501)]
    assert _fields({"a": few, "b": many, "c": few, "d": [many, few, few, 1]}) == {
        "a": few, "b": f"[list withheld: {much}", "c": few, "d": [f"[list withheld: {much}", few, f"[list withheld: {much}", 1]}
    assert _message(_outputs(lambda logger: logger.warning("%s %s", {*many}, tuple(few)))) == f"[set withheld: {much} {tuple(few)}"
    pairs = {str(number): 1 for number in few}
    assert _fields({"a": [pairs, [1]], "b": OrderedDict.fromkeys(many)}) == {"a": [pairs, [1]], "b": f"[collections.OrderedDict withheld: {much}"}
    # So many containers deep.
    assert _fields({"held": _nested(1, 20)}) == {"held": _nested(1, 20)}
    for depth in (21, 100_000):
        assert _fields({"held": _nested(1, depth)}) == {"held": _nested("[list withheld: it lies too deep]", 20)}


def test_what_a_line_withholds_is_searched_for_a_secret_up_to_a_bound(monkeypatch, told):
    error = KeyError(f"{MARKER} {SECRET}")
    repeated: Any = error
    for _ in range(30):
        repeated = [repeated, repeated]
    for held in (repeated, _nested(error, 900), [*range(20_000), error], [error, *range(100_000)], {"a": [*range(20_000)], "b": [[SECRET]]}, {**dict.fromkeys(range(20_000)), error: 1}):
        told.clear()
        assert _fields({"held": held}) and told == ["fixture"]
    # Of a value that a line withholds, the first 100,000 parts, itself included.
    for before, owners in ((99_998, ["fixture"]), (99_999, []), (100_000, [])):
        told.clear()
        assert _fields({"held": [*range(before), error]}) and told == owners, before
    monkeypatch.setattr(log_redaction, "_MOST_SEARCHED", 50)
    for held in ([*range(10_000), error], _nested(error, 900), [[number] for number in range(30)], [dict.fromkeys(range(10_000)), [1], [2]]):
        assert len([*log_redaction._parts([held, held])]) <= 50
    told.clear()
    assert _fields({"held": [*range(20_000), error]}) and told == [] and _fields({"held": [*range(20_000)], "a": error}) and told == ["fixture"]


def test_json_writes_every_plain_value():
    held = {
        "numbers": ([float("nan"), float("inf"), -float("inf"), 1.5, 10**400, 10**5000, Decimal("1.50"), 2j],
                    ["nan", "inf", "-inf", 1.5, 10**400, "[int withheld: it has too many digits]", "1.50", "2j"]),
        "kinds": (({1}, b"raw", frozenset(), True, None, ("a", "b", "c")), ["{1}", "b'raw'", "frozenset()", True, None, ["a", "b", "c"]]),
        # Names of more than one kind cannot be sorted as they are.
        "names": ({1: 1, "b": 2, None: 3, 2.5: 4, (1, 2): 5, frozenset([6]): 6}, {"1": 1, "b": 2, "null": 3, "2.5": 4, "[1, 2]": 5, "frozenset({6})": 6}),
        "truth": ({True: 1, float("nan"): 2}, {"true": 1, "nan": 2}),
        "same": ({1: 1, "1": 2, "b": 3}, {"1": _SAME, "b": 3}),
    }
    assert _fields({name: value for name, (value, _) in held.items()}) == {name: shown for name, (_, shown) in held.items()}


def test_a_secret_registered_meanwhile_stops_no_line(told, monkeypatch):
    # The gateway registers a key each time it reads one, in whichever thread asks for an answer.
    monkeypatch.setattr(log_redaction, "_secrets", {SECRET, *(f"known-secret-{number}" for number in range(300))})
    monkeypatch.setattr(log_redaction, "_owners", dict.fromkeys(log_redaction._secrets, "fixture"))
    ended = threading.Event()

    def register() -> None:
        for number in range(100_000):
            if ended.is_set():
                return
            log_redaction._secrets.discard(f"new-secret-{number - 1}")
            log_redaction._owners.pop(f"new-secret-{number - 1}", None)
            log_redaction.install_log_redaction([f"new-secret-{number}"], owner="fixture")

    interval, end = sys.getswitchinterval(), time.monotonic() + 5
    sys.setswitchinterval(1e-6)
    thread = threading.Thread(target=register)
    thread.start()
    try:
        for lines in range(1, 51):
            assert _written(lambda logger: logger.error("case %s", SECRET))[0]["message"] == f"case {log_redaction.REDACTED}"
            if time.monotonic() > end:  # both threads on one processor
                break
    finally:
        ended.set()
        thread.join()
        sys.setswitchinterval(interval)
    assert told == ["fixture"] * lines


def test_credentials_are_masked_in_each_text_and_the_line_stays_json(monkeypatch):
    monkeypatch.setattr(log_redaction, "_secrets", set())
    log_redaction.install_log_redaction(['pass"word\\1', "it's\\\"one\"", "it's\\one-1", "p\u00e4ssw\u00f6rd-1", "1234567890", "1234567890-abc", "short", None])
    masked = log_redaction.REDACTED
    # A character that JSON writes in another way, a number, and a mask next to a quotation mark.
    for text, shown in (
        ('a pass"word\\1 b', f"a {masked} b"), ("p\u00e4ssw\u00f6rd-1", masked), ("1234567890-abc, 1234567890", f"{masked}, {masked}"),
        ('GET "https://x.example/v1?key=abc" failed', f'GET "https://x.example/v1?key={masked}" failed'),
        ("GET /v1?key=abc", f"GET /v1?key={masked}"), ('X-Api-Key: "abc"', f'X-Api-Key: "{masked}"'), ("authorization: Bearer abc", f"authorization: Bearer {masked}"),
        ("Authorization: Basic abc", f"Authorization: Basic {masked}"), ("{b'authorization': b'Bearer abc'}", f"{{b'authorization': b'Bearer {masked}'}}"),
    ):
        assert _fields({"held": text, text: 1}) == {"held": shown, shown: 1}
        (line,) = _written(lambda logger: logger.error("case %s", text))
        assert line["message"] == f"case {shown}"
    assert _fields({"held": 1234567890, "a": [1.5, 12, "short"]}) == {"held": masked, "a": [1.5, 12, "short"]}
    # In the text of a container, which writes a backslash before a backslash or a quotation mark.
    for secret in ('pass"word\\1', "it's\\\"one\"", "it's\\one-1"):
        (line,) = _written(lambda logger: logger.error("%s %r", [secret, {"a": f"{secret} '"}], secret, extra={FIELDS: {"held": {secret}}}))
        assert line["message"].count(masked) == 3 and line["held"] in (f"{{'{masked}'}}", f'{{"{masked}"}}')
        assert not any(part in f"{line['message']} {line['held']}" for part in ("word", "one"))
    # The value of an entry that has a credential header's name, whatever its kind; also in the pairs of a server.
    for name in ("Authorization", "x-api-key", "X-Goog-Api-Key", "proxy-authorization"):
        assert _fields({name: "abc", "a": {name: ["abc"], "b": 1}}) == {name: masked, "a": {name: masked, "b": 1}}
        (line,) = _written(lambda logger: logger.error("%s", {name.encode(): b"abc", "b": [(name.encode(), b"abc"), (name, 5), (name, 5, 6)]}))
        assert line["message"] == f"{{{name.encode()!r}: '{masked}', 'b': [({name.encode()!r}, '{masked}'), ({name!r}, '{masked}'), ({name!r}, 5, 6)]}}"
        (line,) = _written(lambda logger: logger.error(f"%({name})s %(a)s", {name: "abc", "a": 1}))
        assert line["message"] == f"{masked} 1"
        assert _fields({name: None, "a": {name: False, "b": {name: ""}}}) == {name: None, "a": {name: False, "b": {name: masked}}}


def test_what_changes_while_a_line_is_made_is_not_shown():
    class Adds(Exception):
        """Its SQLSTATE, which a line names, changes the value that holds it."""

        @property
        def orig(self):
            held.append(KeyError(MARKER))
            named[len(named)] = inner[len(inner)] = KeyError(MARKER)

    held: list[Any] = [Adds(MARKER), 1]
    inner: dict[Any, Any] = {}
    named: dict[Any, Any] = {"a": held, "b": Adds(MARKER)}
    (line,) = _written(lambda logger: logger.error("case %s", held, extra={FIELDS: named}))
    adds = f"{__name__}.{Adds.__qualname__}"
    assert line["message"] == f"case ['{adds}', 1]" and (line["a"], line["b"]) == ([adds, 1, "KeyError"], adds) and len(named) > 2
    inner = {"a": Adds(MARKER), "b": 1}
    assert _fields({"held": inner}) == {"held": {"a": adds, "b": 1}} and len(inner) > 2

    # Another thread changes it all the time.
    changing: dict[str, Any] = {"a": [1], "b": 2}
    stop = threading.Event()

    def change():
        while not stop.is_set():
            changing["a"].append(KeyError(MARKER))
            changing[f"{len(changing) % 7}"] = KeyError(MARKER)
            changing["a"].pop()
            changing.pop("3", None)

    interval, end = sys.getswitchinterval(), time.monotonic() + 5
    sys.setswitchinterval(1e-6)
    thread = threading.Thread(target=change)
    thread.start()
    try:
        for _ in range(50):
            (line,) = _written(lambda logger: logger.error("case %s", changing, extra={FIELDS: {"held": changing}}))
            assert line["message"].startswith("case {'a': [1") and line["held"]["b"] == 2
            if time.monotonic() > end:
                break
    finally:
        stop.set()
        thread.join()
        sys.setswitchinterval(interval)


def _random_value(random: Random, error: Callable[[], Exception]) -> Any:
    """A structure of containers and objects that share parts, lead back to themselves and hold exceptions."""
    made: list[Any] = [[], {}, UserList(), UserDict(), _Outcome(None), 1, "text", None, error(), error(), _ByAddress([])]
    for _ in range(random.randint(1, 14)):
        some = [random.choice(made) for _ in range(random.randint(0, 3))]
        kind = random.randrange(12)
        if kind >= 10:
            made.append(error())
            continue
        with suppress(TypeError):  # what cannot be hashed is no key and in no set
            made.append((lambda: some, lambda: tuple(some), lambda: dict(zip(some, reversed(some))), lambda: {f"{n}": item for n, item in enumerate(some)},
                         lambda: UserList(some), lambda: _Outcome(some), lambda: {*some}, lambda: deque(some), lambda: ChainMap({"a": 1}, {"a": some}),
                         lambda: _Spoken(some))[kind]())
    for _ in range(random.randint(0, 6)):
        holder, item = random.choice(made), random.choice(made)
        if type(holder) in (list, UserList, deque):
            holder.append(item)
        elif type(holder) in (dict, UserDict):
            holder[f"{random.randrange(3)}"] = item
        elif type(holder) is _ByAddress:
            holder.held = item
    return random.choice(made[len(made) // 2:])


def _parts_of(value: Any) -> list[Any]:
    """The value, or what is in it when it is a container of Python's own, however deep."""
    parts, seen, waiting = [], {}, [value]
    while waiting:
        item = waiting.pop()
        if id(item) not in seen:
            seen[id(item)] = item
            if type(item) in (list, tuple, set, dict):
                waiting += [part for pair in item.items() for part in pair] if type(item) is dict else [*item]
            else:
                parts.append(item)
    return parts


def test_every_value_is_one_line_of_plain_values_and_tells_the_owner_of_a_secret_in_it(told):
    random, held = Random(9), 0
    for _ in range(600):
        value = _random_value(random, lambda: random.choice((KeyError, ValueError, _Fault))(f"{MARKER} {SECRET}"))
        assert {type(part) for part in _parts_of(log_redaction.by_class(value, []))} <= {int, str, type(None)}
        printed = any(SECRET in f"{part} {part!r}" for part in _parts_of(value))  # what Python would print of it
        held += printed
        for way, emit in _ways(value).items():
            told.clear()
            (line,) = _written(emit)
            assert told == ["fixture"] * printed and line["severity"] == "ERROR", way
    assert 200 < held < 500


def test_fields_in_a_subclass_of_dict_are_logged_by_their_items(told):
    error = KeyError(f"{MARKER} {SECRET}")
    assert _fields(_with(_Listed(a=1), note=error)) == {"a": 1} and told == []
    assert _fields(defaultdict(int, {"a": error, "b": 1})) == {"a": "KeyError", "b": 1} and told == ["fixture"]
    assert _fields(type("Own", (dict,), {"items": _raise, "__iter__": _raise})(a=1)) == {"a": 1}
    # Fields that are no dict are left out: nothing says what their names are.
    assert _fields(UserDict(a=1)) == _fields([("a", 1)]) == _fields(type("Says", (), {"__class__": dict})()) == {}  # type: ignore[arg-type]


def test_an_exception_as_the_name_of_a_field_is_named_by_class_and_never_replaces_another_field(told):
    one, two = KeyError(f"{MARKER} {SECRET}"), KeyError(MARKER)
    assert _fields({one: 1, "event": "fixture"}) == {"KeyError": 1, "event": "fixture"} and told == ["fixture"]
    assert _fields({(1, one): 1}) == {'[1, "KeyError"]': 1} and told == ["fixture"] * 2
    # Two names that read the same, as two exceptions or a text and an exception, in either order.
    assert _fields({one: 1, two: 2, "event": "fixture"}) == {"KeyError": _SAME, "event": "fixture"} and told == ["fixture"] * 3
    assert _fields({"KeyError": 1, one: 2}) == _fields({one: 2, "KeyError": 1}) == {"KeyError": _SAME} and told == ["fixture"] * 5
    assert _fields({2: 1, "2": 2}) == {"2": _SAME}
    # The entry's own names stay its own, and without an exception a field is what it was.
    assert _fields({"message": MARKER, "severity": one, "a": {"b": [1]}, 2: None}) == {"a": {"b": [1]}, "2": None}


def test_a_record_made_from_its_attributes_keeps_them():
    # As a queue or a socket handler makes one, and with nothing at all.
    assert (logging.makeLogRecord({}).msg, logging.makeLogRecord({"msg": "a"}).msg) == ("", "a")
    line = json.loads(JsonLineFormatter().format(logging.makeLogRecord({"msg": "a %s", "args": (1,), "levelno": logging.INFO})))
    assert (line["message"], line["logger"], line["severity"]) == ("a 1", None, "INFO")


def test_a_stack_has_no_source_lines():
    def emit(logger):
        logger.error("Slow call", stack_info=True) or "why-does-my-qubit-decohere, in this source line"

    outputs = _outputs(emit)
    _message(outputs)
    for output in outputs[:2]:
        assert "Stack (most recent call last):" in output and re.search(r'^  File "[^"]+", line \d+, in emit$', output, re.MULTILINE), output
        assert "stack_info=True" not in output and "logger.error" not in output
    assert format_stack(f"Stack (most recent call last):\n{MARKER}") == "Stack (most recent call last):"
    long = "".join(f'  File "a.py", line {line}, in f\n    {MARKER}\n' for line in range(1, 1001))
    assert _frame_lines(format_stack(long)) == 60 and "[940 frames left out]" in format_stack(long) and MARKER not in format_stack(long)


def test_a_traceback_the_caller_formatted_is_formatted_again_without_text():
    # Starlette formats a failed start-up inside its except clause, and uvicorn logs that text as the message.
    def emit(logger):
        try:
            _raise_group()
        except ExceptionGroup:
            logger.error(traceback.format_exc())

    message = _message(_outputs(emit, "uvicorn.error"))
    assert message.startswith("Traceback (most recent call last):\n") and _named(f"-\n{message}") == RAISERS[_raise_group]
    # Logged later, the exception is no longer at hand.
    formatted = "".join(traceback.format_exception(_caught(_raise_cause)))
    assert _message(_outputs(lambda logger: logger.error("Late: %s", formatted))) == f"Late:\n{WITHHELD}"
    group = "".join(traceback.format_exception(_caught(lambda: _raise(ExceptionGroup(MARKER, [ValueError(MARKER)])))))
    assert group.startswith("  + Exception Group Traceback")
    assert _message(_outputs(lambda logger: logger.error("Late:\n%s", group))) == f"Late:\n{WITHHELD}"


def _loop_messages(main) -> list[str]:
    """The messages asyncio's own error handler logs while main runs, with every output checked for the marker."""
    def emit(_logger):
        async def run():
            await main(asyncio.get_running_loop())
            for _ in range(3):
                gc.collect()
                await asyncio.sleep(0)

        asyncio.run(run())

    gc.collect()  # what an earlier test left behind is reported now, not among these messages
    outputs = _outputs(emit, "asyncio")
    assert all(MARKER not in output for output in outputs), outputs
    entries = [json.loads(line) for line in outputs[-1].splitlines()]
    return [entry["message"] for entry in entries if entry["severity"] == "ERROR"]  # debug mode also warns of a slow step


def test_asyncio_s_messages_keep_the_task_and_drop_the_exception_the_result_and_the_arguments():
    async def failing_task():
        raise ValueError(MARKER)

    async def lost_task(loop):
        loop.create_task(failing_task())
        await asyncio.sleep(0)

    async def lost_future(loop):
        loop.create_future().set_exception(ValueError(MARKER))

    async def failing_callback(loop):
        loop.set_debug(True)  # only then does Python 3.13 print a callback's arguments, and where it was scheduled
        loop.call_soon(int, MARKER)
        await asyncio.sleep(0)

    async def context_values(loop):
        done = loop.create_future()
        done.set_result(MARKER)
        loop.call_exception_handler({"message": "Unclosed session", "future": done})
        failed = loop.create_future()
        failed.set_exception(KeyError(MARKER))
        loop.call_exception_handler({"message": "Unclosed session", "future": failed})
        failed.exception()

    (message,) = _loop_messages(lost_task)
    lines = message.splitlines()
    assert lines[0] == "Task exception was never retrieved" and "failing_task() done, defined at " in lines[1] and __file__ in lines[1]
    assert lines[2] == "Traceback (most recent call last):" and lines[-1] == "ValueError" and lines[-2].endswith("in failing_task")
    (message,) = _loop_messages(lost_future)
    assert message.splitlines() == ["Future exception was never retrieved", "future: <Future finished", "ValueError"]
    (message,) = _loop_messages(failing_callback)
    assert message.startswith("Exception in callback int\nTraceback") and message.endswith("\nValueError")
    assert _loop_messages(context_values) == ["Unclosed session\nfuture: <Future finished"] * 2
    # A callback whose repr is a text, and one on a future the task waits for.
    for shown in (f"cb=[{MARKER}]", f"wait_for=<Future pending {MARKER}>"):
        assert message_text("asyncio", f"Task was destroyed but it is pending!\ntask: <Task pending {shown}>").endswith("\ntask: <Task pending")


def test_a_library_that_merges_the_text_into_its_message_loses_it():
    # google-auth's background refresh and pinecone's plugin loading log f"...: {error}".
    assert _message(_outputs(lambda logger: logger.error(f"Background refresh failed due to: {MARKER}"),
                             "google.auth._refresh_worker")) == "Background refresh failed due to"
    assert message_text("pinecone.utils.plugin_aware", f"Error loading plugins: {MARKER}") == "Error loading plugins"
    assert message_text("pinecone_plugin_interface.logging", f"Error loading plugin: {MARKER}") == "Error loading plugin"
    # websockets hands over the text of a failed broadcast as an argument.
    assert _message(_outputs(lambda logger: logger.warning("skipped broadcast: failed to write message: %s", f"ValueError: {MARKER}"),
                             "websockets.server")) == "skipped broadcast: failed to write message"
    assert message_text("websockets.server", "opening handshake failed: a") == "opening handshake failed: a"
    # Every other logger keeps its message, colons and brackets included.
    for name in ("qcai.api", "uvicorn.error", "google.auth.transport", "pineconeish"):
        assert message_text(name, "Exception in ASGI application (a: b) result=1\n") == "Exception in ASGI application (a: b) result=1\n"


def test_a_captured_warning_keeps_its_place_and_category():
    def emit(_logger):
        # pydantic warns with the value it could not serialise; Python then adds the source line.
        warned = UserWarning(f"Expected `int` but got `{MARKER}`")
        logging._showwarning(warned, UserWarning, __file__, 12)

    assert _message(_outputs(emit, "py.warnings")) == f"{__file__}:12: UserWarning"
    assert message_text("py.warnings", MARKER) == "[warning text withheld]"


def test_the_hooks_replace_python_s_own_printers_and_nobody_else_s(tmp_path):
    # A process that configures no logging: a command that prints its result, or a migration.
    script = tmp_path / "command.py"
    script.write_text(textwrap.dedent(f"""
        import logging, sys, threading, warnings
        kept = lambda *args, **more: None
        if sys.argv[1] == "theirs":
            sys.excepthook = threading.excepthook = sys.unraisablehook = warnings.showwarning = logging.Handler.handleError = kept
        from app.core.log_redaction import install_log_redaction
        with warnings.catch_warnings(record=True) as recorded:
            install_log_redaction()  # as a key read inside pytest.warns does
            warnings.warn("{MARKER}")
        install_log_redaction()
        install_log_redaction()
        hooks = [sys.excepthook, threading.excepthook, sys.unraisablehook, warnings.showwarning, logging.Handler.handleError]
        print([hook is kept for hook in hooks], [hook.__module__ for hook in hooks], len(recorded))
        warnings.showwarning("{MARKER}", UserWarning, "called.py", 3, file=None, line="{MARKER}")
        warnings.warn("Expected a number but got {MARKER}", FutureWarning)
        raise LookupError("{MARKER}")
    """), encoding="utf-8")
    environment = _environment("sqlite://", PYTHONPATH=str(API_ROOT))
    assert _run([str(script), "theirs"], environment)[1].startswith(f"{[True] * 5}")
    code, output = _run([str(script), "ours"], environment)
    assert code == 1 and output.startswith(f"{[False] * 5} {['app.core.exception_text'] * 5} 1\n")
    assert "\ncalled.py:3: UserWarning\n" in output
    assert re.search(r"^.*command\.py:\d+: FutureWarning$", output, re.MULTILINE) and output.rstrip().endswith("\nLookupError")


class _BrokenStream(io.StringIO):
    def write(self, _):
        raise OSError(MARKER)


def test_a_hook_never_raises_and_a_thread_that_ends_itself_is_not_reported(monkeypatch):
    # Python prints the original exception, with its text, when its hook raises.
    for stream in (_BrokenStream(), None):
        monkeypatch.setattr(sys, "stderr", stream)
        exception_text._uncaught(ValueError, ValueError(MARKER), None)
    monkeypatch.setattr(sys, "stderr", stderr := io.StringIO())
    for error in (SystemExit(MARKER), ValueError(MARKER)):
        exception_text._uncaught_in_thread(threading.ExceptHookArgs((type(error), error, None, None)))
    assert stderr.getvalue() == "Exception in thread ?:\nValueError\n"


# --- An error inside a handler ---


class _FieldRaises:
    def __repr__(self):
        raise ValueError(MARKER)

    def __str__(self):
        raise ValueError(MARKER)


@pytest.mark.parametrize("handler", [JsonLineHandler, logging.StreamHandler], ids=["json", "standard"])
def test_an_error_inside_a_handler_is_reported_without_the_text_or_the_message(monkeypatch, handler):
    stderr = io.StringIO()
    monkeypatch.setattr(sys, "stderr", stderr)
    item = handler(_BrokenStream())
    item.setFormatter(JsonLineFormatter())
    record = logging.getLogger("qcai.test.handler").makeRecord(
        "qcai.test.handler", logging.ERROR, __file__, 7, f"the question was {MARKER}", (), None, extra={FIELDS: {"value": MARKER}})
    item.handle(record)
    lines = stderr.getvalue().splitlines()
    assert MARKER not in stderr.getvalue() and "raise " not in stderr.getvalue()
    assert lines[0] == "--- Logging error ---" and "OSError" in lines
    assert lines[-1] == f'Logged by qcai.test.handler from "{__file__}", line 7'
    stderr.truncate(0)
    monkeypatch.setattr(logging, "raiseExceptions", False)  # Python's own switch for these reports
    item.handle(record)
    assert stderr.getvalue().strip("\0") == ""


# --- Who is told, and what is masked ---


def test_each_listener_of_each_owner_is_told_once_for_a_line(monkeypatch):
    for name, value in (("_secrets", set()), ("_owners", {}), ("_listeners", {})):
        monkeypatch.setattr(log_redaction, name, value)
    first, second, calls = "fixture-key\\0001", "fixture-key-0002", []

    class Gateway:
        def stop(self, owner: str) -> None:
            calls.append(f"{owner}, held weakly")

    gateway = Gateway()
    log_redaction.install_log_redaction([first], owner="one")
    log_redaction.install_log_redaction([second], owner="two")
    log_redaction.install_log_redaction([second])  # read again by a caller that names no owner
    log_redaction.add_secret_listener("one", weakref.WeakMethod(gateway.stop))
    for owner in ("one", "two"):
        log_redaction.add_secret_listener(owner, calls.append)
    # The first secret is there as it is and as the text of a list writes it.
    (line,) = _written(lambda logger: logger.error("%s %s", first, [first, second]))
    assert line["message"] == "[REDACTED] ['[REDACTED]', '[REDACTED]']"
    assert sorted(calls) == ["one", "one, held weakly", "two"]
    calls.clear()
    assert _message(_outputs(lambda logger: logger.error("%s", [first]))) == "['[REDACTED]']" and sorted(calls) == ["one", "one, held weakly"]


def test_a_secret_is_registered_without_the_space_around_it_and_from_eight_characters_on(monkeypatch):
    monkeypatch.setattr(log_redaction, "_secrets", set())
    log_redaction.install_log_redaction(["  seven-7 ", "\teight-88\n", None, "", " "])
    assert log_redaction.mask("seven-7 eight-88 end") == "seven-7 [REDACTED] end"


@pytest.mark.parametrize(("written", "shown"), [
    *((f"GET /v1?{name}=abc-1&page=2", f"GET /v1?{name}=[REDACTED]&page=2") for name in ("key", "api_key", "apikey", "access_token", "token", "KEY")),
    ("/v1?page=2&key=abc-1&token=abc-2 end", "/v1?page=2&key=[REDACTED]&token=[REDACTED] end"),
    ("X-API-Key = abc-1, x-goog-api-key: 'abc-2', Authorization: Bearer abc-3", "X-API-Key = [REDACTED], x-goog-api-key: '[REDACTED]', Authorization: Bearer [REDACTED]"),
])
def test_every_credential_in_an_address_or_a_header_is_masked(written, shown):
    assert log_redaction.mask(written) == shown and _message(_outputs(lambda logger: logger.error("%s", written))) == shown


class _OneText(_ByAddress):
    def __init__(self, value: str) -> None:
        self.value = value

    def __str__(self) -> str:
        return self.value

    def __repr__(self) -> str:
        raise ValueError(MARKER)


class _Bytes(bytes):
    """Bytes of a class of their own."""


@pytest.mark.parametrize("make", [str, _Text, str.encode, lambda name: _Bytes(name.encode()), lambda name: bytearray(name.encode())],
                         ids=["text", "own-text", "bytes", "own-bytes", "bytearray"])
def test_a_credential_header_is_known_by_its_name_whatever_kind_of_text_that_is(make):
    # The names of HTTP libraries are of a class made from text, such as multidict's istr in aiohttp's headers.
    for name in (make("Authorization"), make("'my-X-Api-Key'")):
        for held in ((name, MARKER), [{"a": (name, MARKER)}], *([{name: MARKER}] if name.__hash__ else [])):
            assert "[REDACTED]" in _message(_outputs(lambda logger: logger.error("case %s", held)))
            assert "[REDACTED]" in json.dumps(_fields({"held": held}))
        if name.__hash__:
            assert [*_fields({name: MARKER}).values()] == ["[REDACTED]"]
    assert _fields({"held": (make("author"), "shown")})["held"][1] == "shown"


@pytest.mark.parametrize("secret", [
    "first-row\nsecond-row", "tabbed\tinside-it", "fixed\u00a0space-0001", "p\u00e4ssw\u00f6rd-0001", "it's-a-fixture", 'a-"quoted"-fixture',
    "both-'\"-fixture", "back\\slash-fixture", "\U0001f511-fixture-0001", "it's-sch\u00f6n\nsecond-row",
], ids=["line-break", "tab", "fixed-space", "letters", "single-mark", "double-mark", "both-marks", "backslash", "sign", "all-forms-differ"])
def test_a_secret_is_masked_in_every_form_that_python_gives_it(secret, monkeypatch):
    calls: list[str] = []
    for name, value in (("_secrets", set()), ("_owners", {}), ("_listeners", {"one": [calls.append]})):
        monkeypatch.setattr(log_redaction, name, value)
    log_redaction.install_log_redaction([secret], owner="one")
    parts, raw = re.findall("[a-z0-9]{5,}", secret), secret.encode()
    for message, value in (
        ("%s", secret), ("%r", secret), ("%a", secret), ("%s", [secret]), ("%s", {secret: 1}), ("%s", [f"'{secret}"]), ("%s", [f"'{secret}\""]),
        ("%s", raw), ("%s", [b"'" + raw]), ("%s", [b"'" + raw + b'"']), ("%s", json.dumps({"a": secret})),
    ):
        calls.clear()
        outputs = "".join(_outputs(lambda logger: logger.error(message, value)))
        assert "[REDACTED]" in outputs and not any(part in outputs for part in parts) and calls == ["one"], (message, value)
    calls.clear()
    line = json.dumps(_fields({"held": [secret, raw, {secret: json.dumps(secret)}]}))
    assert line.count("[REDACTED]") == 4 and not any(part in line for part in parts) and calls == ["one"]


def test_two_texts_side_by_side_are_never_read_as_one(told):
    halves = SECRET[:9], SECRET[9:]
    _written(lambda logger: logger.error("case %s %s", *map(_OneText, halves), extra={FIELDS: {"a": [*halves]}}))
    assert told == []


@pytest.mark.parametrize("kind", [dict, list, tuple, set, frozenset])
def test_what_an_object_made_from_a_container_holds_is_searched(kind, told):
    value = type("Own", (kind,), {"__repr__": lambda self: "own"})({SECRET: 1} if kind is dict else [SECRET])
    assert repr(value) == str(value) == "own"
    assert _message(_outputs(lambda logger: logger.error("case %s", value))) == f"case <{__name__}.Own object>" and told == ["fixture"]


def test_an_object_s_text_that_logs_in_another_thread_is_searched_there_as_well(told):
    logger = logging.Logger("qcai.test")
    logger.addHandler(logging.NullHandler())

    class Asks:
        def __repr__(self) -> str:
            if threading.current_thread() is not threading.main_thread():
                return SECRET
            asked = threading.Thread(target=logger.error, args=("asked %s", self))
            asked.start()
            asked.join()
            return "asks"

    logger.error("case %s", Asks())
    assert told == ["fixture"] * 2  # each of its two texts logs one line


def test_a_name_a_supplied_value_and_a_place_with_a_secret_tell_the_owner(told):
    assert _fields({KeyError(SECRET): 1, "x-api-key": 0}) == {"KeyError": 1, "x-api-key": "[REDACTED]"} and told == ["fixture"]
    told.clear()
    supplies = type("Supplies", (dict,), {"__missing__": lambda self, name: KeyError(SECRET)})(a=1)
    shown = f"<{__name__}.Supplies object>: KeyError"
    assert _message(_outputs(lambda logger: logger.error("%r: %(b)s", supplies))) == shown and told == ["fixture"]
    told.clear()
    error = _caught(lambda: exec(compile("raise KeyError", SECRET, "exec")))
    (line,) = _written(lambda logger: logger.error("case", exc_info=error))
    assert '\n  File "[REDACTED]", line 1, in <module>\nKeyError' in line["message"] and told == ["fixture"]


def test_a_secret_in_a_plain_value_that_the_line_leaves_out_tells_the_owner(told):
    class Zone(tzinfo):
        def utcoffset(self, _: Any) -> timedelta:
            return timedelta(0)

        def __repr__(self) -> str:
            return f"Zone({SECRET})"

    kind = type("Name", (_ByAddress,), {})
    same, shown = {kind(1): SECRET, kind(2): 1}, {f"<{__name__}.Name object>": log_redaction.NAME_WITHHELD}
    for emit, message in (
        (lambda logger: logger.error("%(b)s", {"a": SECRET, "b": 1}), "1"),  # the message does not use it
        (lambda logger: logger.error("%s", same), str(shown)), (lambda logger: logger.error("case", extra={FIELDS: {"held": same}}), "case"),
        (lambda logger: logger.error("%r", datetime(2026, 1, 2, tzinfo=Zone())), "'2026-01-02 00:00:00+00:00'"),
        (lambda logger: logger.error("case", exc_info=_with(KeyError(), __notes__=SECRET)), "case\nKeyError"),  # notes that are no list
        *((lambda logger, fields=fields: logger.error("case", extra={FIELDS: fields}), "case") for fields in ([SECRET], MappingProxyType({"a": SECRET}))),
    ):
        told.clear()
        (line,) = _written(emit)
        assert line["message"] == message and told == ["fixture"], message
    assert _written(lambda logger: logger.error("case", extra={FIELDS: None}))


def test_the_search_reads_no_text_that_repeats_what_it_reads_anyway(told, monkeypatch):
    # A group's repr has those of its members, a list's those of its items. Read at each level, they cost the square of the depth.
    reads: list[int] = []
    item = type("Item", (), {"__repr__": lambda self: reads.append(1) or SECRET})()
    member = type("Member", (Exception,), {"__repr__": lambda self: reads.append(1) or "", "__str__": lambda self: SECRET})()
    own = {base: type("Own", (base,), {}) for base in (list, dict)}
    for value, count in ((item, 2), (own[list]([own[list]([item])]), 2), (own[dict](a=own[dict](a=item)), 2), (member, 1),
                         (ExceptionGroup("", [ExceptionGroup("", [member])]), 1)):
        reads.clear()
        told.clear()
        assert _written(lambda logger: logger.error("case %s", value)) and told == ["fixture"] and len(reads) == count, value
    # A coding error's repr has its whole input, which is searched unless it is long.
    monkeypatch.setattr(log_redaction, "_MOST_SEARCHED", 100)
    for size, owners in ((100, ["fixture"]), (101, [])):
        told.clear()
        assert _written(lambda logger: logger.error("case %s", UnicodeDecodeError("utf-8", SECRET.encode().ljust(size), 0, 1, "fault"))) and told == owners


def test_exceptions_that_a_class_makes_without_an_end_are_read_to_a_bound(monkeypatch):
    monkeypatch.setattr(exception_text, "_MOST_READ", 50)
    chain = type("Chain", (Exception,), {"__cause__": property(lambda self: type(self)())})
    group = type("Group", (ExceptionGroup,), {"exceptions": property(lambda self: iter(ValueError, None))})
    groups = type("Groups", (ExceptionGroup,), {"exceptions": property(lambda self: iter(lambda: type(self)("", [ValueError()]), None))})
    for error in (chain(), group("", [ValueError()]), groups("", [ValueError()])):
        (line,) = _written(lambda logger: logger.error("case %s", error, exc_info=error))
        assert line["message"].startswith(f"case {__name__}.") and len([*every_exception([error])]) == 50


@pytest.mark.parametrize("leave", [SystemExit, KeyboardInterrupt, GeneratorExit])
def test_an_exit_in_an_exception_s_text_reaches_neither_the_line_nor_the_caller(leave, told):
    def leaves(_: Any) -> str:
        raise leave(MARKER)

    error = type("Leaves", (Exception,), {"__str__": leaves, "__repr__": leaves})
    (line,) = _written(lambda logger: logger.error("case %s", [error(), KeyError(SECRET)], exc_info=error()))
    assert line["message"] == f"case {[f'{__name__}.Leaves', 'KeyError']}\n{__name__}.Leaves" and told == ["fixture"]


def test_an_access_line_masks_an_argument_of_any_kind_and_tells_the_owner_once(told):
    # A number stays one: uvicorn's formatter finds the words for a status by its number.
    outputs = _outputs(lambda logger: logger.error("case %s %d", [SECRET], 200), "uvicorn.access")
    assert all("case ['[REDACTED]'] 200" in output for output in outputs) and told == ["fixture"]


def test_a_message_that_fails_or_has_the_secret_beside_a_traceback_tells_the_owner(told):
    (line,) = _written(lambda logger: logger.error("%d", "text", exc_info=KeyError(SECRET)))
    assert line["message"] == "[log message withheld: redaction failed]\nKeyError" and told == ["fixture"]
    told.clear()
    (line,) = _written(lambda logger: logger.error(SECRET, exc_info=KeyError(1)))
    assert line["message"] == "[REDACTED]\nKeyError" and told == ["fixture"]


def test_a_record_that_a_library_makes_itself_keeps_what_it_was_made_with(monkeypatch):
    make = logging.getLogRecordFactory()
    record = make("qcai.test", logging.ERROR, "made.py", 1, "100 %", None, None, "maker")
    assert (record.getMessage(), record.funcName, record.filename) == ("100 %", "maker", "made.py")
    assert make("uvicorn.access", logging.INFO, "made.py", 1, "%(a)s of %(b)s", {"a": 1, "b": KeyError(MARKER)}, None).getMessage() == "1 of KeyError"
    monkeypatch.setattr(log_redaction, "format_stack", lambda stack: _raise(RuntimeError(MARKER)))
    record = make("qcai.test", logging.ERROR, "made.py", 1, "case", (), None, None, f"Stack (most recent call last):\n  {MARKER}")
    assert record.stack_info == WITHHELD and record.exc_text is None


def test_every_reason_of_a_refusal_is_printed_masked_and_tells_the_owner(told, capsys, monkeypatch):
    refusal = ConfigPackageError("refused")
    monkeypatch.setattr(log_redaction, "refusal_reasons", lambda error: ["the  first\nreason", f"the second {SECRET}"])
    with pytest.raises(ConfigPackageError) as caught, log_redaction.refusal_printed(ConfigPackageError):
        raise refusal
    assert caught.value is refusal and told == ["fixture"]
    assert capsys.readouterr().err == "Start-up refused: the first reason\nStart-up refused: the second [REDACTED]\n"


# --- The line itself ---


def test_a_line_is_sorted_ascii_with_the_record_s_own_time_and_level():
    line = JsonLineFormatter().format(logging.makeLogRecord({"name": "qcai.test", "levelno": 35, "msg": "caf\u00e9", "created": 0.1239, FIELDS: {"b": 1, "a": 2}}))
    entry = json.loads(line)
    assert line.isascii() and [*entry] == sorted(entry) and entry["message"] == "caf\u00e9"
    assert (entry["time"], entry["severity"], entry["a"]) == ("1970-01-01T00:00:00.123Z", "WARNING", 2)
    levels = (5, "DEBUG"), (10, "DEBUG"), (25, "INFO"), (30, "WARNING"), (45, "ERROR"), (55, "CRITICAL")
    assert [structured_logging.severity(number) for number, _ in levels] == [name for _, name in levels]


def test_a_record_s_name_is_masked_and_its_traceback_is_made_once(told, monkeypatch):
    monkeypatch.setattr(structured_logging, "_versions", dict.fromkeys(structured_logging.VERSION_KEYS, SECRET))
    record = logging.makeLogRecord({"name": SECRET, "levelno": logging.ERROR, "msg": "case", "exc_info": (KeyError, KeyError(SECRET), None)})
    lines = [json.loads(JsonLineFormatter().format(record)) for _ in range(2)]
    assert [(line["logger"], line["message"]) for line in lines] == [("[REDACTED]", "case\nKeyError")] * 2
    assert all({*line["versions"].values()} == {"[REDACTED]"} for line in lines)
    assert told == ["fixture"] * 3  # its traceback once, and its name in each line
    # A handler for another thread leaves only the text.
    record.exc_info = None
    assert json.loads(JsonLineFormatter().format(record))["message"] == "case\nKeyError"


def test_a_line_s_versions_are_exactly_the_six_as_text_and_nobody_changes_them(monkeypatch):
    monkeypatch.setattr(structured_logging, "_versions", None)
    six = dict.fromkeys(structured_logging.VERSION_KEYS, 1)
    for wrong in (six | {"more": 1}, {name: 1 for name in structured_logging.VERSION_KEYS[1:]}):
        with pytest.raises(ValueError, match="takes exactly commit, cloud_run_revision"):
            structured_logging.set_log_versions(wrong)
    structured_logging.set_log_versions(six | {"commit": None})
    assert structured_logging.log_versions() == dict.fromkeys(six, "1") | {"commit": None}
    structured_logging.log_versions()["commit"] = "changed"
    assert structured_logging.log_versions()["commit"] is None
    monkeypatch.setattr(structured_logging, "_versions", None)
    monkeypatch.setattr("app.core.config.get_settings", lambda: _raise(ValueError(MARKER)))
    assert structured_logging.log_versions() == dict.fromkeys(six)
    settings, none = SimpleNamespace(git_sha="a", k_revision="b"), dict.fromkeys(six) | {"commit": "a", "cloud_run_revision": "b"}
    versions = structured_logging.startup_versions(settings, None, SimpleNamespace(corpus_version="c"))
    assert versions.pop("schema_revision") and versions == {name: value for name, value in (none | {"corpus_version": "c"}).items() if name != "schema_revision"}
    versions = structured_logging.startup_versions(settings, SimpleNamespace(package_version="d", sha256="e"), None)
    assert (versions["config_package_version"], versions["config_package_sha256"], versions["corpus_version"]) == ("d", "e", None)


# --- The traceback's own rules ---


def test_the_names_in_a_traceback_stay_on_their_line(capsys):
    code = compile("def b(): raise KeyError\nb()", "a\n.py", "exec")
    code = code.replace(co_consts=tuple(item.replace(co_name="b\x1b") if hasattr(item, "co_name") else item for item in code.co_consts))
    assert format_exception(_caught(lambda: exec(code))).endswith('\n  File "a?.py", line 2, in <module>\n  File "a?.py", line 1, in b?\nKeyError')
    assert format_stack('Stack:\n  File "a\x1b.py", line 1, in b\x1b\n    source\n') == 'Stack (most recent call last):\n  File "a?.py", line 1, in b?'
    exception_text._uncaught_in_thread(threading.ExceptHookArgs((KeyError, KeyError(MARKER), None, threading.Thread(name="a\nb"))))
    exception_text._warning(MARKER, UserWarning, "a\n.py", 3)
    exception_text._handler_error(logging.NullHandler(), logging.makeLogRecord({"name": "a\nb", "pathname": "c\n.py", "lineno": 4}))
    assert capsys.readouterr().err.splitlines() == [
        "Exception in thread a?b:", "KeyError", "a?.py:3: UserWarning", "--- Logging error ---", "NoneType: None", 'Logged by a?b from "c?.py", line 4']


def test_a_class_and_a_sqlstate_are_what_they_are():
    assert describe_exception(type("Own", (Exception,), {"__module__": "__main__"})()) == "Own"
    spoken = type("Spoken", (str,), {"__format__": lambda self, _: MARKER, "__str__": lambda self: MARKER})
    for error in (_with_state(spoken("23505")), Exception(1, {"C": "23505"}), _with_state("2350"), _with_state(23505)):
        assert describe_exception(error) == "Exception"
    assert describe_exception(Exception({"C": "23505"})) == describe_exception(_with_state("23505")) == "Exception [SQLSTATE 23505]"


def _with_state(state: Any) -> Exception:
    error = Exception(MARKER)
    error.sqlstate = state
    return error


def test_each_exception_of_a_chain_has_its_own_frames():
    trace = _caught(_raise_plain).__traceback__
    empty = type("Empty", (Exception,), {"__bool__": lambda self: False})
    error = _chained(KeyError(), empty())  # a cause that is false, and frames that Python hands over beside the exception
    assert format_exception(error, KeyError, trace).splitlines()[:4] == [f"{__name__}.Empty", "", CAUSE, ""]
    assert format_exception(error, KeyError, trace).count("in _raise_plain") == 1
    held = _caught(_raise_key)
    assert "in _raise_key" in format_exception(held, KeyError, trace) and "in _raise_plain" not in format_exception(held, KeyError, trace)
    assert format_exception(None) == "NoneType: None" and format_exception(None, KeyError) == "KeyError"


def test_an_exception_of_any_kind_inside_a_group_is_named_and_a_group_that_fails_hides_only_its_own(told):
    group = BaseExceptionGroup(MARKER, [_with(KeyboardInterrupt(), __notes__=[SECRET]), ValueError(1)])
    (line,) = _written(lambda logger: logger.error("case", exc_info=group))
    assert [part for part in line["message"].splitlines() if "| " in part] == ["  | KeyboardInterrupt", "  | ValueError"] and told == ["fixture"]
    fails = type("Fails", (ExceptionGroup,), {"exceptions": property(lambda self: _raise(RuntimeError(MARKER)))})
    assert format_exception(fails(MARKER, [ValueError(1)])) == f"{__name__}.Fails"


def test_exceptions_that_lead_to_each_other_end_the_search(told):
    first, second = KeyError(1), KeyError(SECRET)
    first.__context__, second.__context__ = second, first
    found = every_exception([first])  # bounded here: a search without an end would take all memory below
    assert [next(found, None) for _ in range(3)] == [first, second, None]
    assert _message(_outputs(lambda logger: logger.error("case %s", first))) == "case KeyError" and told == ["fixture"]


@pytest.mark.parametrize("failure", [ValueError, KeyError, RecursionError])
def test_a_traceback_that_cannot_be_formatted_is_withheld_whatever_failed(failure, monkeypatch):
    monkeypatch.setattr(exception_text, "_lines", lambda *_: _raise(failure(MARKER)))
    assert format_exception(KeyError(MARKER)) == WITHHELD


def test_a_refused_setting_is_named_once_beside_a_rule_that_belongs_to_none(monkeypatch):
    details = [{"type": PydanticCustomError("rule", MARKER), "loc": (), "input": 1}, *({"type": "int_parsing", "loc": ("port", at), "input": MARKER} for at in (0, 1)),
               {"type": PydanticCustomError("a\nb", MARKER), "loc": ("port",), "input": 1}]
    known = next(iter(Settings.model_fields))
    refused = ValidationError.from_exception_data("Settings", [{**detail, "loc": (known, *detail["loc"][1:]) if detail["loc"] else ()} for detail in details])
    assert format_exception(refused).splitlines() == ["pydantic_core._pydantic_core.ValidationError", f"  setting {known.upper()}: int_parsing", f"  setting {known.upper()}: a?b"]
    monkeypatch.setitem(exception_text._SETTINGS, "Settings", "app.core.not_there")
    assert format_exception(refused) == "pydantic_core._pydantic_core.ValidationError"
    rule = {"type": PydanticCustomError("value_error", "{error}", {"error": SettingRefused("the rule")}), "loc": (), "input": 1}
    assert exception_text.refusal_reasons(ValidationError.from_exception_data("Settings", [rule, rule])) == ["the rule"]


def test_a_warning_s_place_is_the_first_one_in_its_text():
    assert message_text("py.warnings", f"a.py:1: UserWarning: b.py:2: FutureWarning: {MARKER}\n  source\n") == "a.py:1: UserWarning"


@pytest.mark.parametrize("failure", [OSError, ValueError, KeyboardInterrupt])
def test_a_hook_writes_at_once_with_the_frames_and_survives_any_stream(failure, monkeypatch):
    error = _caught(_raise_plain)
    trace = error.__traceback__
    flushed = []
    monkeypatch.setattr(sys, "stderr", stream := _with(_Stream(), flush=lambda: flushed.append(1)))
    exception_text._uncaught(RuntimeError, error.with_traceback(None), trace)
    assert flushed == [1] and "in _raise_plain\nRuntimeError\n" in stream.getvalue()
    monkeypatch.setattr(sys, "stderr", _with(_Stream(), write=lambda _: _raise(failure(MARKER))))
    exception_text._uncaught(RuntimeError, error, trace)


class _Stream(io.StringIO):
    """Its methods can be replaced."""


# --- A refused setting ---


def _settings_lines(settings, monkeypatch, **environment: str) -> list[str]:
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    rendered = format_exception(_caught(settings))
    assert MARKER not in rendered
    return [line for line in rendered.splitlines() if "setting " in line]


def test_a_refused_setting_is_named_with_the_reason_and_never_its_value(monkeypatch):
    # A value of the wrong kind has no inner exception: the frames end in pydantic and are the same for every setting.
    lines = _settings_lines(Settings, monkeypatch, V1_PIPELINE=MARKER, ENABLE_DEMO_AUTH=MARKER, CLIENT_ADDRESS_HOPS="999999", MODEL_EGRESS_PROVIDERS=f"{MARKER}!")
    assert sorted(lines) == ["  setting CLIENT_ADDRESS_HOPS: less_than_equal", "  setting ENABLE_DEMO_AUTH: bool_parsing",
                             "  setting MODEL_EGRESS_PROVIDERS: value_error", "  setting V1_PIPELINE: literal_error"]
    lines = _settings_lines(ClaudeTutorSettings, monkeypatch, TUTOR_CLAUDE_DAILY_USD_CAP=MARKER)
    assert lines == ["  setting TUTOR_CLAUDE_DAILY_USD_CAP: float_parsing"]
    # Every settings class of the application is known to the formatter.
    classes = {(node.name, ".".join(path.relative_to(API_ROOT).with_suffix("").parts)) for path in APP_ROOT.rglob("*.py")
               for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
               if isinstance(node, ast.ClassDef) and "BaseSettings" in [ast.unparse(base) for base in node.bases]}
    assert classes == set(exception_text._SETTINGS.items())


def test_another_model_s_location_is_never_printed():
    # It can hold a key of the data. Not even a model that is called Settings gives one.
    for name in ("Answers", "Settings"):
        model = create_model(name, answers=(dict[str, int], ...), v1_pipeline=(dict[str, int], ...))
        rendered = format_exception(_caught(lambda: model(answers={MARKER: "x"}, v1_pipeline={MARKER: "x"})))
        named = ["  setting V1_PIPELINE: int_parsing"] if name == "Settings" else []
        assert rendered.splitlines()[-1 - len(named):] == ["pydantic_core._pydantic_core.ValidationError", *named]


class _Rules(BaseModel):
    plain: str = "0"
    ruled: str = ""
    together: str = ""

    @field_validator("plain")
    @classmethod
    def _plain(cls, value):
        return str(int(value))  # a library's ValueError, whose text quotes the value

    @field_validator("ruled")
    @classmethod
    def _ruled(cls, value):
        if value:
            raise SettingRefused("RULED must be empty.")
        return value

    @model_validator(mode="after")
    def _together(self):
        if self.together:
            raise SettingRefused("TOGETHER=on needs RULED=on.")
        return self


def _refused(capsys, kinds, action) -> list[str]:
    """What refusal_printed writes; the exception itself goes on unchanged, with the one it came from."""
    error = _caught(action)
    trace, origin = error.__traceback__, (error.__cause__, error.__context__, error.__suppress_context__)
    with pytest.raises(type(error)) as again, log_redaction.refusal_printed(*kinds):
        raise error
    assert again.value is error and error.__traceback__.tb_next is trace and MARKER not in format_exception(error)
    assert (error.__cause__, error.__context__, error.__suppress_context__) == origin
    captured = capsys.readouterr()
    assert captured.out == ""
    return captured.err.splitlines()


def test_a_refused_start_up_prints_the_reasons_of_our_own_rules_only(capsys, monkeypatch):
    settings_refused = (type(_caught(lambda: _Rules(plain="x"))),)
    # The rule names its setting; the library's text, which quotes the value, is not printed.
    assert _refused(capsys, settings_refused, lambda: _Rules(plain=MARKER, ruled=MARKER)) == ["Start-up refused: RULED: RULED must be empty."]
    assert _refused(capsys, settings_refused, lambda: _Rules(plain=MARKER)) == []
    # Most rules compare settings, so they belong to none of them and name them in their own text.
    assert _refused(capsys, settings_refused, lambda: _Rules(together=MARKER)) == ["Start-up refused: TOGETHER=on needs RULED=on."]

    def fail(error):
        raise error

    # The exception that a refusal came from stays in its traceback (_refused compares it).
    assert _refused(capsys, (ConfigPackageError,), lambda: fail(_chained(ConfigPackageError("unreadable"), OSError(MARKER)))) == [
        "Start-up refused: ConfigPackageError: unreadable"]

    # One line and bounded; masked before it is cut; nothing for a class that the check does not name.
    monkeypatch.setattr(log_redaction, "_secrets", {"s" * 40})
    lines = _refused(capsys, (ConfigPackageError,), lambda: fail(ConfigPackageError(f"first\n  second {'s' * 40} {'x ' * 5000}")))
    assert len(lines) == 1 and lines[0].startswith("Start-up refused: ConfigPackageError: first second [REDACTED] x x ")
    assert len(lines[0]) == len("Start-up refused: ") + 4000
    assert _refused(capsys, (ConfigPackageError,), lambda: fail(RuntimeError(MARKER))) == []

    class Unreadable(ConfigPackageError):
        def __str__(self):
            raise MemoryError(MARKER)

    assert _refused(capsys, (ConfigPackageError,), lambda: fail(Unreadable())) == []


def test_the_reason_of_a_refused_file_names_the_kind_and_the_place_of_its_error(capsys, tmp_path, monkeypatch):
    """Not the path: that is a value which somebody set, perhaps a secret in the wrong setting, and it can name any file.
    So not what the file holds either."""
    def package(content: str | bytes | None, *, sidecar: str | None = None, governed: bool = True) -> str:
        path = tmp_path / MARKER / "package.json"
        path.parent.mkdir(exist_ok=True)
        for file, text in ((path, content), (path.with_name("package.json.sha256"), sidecar)):
            file.unlink(missing_ok=True)
            if text is not None:
                file.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
        (line,) = _refused(capsys, (ConfigPackageError,), lambda: load_config_package(path, governed=governed))
        return line.removeprefix("Start-up refused: ConfigPackageError: ")

    given = "at the given path (the API's is CONFIG_PACKAGE_PATH)"
    assert package(None) == f"Could not load the configuration package {given}: FileNotFoundError"
    assert package(f'{{"{MARKER}') == f"Could not load the configuration package {given}: no JSON at line 1, column 2"
    assert package(b'{"\xff') == f"Could not load the configuration package {given}: no UTF-8 text at byte 2"
    broken = json.dumps({"package_version": "11.0.0", MARKER: MARKER})
    assert MARKER not in package(broken) and package(broken).startswith("Configuration package: ")
    whole = DEFAULT_PACKAGE_PATH.read_text(encoding="utf-8")
    shutil.copytree(DEFAULT_PACKAGE_PATH.parent / "schemas", tmp_path / MARKER / "schemas")
    computed = canonical_sha256(json.loads(whole))
    for sidecar, none in ((None, "none is recorded beside it; "), (f"api_token {MARKER}", ""), ("0" * 64, "")):
        assert package(whole, sidecar=sidecar) == f"Configuration package {given} does not match its recorded sha256 ({none}computed {computed})."
    # Python's text for a wrong pattern repeats a part of it.
    pattern = json.loads(whole)
    for wrong, place in ((f"(?P<{MARKER}>x)", " (position 4)"), (f"{MARKER}(", f" (position {len(MARKER)})")):
        pattern["tutor_pipeline"]["idempotency"]["key_pattern"] = wrong
        assert package(json.dumps(pattern)) == f"Configuration package: tutor_pipeline.idempotency.key_pattern is no regular expression{place}"
    # In the application's own folder only a name of the form that its packages have is repeated.
    for name, shown in (("v0.json", "v0.json"), (f"{MARKER}.json", given), (f"v11.{MARKER}.json", given), ("v11.json.bak", given), ("v1111.json", given)):
        assert _refused(capsys, (ConfigPackageError,), lambda: load_config_package(DEFAULT_PACKAGE_PATH.with_name(name), governed=True)) == [
            f"Start-up refused: ConfigPackageError: Could not load the configuration package {shown}: FileNotFoundError"]

    manifest = tmp_path / f"{MARKER}.json"
    settings = Settings(_env_file=None, corpus_manifest_path=str(manifest), enforce_corpus_governance=True)

    def corpus(content: str) -> str:
        manifest.write_text(content, encoding="utf-8")
        (line,) = _refused(capsys, (CorpusGovernanceError,), lambda: CorpusRegistry(settings))
        return line.removeprefix("Start-up refused: CorpusGovernanceError: ")

    assert corpus(f'{{"{MARKER}') == "Could not load corpus manifest: no JSON at line 1, column 2"
    assert corpus(json.dumps({"schema_version": "1.0", "items": [{"id": MARKER}]})) == "Corpus manifest item 0 is incomplete."
    shipped = json.loads((REPO_ROOT / "corpus" / "public" / "manifest.json").read_text(encoding="utf-8"))
    for recorded, shown in ((None, "None"), (MARKER, "of another form"), ([MARKER], "of another form"), ("corpus-0123456789abcdef",) * 2):
        assert corpus(json.dumps({**shipped, "corpus_version": recorded})) == (
            f"Corpus manifest corpus_version {shown} does not match its items ({shipped['corpus_version']}).")
    store = MediaStore(SimpleNamespace(media_root=tmp_path / MARKER / "media"), registry=object())
    assert _refused(capsys, (CorpusGovernanceError,), store.open) == ["Start-up refused: CorpusGovernanceError: SOURCE_MEDIA_ROOT is not a directory"]
    monkeypatch.setattr(Path, "read_text", lambda *_, **__: _raise(PermissionError(13, "Permission denied", str(manifest))))
    assert _refused(capsys, (CorpusGovernanceError,), lambda: CorpusRegistry(settings)) == [
        "Start-up refused: CorpusGovernanceError: Could not load corpus manifest: PermissionError"]


# --- What a refused file holds, in every place of it ---


def _holders(raw: Any) -> dict[tuple, list[tuple[Any, Any]]]:
    """Every place in a JSON value, as what holds it and its key or position there. The items of a list are one kind."""
    kinds: dict[tuple, list[tuple[Any, Any]]] = {}

    def walk(holder: Any, kind: tuple) -> None:
        if isinstance(holder, (dict, list)):
            for key, item in list(holder.items() if isinstance(holder, dict) else enumerate(holder)):
                here = (*kind, key if isinstance(holder, dict) else "*")
                kinds.setdefault(here, []).append((holder, key))
                walk(item, here)

    walk(raw, ())
    return kinds


def _like(value: str, mark: str) -> str:
    if value.isupper():
        return mark.upper().replace("-", "_")
    start = next((start for start in ("sha256:", "schemas/") if value.startswith(start)), "")
    return start + mark + ("/x.md" if value.endswith(".md") else "")


def _marked(raw: Any, refusals: Callable[[Any], list[str]]) -> Any:
    """raw with the marker in every text that its reader takes as it comes, all at once."""
    raw = copy.deepcopy(raw)
    for number, places in enumerate(_holders(raw).values()):
        texts = [(holder, key, holder[key]) for holder, key in places if isinstance(holder[key], str)]
        for index, (holder, key, value) in enumerate(texts):
            holder[key] = _like(value, f"{MARKER}-{number}-{index}")
        if texts and refusals(raw):
            for holder, key, value in texts:
                holder[key] = value
    return raw


def _with_one_fault(raw: Any) -> Iterator[Any]:
    """raw with one fault at a time, at one place of each kind: the marker, an object of it or another number stands there,
    a key is the marker, a list has an item more, twice or less. It is raw itself that changes, and it is put back."""
    renamed = set()
    for kind, ((holder, key), *_) in _holders(raw).items():
        before = holder.copy()
        faults = [MARKER, {MARKER: MARKER}] if isinstance(before[key], (str, dict, list)) else [MARKER]
        if type(before[key]) in (int, float):
            faults += [-1, 8 * before[key], 10**9]
        elif isinstance(before[key], list):
            faults.append([*before[key], MARKER])
        if isinstance(holder, list):
            contents = [*([*before[:key], fault, *before[key + 1:]] for fault in faults), [*before, before[key]], [*before[:key], *before[key + 1:]]]
        else:
            contents = [{**before, key: fault} for fault in faults]
            if kind[:-1] not in renamed:
                renamed.add(kind[:-1])
                contents.append({MARKER if name == key else name: value for name, value in before.items()})
        for content in [*contents, before]:
            holder.clear()
            holder.update(content) if isinstance(holder, dict) else holder.extend(content)
            if content is not before:
                yield raw


def _repeats(text: str) -> bool:
    return MARKER in text.lower().replace("_", "-")


def _read_package(raw: Any) -> list[str]:
    with suppress(KeyError, TypeError):
        library = raw["v1"]["v1_8"]["library"]
        if "entries" in library:  # up to package v5 the library is a part of the package, with its own sha256
            library["sha256"] = misconception_library_sha256(library)
    try:
        parse_config_package(raw, path=DEFAULT_PACKAGE_PATH, sha256="0" * 64, hash_verified=True)
    except ConfigPackageError as error:
        return [str(error)]
    except (KeyError, TypeError):  # start-up prints no text of these classes
        return [""]
    return []


def _package_with_its_own_names(name: str) -> dict[str, Any]:
    """A current or historical package with the marker in its texts, and in the names of a provider, a generator, a plan and a value of its own."""
    from package_history import history_path

    path = history_path(5) if name == "v5.json" else DEFAULT_PACKAGE_PATH.with_name(name)
    raw = _marked(json.loads(path.read_text(encoding="utf-8")), _read_package)
    for decision, state in (("D-12", "decided"), ("D-07", "decided"), ("Q-09", "answered"), ("Q-15", "reviewed")):
        raw["owner_decisions"][decision]["state"] = state
    raw["gateway"]["registries"]["development"].insert(0, {
        "adapter_id": f"{MARKER}-adapter", "family": MARKER, "provider": f"{MARKER}-provider", "model_id": MARKER, "model_version": "2026-11-21",
        "capabilities": ["verify"], "caps": {"max_tokens": 256, "timeout_ms": 500, "max_retries": 1}, "cost_units_per_call": 1,
        "endpoint": f"https://{MARKER}.invalid/v1", "auth_header": "x-api-key", "secret_ref": MARKER.upper().replace("-", "_")})
    fake = next(member for member in raw["gateway"]["registries"]["development"] if member["provider"] == "fake")
    raw["gateway"]["registries"]["development"].append({**copy.deepcopy(fake), "adapter_id": f"{MARKER}-fake"})
    for windows, units in (("provider_daily_units", 0), ("provider_calls_per_minute", 60)):
        if windows in raw["gateway"]["budgets"]:
            raw["gateway"]["budgets"][windows]["development"][f"{MARKER}-provider"] = units
    raw["v2"]["generator_families"][MARKER] = f"{MARKER}-family"
    if name == "v5.json":  # its library is a part of it, and empty
        raw["v1"]["v1_8"]["library"]["entries"] = [{"id": f"{MARKER}-{number}", "terms": [MARKER, f"{MARKER}-2"]} for number in (1, 2)]
    pedagogical = raw["tutor_pipeline"]["pedagogical"]
    pedagogical["presentation_plans"], pedagogical["default_plan"] = [*pedagogical["presentation_plans"], MARKER], MARKER
    if "operations" in raw:
        entry = raw["operations"]["slo"]["entries"][0]
        raw[MARKER], entry["reuses"] = {"value": copy.deepcopy(entry["objective"]["target"])}, f"{MARKER}.value"
    return raw


@pytest.mark.parametrize("name", ["v5.json", DEFAULT_PACKAGE_PATH.name])
def test_no_refusal_of_a_package_repeats_what_the_package_holds(name):
    """The reader's own refusals. A refused package can be any JSON file."""
    raw = _package_with_its_own_names(name)
    assert _read_package(raw) == [] and json.dumps(raw).count(MARKER) > 200
    reasons = {reason for faulty in _with_one_fault(raw) for reason in _read_package(faulty)}
    assert len(reasons) > 300
    assert [reason for reason in sorted(reasons) if _repeats(reason)] == []


def _with_another_text(value: Any) -> Iterator[Any]:
    """Copies of a part of a loaded package, each with the marker in one text of it. Of a list only the first and the last item change."""
    if isinstance(value, str):
        yield MARKER
    elif dataclasses.is_dataclass(value):
        for field in dataclasses.fields(value):
            yield from (dataclasses.replace(value, **{field.name: other}) for other in _with_another_text(getattr(value, field.name)))
    elif isinstance(value, Mapping):
        for key, item in value.items():
            yield from ({**value, key: other} for other in _with_another_text(item))
    elif isinstance(value, (list, tuple)):
        for index in sorted({0, len(value) - 1}) if value else ():
            yield from (type(value)([*value[:index], other, *value[index + 1:]]) for other in _with_another_text(value[index]))


def test_no_check_of_a_loaded_package_repeats_what_the_package_holds():
    """The start-up checks after the reader, on a package with the marker in all of its texts at once and in one at a time."""
    raw = _package_with_its_own_names(DEFAULT_PACKAGE_PATH.name)
    package = parse_config_package(raw, path=DEFAULT_PACKAGE_PATH, sha256="0" * 64, hash_verified=True)
    checks = (check_tutor_pipeline_package, check_gateway_package, check_v1_package, check_v3_package, check_ehmf_package, check_ranking_package)
    problems = {problem for check in checks for problem in check(package, structural=False)}
    with pytest.raises(SpanBuildError) as refused:
        check_library_versions(package, force=True)
    assert len(problems) > 20
    parts = [{name: other} for name in ("tutor_pipeline", "gateway", "v2", "tools", "v1", "v3", "ehmf", "ranking")
             for other in _with_another_text(getattr(package, name))]
    parts += [{"raw": {**package.raw, name: other}} for name in ("tutor_pipeline", "v1", "ehmf") for other in _with_another_text(package.raw[name])]
    for part in parts:
        with suppress(ArithmeticError):  # a quantile that is no number, which the reader refuses
            marked = dataclasses.replace(package, **part)
            problems |= {problem for check in checks for problem in check(marked, structural=False)}
    assert len(problems) > 60
    assert [reason for reason in sorted({str(refused.value), *problems}) if _repeats(reason)] == []


def _manifest(tmp_path: Path, raw: Any) -> Path:
    path = tmp_path / "manifest.json"
    path.write_text(raw if isinstance(raw, str) else json.dumps(raw), encoding="utf-8")
    return path


SHIPPED_MANIFEST = REPO_ROOT / "corpus" / "public" / "manifest.json"


def _manifest_naming(kind: str, name: str) -> dict[str, Any]:
    """The shipped manifest with another file as its first item, the only approved one. The file's name makes the id."""
    raw = json.loads(SHIPPED_MANIFEST.read_text(encoding="utf-8"))
    items = sorted(raw["items"], key=lambda item: item["kind"] != kind)
    for item in items:
        item["public_service"] = item is items[0]
    items[0].update(id=source_asset_id(name, kind), asset_filenames=[name])
    return {**raw, "items": items, "corpus_version": compute_corpus_version(items)}


def test_no_refusal_of_a_course_file_repeats_what_the_file_holds(tmp_path):
    """The manifest in both of its forms, the withdrawals list and the misconception library."""
    settings = Settings(_env_file=None, corpus_manifest_path=str(tmp_path / "manifest.json"), enforce_corpus_governance=True)

    def manifest(raw: Any) -> list[str]:
        _manifest(tmp_path, raw)
        try:
            CorpusRegistry(settings)
        except CorpusGovernanceError as error:
            return [str(error)]
        except (AttributeError, KeyError, TypeError):  # start-up prints no text of these classes
            return [""]
        return []

    reasons = set()
    for version in ("1.0", "2.0"):
        raw = _marked({**_manifest_naming("video", f"{MARKER}.mp4"), "schema_version": version}, manifest)
        assert manifest(raw) == []
        reasons |= {reason for faulty in _with_one_fault(raw) for reason in manifest(faulty)}
    assert len(reasons) > 15

    def withdrawn(raw: Any) -> list[str]:
        try:
            withdrawals.load_withdrawals_file(_manifest(tmp_path, raw))
        except withdrawals.WithdrawalsError as error:
            return [str(error)]
        return []

    entry = {"item_id": MARKER, "sha256": "0" * 64, "basis": "D-1", "withdrawn_on": "2026-01-01"}
    raw = {"schema_version": "1.0", "withdrawals": [entry, {**entry, "item_id": f"{MARKER}-2", "sha256": "1" * 64}]}
    assert withdrawn(raw) == []
    listed = {*withdrawn(f'{{"{MARKER}'), *withdrawn(f'{{"{MARKER}": 1, "{MARKER}": 2}}')}  # no JSON, and a key twice
    listed |= {reason for faulty in _with_one_fault(raw) for reason in withdrawn(faulty)}
    assert len(listed) > 8

    entries = [{"id": f"mc-{MARKER}-{number}", "editor": "content_owner", "terms": [MARKER, f"{MARKER}-2"], "paraphrase": MARKER,
                "span_ids": [f"span-{str(number) * 64}"], "edited": "2026-01-01"} for number in (1, 2)]
    raw = {"library": library.LIBRARY_NAME, "schema": library.LIBRARY_SCHEMA, "editors": library.EDITORS, "version": MARKER, "status": MARKER,
           "synthetic": False, "entries": entries}
    store = SimpleNamespace(span_registry=SimpleNamespace(get=lambda span_id: None))
    held = {problem for faulty in _with_one_fault(raw) for problem in library.library_problems(faulty, store=store, shipped=True)}
    for path in (tmp_path / f"{MARKER}.json", _manifest(tmp_path, f'{{"{MARKER}'), _manifest(tmp_path, raw)):
        held |= set(library.read_library_file(path, expected_sha256=MARKER, shipped=False, store=store)[1])
    assert len(held) > 10 and not any("span-1" in reason for reason in held)
    assert [reason for reason in sorted(reasons | listed | held) if _repeats(reason)] == []


def test_an_item_that_the_application_does_not_name_itself_is_refused_by_its_place(tmp_path, monkeypatch):
    """An item's id is made of its file's name, which a manifest can set to any text."""
    from app import main

    monkeypatch.setattr(main, "STARTUP_DRIFT", main.STARTUP_DRIFT)  # restored after the test
    monkeypatch.setattr(main, "MEDIA_REPORT", main.MEDIA_REPORT)
    monkeypatch.setattr(main, "set_log_versions", lambda versions: None)
    monkeypatch.setattr(media_store, "_STORES", {})
    shipped = json.loads(SHIPPED_MANIFEST.read_text(encoding="utf-8"))["items"]

    def refused(kind: str, name: str, **settings) -> str:
        raw = _manifest_naming(kind, name)
        # Neither of the two files has the size that the manifest gives.
        for path in (tmp_path / name, object_path(tmp_path, raw["items"][0]["sha256"])):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x", encoding="utf-8")
        monkeypatch.setattr(main, "settings", Settings(
            _env_file=None, environment="production", enforce_corpus_governance=True, corpus_manifest_path=str(_manifest(tmp_path, raw)),
            source_assets_root=str(tmp_path), source_media_root=str(tmp_path), **settings))
        with pytest.raises(CorpusGovernanceError) as refusal:
            main._check_corpus_before_any_table()
        return str(refusal.value)

    (video,), own_id = next((item["asset_filenames"], item["id"]) for item in shipped if item["kind"] == "video")
    for name, shown in ((f"{MARKER}.mp4", "item 0"), (video, own_id)):
        assert refused("video", name, manifest_drift_check="fast") == f"manifest drift: {shown}: size differs"
        assert refused("video", name, asset_source="mount") == f"media object size differs: {shown}"
    recall = refused("document", f"{MARKER}.docx", manifest_drift_check="off")
    assert recall.startswith("recall stop ") and "1 document item(s) would be indexed under the p1-floor gate, for example item 0; " in recall
    assert refused("document", f"{MARKER}.docx", asset_source="mount") == (
        "ASSET_SOURCE=mount serves approved videos only; an approved document cannot be served from the media store: item 0")
    monkeypatch.setattr(media_store, "object_path", lambda root, sha256: root.parent)  # what a link in the store could do
    assert refused("video", f"{MARKER}.mp4", asset_source="mount") == "media object path leaves SOURCE_MEDIA_ROOT: item 0"


def test_the_exceptions_inside_a_validation_error_are_bounded():
    many = create_model("Many", scores=(list[_Answer], ...))
    for count, inside in ((20, 20), (21, 0)):
        rendered = format_exception(_caught(lambda: many(scores=[{"score": 3}] * count)))
        assert rendered.count("| ValueError") == inside and MARKER not in rendered


# --- Real processes ---


def test_the_retention_job_s_line_names_each_table_with_its_number_of_deleted_rows(tmp_path):
    # Nothing else holds these numbers afterwards. SQLAlchemy's table names are of a text class of their own.
    from app.services.retention import GUEST_STUDY_RETENTION_DAYS
    from test_erasure_retention import _seed_everything

    database = f"sqlite:///{(tmp_path / 'retention.db').as_posix()}"
    engine = create_engine(database)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        for guest in ("guest-1", "guest-2"):
            _seed_everything(db, guest, created_at=datetime.now(UTC) - timedelta(days=GUEST_STUDY_RETENTION_DAYS + 30))
        db.commit()
    engine.dispose()
    code, output = _run(["-m", "app.workers.retention"], _environment(database))
    (entry,) = [json.loads(line) for line in output.splitlines() if '"job": "retention"' in line]
    assert code == 0 and entry["status"] == "ok" and {*entry["deleted"]} <= {*Base.metadata.tables}
    assert {name: entry["deleted"].get(name) for name in ("notes", "quiz_attempts", "tutor_messages")} == dict.fromkeys(("notes", "quiz_attempts", "tutor_messages"), 2)


def _environment(database_url: str, **values: str) -> dict[str, str]:
    dropped = {"TEST_DATABASE_URL", "K_REVISION", "CONFIG_PACKAGE_PATH", "CORPUS_MANIFEST_PATH", "PYTHONWARNINGS"}
    kept = {key: value for key, value in os.environ.items() if key not in dropped}
    return {**kept, "DATABASE_URL": database_url, "ENVIRONMENT": "development", "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8", **values}


def _run(arguments: list[str], environment: dict[str, str]) -> tuple[int, str]:
    done = subprocess.run([sys.executable, *arguments], cwd=API_ROOT, env=environment, capture_output=True, text=True, encoding="utf-8", timeout=240)
    output = done.stdout + done.stderr
    assert MARKER not in output, output[-6000:]
    return done.returncode, output


# The API as uvicorn loads it, with one route that fails on every path a running process has.
PROBE = f'''
import asyncio, atexit, threading, warnings
from app.main import app
from app import main
from sqlalchemy import exc

MARKER = "{MARKER}"

class Finaliser:
    def __repr__(self): return MARKER
    def __del__(self): raise BufferError(MARKER)

def in_thread(): raise ArithmeticError(MARKER)
async def in_task(): raise EOFError(MARKER)
def at_exit(): raise ReferenceError(MARKER)
atexit.register(at_exit)

@app.get("/probe")
async def probe():
    thread = threading.Thread(target=in_thread, name="probe-thread")
    thread.start()
    thread.join()
    asyncio.get_running_loop().create_task(in_task())
    await asyncio.sleep(0)
    Finaliser()
    warnings.warn("Expected a number but got " + MARKER, FutureWarning)
    raise exc.IntegrityError("INSERT INTO messages VALUES (:question)", {{"question": MARKER}}, ValueError(MARKER))

@app.get("/probe-again")
def probe_again():  # not a database error: Starlette raises it again after the answer, and uvicorn logs it too
    raise RuntimeError(MARKER)
'''
SERVE = f'''
import threading, time, urllib.error, urllib.request
import uvicorn

server = uvicorn.Server(uvicorn.Config("probe:app", host="127.0.0.1", port=0, log_level="info", access_log=False))

def drive():
    while not server.started:
        time.sleep(0.05)
    try:
        for path in ("probe", "probe-again"):
            try:
                urllib.request.urlopen("http://127.0.0.1:%d/%s" % (server.servers[0].sockets[0].getsockname()[1], path), timeout=60)
            except urllib.error.HTTPError as error:
                print("status", error.code, error.read().decode())
    finally:
        server.should_exit = True

threading.Thread(target=drive, daemon=True).start()  # ends with a server that does not start
server.run()
raise LookupError("{MARKER}")
'''


def test_no_exception_text_leaves_a_running_api_process(fresh_database_url, tmp_path):
    (tmp_path / "probe.py").write_text(PROBE, encoding="utf-8")
    code, output = _run(["-c", SERVE], _environment(fresh_database_url, PYTHONPATH=os.pathsep.join([str(API_ROOT), str(tmp_path)])))

    assert code == 1
    # The answers to the client are what they were.
    assert output.count('status 500 {"error":"internal","detail":"Unexpected server error."}') == 2
    entries = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
    unhandled, again = [entry["message"] for entry in entries if entry.get("event") == "http.unhandled_error"]
    assert again.endswith("\nRuntimeError")
    assert unhandled.startswith("Unhandled server error\nTraceback (most recent call last):\n")
    assert unhandled.endswith("\nsqlalchemy.exc.IntegrityError") and re.search(r'probe\.py", line \d+, in probe\n', unhandled)
    (task,) = [entry["message"] for entry in entries if entry["logger"] == "asyncio"]
    assert task.startswith("Task exception was never retrieved\n") and "coro=<in_task() done" in task and task.endswith("\nEOFError")
    (warned,) = [entry["message"] for entry in entries if entry["logger"] == "py.warnings" and "FutureWarning" in entry["message"]]
    assert re.fullmatch(r".*probe\.py:\d+: FutureWarning", warned)
    # Past the loggers, or by uvicorn's own handlers: plain text.
    plain = "\n".join(line for line in output.splitlines() if not line.startswith("{"))
    for expected in (
        r'^ERROR: +Exception in ASGI application\nTraceback \(most recent call last\):\n(.*\n)+  File ".*probe\.py", line \d+, in probe_again\nRuntimeError$',
        r'^Exception in thread probe-thread:\nTraceback \(most recent call last\):\n(  .*\n)+ArithmeticError$',
        r'^Exception ignored in function:\nTraceback \(most recent call last\):\n  .*probe\.py", line \d+, in __del__\nBufferError$',
        r'^Traceback \(most recent call last\):\n  File "<string>", line \d+, in <module>\nLookupError$',
        r'^Exception ignored( in \w+)?:\nTraceback \(most recent call last\):\n  .*probe\.py", line \d+, in at_exit\nReferenceError$',
    ):
        assert re.search(expected, plain, re.MULTILINE), (expected, plain)


FAILING_START = f'''
from app.main import app
from app import main

def fail(): raise PermissionError("{MARKER}")
main._initialize_database = fail
'''


def test_no_exception_text_leaves_an_api_process_that_cannot_start(fresh_database_url, tmp_path):
    (tmp_path / "failing.py").write_text(FAILING_START, encoding="utf-8")
    environment = _environment(fresh_database_url, PYTHONPATH=os.pathsep.join([str(API_ROOT), str(tmp_path)]))
    code, output = _run(["-m", "uvicorn", "failing:app", "--host", "127.0.0.1", "--port", "0"], environment)
    assert code == 3 and "Application startup failed. Exiting." in output
    assert re.search(r'^ERROR: +Traceback \(most recent call last\):\n(  .*\n)+  .*failing\.py", line \d+, in fail\nPermissionError$', output, re.MULTILINE), output

    # A refused setting ends the import itself: the setting and, for one that a rule of the code refused, the rule's frame.
    code, output = _run(["-m", "uvicorn", "app.main:app", "--port", "0"], _environment(fresh_database_url, MODEL_EGRESS_PROVIDERS=f"{MARKER}!", V1_PIPELINE=MARKER))
    assert code == 1
    # The rule's own text, once and before the traceback. The value of the wrong kind has none that is printed.
    assert re.findall("^Start-up refused: .*$", output, re.MULTILINE) == [
        "Start-up refused: MODEL_EGRESS_PROVIDERS: entry 1 of the list is not a provider or adapter name ([a-z0-9][a-z0-9-]{0,63})"]
    assert re.search(r'^pydantic_core\._pydantic_core\.ValidationError\n  setting V1_PIPELINE: literal_error\n  setting MODEL_EGRESS_PROVIDERS: value_error\n'
                     r'  \+-- exception 1 of 1 inside:\n  \| Traceback \(most recent call last\):\n'
                     r'  \|   File ".*config\.py", line \d+, in check_names\n  \| app\.core\.exception_text\.SettingRefused$', output, re.MULTILINE), output


def test_a_refused_package_or_secret_prints_its_reason_and_the_traceback_has_none(tmp_path):
    path = tmp_path / DEFAULT_PACKAGE_PATH.name
    shutil.copytree(DEFAULT_PACKAGE_PATH.parent / "schemas", tmp_path / "schemas")
    serve = ["-m", "uvicorn", "app.main:app", "--port", "0"]

    def write(change: Callable[[Any], None]) -> str:
        raw = json.loads(DEFAULT_PACKAGE_PATH.read_text(encoding="utf-8"))
        change(raw)
        path.write_text(json.dumps(raw), encoding="utf-8")
        path.with_name(f"{path.name}.sha256").write_text(f"{canonical_sha256(raw)}\n", encoding="utf-8")
        return str(path)

    # A name in the application's own folder is somebody's text too, and so is the pattern that Python's own text quotes.
    for package, reason in (
        (str(DEFAULT_PACKAGE_PATH.with_name(f"{MARKER}.json")), "Could not load the configuration package at the given path "
         "(the API's is CONFIG_PACKAGE_PATH): FileNotFoundError"),
        (write(lambda raw: raw["tutor_pipeline"]["idempotency"].update(key_pattern=f"(?P<{MARKER}>x)")),
         "Configuration package: tutor_pipeline.idempotency.key_pattern is no regular expression (position 4)"),
    ):
        code, output = _run(serve, _environment("sqlite://", CONFIG_PACKAGE_PATH=package))
        assert code == 3 and re.findall("^Start-up refused: .*$", output, re.MULTILINE) == [f"Start-up refused: ConfigPackageError: {reason}"], output

    write(lambda raw: raw["gateway"]["embeddings"].update(model_id=MARKER, model_version="latest"))
    code, output = _run(serve, _environment("sqlite://", CONFIG_PACKAGE_PATH=str(path)))
    assert code == 3 and output.count("gateway.embeddings is unpinned") == 1, output
    assert re.search("^Start-up refused: ConfigPackageError: Configuration package: gateway.embeddings is unpinned", output, re.MULTILINE), output
    assert re.search(r'config_package\.py", line \d+, in _parse_embeddings\n  File ".*config_package\.py", line \d+, in _require\n'
                     r'app\.core\.config_package\.ConfigPackageError$', output, re.MULTILINE), output

    environment = _environment("sqlite://", ENVIRONMENT="production")
    environment.pop("GUEST_TOKEN_SECRET", None)
    code, output = _run(serve, environment)
    reason = "Start-up refused: RuntimeError: GUEST_TOKEN_SECRET of at least 32 characters is required outside development."
    assert code == 3 and [line for line in output.splitlines() if "of at least 32 characters" in line] == [reason], output
    assert re.search(r'guest_tokens\.py", line \d+, in require_guest_token_secret\nRuntimeError$', output, re.MULTILINE), output


def test_refused_course_files_and_a_database_url_without_a_user_print_their_reason(tmp_path):
    # The course files are read after the database step, by a check of its own.
    path = tmp_path / DEFAULT_PACKAGE_PATH.name
    raw = json.loads(DEFAULT_PACKAGE_PATH.read_text(encoding="utf-8"))
    raw["span_identity"]["parser"]["version"] = MARKER
    shutil.copytree(DEFAULT_PACKAGE_PATH.parent / "schemas", tmp_path / "schemas")
    path.write_text(json.dumps(raw), encoding="utf-8")
    code, output = _run(["-m", "uvicorn", "app.main:app", "--port", "0"], _environment("sqlite://", CONFIG_PACKAGE_PATH=str(path)))
    assert code == 3 and re.findall("^Start-up refused: .*$", output, re.MULTILINE) == [
        f"Start-up refused: SpanBuildError: Span scheme span-v2 needs its pinned libraries: python-docx {importlib.metadata.version('python-docx')} "
        "installed, package pins another version"], output

    # Before that, app.core.db refuses its own setting when it is imported, in a job or a migration too.
    environment = _environment(f"postgresql+psycopg://127.0.0.1/{MARKER}", CLOUD_SQL_CONNECTION_NAME="project:region:instance")
    code, output = _run(["-m", "app.workers.retention"], environment)
    assert code == 1 and re.findall("^Start-up refused: .*$", output, re.MULTILINE) == [
        "Start-up refused: SettingRefused: DATABASE_URL must include a database name and username when CLOUD_SQL_CONNECTION_NAME is set."], output
    assert output.rstrip().endswith("\napp.core.exception_text.SettingRefused")


def test_no_exception_text_leaves_a_job(tmp_path):
    # An empty database: the statement of the first query is in the error's text.
    environment = _environment(f"sqlite:///{(tmp_path / 'empty.db').as_posix()}")
    code, output = _run(["-m", "app.workers.retention"], environment)
    (failed,) = [json.loads(line) for line in output.splitlines() if '"job": "retention"' in line]
    assert code == 1 and (failed["severity"], failed["status"]) == ("ERROR", "failed")
    assert failed["message"].startswith("Retention job failed\nTraceback") and failed["message"].endswith("\nsqlalchemy.exc.OperationalError")
    assert "[SQL" not in output and "no such table" not in output

    # A job that does not catch it: Python prints the traceback.
    code, output = _run(["-m", "app.workers.gateway_stop"], environment)
    assert code == 1 and output.rstrip().endswith("\nsqlalchemy.exc.OperationalError") and "in stop_rows" in output
    assert "[SQL" not in output and "no such table" not in output


def test_no_exception_text_leaves_a_migration(tmp_path):
    # The texts a migration writes for its operator still appear: test_phase11_migrations.py and
    # test_response_ledger_migrations.py read them from the same command.
    (tmp_path / "broken.db").write_bytes(b"not a database " * 100)
    code, output = _run(["-m", "alembic", "upgrade", "head"], _environment(f"sqlite:///{(tmp_path / 'broken.db').as_posix()}"))
    assert code == 1 and output.rstrip().endswith("\nsqlalchemy.exc.DatabaseError") and "sqlite3.DatabaseError" in output
    assert "[SQL" not in output and "file is not a database" not in output and "Migration refused" not in output

    # Only the refusal that a migration's own file raises is printed, not every RuntimeError.
    elsewhere = tmp_path / "elsewhere.py"
    elsewhere.write_text(f"""
from alembic.runtime.environment import EnvironmentContext
def fail(*_, **__): raise RuntimeError("{MARKER}")
EnvironmentContext.run_migrations = fail
from alembic.config import main
main(["upgrade", "head"])
""", encoding="utf-8")
    code, output = _run([str(elsewhere)], _environment("sqlite://", PYTHONPATH=str(API_ROOT)))
    assert code == 1 and output.rstrip().endswith("\nRuntimeError") and "Migration refused" not in output


# --- The source ---


def _first_statements(path: Path) -> list[str]:
    body = ast.parse(path.read_text(encoding="utf-8")).body
    return [ast.unparse(node) for node in body if not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant))]


def test_every_entry_point_installs_the_hooks_before_its_other_imports():
    installed = ["from app.core.log_redaction import install_log_redaction", "install_log_redaction()"]
    assert _first_statements(APP_ROOT / "main.py")[:2] == [f"{installed[0]}, refusal_printed", installed[1]]
    # Python imports the package before any module in it, so this covers every `python -m app.workers.<name>`.
    assert _first_statements(APP_ROOT / "workers" / "__init__.py") == installed
    migrations = _first_statements(API_ROOT / "alembic" / "env.py")
    assert next(index for index, line in enumerate(migrations) if line.startswith("from app")) == migrations.index(installed[0])
    assert migrations.index(installed[1]) == migrations.index(installed[0]) + 1
    runnable = {path.relative_to(APP_ROOT).parts[0] for path in APP_ROOT.rglob("*.py") if "if __name__ ==" in path.read_text(encoding="utf-8")}
    assert runnable == {"workers"}


def test_only_the_checks_of_the_configuration_print_a_reason():
    """The exact checks that may print fixed reasons. The receipt check inspects schema, never learner data."""
    found = []
    for path in sorted(APP_ROOT.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        blocks = [node for node in ast.walk(tree) if isinstance(node, (ast.With, ast.AsyncWith))]
        for call in (node for node in ast.walk(tree) if isinstance(node, ast.Call) and ast.unparse(node.func).endswith("refusal_printed")):
            (body,) = [block.body for block in blocks if len(block.items) == 1 and block.items[0].context_expr is call]
            found.append((path.name, ast.unparse(call), [ast.unparse(statement) for statement in body]))
    assert found == [
        ("config.py", "refusal_printed(ValidationError)", ["return Settings()"]),
        ("db.py", "refusal_printed(SettingRefused)",
         ["raise SettingRefused('DATABASE_URL must include a database name and username when CLOUD_SQL_CONNECTION_NAME is set.')"]),
        ("schema_upgrades.py", "refusal_printed(receipts.ProjectSubmissionSchemaError)", ["_expand_project_submissions(engine)"]),
        ("main.py", "refusal_printed(ConfigPackageError, CorpusGovernanceError)", ["_check_corpus_before_any_table()"]),
        ("main.py", "refusal_printed(RuntimeError)", ["require_guest_token_secret(settings)"]),
        ("main.py", "refusal_printed(CorpusGovernanceError, SpanBuildError)", ["store = get_course_store()"]),
    ]


def test_the_reason_of_a_refused_setting_holds_no_value():
    """The settings' rules raise SettingRefused, and its text takes in only what the code itself writes."""
    # Flag names with one of the code's own words for their value; a refused package's reason; a position in a list.
    allowed = {"names", "flag.upper()", "exc", "number"}
    texts = 0
    for name in ("config.py", "phase8_settings.py", "phase12_settings.py"):
        for node in ast.walk(ast.parse((APP_ROOT / "core" / name).read_text(encoding="utf-8"))):
            if isinstance(node, ast.Raise) and node.exc is not None:
                kind = ast.unparse(node.exc.func)
                assert kind == "SettingRefused" or (name, kind) == ("phase8_settings.py", "ConfigPackageError"), (name, node.lineno)
                (reason,) = node.exc.args
                assert isinstance(reason, (ast.Constant, ast.JoinedStr)), (name, node.lineno)
                if kind == "SettingRefused":
                    texts += 1
                    assert {ast.unparse(part.value) for part in ast.walk(reason) if isinstance(part, ast.FormattedValue)} <= allowed, (name, node.lineno)
            # exc is a refused package's, whose text repeats no library's error but a position in the file.
            if isinstance(node, ast.ExceptHandler) and any(isinstance(part, ast.FormattedValue) and ast.unparse(part.value) == "exc" for part in ast.walk(node)):
                assert ast.unparse(node.type) == "ConfigPackageError", (name, node.lineno)
    assert texts >= 41  # The walk sees today's rules, and a new one may join them.


def _prints_an_exception(source: str) -> list[int]:
    """The lines that hand a caught exception to print, a stream or the end of the process."""
    found = []
    for handler in (node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.ExceptHandler) and node.name):
        for call in (node for statement in handler.body for node in ast.walk(statement) if isinstance(node, ast.Call)):
            called = ast.unparse(call.func).rsplit(".", 1)[-1]
            if called in {"print", "write", "write_line", "exit", "error", "SystemExit", "print_exc", "print_exception"} and "log" not in ast.unparse(call.func).lower():
                if called.startswith("print_") or any(isinstance(node, ast.Name) and node.id == handler.name for item in call.args for node in ast.walk(item)):
                    found.append(call.lineno)
    return found


def test_the_application_never_prints_an_exception_itself():
    assert {str(path): lines for path in APP_ROOT.rglob("*.py") if (lines := _prints_an_exception(path.read_text(encoding="utf-8")))} == {}
    template = textwrap.dedent("""
        try:
            work()
        except ValueError as exc:
            {}
    """)
    for line in ("print(exc)", "sys.exit(f'failed: {exc}')", "sys.stderr.write(str(exc))", "write_line(f'failed: {exc}')", "parser.error(str(exc))",
                 "traceback.print_exc()"):
        assert _prints_an_exception(template.format(line)) == [5], line
    assert _prints_an_exception(template.format("print('failed')")) == []


def _exits_with_a_text(source: str) -> list[int]:
    """The lines that end the process with anything but nothing, a number, a constant's name or main()'s result. A
    parser's exit(2, "...") may add a constant text."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and ast.unparse(node.func).rsplit(".", 1)[-1] in {"SystemExit", "exit", "_exit"}:
            for place, value in enumerate((*node.args, *node.keywords)):
                constant = isinstance(value, ast.Constant) and (isinstance(value.value, int) or place > 0)
                if not constant and not (isinstance(value, ast.Name) and value.id.isupper()) and ast.unparse(value) != "main()":
                    found.append(node.lineno)
    return found


def test_the_application_never_ends_a_process_with_a_text():
    # Python prints the argument of an uncaught SystemExit itself, past sys.excepthook.
    sources = [*APP_ROOT.rglob("*.py"), *(API_ROOT / "alembic").rglob("*.py")]
    assert {str(path): lines for path in sources if (lines := _exits_with_a_text(path.read_text(encoding="utf-8")))} == {}
    for line in ("raise SystemExit(str(exc))", "raise SystemExit('refused')", "sys.exit(f'refused: {exc}')", "sys.exit(exc)", "exit(message)", "parser.exit(2, str(exc))"):
        assert _exits_with_a_text(line) == [1], line
    for line in ("raise SystemExit", "raise SystemExit()", "sys.exit(2)", "raise SystemExit(EXIT_USAGE)", "sys.exit(main())", "parser.exit(2, 'No posting committed.')"):
        assert _exits_with_a_text(line) == [], line
