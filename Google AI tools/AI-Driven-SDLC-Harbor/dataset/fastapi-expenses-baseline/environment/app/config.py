"""Runtime configuration for the Expense Tracker API (vulnerable starter fixture)."""
from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

APP_SECRET = os.environ.get("APP_SECRET", "dev-secret-change-me")
DEBUG = os.environ.get("DEBUG", "true").lower() == "true"
CORS_ORIGINS = [
    o.strip() for o in os.environ.get("CORS_ORIGINS", "*").split(",") if o.strip()
]


def get_db_path() -> str:
    return os.environ.get("DB_PATH", str(BASE_DIR / "expenses.db"))


def get_receipts_dir() -> Path:
    return Path(os.environ.get("RECEIPTS_DIR", str(BASE_DIR / "receipts")))
