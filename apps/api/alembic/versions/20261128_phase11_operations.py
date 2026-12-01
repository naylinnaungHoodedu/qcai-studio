"""Phase 11 operations core: web-vital build and route columns, one row per metric id, and the gateway's spend windows
(Phase 11 design E5; Phase 11 spec 3).

Additive and reversible (expand step, plan 13.3). It changes two existing tables and adds one, none with a learner
identifier:
  public_web_vitals        gains build_sha VARCHAR(48), form_factor VARCHAR(8) and route VARCHAR(64) (nullable);
                           path becomes nullable (PostgreSQL only: SQLite cannot drop NOT NULL by ALTER, and it is
                           development and test only); later rows of a repeated metric_id are deleted (the lowest id is
                           kept) and ix_public_web_vitals_metric_id is recreated as a unique index, on PostgreSQL under
                           the table lock the start-up path takes (SHARE ROW EXCLUSIVE, taken first, 5 s lock_timeout)
  gateway_budget_days      gains exhausted BOOLEAN (nullable: existing rows read NULL, which the code reads as false)
  gateway_budget_windows   the spend per registry, scope and window (registry, scope, window_key, spent, alerted,
                           exhausted)
Start-up's create_all and schema upgrades (app.core.schema_upgrades) make the same objects on a database that Alembic
never ran on, and this revision accepts what they already made: an inspector check skips a table, column or unique
index that exists.

The downgrade refuses while gateway_budget_windows holds rows, a public_web_vitals row has a build_sha, form_factor or
route or no path, or a gateway_budget_days row is exhausted, unless run as
    alembic -x allow_phase11_drop=true downgrade 20261123_phase8_learner
(an absolute target, never -1; check `alembic current` first; only "true" is accepted, the allow_<name>_drop
convention of the Phase 3, 6, 7 and 9 revisions). With the flag it deletes the web-vital rows that have no path (the
earlier schema cannot hold them), then reverses everything: the windows table, the exhausted column, the unique index
(recreated non-unique), path NOT NULL (PostgreSQL) and the three columns. The image before Phase 11 reads none of the
new columns or the new table, so a digest rollback needs no downgrade.

Revision ID: 20261128_phase11_operations
Revises: 20261123_phase8_learner
Create Date: 2026-11-28
"""

from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa


revision: str = "20261128_phase11_operations"
down_revision: Union[str, Sequence[str], None] = "20261123_phase8_learner"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

VITALS = "public_web_vitals"
METRIC_ID_INDEX = "ix_public_web_vitals_metric_id"
VITAL_COLUMNS = (("build_sha", 48), ("form_factor", 8), ("route", 64))
WINDOWS = "gateway_budget_windows"
# The start-up path's bound on a lock wait (app.core.schema_upgrades.COLUMN_LOCK_TIMEOUT_MS).
LOCK_TIMEOUT_MS = 5000
# Later rows of a repeated metric_id; the row with the lowest id stays.
DELETE_LATER_DUPLICATES = (
    "DELETE FROM public_web_vitals WHERE EXISTS (SELECT 1 FROM public_web_vitals earlier "
    "WHERE earlier.metric_id = public_web_vitals.metric_id AND earlier.id < public_web_vitals.id)"
)


def _columns(inspector, table: str) -> dict[str, dict]:
    return {column["name"]: column for column in inspector.get_columns(table)}


def _metric_id_index(inspector) -> dict | None:
    return next((index for index in inspector.get_indexes(VITALS) if index["name"] == METRIC_ID_INDEX), None)


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if VITALS in tables:
        columns = _columns(inspector, VITALS)
        for name, length in VITAL_COLUMNS:
            if name not in columns:
                op.add_column(VITALS, sa.Column(name, sa.String(length=length), nullable=True))
        if bind.dialect.name == "postgresql" and not columns["path"]["nullable"]:
            op.alter_column(VITALS, "path", existing_type=sa.String(length=255), nullable=True)
        index = _metric_id_index(inspector)
        if index is None or not index["unique"]:
            if bind.dialect.name == "postgresql":
                # As the start-up path does (app.core.schema_upgrades): the lock is taken first, with a bounded wait, so no
                # row with a repeated metric_id is written between the delete and the new unique index.
                op.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT_MS}ms'")
                op.execute("LOCK TABLE public_web_vitals IN SHARE ROW EXCLUSIVE MODE")
            op.execute(DELETE_LATER_DUPLICATES)
            if index is not None:
                op.drop_index(METRIC_ID_INDEX, table_name=VITALS)
            op.create_index(METRIC_ID_INDEX, VITALS, ["metric_id"], unique=True)
    if "gateway_budget_days" in tables and "exhausted" not in _columns(inspector, "gateway_budget_days"):
        op.add_column("gateway_budget_days", sa.Column("exhausted", sa.Boolean(), nullable=True))
    if WINDOWS not in tables:
        op.create_table(
            WINDOWS,
            sa.Column("registry", sa.String(length=32), primary_key=True),
            sa.Column("scope", sa.String(length=64), primary_key=True),
            sa.Column("window_key", sa.String(length=16), primary_key=True),
            sa.Column("spent", sa.Integer(), nullable=False),
            sa.Column("alerted", sa.Boolean(), nullable=False),
            sa.Column("exhausted", sa.Boolean(), nullable=False),
        )


def _count(bind, statement: str) -> int:
    return int(bind.execute(sa.text(statement)).scalar() or 0)


def downgrade() -> None:
    allow = context.get_x_argument(as_dictionary=True).get("allow_phase11_drop") == "true"
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    vital_columns = _columns(inspector, VITALS) if VITALS in tables else {}
    held = []
    if WINDOWS in tables:
        held.append((WINDOWS, _count(bind, f"SELECT COUNT(*) FROM {WINDOWS}"), "rows"))
    if vital_columns:
        added = [name for name, _ in VITAL_COLUMNS if name in vital_columns]
        conditions = [f"{name} IS NOT NULL" for name in added] + ["path IS NULL"]
        held.append((VITALS, _count(bind, f"SELECT COUNT(*) FROM {VITALS} WHERE {' OR '.join(conditions)}"),
                     "rows with a build_sha, form_factor or route or no path"))
    if "gateway_budget_days" in tables and "exhausted" in _columns(inspector, "gateway_budget_days"):
        held.append(("gateway_budget_days", _count(bind, "SELECT COUNT(*) FROM gateway_budget_days WHERE exhausted = TRUE"),
                     "exhausted rows"))
    held = [(table, count, what) for table, count, what in held if count]
    if held and not allow:
        found = "; ".join(f"{table} holds {count} {what}" for table, count, what in held)
        raise RuntimeError(
            f"{found} (Phase 11 spend windows and web-vital build fields the earlier schema cannot hold); record them "
            "first, then: alembic -x allow_phase11_drop=true downgrade 20261123_phase8_learner"
        )
    if WINDOWS in tables:
        op.drop_table(WINDOWS)
    if "gateway_budget_days" in tables and "exhausted" in _columns(inspector, "gateway_budget_days"):
        op.drop_column("gateway_budget_days", "exhausted")
    if vital_columns:
        # The earlier schema requires a path: rows without one are Phase 11 rows only, and the flag allows dropping them.
        op.execute(f"DELETE FROM {VITALS} WHERE path IS NULL")
        index = _metric_id_index(inspector)
        if index is not None:
            op.drop_index(METRIC_ID_INDEX, table_name=VITALS)
        op.create_index(METRIC_ID_INDEX, VITALS, ["metric_id"], unique=False)
        if bind.dialect.name == "postgresql" and vital_columns["path"]["nullable"]:
            op.alter_column(VITALS, "path", existing_type=sa.String(length=255), nullable=False)
        for name, _ in reversed(VITAL_COLUMNS):
            if name in vital_columns:
                op.drop_column(VITALS, name)
