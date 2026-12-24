"""What the read-only export commands share: one read-only database snapshot, one JSON object, one set of refusals.

export_x6_audit_snapshot.py, export_citation_spans.py and export_ranking_log.py use it. It has no command of its own.

The database. read_only_session opens one transaction that sees one snapshot and that the database itself keeps from
writing; it always ends with a rollback:
  PostgreSQL  REPEATABLE READ and READ ONLY, both read back from the server before the first row is read;
  SQLite      PRAGMA query_only and an explicit BEGIN with a first read. The driver alone would open no transaction for
              a SELECT, so two reads could see two states.
Another database is refused. connect_as_the_api uses the API's own engine (app.core.db: the Cloud SQL Python connector
when CLOUD_SQL_CONNECTION_NAME is set), and only when this process names DATABASE_URL and ENVIRONMENT itself: neither
has a default here. Every setting comes from the process environment: the settings file that the application also reads
from the working folder is not read, because it could name another Cloud SQL instance or another build. A SQLite file
that does not exist is refused, because opening it would create it.

The output. The object is built in a temporary file that the system deletes, and only a complete object is copied to
standard output or to a new file, and memory does not grow with the number of rows. So a refusal prints nothing on
standard output, except output_failed: a write that breaks half-way can leave a part of the object there. An existing file
is never opened for writing.

Refusals. The last line on standard error: `refused: <code>: <fixed text>`. No stored value, path or exception text is in
it. With settings_refused the application's own masked line, `Start-up refused: <reason>`, can come before it. When
standard error is closed, nothing is printed; the exit code stays.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import sys
import tempfile
from typing import IO, Any

REPO_ROOT = Path(__file__).resolve().parents[1]
API_ROOT = REPO_ROOT / "apps" / "api"

EXIT_OK, EXIT_REFUSED, EXIT_USAGE = 0, 1, 2
ENVIRONMENTS = ("development", "staging", "preview", "production")
# The tools that read the exports refuse a larger input.
MAX_BYTES = 64 * 1024 * 1024
SPOOL_BYTES = 1024 * 1024
BATCH = 500

# code -> (exit code, text). Exit 1: the database was read and cannot give this export. Exit 2: nothing could be judged.
COMMON_REFUSALS: dict[str, tuple[int, str]] = {
    "export_too_large": (EXIT_REFUSED, "the export is larger than 64 MiB, which its reader refuses"),
    "stored_value_refused": (EXIT_REFUSED, "a stored value does not have the form of its field, so it is not copied"),
    "database_not_named": (EXIT_USAGE, "set DATABASE_URL and ENVIRONMENT for this command; it uses no default"),
    "other_environment": (EXIT_USAGE, "--environment differs from the ENVIRONMENT of this process"),
    "settings_refused": (EXIT_USAGE, "the application's settings do not load"),
    "database_not_found": (EXIT_USAGE, "the SQLite file does not exist; it is not created"),
    "database_uri_refused": (EXIT_USAGE, "name a SQLite file by its path, not by a file: address, which can create it"),
    "database_not_read_only": (EXIT_USAGE, "the database does not confirm one read-only snapshot"),
    "database_failed": (EXIT_USAGE, "the database cannot be reached or read"),
    "output_exists": (EXIT_USAGE, "the output file exists; it is not overwritten"),
    "output_not_allowed": (EXIT_USAGE, "the output must be a new file in an existing folder outside any Git checkout"),
    "output_failed": (EXIT_USAGE, "the output could not be written in full"),
    "failed": (EXIT_USAGE, "the command stopped on an unexpected error"),
}


class Refused(Exception):
    """A refusal by its code; the code's text and exit code are in the command's table."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


# --------------------------------------------------------------------------------------------------- arguments


class _Once(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        given = getattr(namespace, "_given", None) or set()
        if self.dest in given:
            parser.error(f"{option_string} is given twice")
        given.add(self.dest)
        namespace._given = given
        setattr(namespace, self.dest, values)


def base_parser(description: str | None, *, private: bool = False) -> argparse.ArgumentParser:
    """The options of every export. A private one names its new file and never goes to standard output."""
    if sys.stderr is None:
        # A closed standard error: print() and argparse would then write their messages to standard output.
        sys.stderr = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    parser = argparse.ArgumentParser(description=description, formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False)
    parser.add_argument("--environment", action=_Once, required=True, choices=ENVIRONMENTS, help="the environment of the database")
    where = "a new private file outside any Git checkout" if private else "a new file outside any Git checkout (default: standard output)"
    parser.add_argument("--output", action=_Once, type=Path, required=private, default=None, help=where)
    return parser


def add_option(parser: argparse.ArgumentParser, name: str, **options: Any) -> None:
    parser.add_argument(name, action=_Once, **options)


# ---------------------------------------------------------------------------------------------------- database


def connect_as_the_api(environment: str) -> Any:
    """The API's engine, when this process names the database and the environment and the settings agree with the option."""
    if not os.environ.get("DATABASE_URL") or not os.environ.get("ENVIRONMENT"):
        raise Refused("database_not_named")
    try:
        from app.core.config import Settings, get_settings

        # The process environment alone names the database and the build, never a settings file of the working folder.
        Settings.model_config["env_file"] = None
        named = get_settings().environment.lower()
    except Exception as exc:  # noqa: BLE001 - its text can hold a setting's value
        raise Refused("settings_refused") from exc
    if named != environment:
        raise Refused("other_environment")
    try:
        from app.core.db import engine
        from app.core.log_redaction import install_log_redaction
    except Exception as exc:  # noqa: BLE001 - as above
        raise Refused("settings_refused") from exc
    install_log_redaction()
    return engine


@contextmanager
def read_only_session(engine: Any) -> Iterator[Any]:
    """A session over one read-only transaction with one snapshot; rolled back at the end, whatever happened."""
    from sqlalchemy.orm import Session

    dialect = engine.dialect.name
    if dialect == "sqlite":
        name = engine.url.database
        if name and name.lower().startswith("file:"):
            raise Refused("database_uri_refused")
        if name and name != ":memory:" and not Path(name).is_file():
            raise Refused("database_not_found")
    elif dialect != "postgresql":
        raise Refused("database_not_read_only")
    try:
        connection = engine.connect()
    except Exception as exc:  # noqa: BLE001 - the Cloud SQL connector raises errors of its own; their text can name an account
        raise Refused("database_failed") from exc
    restricted = None
    try:
        if dialect == "sqlite":
            restricted = connection.exec_driver_sql("PRAGMA query_only").scalar()
            connection.exec_driver_sql("PRAGMA query_only=ON")
            connection.exec_driver_sql("BEGIN")
            confirmed = connection.exec_driver_sql("PRAGMA query_only").scalar() == 1
        else:
            connection.execution_options(isolation_level="REPEATABLE READ", postgresql_readonly=True)
            confirmed = (connection.exec_driver_sql("SHOW transaction_read_only").scalar() == "on"
                         and connection.exec_driver_sql("SHOW transaction_isolation").scalar() == "repeatable read")
        if not confirmed:
            raise Refused("database_not_read_only")
        # The first read fixes the snapshot, so a time that build() takes is not earlier than what it reads.
        connection.exec_driver_sql("SELECT count(*) FROM response_ledger_head").scalar()
        session = Session(bind=connection, autoflush=False)
        try:
            yield session
        finally:
            session.close()
    finally:
        try:
            connection.rollback()
            if restricted is not None:
                # As the pool gave it: a connection that its owner had restricted stays so.
                connection.exec_driver_sql(f"PRAGMA query_only={int(restricted)}")
                connection.rollback()
        except BaseException:
            connection.invalidate()  # its state is unknown, so it does not go back to the pool
            raise
        finally:
            connection.close()


def moment(session: Any, when: datetime) -> Any:
    """A time to compare a stored time with. SQLite keeps times as text, some with a fraction and some without; text
    without a zero fraction sorts at or before both forms of the same second."""
    from sqlalchemy import String, literal

    when = when.astimezone(UTC)
    if session.get_bind().dialect.name != "sqlite":
        return when
    return literal(when.strftime("%Y-%m-%d %H:%M:%S") + (f".{when.microsecond:06d}" if when.microsecond else ""), String)


def seconds(when: datetime) -> str:
    """UTC in whole seconds, rounded down; a stored time without a zone is UTC."""
    when = when.replace(tzinfo=UTC) if when.tzinfo is None else when.astimezone(UTC)
    return f"{when.year:04d}-{when:%m-%dT%H:%M:%S}Z"


def clock() -> datetime:
    return datetime.now(UTC)


# ------------------------------------------------------------------------------------------------------ output


def encode(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode("ascii")


class Rows:
    """A JSON array that grows in a temporary file."""

    def __init__(self) -> None:
        self.file: IO[bytes] = tempfile.SpooledTemporaryFile(max_size=SPOOL_BYTES)
        self.count = 0

    def add(self, row: dict) -> None:
        data = encode(row)
        if self.file.tell() + len(data) + 1 > MAX_BYTES:
            raise Refused("export_too_large")
        self.file.write((b"," if self.count else b"") + data)
        self.count += 1

    def __enter__(self) -> Rows:
        return self

    def __exit__(self, *_: Any) -> None:
        self.file.close()


def _blocks(file: IO[bytes]) -> Iterator[bytes]:
    file.seek(0)
    while block := file.read(SPOOL_BYTES):
        yield block


def _pieces(fields: Iterable[tuple[str, Any]]) -> Iterator[bytes]:
    for number, (name, value) in enumerate(fields):
        yield (b"," if number else b"{") + encode(name) + b":"
        if isinstance(value, Rows):
            yield b"["
            yield from _blocks(value.file)
            yield b"]"
        else:
            yield encode(value)
    yield b"}\n"


def compose(fields: Iterable[tuple[str, Any]], target: IO[bytes]) -> None:
    """One JSON object, its keys in the given order, into `target`."""
    size = 0
    for piece in _pieces(fields):
        size += len(piece)
        if size > MAX_BYTES:
            raise Refused("export_too_large")
        target.write(piece)


def check_output(path: Path | None) -> None:
    """Before any database work: the output is a new file in an existing folder outside this and any other checkout."""
    if path is None:
        return
    try:
        if os.path.lexists(path):
            raise Refused("output_exists")
        folder = path.resolve().parent
        if not folder.is_dir() or any(parent == REPO_ROOT or (parent / ".git").exists() for parent in (folder, *folder.parents)):
            raise Refused("output_not_allowed")
    except (OSError, RuntimeError, ValueError) as exc:
        raise Refused("output_not_allowed") from exc


def _write_all(target: IO[bytes], block: bytes) -> None:
    """A raw stream may take a part of a block, or nothing (None), without an error."""
    rest = memoryview(block)
    while rest:
        taken = target.write(rest)
        if type(taken) is not int or not 0 < taken <= len(rest):
            raise OSError("the stream did not take the block")
        rest = rest[taken:]


def deliver(source: IO[bytes], path: Path | None, stdout: IO[bytes] | None) -> None:
    if path is None:
        if stdout is None:
            raise Refused("output_failed")
        try:
            for block in _blocks(source):
                _write_all(stdout, block)
            stdout.flush()
        except (OSError, ValueError) as exc:
            raise Refused("output_failed") from exc
        return
    try:
        handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    except FileExistsError as exc:
        raise Refused("output_exists") from exc
    except OSError as exc:
        raise Refused("output_failed") from exc
    try:
        with os.fdopen(handle, "wb") as file:
            for block in _blocks(source):
                _write_all(file, block)
            file.flush()
            os.fsync(file.fileno())
    except BaseException as exc:
        # The file is this call's own: O_EXCL created it.
        path.unlink(missing_ok=True)
        if isinstance(exc, OSError):
            raise Refused("output_failed") from exc
        raise


# --------------------------------------------------------------------------------------------------------- run


def run(args: argparse.Namespace, build: Callable[[Any, IO[bytes]], None], *, refusals: dict[str, tuple[int, str]], engine: Any = None,
        stdout: IO[bytes] | None = None, prepare: Callable[[], None] | None = None) -> int:
    """Check the output, call prepare() for what needs no database, open the snapshot, let `build(session, target)` write
    the object, close the database, deliver."""
    from sqlalchemy.exc import SQLAlchemyError

    code = None
    try:
        check_output(args.output)
        if prepare is not None:
            prepare()
        if engine is None:
            engine = connect_as_the_api(args.environment)
        with tempfile.SpooledTemporaryFile(max_size=SPOOL_BYTES) as target:
            try:
                with read_only_session(engine) as session:
                    build(session, target)
            except (SQLAlchemyError, ConnectionError, TimeoutError) as exc:
                raise Refused("database_failed") from exc
            deliver(target, args.output, stdout if stdout is not None or sys.stdout is None else sys.stdout.buffer)
    except Refused as exc:
        code = exc.code
    except Exception:  # noqa: BLE001 - the last handler: an exception's text can hold a stored value
        code = "failed"
    if code is None:
        return EXIT_OK
    exit_code, text = refusals[code]
    if code == "output_failed" and args.output is None and stdout is None:
        # A closed standard output: the interpreter's own flush at exit must not fail a second time.
        sys.stdout = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    print(f"refused: {code}: {text}", file=sys.stderr)
    return exit_code
