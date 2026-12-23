from pathlib import Path
import sys
from logging.config import fileConfig

from sqlalchemy import engine_from_config
from sqlalchemy import pool

from alembic import context

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.log_redaction import install_log_redaction

# A migration that moves data can fail with a row's values in the database error's text (DI-153).
install_log_redaction()

from app import db_models  # noqa: F401
from app.core.config import get_settings
from app.core.db import Base

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

# Interpret the config file for Python logging.
# This line sets up loggers basically.
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

settings = get_settings()
config.set_main_option("sqlalchemy.url", settings.database_url)

# add your model's MetaData object here
# for 'autogenerate' support
# from myapp import mymodel
# target_metadata = mymodel.Base.metadata
target_metadata = Base.metadata

# other values from the config, defined by the needs of env.py,
# can be acquired:
# my_important_option = config.get_main_option("my_important_option")
# ... etc.


def run_migrations() -> None:
    """Run the migrations. One that refuses (a downgrade that would drop records) raises RuntimeError with a text written
    in its own file for the operator: what is still stored, by table and count, and the next command. Only that text is
    printed; the exception itself ends the command without it."""
    try:
        context.run_migrations()
    except RuntimeError as refusal:
        frame = refusal.__traceback__
        while frame.tb_next is not None:
            frame = frame.tb_next
        if Path(frame.tb_frame.f_code.co_filename).parent.name == "versions":
            print(f"Migration refused: {refusal}", file=sys.stderr)
        raise


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode.

    This configures the context with just a URL
    and not an Engine, though an Engine is acceptable
    here as well.  By skipping the Engine creation
    we don't even need a DBAPI to be available.

    Calls to context.execute() here emit the given string to the
    script output.

    """
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        render_as_batch=url.startswith("sqlite"),
    )

    with context.begin_transaction():
        run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode.

    In this scenario we need to create an Engine
    and associate a connection with the context.

    """
    if settings.cloud_sql_connection_name and settings.database_url.startswith(("postgresql", "postgres")):
        # Production: connect as the API does, through the Cloud SQL Python connector (CLOUD_SQL_CONNECTION_NAME
        # and a DATABASE_URL with the user and database only); a plain URL has no host to reach there
        # (infra/cloudrun/deployment.md, Phase 3; spec 18.7 E10).
        from app.core.db import engine as connectable
    else:
        connectable = engine_from_config(
            config.get_section(config.config_ini_section, {}),
            prefix="sqlalchemy.",
            poolclass=pool.NullPool,
        )

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            render_as_batch=connection.dialect.name == "sqlite",
        )

        with context.begin_transaction():
            run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
