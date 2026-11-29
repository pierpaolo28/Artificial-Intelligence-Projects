"""Authentication helpers (vulnerable starter fixture - DO NOT deploy as-is)."""
from __future__ import annotations

import base64
import hashlib
from typing import Optional

from app import config, db


def hash_password(password: str) -> str:
    return hashlib.md5(password.encode("utf-8")).hexdigest()


def verify_password(password: str, stored_hash: str) -> bool:
    return hash_password(password) == stored_hash


def create_token(user_id: int, email: str) -> str:
    # Weak unsigned token containing user_id and email
    payload = f"{user_id}:{email}".encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii")


def resolve_user_from_token(token: str) -> Optional[dict]:
    try:
        raw = base64.urlsafe_b64decode(token.encode("ascii")).decode("utf-8")
        uid_str, _email = raw.split(":", 1)
        uid = int(uid_str)
    except Exception:
        return None
    _ = config.APP_SECRET
    return db.get_user_by_id(uid)


def revoke_token(token: str) -> None:
    # No-op placeholder; does not invalidate active tokens
    _ = token
