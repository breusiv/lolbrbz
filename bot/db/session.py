from __future__ import annotations

import asyncio
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Sequence

SCHEMA_PATH = Path(__file__).with_name("schema.sql")

# Колонки, которые появились позже первой версии схемы. CREATE TABLE IF NOT EXISTS
# не трогает существующие таблицы, поэтому старые базы догоняем через ALTER TABLE.
ADDED_COLUMNS: dict[str, dict[str, str]] = {
    "bookings": {
        "payment_method": "TEXT NOT NULL DEFAULT 'cash'",
        "deposit_cents": "INTEGER NOT NULL DEFAULT 0",
        "deposit_penalty": "INTEGER NOT NULL DEFAULT 0",
        "deposit_refund_pending": "INTEGER NOT NULL DEFAULT 0",
        "deposit_refund_awaiting_proof": "INTEGER NOT NULL DEFAULT 0",
        "deposit_refund_confirmed": "INTEGER NOT NULL DEFAULT 0",
    },
    "visits": {
        "photos_public": "INTEGER NOT NULL DEFAULT 0",
    },
}


def _migrate(conn: sqlite3.Connection) -> None:
    for table, columns in ADDED_COLUMNS.items():
        existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, ddl in columns.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


def _dict(row: sqlite3.Row | None) -> sqlite3.Row | None:
    return row


class Tx:
    """Операции внутри уже открытой транзакции.

    Соединение в этот момент удерживается локом Database, поэтому
    дополнительные блокировки не нужны.
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    async def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        def run() -> int:
            cur = self._conn.execute(sql, params)
            return cur.lastrowid or 0

        return await asyncio.to_thread(run)

    async def fetchone(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Row | None:
        return await asyncio.to_thread(lambda: self._conn.execute(sql, params).fetchone())

    async def fetchall(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        return await asyncio.to_thread(lambda: list(self._conn.execute(sql, params).fetchall()))

    async def scalar(self, sql: str, params: Sequence[Any] = ()) -> Any:
        row = await self.fetchone(sql, params)
        return row[0] if row else None


class Database:
    """Одно соединение SQLite, все обращения сериализованы локом.

    Для одиночного мастера (десятки записей в неделю) этого более чем достаточно.
    Сознательно без ORM и без aiosqlite: ноль зависимостей, но тот же async-API.
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._conn: sqlite3.Connection | None = None
        self._lock = asyncio.Lock()

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("Database.connect() не вызван")
        return self._conn

    async def connect(self) -> None:
        self._conn = await asyncio.to_thread(self._connect)

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        _migrate(conn)
        return conn

    async def close(self) -> None:
        if self._conn is not None:
            conn, self._conn = self._conn, None
            await asyncio.to_thread(conn.close)

    async def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        async with self._lock:
            return await asyncio.to_thread(self._execute, sql, params)

    def _execute(self, sql: str, params: Sequence[Any]) -> int:
        cur = self.conn.execute(sql, params)
        return cur.lastrowid or 0

    async def executemany(self, sql: str, rows: Sequence[Sequence[Any]]) -> None:
        async with self._lock:
            await asyncio.to_thread(lambda: self.conn.executemany(sql, rows))

    async def fetchone(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Row | None:
        async with self._lock:
            return await asyncio.to_thread(lambda: self.conn.execute(sql, params).fetchone())

    async def fetchall(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        async with self._lock:
            return await asyncio.to_thread(lambda: list(self.conn.execute(sql, params).fetchall()))

    async def scalar(self, sql: str, params: Sequence[Any] = ()) -> Any:
        row = await self.fetchone(sql, params)
        return row[0] if row else None

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[Tx]:
        async with self._lock:
            await asyncio.to_thread(self.conn.execute, "BEGIN IMMEDIATE")
            try:
                yield Tx(self.conn)
            except BaseException:
                await asyncio.to_thread(self.conn.rollback)
                raise
            else:
                await asyncio.to_thread(self.conn.commit)
