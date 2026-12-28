"""Работа с локальной SQLite-базой portfolio.db.

Таблицы:
    users         — пользователи Telegram;
    securities    — кэш найденных инструментов;
    transactions  — журнал сделок, пополнений и выводов.

sqlite3 синхронный, поэтому публичные методы обёрнуты в asyncio.to_thread,
чтобы не блокировать цикл событий aiogram.
"""

from __future__ import annotations

import asyncio
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterator

from config import DATABASE_URL, DB_PATH


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    telegram_id INTEGER PRIMARY KEY,
    username TEXT,
    first_name TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS securities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    secid TEXT NOT NULL UNIQUE,
    isin TEXT,
    shortname TEXT,
    name TEXT,
    sec_type TEXT NOT NULL,
    face_value REAL,
    mat_date TEXT,
    coupon_percent REAL,
    coupon_value REAL,
    currency TEXT,
    board TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    tx_type TEXT NOT NULL,
    ticker TEXT,
    isin TEXT,
    quantity REAL,
    price REAL,
    commission REAL NOT NULL DEFAULT 0,
    trade_date TEXT NOT NULL,
    accrued REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'active',
    note TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users (telegram_id)
);

CREATE INDEX IF NOT EXISTS idx_tx_user_date
    ON transactions (user_id, trade_date, id);
"""

PG_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    telegram_id BIGINT PRIMARY KEY,
    username TEXT,
    first_name TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS securities (
    id BIGSERIAL PRIMARY KEY,
    secid TEXT NOT NULL UNIQUE,
    isin TEXT,
    shortname TEXT,
    name TEXT,
    sec_type TEXT NOT NULL,
    face_value DOUBLE PRECISION,
    mat_date TEXT,
    coupon_percent DOUBLE PRECISION,
    coupon_value DOUBLE PRECISION,
    currency TEXT,
    board TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS transactions (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users (telegram_id),
    tx_type TEXT NOT NULL,
    ticker TEXT,
    isin TEXT,
    quantity DOUBLE PRECISION,
    price DOUBLE PRECISION,
    commission DOUBLE PRECISION NOT NULL DEFAULT 0,
    trade_date TEXT NOT NULL,
    accrued DOUBLE PRECISION NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'active',
    note TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tx_user_date
    ON transactions (user_id, trade_date, id);
"""


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _today() -> str:
    return date.today().isoformat()


class Database:
    """SQLite локально и Postgres, если задан DATABASE_URL (Render)."""

    def __init__(self, path: Path | str = DB_PATH, database_url: str | None = None) -> None:
        self.path = Path(path)
        self.database_url = DATABASE_URL if database_url is None else database_url
        self.use_postgres = bool(self.database_url)
        self._lock = asyncio.Lock()

    def _sql(self, query: str) -> str:
        if self.use_postgres:
            return query.replace("?", "%s")
        return query

    @contextmanager
    def _connect(self) -> Iterator[Any]:
        if self.use_postgres:
            import psycopg
            from psycopg.rows import dict_row

            url = self.database_url.replace("postgres://", "postgresql://", 1)
            conn = psycopg.connect(url, row_factory=dict_row)
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
            return

        # sqlite3.Connection как context manager делает commit, но не закрывает файл.
        # На Windows незакрытое соединение блокирует portfolio.db.
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init(self) -> None:
        if self.use_postgres:
            with self._connect() as conn:
                for statement in PG_SCHEMA.split(";"):
                    sql = statement.strip()
                    if sql:
                        conn.execute(sql)
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(SCHEMA)

    async def init_async(self) -> None:
        await asyncio.to_thread(self.init)

    async def _run(self, fn, *args, **kwargs):
        async with self._lock:
            return await asyncio.to_thread(fn, *args, **kwargs)

    def _ensure_user(self, telegram_id: int, username: str | None, first_name: str | None) -> None:
        with self._connect() as conn:
            conn.execute(
                self._sql(
                    """
                INSERT INTO users (telegram_id, username, first_name, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(telegram_id) DO UPDATE SET
                    username = excluded.username,
                    first_name = excluded.first_name
                """
                ),
                (telegram_id, username, first_name, _now()),
            )

    async def ensure_user(self, telegram_id: int, username: str | None, first_name: str | None) -> None:
        await self._run(self._ensure_user, telegram_id, username, first_name)

    def _upsert_security(self, payload: dict[str, Any]) -> None:
        with self._connect() as conn:
            conn.execute(
                self._sql(
                    """
                INSERT INTO securities (
                    secid, isin, shortname, name, sec_type, face_value, mat_date,
                    coupon_percent, coupon_value, currency, board, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(secid) DO UPDATE SET
                    isin = excluded.isin,
                    shortname = excluded.shortname,
                    name = excluded.name,
                    sec_type = excluded.sec_type,
                    face_value = excluded.face_value,
                    mat_date = excluded.mat_date,
                    coupon_percent = excluded.coupon_percent,
                    coupon_value = excluded.coupon_value,
                    currency = excluded.currency,
                    board = excluded.board,
                    updated_at = excluded.updated_at
                """
                ),
                (
                    payload.get("secid"),
                    payload.get("isin"),
                    payload.get("shortname"),
                    payload.get("name"),
                    payload.get("sec_type"),
                    payload.get("face_value"),
                    payload.get("mat_date"),
                    payload.get("coupon_percent"),
                    payload.get("coupon_value"),
                    payload.get("currency"),
                    payload.get("board"),
                    _now(),
                ),
            )

    async def upsert_security(self, payload: dict[str, Any]) -> None:
        await self._run(self._upsert_security, payload)

    def _add_transaction(self, payload: dict[str, Any]) -> int:
        query = self._sql(
            """
                INSERT INTO transactions (
                    user_id, tx_type, ticker, isin, quantity, price, commission,
                    trade_date, accrued, status, note, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """
        )
        params = (
            payload["user_id"],
            payload["tx_type"],
            payload.get("ticker"),
            payload.get("isin"),
            payload.get("quantity"),
            payload.get("price"),
            payload.get("commission") or 0.0,
            payload.get("trade_date") or _today(),
            payload.get("accrued") or 0.0,
            payload.get("status") or "active",
            payload.get("note"),
            _now(),
        )
        with self._connect() as conn:
            if self.use_postgres:
                row = conn.execute(query + " RETURNING id", params).fetchone()
                return int(row["id"])
            cur = conn.execute(query, params)
            return int(cur.lastrowid)

    async def add_transaction(self, payload: dict[str, Any]) -> int:
        return await self._run(self._add_transaction, payload)

    def _list_transactions(self, user_id: int, active_only: bool = True) -> list[dict[str, Any]]:
        query = self._sql("SELECT * FROM transactions WHERE user_id = ?")
        params: list[Any] = [user_id]
        if active_only:
            query += " AND status = 'active'"
        query += " ORDER BY trade_date ASC, id ASC"
        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
        return [dict(row) for row in rows]

    async def list_transactions(self, user_id: int, active_only: bool = True) -> list[dict[str, Any]]:
        return await self._run(self._list_transactions, user_id, active_only)

    def _get_security(self, secid: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(self._sql("SELECT * FROM securities WHERE secid = ?"), (secid,)).fetchone()
        return dict(row) if row else None

    async def get_security(self, secid: str) -> dict[str, Any] | None:
        return await self._run(self._get_security, secid)

    def _cancel_transaction(self, user_id: int, tx_id: int) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                self._sql(
                    """
                UPDATE transactions
                SET status = 'cancelled'
                WHERE id = ? AND user_id = ? AND status = 'active'
                """
                ),
                (tx_id, user_id),
            )
            return cur.rowcount > 0

    async def cancel_transaction(self, user_id: int, tx_id: int) -> bool:
        return await self._run(self._cancel_transaction, user_id, tx_id)
