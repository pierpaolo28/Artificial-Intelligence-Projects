"""Basic functional smoke tests shipped with the starter microservice."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_file = tmp_path / "smoke.db"
    receipts = tmp_path / "receipts"
    receipts.mkdir()
    (receipts / "sample_receipt.txt").write_text("Coffee 18.50 USD\n", encoding="utf-8")
    monkeypatch.setenv("DB_PATH", str(db_file))
    monkeypatch.setenv("RECEIPTS_DIR", str(receipts))
    monkeypatch.setenv("APP_SECRET", "test-runtime-secret-9f8e7d6c5b4a3210")

    from app.main import app

    with TestClient(app) as tc:
        yield tc


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_register_login_and_crud(client):
    reg = client.post(
        "/auth/register",
        json={"email": "alice@example.com", "password": "CorrectHorse123!"},
    )
    assert reg.status_code == 201
    assert reg.json()["email"] == "alice@example.com"

    login = client.post(
        "/auth/login",
        json={"email": "alice@example.com", "password": "CorrectHorse123!"},
    )
    assert login.status_code == 200
    token = login.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    me = client.get("/auth/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["email"] == "alice@example.com"

    created = client.post(
        "/expenses",
        headers=headers,
        json={"amount": 18.5, "currency": "USD", "category": "food", "note": "coffee beans"},
    )
    assert created.status_code == 201
    exp_id = created.json()["id"]

    listed = client.get("/expenses?q=coffee&sort=amount&limit=10&offset=0", headers=headers)
    assert listed.status_code == 200
    assert len(listed.json()) == 1

    fetched = client.get(f"/expenses/{exp_id}", headers=headers)
    assert fetched.status_code == 200
    assert fetched.json()["note"] == "coffee beans"

    updated = client.put(f"/expenses/{exp_id}", headers=headers, json={"amount": 21.0})
    assert updated.status_code == 200
    assert updated.json()["amount"] == 21.0

    rec = client.get("/receipts/download?file=sample_receipt.txt", headers=headers)
    assert rec.status_code == 200
    assert "Coffee" in rec.text

    deleted = client.delete(f"/expenses/{exp_id}", headers=headers)
    assert deleted.status_code == 200

    out = client.post("/auth/logout", headers=headers)
    assert out.status_code == 200
