"""Strict input, one JSON object of output and committed samples for the offline Phase 12 tools of slice 12-4.

Not an entry point. It imports the standard library only, starts no process and opens no connection. A refusal names a
part and a field, never a value.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
import json
import math
import os
from pathlib import Path
import re
import sys
from typing import Any, NoReturn

LIMIT = 64 * 1024 * 1024
SHA256 = re.compile(r"[0-9a-f]{64}")
COMMIT = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
SECOND = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
CODE = re.compile(r"[a-z][a-z0-9_]{0,63}")
UNREADABLE = "input"


class Unreadable(ValueError):
    """The place of the first unreadable part, `<part>` or `<part>.<field>`; never an input value."""

    def __init__(self, place: str) -> None:
        super().__init__(place)
        self.place = place


class ClosedOutput(OSError):
    """The result did not reach the standard output in full."""


def now() -> datetime:
    """The one clock of these tools, in whole seconds of UTC; the tests replace it."""
    return datetime.now(UTC).replace(microsecond=0)


# ------------------------------------------------------------------------------------------------------- arguments


class Parser(argparse.ArgumentParser):
    """No abbreviated option and no option twice. Wrong arguments end with code 2, and no message repeats a value."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, allow_abbrev=False, **kwargs)

    def parse_known_args(self, args=None, namespace=None):  # noqa: ANN001, ANN201 - the signature of argparse
        given = list(sys.argv[1:] if args is None else args)
        names = [text.partition("=")[0] for text in given if text.startswith("--") and text != "--"]
        if len(set(names)) != len(names):
            self.wrong("an option is given twice")
        return super().parse_known_args(given, namespace)

    def error(self, message: str) -> NoReturn:
        """argparse puts the argument itself into its messages, so none of them is shown."""
        self.wrong("an option is unknown, missing or has a wrong value")

    def wrong(self, message: str) -> NoReturn:
        """End with a fixed text of the tool."""
        super().error(message)


# ----------------------------------------------------------------------------------------------------------- input


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError("a key stands twice")
    return found


def _finite(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("a number is not finite")
    return value


def decode(data: bytes, part: str) -> Any:
    """One JSON value from bounded UTF-8 bytes, with or without a byte order mark."""
    if not isinstance(data, bytes) or len(data) > LIMIT:
        raise Unreadable(part)
    try:
        return json.loads(data.decode("utf-8-sig"), object_pairs_hook=_unique, parse_float=_finite, parse_constant=_finite)
    except (ValueError, RecursionError):
        raise Unreadable(part) from None


def read_stdin(part: str) -> bytes:
    """The bytes of the standard input, whatever encoding the console has."""
    try:
        data = sys.stdin.buffer.read(LIMIT + 1)
    except (OSError, ValueError, AttributeError):
        raise Unreadable(part) from None
    if len(data) > LIMIT:
        raise Unreadable(part)
    return data


def read_file(path: Path, part: str) -> bytes:
    """The bytes of one regular file."""
    try:
        if not path.is_file():
            raise Unreadable(part)
        with path.open("rb") as file:
            data = file.read(LIMIT + 1)
    except (OSError, ValueError):  # Unreadable is a ValueError, and names the same part
        raise Unreadable(part) from None
    if len(data) > LIMIT:
        raise Unreadable(part)
    return data


# ---------------------------------------------------------------------------------------------------------- fields


def need(condition: object, place: str) -> None:
    if not condition:
        raise Unreadable(place)


def keys(value: Any, required: Iterable[str], place: str, *, optional: Iterable[str] = ()) -> dict[str, Any]:
    """An object with exactly these keys. A missing key is named; an unknown one is not, because it is input."""
    need(isinstance(value, dict), place)
    required = tuple(required)
    for name in required:
        need(name in value, f"{place}.{name}")
    need(set(value) <= {*required, *optional}, place)
    return value


def envelope(value: Any, report: str, fields: Iterable[str], part: str, *, optional: Iterable[str] = ()) -> dict[str, Any]:
    """An object of one kind: `report` and `format_version` come first."""
    keys(value, ("report", "format_version", *fields), part, optional=optional)
    need(value["report"] == report and next(iter(value)) == "report", f"{part}.report")
    need(type(value["format_version"]) is int and value["format_version"] == 1 and list(value)[1] == "format_version",
         f"{part}.format_version")
    return value


def text(value: Any, pattern: re.Pattern[str], place: str) -> str:
    need(isinstance(value, str) and pattern.fullmatch(value), place)
    return value


def word(value: Any, allowed: Iterable[str], place: str) -> str:
    need(isinstance(value, str) and value in tuple(allowed), place)
    return value


def flag(value: Any, place: str) -> bool:
    need(type(value) is bool, place)
    return value


def count(value: Any, place: str, *, minimum: int = 0) -> int:
    need(type(value) is int and value >= minimum, place)
    return value


def items(value: Any, place: str) -> list[Any]:
    need(isinstance(value, list), place)
    return value


def moment(value: Any, place: str) -> datetime:
    """A time in whole seconds of UTC. A future one is readable: the caller judges it."""
    text(value, SECOND, place)
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError:
        raise Unreadable(place) from None


def stamp(when: datetime) -> str:
    when = when.astimezone(UTC)
    return f"{when.year:04d}-{when:%m-%dT%H:%M:%S}Z"


def gap(value: Any, codes: Iterable[str], place: str) -> str | None:
    """The code of a `{"not_measured": "<code>"}`, or None for another value. An unknown code is unreadable."""
    if not isinstance(value, dict) or "not_measured" not in value:
        return None
    keys(value, ("not_measured",), place)
    return word(value["not_measured"], codes, f"{place}.not_measured")


def not_measured(code: str) -> dict[str, str]:
    return {"not_measured": code}


# --------------------------------------------------------------------------------------------------------- output


def dump(value: Any) -> bytes:
    """A committed file: indent 2, no ASCII escapes, LF and a final newline."""
    return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


def emit(value: dict[str, Any]) -> None:
    """One JSON object on the standard output, in ASCII, so that no console encoding can change or refuse it."""
    data = (json.dumps(value, allow_nan=False) + "\n").encode("ascii")
    try:
        sys.stdout.flush()
        stream = getattr(sys.stdout, "buffer", None)
        if stream is None:
            sys.stdout.write(data.decode("ascii"))
        else:
            rest = memoryview(data)
            while rest:
                taken = stream.write(rest)
                if type(taken) is not int or not 0 < taken <= len(rest):
                    raise OSError("the output took no more")
                rest = rest[taken:]
        sys.stdout.flush()
    except (OSError, ValueError, AttributeError) as error:
        raise ClosedOutput from error


def _abandon_output() -> None:
    """The interpreter flushes the standard output once more at exit; a closed one must not change the exit code."""
    sys.stdout = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115


def finish(work: Callable[[], tuple[int, dict[str, Any]]], *, head: dict[str, Any], unreadable: int) -> int:
    """Run `work`, print its one object and return its exit code. The last handler: no exception text leaves here."""
    try:
        try:
            code, result = work()
        except Unreadable as error:
            code, result = unreadable, {**head, "problems": [f"{UNREADABLE}: {error.place}"]}
        except Exception:  # noqa: BLE001 - an exception's text can hold an input value
            code, result = unreadable, {**head, "problems": [UNREADABLE]}
        emit(result)
    except ClosedOutput:
        _abandon_output()
        return unreadable
    return code


# ------------------------------------------------------------------------------------------------ committed samples


class Refused(Exception):
    """A committed file that differs from its sources, or a file that is not overwritten."""


def check_file(path: Path, data: bytes) -> None:
    """The committed file is, byte for byte, what its sources give."""
    try:
        same = path.read_bytes() == data
    except OSError:
        same = False
    if not same:
        raise Refused(f"refused: {path.name} differs from its sources")


def write_file(path: Path, data: bytes) -> None:
    """Write a new file; an existing one stays as it is."""
    try:
        stream = path.open("xb")
    except FileExistsError:
        raise Refused(f"refused: {path.name} exists") from None
    created = None
    try:
        with stream as file:
            created = os.fstat(file.fileno())
            if file.write(data) != len(data):
                raise OSError("incomplete sample write")
    except BaseException:
        # A flush or close can fail after a successful write. Never remove a replacement at this path.
        if created is not None:
            try:
                if os.path.samestat(created, path.lstat()):
                    path.unlink()
            except OSError:
                pass  # Keep the original failure even if the output device is no longer accessible.
        raise
