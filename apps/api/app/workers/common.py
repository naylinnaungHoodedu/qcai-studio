import logging
import signal
import time
from collections.abc import Callable

from app.core.config import get_settings
from app.core.db import Base, engine
from app.core.log_redaction import install_log_redaction
from app.core.structured_logging import FIELDS, configure_logging
from app.gateway.retired import retired_secret_values
from app.gateway.secrets import provider_secret_values

LOGGER = logging.getLogger("qcai.worker")
_settings = get_settings()
install_log_redaction([*retired_secret_values(), *provider_secret_values(), _settings.pinecone_api_key])
configure_logging()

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
