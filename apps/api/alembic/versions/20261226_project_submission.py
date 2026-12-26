"""Add private per-owner receipts for retry-safe project submissions."""

from alembic import op

from app.core import project_submission_schema_v1 as receipts


revision: str = "20261226_project_submission"
down_revision: str = "20261204_d21_outbox_slice_a"
branch_labels = None
depends_on = None


def _check(operation, conn):
    # Only a refusal raised in a version file is printed by the migration runner.
    try:
        return operation(conn)
    except receipts.ProjectSubmissionSchemaError as refusal:
        raise RuntimeError(refusal) from refusal


def upgrade():
    _check(receipts.expand, op.get_bind())


def downgrade():
    # Reverting the application leaves the expansion in place. A destructive
    # rollback requires stopped writers and no retained (even retracted) receipts.
    conn = op.get_bind()
    receipts.lock_for_change(conn)
    if not _check(receipts.expanded, conn):
        raise RuntimeError("Incomplete project_submissions receipt schema")
    if conn.exec_driver_sql(
        "SELECT 1 FROM project_submissions WHERE request_key_sha256 IS NOT NULL "
        "OR request_body_sha256 IS NOT NULL LIMIT 1"
    ).first():
        raise RuntimeError("project_submissions still holds retry receipts")
    op.drop_index(receipts.INDEX, table_name=receipts.TABLE)
    for name in receipts.DIGESTS:
        op.drop_column(receipts.TABLE, name)
