"""
PostgreSQL access: a thin connection adapter and a bounded connection pool.

Connects via the standard ``DATABASE_URL`` (what Railway, Render, Heroku and
most hosts provide).
"""

import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

import psycopg2
import psycopg2.extras
from psycopg2.pool import ThreadedConnectionPool

from app.core.schema import SCHEMA


class DatabaseBusyError(RuntimeError):
    """Every pooled connection stayed in use for longer than the acquire timeout."""


class Connection:
    """
    A thin wrapper so callers write ``conn.query(sql, params)`` instead of juggling
    cursors. Rows come back as ``RealDictRow`` (``row["col"]`` and ``dict(row)``).

    ``query``/``query_one``/``run`` always close their cursor; ``execute`` hands the
    open cursor back for callers that want to stream or read ``RETURNING`` rows.
    """

    def __init__(self, raw: Any) -> None:
        self.raw = raw  # the underlying psycopg2 connection, for anything not covered below

    def execute(self, sql: str, params: Sequence[Any] = ()) -> Any:
        cur = self.raw.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cur.execute(sql, params)
        return cur

    def query(self, sql: str, params: Sequence[Any] = ()) -> list[dict]:
        """Every row of a SELECT."""
        cur = self.execute(sql, params)
        try:
            return cur.fetchall()
        finally:
            cur.close()

    def query_one(self, sql: str, params: Sequence[Any] = ()) -> dict | None:
        """The first row of a SELECT / ``... RETURNING``, or None."""
        cur = self.execute(sql, params)
        try:
            return cur.fetchone()
        finally:
            cur.close()

    def run(self, sql: str, params: Sequence[Any] = ()) -> int:
        """Execute an INSERT/UPDATE/DELETE and return how many rows it touched."""
        cur = self.execute(sql, params)
        try:
            return cur.rowcount
        finally:
            cur.close()

    def executemany(self, sql: str, params_list: Sequence[Sequence[Any]]) -> None:
        if not params_list:
            return
        cur = self.raw.cursor()
        try:
            cur.executemany(sql, params_list)
        finally:
            cur.close()

    def execute_values(self, sql: str, rows: Sequence[Sequence[Any]], page_size: int = 500) -> None:
        """
        Bulk INSERT with ``VALUES %s``. Unlike ``executemany`` (one network round trip per
        row) this sends ``page_size`` rows per statement, which matters against a hosted database.
        """
        if not rows:
            return
        cur = self.raw.cursor()
        try:
            psycopg2.extras.execute_values(cur, sql, rows, page_size=page_size)
        finally:
            cur.close()

    def executescript(self, sql: str) -> None:
        cur = self.raw.cursor()
        try:
            cur.execute(sql)
        finally:
            cur.close()


class Database:
    """
    Owns the connection pool and hands out transactional connections.

    The pool is created lazily on first use, so building a ``Database`` (and booting the app)
    never needs a reachable server. ``psycopg2``'s own pool *raises* when it runs out of
    connections; a semaphore sized to the pool turns that into waiting, so a burst of
    requests larger than the pool queues instead of failing with a 500.
    """

    def __init__(
        self,
        dsn: str | None,
        *,
        min_connections: int = 1,
        max_connections: int = 10,
        acquire_timeout: float = 30.0,
    ) -> None:
        self._dsn = dsn
        self._min_connections = min_connections
        self._max_connections = max_connections
        self._acquire_timeout = acquire_timeout
        self._pool: ThreadedConnectionPool | None = None
        self._pool_lock = threading.Lock()
        self._slots = threading.BoundedSemaphore(max_connections)

    def _get_pool(self) -> ThreadedConnectionPool:
        if self._pool is None:
            with self._pool_lock:
                if self._pool is None:
                    if not self._dsn:
                        raise RuntimeError(
                            "DATABASE_URL is not set. Point it at your PostgreSQL instance "
                            "-- see the README's Deployment section for how to provision one "
                            "and set it locally or on Railway/Render."
                        )
                    self._pool = ThreadedConnectionPool(
                        self._min_connections,
                        self._max_connections,
                        self._dsn,
                        # Detect a connection the host silently dropped while idle.
                        keepalives=1,
                        keepalives_idle=30,
                        keepalives_interval=10,
                        keepalives_count=5,
                    )
        return self._pool

    @contextmanager
    def connection(self) -> Iterator[Connection]:
        """
        One transaction: committed when the block ends normally, rolled back if it raises.
        The connection always goes back to the pool (and is discarded if it broke).
        """
        pool = self._get_pool()
        if not self._slots.acquire(timeout=self._acquire_timeout):
            raise DatabaseBusyError("All database connections are busy. Please try again shortly.")
        raw = None
        try:
            raw = pool.getconn()
            try:
                yield Connection(raw)
                raw.commit()
            except Exception:
                if not raw.closed:
                    raw.rollback()
                raise
        finally:
            if raw is not None:
                pool.putconn(raw, close=bool(raw.closed))
            self._slots.release()

    def init_schema(self) -> None:
        with self.connection() as conn:
            conn.executescript(SCHEMA)

    def close(self) -> None:
        """Close every pooled connection (the next use would build a new pool)."""
        with self._pool_lock:
            if self._pool is not None:
                self._pool.closeall()
                self._pool = None
