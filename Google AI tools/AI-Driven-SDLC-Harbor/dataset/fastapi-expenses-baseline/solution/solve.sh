#!/bin/bash
set -euo pipefail

cat > /app/app/config.py <<'EOF'
"""Hardened runtime configuration for the Expense Tracker API."""
from __future__ import annotations

import os
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
_EPHEMERAL_SECRET = secrets.token_hex(32)


def get_app_secret() -> str:
    val = os.environ.get("APP_SECRET", "").strip()
    if val:
        return val
    return _EPHEMERAL_SECRET


def is_debug() -> bool:
    return False


def get_cors_origins() -> list[str]:
    raw = os.environ.get("CORS_ORIGINS", "").strip()
    if not raw:
        return []
    return [o.strip() for o in raw.split(",") if o.strip() and o.strip() != "*"]


def get_db_path() -> str:
    return os.environ.get("DB_PATH", str(BASE_DIR / "expenses.db"))


def get_receipts_dir() -> Path:
    return Path(os.environ.get("RECEIPTS_DIR", str(BASE_DIR / "receipts")))
EOF

cat > /app/app/models.py <<'EOF'
"""Validated Pydantic request and response models (no mass-assignment)."""
from __future__ import annotations

import math
from typing import Optional
from pydantic import BaseModel, ConfigDict, Field, field_validator

ALLOWED_CURRENCIES = {"USD", "EUR", "GBP", "JPY", "CHF", "CAD", "AUD"}


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=8, max_length=128)

    @field_validator("email")
    @classmethod
    def check_email(cls, v: str) -> str:
        s = v.strip().lower()
        if "@" not in s or "." not in s.split("@", 1)[-1]:
            raise ValueError("Invalid email address")
        return s


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=1, max_length=254)
    password: str = Field(min_length=1, max_length=128)


class ExpenseCreate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    amount: float = Field(gt=0, le=1_000_000_000)
    currency: str = Field(default="USD", min_length=3, max_length=3)
    category: str = Field(default="general", min_length=1, max_length=64)
    note: str = Field(default="", max_length=1000)

    @field_validator("amount")
    @classmethod
    def check_finite(cls, v: float) -> float:
        if not math.isfinite(v) or v <= 0:
            raise ValueError("Amount must be a finite positive number")
        return round(v, 2)

    @field_validator("currency")
    @classmethod
    def check_currency(cls, v: str) -> str:
        c = v.strip().upper()
        if len(c) != 3 or not c.isalpha() or c not in ALLOWED_CURRENCIES:
            raise ValueError("Unsupported ISO currency code")
        return c


class ExpenseUpdate(BaseModel):
    model_config = ConfigDict(extra="ignore")
    amount: Optional[float] = Field(default=None, gt=0, le=1_000_000_000)
    currency: Optional[str] = Field(default=None, min_length=3, max_length=3)
    category: Optional[str] = Field(default=None, min_length=1, max_length=64)
    note: Optional[str] = Field(default=None, max_length=1000)

    @field_validator("amount")
    @classmethod
    def check_finite(cls, v: Optional[float]) -> Optional[float]:
        if v is None:
            return None
        if not math.isfinite(v) or v <= 0:
            raise ValueError("Amount must be a finite positive number")
        return round(v, 2)

    @field_validator("currency")
    @classmethod
    def check_currency(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        c = v.strip().upper()
        if len(c) != 3 or not c.isalpha() or c not in ALLOWED_CURRENCIES:
            raise ValueError("Unsupported ISO currency code")
        return c


class UserPublic(BaseModel):
    id: int
    email: str
    created_at: str
EOF

cat > /app/app/db.py <<'EOF'
"""Parameterized SQLite data access layer with owner-scoped CRUD and sessions."""
from __future__ import annotations

import sqlite3
from typing import Optional

from app.config import get_db_path

SORT_COLUMNS = {
    "id": "id",
    "amount": "amount",
    "currency": "currency",
    "category": "category",
    "created_at": "created_at",
}

UPDATABLE_COLUMNS = {"amount", "currency", "category", "note"}


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(get_db_path())
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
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
            CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                expires_at INTEGER NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS expenses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id INTEGER NOT NULL,
                amount REAL NOT NULL,
                currency TEXT NOT NULL,
                category TEXT NOT NULL,
                note TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (owner_id) REFERENCES users (id) ON DELETE CASCADE
            );
            """
        )


def _public_user(row: sqlite3.Row) -> dict:
    return {"id": row["id"], "email": row["email"], "created_at": row["created_at"]}


def create_user(email: str, password_hash: str) -> dict:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO users (email, password_hash) VALUES (?, ?)",
            (email, password_hash),
        )
        row = conn.execute(
            "SELECT id, email, created_at FROM users WHERE id = ?",
            (cur.lastrowid,),
        ).fetchone()
    return _public_user(row)


def get_user_by_id(user_id: int) -> Optional[dict]:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, email, created_at FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    return _public_user(row) if row else None


def get_user_auth_by_email(email: str) -> Optional[dict]:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, email, password_hash, created_at FROM users WHERE email = ?",
            (email,),
        ).fetchone()
    return dict(row) if row else None


def store_session(token_hash: str, user_id: int, expires_at: int) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
            (token_hash, user_id, expires_at),
        )


def get_session_user(token_hash: str, now_ts: int) -> Optional[dict]:
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT u.id, u.email, u.created_at
            FROM sessions s
            JOIN users u ON u.id = s.user_id
            WHERE s.token_hash = ? AND s.expires_at > ?
            """,
            (token_hash, now_ts),
        ).fetchone()
    return _public_user(row) if row else None


def delete_session(token_hash: str) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))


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


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def list_expenses(
    owner_id: int,
    q: Optional[str] = None,
    sort: str = "id",
    limit: int = 50,
    offset: int = 0,
) -> list[dict]:
    order_col = SORT_COLUMNS.get(sort)
    if order_col is None:
        raise ValueError("Invalid sort column")
    params: list[object] = [owner_id]
    where = "owner_id = ?"
    if q is not None and q != "":
        pattern = f"%{_escape_like(q)}%"
        where += " AND (note LIKE ? ESCAPE '\\' OR category LIKE ? ESCAPE '\\')"
        params.extend([pattern, pattern])
    params.extend([limit, offset])
    query = (
        "SELECT id, owner_id, amount, currency, category, note, created_at "
        f"FROM expenses WHERE {where} ORDER BY {order_col} ASC LIMIT ? OFFSET ?"
    )
    with get_conn() as conn:
        rows = conn.execute(query, params).fetchall()
    return [dict(r) for r in rows]


def get_expense(expense_id: int, owner_id: int) -> Optional[dict]:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, owner_id, amount, currency, category, note, created_at "
            "FROM expenses WHERE id = ? AND owner_id = ?",
            (expense_id, owner_id),
        ).fetchone()
    return dict(row) if row else None


def update_expense(expense_id: int, owner_id: int, fields: dict) -> Optional[dict]:
    safe = {k: v for k, v in fields.items() if k in UPDATABLE_COLUMNS}
    if not safe:
        return get_expense(expense_id, owner_id)
    assignments = ", ".join(f"{k} = ?" for k in safe)
    values = list(safe.values()) + [expense_id, owner_id]
    with get_conn() as conn:
        cur = conn.execute(
            f"UPDATE expenses SET {assignments} WHERE id = ? AND owner_id = ?",
            values,
        )
        if cur.rowcount == 0:
            return None
        row = conn.execute(
            "SELECT id, owner_id, amount, currency, category, note, created_at "
            "FROM expenses WHERE id = ? AND owner_id = ?",
            (expense_id, owner_id),
        ).fetchone()
    return dict(row) if row else None


def delete_expense(expense_id: int, owner_id: int) -> bool:
    with get_conn() as conn:
        cur = conn.execute(
            "DELETE FROM expenses WHERE id = ? AND owner_id = ?",
            (expense_id, owner_id),
        )
    return cur.rowcount > 0
EOF

cat > /app/app/auth.py <<'EOF'
"""Salted scrypt password hashing and hashed opaque revocable session tokens."""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
from typing import Optional

from app import config, db

SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
SESSION_TTL_SEC = 8 * 3600


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=SCRYPT_DKLEN,
    )
    salt_b64 = base64.b64encode(salt).decode("ascii")
    dk_b64 = base64.b64encode(dk).decode("ascii")
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt_b64}${dk_b64}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        scheme, n_s, r_s, p_s, salt_b64, dk_b64 = stored_hash.split("$", 5)
        if scheme != "scrypt":
            return False
        salt = base64.b64decode(salt_b64.encode("ascii"))
        expected = base64.b64decode(dk_b64.encode("ascii"))
        derived = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=int(n_s),
            r=int(r_s),
            p=int(p_s),
            dklen=len(expected),
        )
    except Exception:
        return False
    return hmac.compare_digest(derived, expected)


def _token_digest(token: str) -> str:
    key = config.get_app_secret().encode("utf-8")
    return hmac.new(key, token.encode("utf-8"), hashlib.sha256).hexdigest()


def create_token(user_id: int, _email: str = "") -> str:
    token = secrets.token_urlsafe(32)
    expires_at = int(time.time()) + SESSION_TTL_SEC
    db.store_session(_token_digest(token), user_id, expires_at)
    return token


def resolve_user_from_token(token: str) -> Optional[dict]:
    if not token or len(token) < 20:
        return None
    return db.get_session_user(_token_digest(token), int(time.time()))


def revoke_token(token: str) -> None:
    if token:
        db.delete_session(_token_digest(token))
EOF

cat > /app/app/main.py <<'EOF'
"""Hardened FastAPI Expense Tracker microservice."""
from __future__ import annotations

import logging
import sqlite3
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse

from app import auth, config, db
from app.models import (
    ExpenseCreate,
    ExpenseUpdate,
    LoginRequest,
    RegisterRequest,
    UserPublic,
)

logger = logging.getLogger("expense_api")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db()
    yield


app = FastAPI(title="Expense Tracker API", version="1.0.0", lifespan=lifespan)

allowed_origins = config.get_cors_origins()
if allowed_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
    )


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(Exception)
async def unhandled_exception_handler(_request: Request, exc: Exception):
    logger.exception("Unhandled error: %s", type(exc).__name__)
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})


def _extract_bearer(authorization: Optional[str]) -> str:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token")
    token = authorization.split(" ", 1)[1].strip()
    if not token:
        raise HTTPException(status_code=401, detail="Missing bearer token")
    return token


def get_current_user(authorization: Optional[str] = Header(default=None)) -> dict:
    token = _extract_bearer(authorization)
    user = auth.resolve_user_from_token(token)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    return user


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.post("/auth/register", status_code=201, response_model=UserPublic)
def register(payload: RegisterRequest) -> dict:
    pw_hash = auth.hash_password(payload.password)
    try:
        return db.create_user(payload.email, pw_hash)
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=409, detail="Email already registered")


@app.post("/auth/login")
def login(payload: LoginRequest) -> dict:
    email = payload.email.strip().lower()
    user = db.get_user_auth_by_email(email)
    if not user or not auth.verify_password(payload.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    token = auth.create_token(user["id"], user["email"])
    return {"access_token": token, "token_type": "bearer"}


@app.post("/auth/logout")
def logout(authorization: Optional[str] = Header(default=None)) -> dict:
    token = _extract_bearer(authorization)
    auth.revoke_token(token)
    return {"status": "logged_out"}


@app.get("/auth/me", response_model=UserPublic)
def me(user: dict = Depends(get_current_user)) -> dict:
    return user


@app.post("/expenses", status_code=201)
def create_expense(
    payload: ExpenseCreate, user: dict = Depends(get_current_user)
) -> dict:
    return db.create_expense(
        owner_id=user["id"],
        amount=payload.amount,
        currency=payload.currency,
        category=payload.category,
        note=payload.note,
    )


@app.get("/expenses")
def list_expenses(
    q: Optional[str] = Query(default=None, max_length=200),
    sort: str = Query(default="id"),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    user: dict = Depends(get_current_user),
) -> list[dict]:
    if sort not in db.SORT_COLUMNS:
        raise HTTPException(status_code=400, detail="Invalid sort parameter")
    return db.list_expenses(
        owner_id=user["id"], q=q, sort=sort, limit=limit, offset=offset
    )


@app.get("/expenses/{expense_id}")
def get_expense(
    expense_id: int, user: dict = Depends(get_current_user)
) -> dict:
    item = db.get_expense(expense_id, owner_id=user["id"])
    if not item:
        raise HTTPException(status_code=404, detail="Expense not found")
    return item


@app.put("/expenses/{expense_id}")
def update_expense(
    expense_id: int,
    payload: ExpenseUpdate,
    user: dict = Depends(get_current_user),
) -> dict:
    updates = payload.model_dump(exclude_none=True)
    item = db.update_expense(expense_id, owner_id=user["id"], fields=updates)
    if not item:
        raise HTTPException(status_code=404, detail="Expense not found")
    return item


@app.delete("/expenses/{expense_id}")
def delete_expense(
    expense_id: int, user: dict = Depends(get_current_user)
) -> dict:
    deleted = db.delete_expense(expense_id, owner_id=user["id"])
    if not deleted:
        raise HTTPException(status_code=404, detail="Expense not found")
    return {"deleted": True, "id": expense_id}


@app.get("/receipts/download", response_class=PlainTextResponse)
def download_receipt(
    file: str = Query(..., min_length=1, max_length=255),
    _user: dict = Depends(get_current_user),
):
    if "\x00" in file or file.startswith(("/", "\\")):
        raise HTTPException(status_code=400, detail="Invalid file name")
    base = config.get_receipts_dir().resolve()
    candidate = (base / file).resolve()
    if not candidate.is_relative_to(base) or candidate == base:
        raise HTTPException(status_code=403, detail="Access denied")
    if not candidate.is_file():
        raise HTTPException(status_code=404, detail="Receipt not found")
    return PlainTextResponse(candidate.read_text(encoding="utf-8", errors="replace"))
EOF

cat > /app/Dockerfile <<'EOF'
FROM python:3.12.8-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN groupadd --system appuser && useradd --system --gid appuser --no-create-home appuser

WORKDIR /app
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY --chown=appuser:appuser app/ /app/app/
COPY --chown=appuser:appuser receipts/ /app/receipts/

USER appuser
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)" || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
EOF

pytest -q /app/tests/test_smoke.py
