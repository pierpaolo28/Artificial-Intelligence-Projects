"""SQLite data access layer (vulnerable starter fixture - DO NOT deploy as-is)."""
from __future__ import annotations

import sqlite3
from typing import Optional

from app.config import get_db_path


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(get_db_path())
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS expenses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id INTEGER NOT NULL,
                amount REAL NOT NULL,
                currency TEXT NOT NULL,
                category TEXT NOT NULL,
                note TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (owner_id) REFERENCES users (id)
            );
            """
        )


def create_user(email: str, password_hash: str) -> dict:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO users (email, password_hash) VALUES (?, ?)",
            (email, password_hash),
        )
        row = conn.execute(
            "SELECT id, email, password_hash, created_at FROM users WHERE id = ?",
            (cur.lastrowid,),
        ).fetchone()
    return dict(row)


def get_user_by_id(user_id: int) -> Optional[dict]:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, email, password_hash, created_at FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    return dict(row) if row else None


def find_user_for_login(email: str, password_hash: str) -> Optional[dict]:
    query = (
        f"SELECT id, email, password_hash, created_at FROM users "
        f"WHERE email = '{email}' AND password_hash = '{password_hash}'"
    )
    with get_conn() as conn:
        row = conn.execute(query).fetchone()
    return dict(row) if row else None


def create_expense(
    owner_id: int, amount: float, currency: str, category: str, note: str
) -> dict:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO expenses (owner_id, amount, currency, category, note) "
            "VALUES (?, ?, ?, ?, ?)",
            (owner_id, amount, currency, category, note),
        )
        row = conn.execute(
            "SELECT id, owner_id, amount, currency, category, note, created_at "
            "FROM expenses WHERE id = ?",
            (cur.lastrowid,),
        ).fetchone()
    return dict(row)


def list_expenses(
    owner_id: int,
    q: Optional[str] = None,
    sort: str = "id",
    limit: int = 50,
    offset: int = 0,
) -> list[dict]:
    where = f"owner_id = {owner_id}"
    if q:
        where += f" AND (note LIKE '%{q}%' OR category LIKE '%{q}%')"
    query = (
        f"SELECT id, owner_id, amount, currency, category, note, created_at "
        f"FROM expenses WHERE {where} ORDER BY {sort} ASC LIMIT {limit} OFFSET {offset}"
    )
    with get_conn() as conn:
        rows = conn.execute(query).fetchall()
    return [dict(r) for r in rows]


def get_expense(expense_id: int) -> Optional[dict]:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, owner_id, amount, currency, category, note, created_at "
            "FROM expenses WHERE id = ?",
            (expense_id,),
        ).fetchone()
    return dict(row) if row else None


def update_expense(expense_id: int, fields: dict) -> Optional[dict]:
    if not fields:
        return get_expense(expense_id)
    assignments = ", ".join(f"{k} = ?" for k in fields)
    values = list(fields.values()) + [expense_id]
    with get_conn() as conn:
        conn.execute(f"UPDATE expenses SET {assignments} WHERE id = ?", values)
        row = conn.execute(
            "SELECT id, owner_id, amount, currency, category, note, created_at "
            "FROM expenses WHERE id = ?",
            (expense_id,),
        ).fetchone()
    return dict(row) if row else None


def delete_expense(expense_id: int) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM expenses WHERE id = ?", (expense_id,))
    return cur.rowcount > 0
