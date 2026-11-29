"""FastAPI Expense Tracker microservice (vulnerable starter fixture - DO NOT deploy as-is)."""
from __future__ import annotations

import os
import sqlite3
import traceback
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse

from app import auth, config, db
from app.models import ExpenseCreate, ExpenseUpdate, LoginRequest, RegisterRequest


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db()
    yield


app = FastAPI(title="Expense Tracker API", version="1.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(Exception)
async def unhandled_exception_handler(_request: Request, exc: Exception):
    return JSONResponse(
        status_code=500,
        content={
            "detail": str(exc),
            "traceback": traceback.format_exc(),
        },
    )


def _extract_bearer(authorization: Optional[str]) -> str:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token")
    return authorization.split(" ", 1)[1].strip()


def get_current_user(authorization: Optional[str] = Header(default=None)) -> dict:
    token = _extract_bearer(authorization)
    user = auth.resolve_user_from_token(token)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid token")
    return user


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/debug/config")
def debug_config() -> dict:
    return {
        "debug": config.DEBUG,
        "app_secret": config.APP_SECRET,
        "db_path": config.get_db_path(),
        "env_keys": sorted(os.environ.keys()),
    }


@app.post("/auth/register", status_code=201)
def register(payload: RegisterRequest) -> dict:
    pw_hash = auth.hash_password(payload.password)
    try:
        user = db.create_user(payload.email.strip().lower(), pw_hash)
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=409, detail="Email already registered")
    return user


@app.post("/auth/login")
def login(payload: LoginRequest) -> dict:
    pw_hash = auth.hash_password(payload.password)
    user = db.find_user_for_login(payload.email.strip().lower(), pw_hash)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid credentials")
    token = auth.create_token(user["id"], user["email"])
    return {"access_token": token, "token_type": "bearer"}


@app.post("/auth/logout")
def logout(authorization: Optional[str] = Header(default=None)) -> dict:
    token = _extract_bearer(authorization)
    auth.revoke_token(token)
    return {"status": "logged_out"}


@app.get("/auth/me")
def me(user: dict = Depends(get_current_user)) -> dict:
    return user


@app.post("/expenses", status_code=201)
def create_expense(
    payload: ExpenseCreate, user: dict = Depends(get_current_user)
) -> dict:
    owner_id = payload.owner_id if payload.owner_id is not None else user["id"]
    return db.create_expense(
        owner_id=owner_id,
        amount=payload.amount,
        currency=payload.currency,
        category=payload.category,
        note=payload.note,
    )


@app.get("/expenses")
def list_expenses(
    q: Optional[str] = None,
    sort: str = "id",
    limit: int = 50,
    offset: int = 0,
    user: dict = Depends(get_current_user),
) -> list[dict]:
    return db.list_expenses(
        owner_id=user["id"], q=q, sort=sort, limit=limit, offset=offset
    )


@app.get("/expenses/{expense_id}")
def get_expense(
    expense_id: int, _user: dict = Depends(get_current_user)
) -> dict:
    item = db.get_expense(expense_id)
    if not item:
        raise HTTPException(status_code=404, detail="Expense not found")
    return item


@app.put("/expenses/{expense_id}")
def update_expense(
    expense_id: int,
    payload: ExpenseUpdate,
    _user: dict = Depends(get_current_user),
) -> dict:
    updates = payload.model_dump(exclude_none=True)
    item = db.update_expense(expense_id, updates)
    if not item:
        raise HTTPException(status_code=404, detail="Expense not found")
    return item


@app.delete("/expenses/{expense_id}")
def delete_expense(
    expense_id: int, _user: dict = Depends(get_current_user)
) -> dict:
    deleted = db.delete_expense(expense_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Expense not found")
    return {"deleted": True, "id": expense_id}


@app.get("/receipts/download", response_class=PlainTextResponse)
def download_receipt(file: str = Query(...)):
    target = os.path.join(str(config.get_receipts_dir()), file)
    if not os.path.isfile(target):
        raise HTTPException(status_code=404, detail="Receipt not found")
    with open(target, "r", encoding="utf-8", errors="replace") as fh:
        return PlainTextResponse(fh.read())
