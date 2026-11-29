from app.core.structured_logging import FIELDS
from app.services.store import rebuild_course_store
from app.workers.common import LOGGER, run_worker


def startup() -> None:
    store = rebuild_course_store()
    LOGGER.info(
        "Ingestion worker indexed the course",
        extra={FIELDS: {"event": "worker.ingestion_indexed", "modules": len(store.modules), "lessons": len(store.lessons), "chunks": len(store.chunks)}},
    )


if __name__ == "__main__":
    run_worker("ingestion", on_start=startup, interval_seconds=300)
