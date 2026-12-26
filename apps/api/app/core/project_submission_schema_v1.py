"""Frozen expansion shared by startup and Alembic revision 20261226_project_submission."""

from sqlalchemy import Connection, inspect


TABLE = "project_submissions"
INDEX = "uq_project_submissions_user_request_key"
DIGESTS = ("request_key_sha256", "request_body_sha256")


class ProjectSubmissionSchemaError(RuntimeError):
    """Only fixed schema identifiers belong in the operator's refusal, never a value or driver error."""


def expanded(conn: Connection) -> bool:
    inspector = inspect(conn)
    columns = {c["name"]: c for c in inspector.get_columns(TABLE)}
    for name in DIGESTS:
        if name not in columns:
            return False
        column = columns[name]
        if not column["nullable"] or column["default"] is not None or str(column["type"]) != "CHAR(64)":
            raise ProjectSubmissionSchemaError(f"Incompatible project_submissions column: {name}")
    index = next((i for i in inspector.get_indexes(TABLE) if i["name"] == INDEX), None)
    if index is None:
        return False
    options = index.get("dialect_options", {})
    if (not index["unique"] or index["column_names"] != ["user_id", DIGESTS[0]]
            or any(k.endswith("_where") for k in options) or options.get("postgresql_nulls_not_distinct")):
        raise ProjectSubmissionSchemaError(f"Incompatible project_submissions index: {INDEX}")
    if conn.dialect.name == "postgresql" and not conn.exec_driver_sql(
        "SELECT indisvalid AND indisready AND indimmediate FROM pg_index "
        "WHERE indrelid = 'project_submissions'::regclass "
        "AND indexrelid = 'uq_project_submissions_user_request_key'::regclass"
    ).scalar():
        raise ProjectSubmissionSchemaError(f"Unusable project_submissions index: {INDEX}")
    return True


def lock_for_change(conn: Connection) -> None:
    if conn.dialect.name == "postgresql":
        conn.exec_driver_sql("SET LOCAL lock_timeout = '5s'")
        conn.exec_driver_sql("LOCK TABLE project_submissions IN ACCESS EXCLUSIVE MODE")
    else:
        # SQLite legacy transactions do not start on SELECT or DDL. Serialize the
        # inspection and the change even when two instances start together.
        conn.exec_driver_sql("UPDATE project_submissions SET id = id WHERE 0 = 1")


def expand(conn: Connection) -> None:
    lock_for_change(conn)
    columns = {c["name"] for c in inspect(conn).get_columns(TABLE)}
    for name in DIGESTS:
        if name not in columns:
            conn.exec_driver_sql(f"ALTER TABLE {TABLE} ADD COLUMN {name} CHAR(64)")
    conn.exec_driver_sql(
        f"CREATE UNIQUE INDEX IF NOT EXISTS {INDEX} ON {TABLE} (user_id, request_key_sha256)"
    )
    if not expanded(conn):
        raise ProjectSubmissionSchemaError(f"Missing project_submissions index: {INDEX}")
