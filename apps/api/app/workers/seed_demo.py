from app.core.db import Base, SessionLocal, engine
from app.core.structured_logging import FIELDS
from app.services.demo_seed import seed_demo_data
from app.workers.common import LOGGER


def main() -> None:
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as session:
        report = seed_demo_data(session)
    LOGGER.info(
        "seed_demo completed: the demo data is seeded",
        extra={FIELDS: {"event": "worker.seed_demo_completed", "created": report.total_created, "updated": report.total_updated,
                        "unchanged": report.total_unchanged}},
    )


if __name__ == "__main__":
    main()
