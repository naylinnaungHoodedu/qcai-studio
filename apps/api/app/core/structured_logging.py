"""Application logs as one JSON object per line, the shape Cloud Logging reads (plan Phase 1, item I).

Before this, the API configured no logging. Uvicorn sets up only its own loggers, so application records
at INFO were dropped, and WARNING and above reached stderr as bare text through Python's last-resort
handler (task 1.7, finding 2). Now each record is one line with `severity`, `message`, `logger` and `time`,
plus any fields passed as `extra={"json_fields": {...}}`, which the platform keeps as queryable fields.
The Phase 1 SLIs and the alert on overrides are built from those fields (`infra/cloudrun/observability.md`).
A traceback stays inside its record's message, so a failure is one entry, not one entry per line. It names the chain of
exceptions by class, with the SQLSTATE of a database error, and gives their frames (file, line number, function). It
carries no exception text and no source line, as no field does (the log rule, apps/api/tests/test_log_events.py), because
the text can hold data: a database error's holds its statement and parameters (core/exception_text.py; DI-153).
Python's warnings become lines too, by place and category.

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

from datetime import UTC, datetime
import json
import logging
import sys
from typing import TextIO

from app.core.log_redaction import by_class, by_name, redact, traceback_text

FIELDS = "json_fields"
VERSIONS = "versions"
_ENTRY_KEYS = ("logger", "message", "severity", "time", VERSIONS)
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


def _plain(value: object) -> str:
    """A field value that JSON cannot hold: as text, an exception in it by its class."""
    return str(by_class(value))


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
        }
        fields = getattr(record, FIELDS, None)
        if isinstance(fields, dict):
            # An exception by its class before a name becomes a text: a name can be one too.
            named = by_name((str(key), value) for key, value in by_class(dict(fields)).items())
            entry.update({name: value for name, value in named.items() if name not in _ENTRY_KEYS})
        entry[VERSIONS] = log_versions()
        # The record factory has already masked the message; this masks the extra fields too.
        return redact(json.dumps(entry, default=_plain, sort_keys=True))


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
