from __future__ import annotations

import asyncio
import pathlib
from contextlib import asynccontextmanager

import aiosqlite

MIGRATIONS_DIR = pathlib.Path(__file__).parent / "migrations"


class Database:
    """Тонкая обёртка над aiosqlite: чистый SQL, без ORM.

    Переход на PostgreSQL: заменить драйвер на asyncpg и диалектные мелочи
    (AUTOINCREMENT -> GENERATED ..., PRAGMA не нужны); SQL в репозиториях
    написан совместимым (ON CONFLICT, частичные индексы, без RETURNING).
    """

    def __init__(self, path: str):
        self._path = path
        self._conn: aiosqlite.Connection | None = None
        self._tx_lock = asyncio.Lock()
        self._in_tx = False

    async def connect(self) -> None:
        if self._path != ":memory:":
            pathlib.Path(self._path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self._path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL")
        await self._conn.execute("PRAGMA foreign_keys=ON")
        await self._conn.execute("PRAGMA busy_timeout=5000")
        await self._migrate()

    async def _migrate(self) -> None:
        await self._conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations "
            "(version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
        )
        await self._conn.commit()
        cur = await self._conn.execute("SELECT version FROM schema_migrations")
        applied = {row[0] for row in await cur.fetchall()}
        for file in sorted(MIGRATIONS_DIR.glob("*.sql")):
            if file.stem in applied:
                continue
            await self._conn.executescript(file.read_text(encoding="utf-8"))
            await self._conn.execute(
                "INSERT INTO schema_migrations(version, applied_at) VALUES (?, datetime('now'))",
                (file.stem,),
            )
            await self._conn.commit()

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()

    async def execute(self, sql: str, params: tuple = ()):
        cur = await self._conn.execute(sql, params)
        if not self._in_tx:
            await self._conn.commit()
        return cur

    async def fetchone(self, sql: str, params: tuple = ()):
        cur = await self._conn.execute(sql, params)
        return await cur.fetchone()

    async def fetchall(self, sql: str, params: tuple = ()):
        cur = await self._conn.execute(sql, params)
        return await cur.fetchall()

    @asynccontextmanager
    async def transaction(self):
        """Сериализует транзакции воркера и API на одном соединении."""
        async with self._tx_lock:
            await self._conn.execute("BEGIN")
            self._in_tx = True
            try:
                yield
                await self._conn.commit()
            except BaseException:
                await self._conn.rollback()
                raise
            finally:
                self._in_tx = False
