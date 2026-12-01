"""Pydantic request and response models for the Expense Tracker API."""
from __future__ import annotations

from typing import Optional
from pydantic import BaseModel


class RegisterRequest(BaseModel):
    email: str
    password: str


class LoginRequest(BaseModel):
    email: str
    password: str


class ExpenseCreate(BaseModel):
    amount: float
    currency: str = "USD"
    category: str = "general"
    note: str = ""
    owner_id: Optional[int] = None


class ExpenseUpdate(BaseModel):
    amount: Optional[float] = None
    currency: Optional[str] = None
    category: Optional[str] = None
    note: Optional[str] = None
