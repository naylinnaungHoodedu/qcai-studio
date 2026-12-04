"""Persist provider attempts, single-use key fingerprints and accounting movements (D-21, slice A).

The optional replay extension refers to v10's idempotency row. An old writer need not
populate it, and the expansion neither alters nor backfills any existing table.
Roll back the application with these tables in place. A destructive schema rollback
requires that every fingerprint, replay link, attempt and movement has been retired.
"""

from alembic import context, op
import sqlalchemy as sa


revision: str = "20261204_d21_outbox_slice_a"
down_revision: str = "20261128_phase11_operations"
branch_labels = None
depends_on = None

ATTEMPTS = "tutor_provider_attempts"
KEYS = "tutor_provider_key_tombstones"
LINKS = "tutor_provider_replay_links"
MOVEMENTS = "tutor_provider_accounting_movements"
INVOICES = "tutor_provider_invoice_months"
POLICY = "tutor_provider_dispatch_policy"


def _bound_ddl(bind):
    if bind.dialect.name == "postgresql":
        bind.exec_driver_sql("SET LOCAL lock_timeout = '5s'")
    elif bind.dialect.name == "sqlite":
        # sqlite3's legacy transaction mode does not begin a transaction for DDL
        # or SELECT. Take its write lock before the first schema change or data check.
        bind.exec_driver_sql("UPDATE alembic_version SET version_num = version_num WHERE 0 = 1")


def upgrade():
    bind = op.get_bind()
    _bound_ddl(bind)
    tables = set(sa.inspect(bind).get_table_names())
    if ATTEMPTS not in tables:
        op.create_table(
            ATTEMPTS,
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("state", sa.String(24), nullable=False),
            sa.Column("generation", sa.Integer(), nullable=False),
            sa.Column("lease_until", sa.DateTime(timezone=True)),
            sa.Column("accounting_day", sa.Date(), nullable=False),
            sa.Column("reserved_micro_usd", sa.BigInteger(), nullable=False),
            sa.Column("reported_micro_usd", sa.BigInteger()),
            sa.Column("slot_state", sa.String(12), nullable=False),
            sa.Column("settlement_state", sa.String(12), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("dispatched_at", sa.DateTime(timezone=True)),
            sa.Column("deadline_at", sa.DateTime(timezone=True)),
            sa.Column("billing_key_id", sa.String(110)),
            sa.Column("measured_usage", sa.JSON(none_as_null=True)),
            sa.CheckConstraint("generation >= 1 AND reserved_micro_usd >= 0 AND reported_micro_usd >= 0", name="ck_tutor_attempt_amounts"),
            sa.CheckConstraint("state IN ('reserved','dispatch_possible','unsent','unbilled','settled','uncertain','completed','publication_blocked')", name="ck_tutor_attempt_state"),
            sa.CheckConstraint("slot_state IN ('held','counted','released')", name="ck_tutor_attempt_slot"),
            sa.CheckConstraint("settlement_state IN ('held','released','actual','estimated','adjusted')", name="ck_tutor_attempt_settlement"),
        )
    if INVOICES not in tables:
        op.create_table(INVOICES, sa.Column("month", sa.String(7), primary_key=True),
                        sa.Column("final_at", sa.DateTime(timezone=True)))
    if POLICY not in tables:
        op.create_table(POLICY, sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
                        sa.Column("cutover_at", sa.DateTime(timezone=True), nullable=False),
                        sa.CheckConstraint("id = 1", name="ck_tutor_dispatch_policy_singleton"))
    if KEYS not in tables:
        op.create_table(
            KEYS,
            sa.Column("key_sha256", sa.String(64), primary_key=True),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        )
    if LINKS not in tables:
        op.create_table(
            LINKS,
            sa.Column("replay_id", sa.Integer(), sa.ForeignKey("tutor_turn_idempotency.id", ondelete="CASCADE"),
                      primary_key=True, autoincrement=False),
            sa.Column("attempt_id", sa.String(36), sa.ForeignKey(f"{ATTEMPTS}.id"), nullable=True),
            sa.Column("principal_provider", sa.String(16), nullable=False),
            sa.Column("route", sa.String(32), nullable=False),
            sa.Column("lease_until", sa.DateTime(timezone=True)),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint("attempt_id", name="uq_tutor_provider_replay_attempt"),
        )
    if MOVEMENTS not in tables:
        op.create_table(
            MOVEMENTS,
            sa.Column("attempt_id", sa.String(36), sa.ForeignKey(f"{ATTEMPTS}.id"), primary_key=True),
            sa.Column("kind", sa.String(12), primary_key=True),
            sa.Column("micro_usd_delta", sa.BigInteger(), nullable=False),
            sa.Column("slot_delta", sa.Integer(), nullable=False),
            sa.Column("posted_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("evidence_sha256", sa.String(64)),
            sa.CheckConstraint("kind IN ('reserve','release','settle','estimate','adjust')", name="ck_tutor_movement_kind"),
            sa.CheckConstraint("slot_delta IN (-1,0,1)", name="ck_tutor_movement_slot_delta"),
        )
    op.create_index("ix_tutor_attempt_recovery", ATTEMPTS, ["state", "lease_until"], if_not_exists=True)
    op.create_index("ix_tutor_attempt_settlement", ATTEMPTS, ["settlement_state", "accounting_day"], if_not_exists=True)
    op.create_index("ix_tutor_attempt_deadline", ATTEMPTS, ["settlement_state", "deadline_at"], if_not_exists=True)
    op.create_index(f"ix_{KEYS}_expires_at", KEYS, ["expires_at"], if_not_exists=True)
    op.create_index(f"ix_{LINKS}_expires_at", LINKS, ["expires_at"], if_not_exists=True)


def downgrade():
    bind = op.get_bind()
    _bound_ddl(bind)
    tables = (MOVEMENTS, LINKS, KEYS, ATTEMPTS, INVOICES, POLICY)
    if bind.dialect.name == "postgresql":
        # Keep a racing writer out between the emptiness check and the drops.
        bind.exec_driver_sql(f"LOCK TABLE {', '.join(tables)} IN ACCESS EXCLUSIVE MODE")
    for table in tables:
        if table == POLICY and context.get_x_argument(as_dictionary=True).get("retire_tutor_cutover") == "true":
            continue
        if bind.exec_driver_sql(f"SELECT 1 FROM {table} LIMIT 1").scalar() is not None:
            raise RuntimeError(f"Slice A data remains in {table}; keep the expanded schema during rollback")
    for table in tables:
        op.drop_table(table)
