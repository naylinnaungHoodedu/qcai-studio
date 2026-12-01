import logging
import signal
import time
from collections.abc import Callable

from app.core.config import get_settings
from app.core.db import Base, engine
from app.core.log_redaction import install_log_redaction
from app.core.config_package import get_config_package
from app.core.corpus_governance import get_corpus_registry
from app.core.structured_logging import FIELDS, configure_logging, set_log_versions, startup_versions
from app.gateway.retired import retired_secret_values
from app.gateway.secrets import provider_secret_values

LOGGER = logging.getLogger("qcai.worker")
_settings = get_settings()
install_log_redaction([*retired_secret_values(), *provider_secret_values(), _settings.pinecone_api_key])
configure_logging()


def _process_log_versions() -> dict[str, str | None]:
    """The versions object of every worker and job line, the API's own (design E18; plan 13.8): set here, at import,
    since every worker and job imports this module. A worker never failed closed on the package or the manifest and
    still does not: one that does not load leaves only its own fields null, and one warning says which."""
    versions = startup_versions(_settings, None, None)
    try:
        package = get_config_package(_settings)
        versions |= {"config_package_version": package.package_version, "config_package_sha256": package.sha256}
    except Exception as exc:  # noqa: BLE001 - the worker goes on, as before; its lines say the version is unknown
        LOGGER.warning("Worker log versions are incomplete",
                       extra={FIELDS: {"event": "worker.log_versions_incomplete", "part": "config_package", "error": type(exc).__name__}})
    try:
        versions["corpus_version"] = get_corpus_registry(_settings).corpus_version
    except Exception as exc:  # noqa: BLE001 - as above
        LOGGER.warning("Worker log versions are incomplete",
                       extra={FIELDS: {"event": "worker.log_versions_incomplete", "part": "corpus", "error": type(exc).__name__}})
    return versions


set_log_versions(_process_log_versions())

_running = True


def _handle_shutdown(signum, _frame):
    global _running
    LOGGER.info("Received a shutdown signal", extra={FIELDS: {"event": "worker.shutdown_signal", "signal": int(signum)}})
    _running = False


signal.signal(signal.SIGTERM, _handle_shutdown)
signal.signal(signal.SIGINT, _handle_shutdown)


def run_worker(name: str, on_start: Callable[[], None] | None = None, interval_seconds: int = 60) -> None:
    LOGGER.info("Worker starting", extra={FIELDS: {"event": "worker.starting", "worker": name}})
    Base.metadata.create_all(bind=engine)
    if on_start:
        on_start()
    while _running:
        LOGGER.info("Worker heartbeat", extra={FIELDS: {"event": "worker.heartbeat", "worker": name}})
        time.sleep(interval_seconds)
    LOGGER.info("Worker stopping", extra={FIELDS: {"event": "worker.stopping", "worker": name}})
