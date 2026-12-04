"""Rate-limit counters in the application database, shared by every API instance (task 1.6, P1-D-06).

A `limits` storage backend, so slowapi uses it through `storage_uri="qcai-database://"`. Each counter is
a row of `rate_limit_counters`, keyed by a keyed digest of the limiter's key, which holds a principal id
or a client address. An increment is one atomic upsert: a counter whose window has ended starts again.
"""

import time

from limits.storage import Storage
from sqlalchemy import case, delete, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import SQLAlchemyError

from app.core.client_identity import keyed_digest

DATABASE_STORAGE_URI = "qcai-database://"


def _engine():
    # Imported here: app.core.db builds the engine from settings, and the limiter is built at import time.
    from app.core.db import engine

    return engine


def _table():
    from app.db_models import RateLimitCounter

    return RateLimitCounter.__table__


class DatabaseStorage(Storage):
    STORAGE_SCHEME = ["qcai-database"]

    def __init__(self, uri: str | None = None, wrap_exceptions: bool = False, **options) -> None:
        super().__init__(uri, wrap_exceptions=wrap_exceptions, **options)

    @property
    def base_exceptions(self) -> type[Exception]:
        return SQLAlchemyError

    @staticmethod
    def _digest(key: str) -> str:
        return keyed_digest(key, "rate-limit")

    def incr(self, key: str, expiry: int, amount: int = 1) -> int:
        now = time.time()
        table = _table()
        engine = _engine()
        insert = postgresql_insert if engine.dialect.name == "postgresql" else sqlite_insert
        expired = table.c.expires_at <= now
        statement = (
            insert(table)
            .values(key=self._digest(key), count=amount, expires_at=now + expiry)
            .on_conflict_do_update(
                index_elements=[table.c.key],
                set_={
                    "count": case((expired, amount), else_=table.c.count + amount),
                    "expires_at": case((expired, now + expiry), else_=table.c.expires_at),
                },
            )
            .returning(table.c.count)
        )
        with engine.begin() as connection:
            return int(connection.execute(statement).scalar_one())

    def take_bounded(self, key: str, expiry: int, limit: int, token: str | None = None) -> bool:
        """One more on a counter only while it is below limit, in one atomic upsert (two takes at the last place never
        both pass, and the one refused changes nothing). With a token, a marker row of this take is written in the same
        transaction, so release_taken() can later undo exactly this take, once, and nothing when it never happened."""
        with _engine().begin() as connection:
            return self.take_bounded_in(connection, key, expiry, limit, token)

    def take_bounded_in(self, connection, key: str, expiry: int, limit: int, token: str | None) -> bool:
        now = time.time()
        table = _table()
        insert = postgresql_insert if connection.dialect.name == "postgresql" else sqlite_insert
        expired = table.c.expires_at <= now
        statement = (
            insert(table)
            .values(key=self._digest(key), count=1, expires_at=now + expiry)
            .on_conflict_do_update(
                index_elements=[table.c.key],
                set_={
                    "count": case((expired, 1), else_=table.c.count + 1),
                    "expires_at": case((expired, now + expiry), else_=table.c.expires_at),
                },
                where=or_(expired, table.c.count < limit),
            )
            .returning(table.c.count)
        )
        if limit <= 0 or connection.execute(statement).first() is None:
            return False
        if token is not None:
            connection.execute(insert(table).values(key=self._digest(self._taken_key(key, token)), count=1,
                                                    expires_at=now + expiry))
        return True

    @staticmethod
    def _taken_key(key: str, token: str) -> str:
        return f"{key}:taken:{token}"

    def release_taken(self, key: str, token: str) -> bool:
        """Undo the take_bounded() of this token: its marker row goes and the counter goes one down, in one transaction.
        False, changing nothing, when that take never happened or was already undone."""
        with _engine().begin() as connection:
            return self.release_taken_in(connection, key, token)

    def release_taken_in(self, connection, key: str, token: str) -> bool:
        table = _table()
        gone = connection.execute(delete(table).where(table.c.key == self._digest(self._taken_key(key, token)))).rowcount
        if gone != 1:
            return False
        connection.execute(update(table).where(table.c.key == self._digest(key), table.c.count > 0)
                           .values(count=table.c.count - 1))
        return True

    def _live(self, key: str):
        table = _table()
        with _engine().connect() as connection:
            return connection.execute(
                select(table.c.count, table.c.expires_at).where(
                    table.c.key == self._digest(key), table.c.expires_at > time.time()
                )
            ).first()

    def get(self, key: str) -> int:
        row = self._live(key)
        return int(row.count) if row else 0

    def get_expiry(self, key: str) -> float:
        row = self._live(key)
        return float(row.expires_at) if row else time.time()

    def check(self) -> bool:
        try:
            with _engine().connect() as connection:
                connection.execute(text("SELECT 1"))
            return True
        except SQLAlchemyError:
            return False

    def reset(self) -> int | None:
        with _engine().begin() as connection:
            return connection.execute(delete(_table())).rowcount

    def clear(self, key: str) -> None:
        table = _table()
        with _engine().begin() as connection:
            connection.execute(delete(table).where(table.c.key == self._digest(key)))
