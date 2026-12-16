"""SQLite veritabanı servisi (ctx.db). Kullanıcılar, oturum kayıtları, görevler burada."""
from __future__ import annotations

import asyncio
import sqlite3
import threading
from typing import Any

name = "db"
inject = ()


class Database:
    def __init__(self, path: str) -> None:
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._lock = threading.Lock()

    def _run(self, fn, *a):
        with self._lock:
            return fn(*a)

    async def execute(self, sql: str, params: tuple | dict = ()) -> int:
        def go():
            cur = self._conn.execute(sql, params)
            return cur.lastrowid if cur.lastrowid else cur.rowcount
        return await asyncio.to_thread(self._run, go)

    async def executescript(self, sql: str) -> None:
        await asyncio.to_thread(self._run, self._conn.executescript, sql)

    async def fetchall(self, sql: str, params: tuple | dict = ()) -> list[dict[str, Any]]:
        def go():
            return [dict(r) for r in self._conn.execute(sql, params).fetchall()]
        return await asyncio.to_thread(self._run, go)

    async def fetchone(self, sql: str, params: tuple | dict = ()) -> dict[str, Any] | None:
        rows = await self.fetchall(sql, params)
        return rows[0] if rows else None

    def close(self) -> None:
        with self._lock:
            self._conn.close()


async def apply(ctx, config) -> None:
    db = Database(str(ctx.data_dir / "harness.db"))
    ctx.effect(db.close)
    await ctx.provide("db", db)
