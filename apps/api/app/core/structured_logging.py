"""Application logs as one JSON object per line, the shape Cloud Logging reads (plan Phase 1, item I).

Before this, the API configured no logging. Uvicorn sets up only its own loggers, so application records
at INFO were dropped, and WARNING and above reached stderr as bare text through Python's last-resort
handler (task 1.7, finding 2). Now each record is one line with `severity`, `message`, `logger` and `time`,
plus any fields passed as `extra={"json_fields": {...}}`, which the platform keeps as queryable fields.
The Phase 1 SLIs and the alert on overrides are built from those fields (`infra/cloudrun/observability.md`).
A traceback stays inside its record's message, so a failure is one entry, not one entry per line. It names the chain of
exceptions by class, with the code of a database or system error, and gives their frames (file, line number, function). It
carries no exception text and no source line, as no field does (the log rule, apps/api/tests/test_log_events.py), because
the text can hold data: a database error's holds its statement and parameters (core/exception_text.py; DI-153).
Python's warnings become lines too, by place and category. A field shows plain values only, like an argument of a
message, and any object as its class, a few named library classes excepted (core/log_redaction.py). Secrets are masked in
each text before it becomes JSON, so a line stays valid, and a secret with a character that JSON writes in another way is
masked too.

Phase 11 (design E18; plan 13.8, "JSON logs carrying 13.5 versions"): every line also carries a `versions` object, set
once at start-up (set_log_versions): the code commit, the Cloud Run revision (`cloud_run_revision`, from K_REVISION; an
operations field, named so it is not read as the Alembic revision), the Alembic revision the code expects
(`schema_revision`), the configuration package's version and sha256, and the corpus version. The API sets them in its
start-up check, after the package and the manifest have loaded; every worker and job sets them when it imports
app.workers.common, where a package or manifest that does not load leaves only its own fields null (a worker never
failed closed on them, and still does not). A line logged before either (or by a process that is neither) has the
commit and the Cloud Run revision from the settings and the others null. The other 13.5 versions (the prompt hashes of
both L5 passes, the pinned model ids and the MCP contract version) are not carried per line (DI-152).
"""

from collections.abc import Callable
from datetime import UTC, datetime
import json
import logging
from math import isfinite
import sys
from typing import TextIO

from app.core.log_redaction import by_name, fields_by_class, mask, report, traceback_text, withheld

FIELDS = "json_fields"
VERSIONS = "versions"
VERSION_KEYS = ("commit", "cloud_run_revision", "schema_revision", "config_package_version", "config_package_sha256", "corpus_version")
_versions: dict[str, str | None] | None = None
# The application's own loggers log from INFO; libraries from WARNING, which keeps httpx's per-request
# INFO lines out. Uvicorn keeps its own handlers and does not propagate to the root logger.
_APPLICATION_LOGGERS = ("qcai", "app")


def set_log_versions(versions: dict[str, str | None]) -> None:
    """Set the versions object every later line carries (once at start-up; a later call replaces it)."""
    global _versions
    missing = [key for key in VERSION_KEYS if key not in versions]
    if missing or set(versions) - set(VERSION_KEYS):
        raise ValueError(f"the log versions object takes exactly {', '.join(VERSION_KEYS)}")
    _versions = {key: None if versions[key] is None else str(versions[key]) for key in VERSION_KEYS}


def startup_versions(settings, package, registry) -> dict[str, str | None]:
    """The versions object start-up sets: the settings' commit and Cloud Run revision, the Alembic revision this code
    expects, and the package's and the corpus registry's versions; a package or registry of None leaves its fields null."""
    from app.services.ledger import SCHEMA_REVISION

    return {
        "commit": settings.git_sha,
        "cloud_run_revision": settings.k_revision,
        "schema_revision": SCHEMA_REVISION,
        "config_package_version": None if package is None else package.package_version,
        "config_package_sha256": None if package is None else package.sha256,
        "corpus_version": None if registry is None else registry.corpus_version,
    }


def log_versions() -> dict[str, str | None]:
    """The versions object of the next line: the start-up one, else the commit and Cloud Run revision from the settings."""
    if _versions is not None:
        return dict(_versions)
    versions: dict[str, str | None] = {key: None for key in VERSION_KEYS}
    try:
        from app.core.config import get_settings

        settings = get_settings()
    except Exception:  # noqa: BLE001 - a line logged while the settings cannot load still formats
        return versions
    return versions | {"commit": settings.git_sha, "cloud_run_revision": settings.k_revision}


def severity(levelno: int) -> str:
    for threshold, name in ((logging.CRITICAL, "CRITICAL"), (logging.ERROR, "ERROR"), (logging.WARNING, "WARNING"), (logging.INFO, "INFO")):
        if levelno >= threshold:
            return name
    return "DEBUG"


def _json(value: object, written: Callable[[str], str]) -> object:
    """A plain value (core/log_redaction.py, by_class) as JSON takes it: names are text, and what JSON has no kind for is
    text too (a set, bytes, a decimal number, a number that is not finite). written gives each text as the line has it."""
    if value is None or type(value) is bool:
        return value
    if type(value) is dict:
        return by_name((_name(name, written), _json(item, written)) for name, item in value.items())
    if type(value) in (list, tuple):
        return [_json(item, written) for item in value]
    try:
        text = str(value)
    except ValueError:
        return withheld(value, "it has too many digits")
    shown = written(text)
    a_number = type(value) is int or type(value) is float and isfinite(value)
    return value if a_number and shown == text else shown


def _name(value: object, written: Callable[[str], str]) -> str:
    """A field's name as JSON writes it."""
    name = _json(value, written)
    return name if type(name) is str else json.dumps(name)


class JsonLineFormatter(logging.Formatter):
    def formatException(self, ei) -> str:
        return traceback_text(ei)

    def format(self, record: logging.LogRecord) -> str:
        message = record.getMessage()
        if record.exc_info and not record.exc_text:
            record.exc_text = self.formatException(record.exc_info)
        if record.exc_text:
            message = f"{message}\n{record.exc_text}"
        entry = {
            "severity": severity(record.levelno),
            "message": message,
            "logger": record.name,
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            VERSIONS: log_versions(),
        }
        fields = getattr(record, FIELDS, None)
        a_dict = issubclass(type(fields), dict)
        left_out: list = [] if a_dict or fields is None else [fields]  # of fields that are no dict the line has nothing
        shown = [*fields_by_class(fields, left_out)] if a_dict else []

        def line(written: Callable[[str], str]) -> dict[str, object]:
            named = by_name((_name(name, written), _json(value, written)) for name, value in shown)
            # The line's own entries last: no field takes the place of one.
            return named | {name: _json(value, written) for name, value in entry.items()}

        texts: list[str] = []
        whole = line(lambda text: texts.append(text) or text)
        together = "\n".join(texts)
        report(left_out, [together])
        if mask(together) != together:  # seldom: then each text on its own
            whole = line(mask)
        return json.dumps(whole, sort_keys=True, allow_nan=False)


class JsonLineHandler(logging.StreamHandler):
    pass


def configure_logging(stream: TextIO | None = None) -> logging.Handler:
    """Send every record through one JSON-line handler on the root logger. Calling it again replaces it."""
    root = logging.getLogger()
    for handler in list(root.handlers):
        if isinstance(handler, JsonLineHandler):
            root.removeHandler(handler)
    handler = JsonLineHandler(stream if stream is not None else sys.stderr)
    handler.setFormatter(JsonLineFormatter())
    root.addHandler(handler)
    root.setLevel(logging.WARNING)
    for name in _APPLICATION_LOGGERS:
        logging.getLogger(name).setLevel(logging.INFO)
    # Python prints a warning as bare text, with the values it is about (pydantic's name the input); as a record it goes
    # through the factory, which keeps its place and category.
    logging.captureWarnings(True)
    return handler
