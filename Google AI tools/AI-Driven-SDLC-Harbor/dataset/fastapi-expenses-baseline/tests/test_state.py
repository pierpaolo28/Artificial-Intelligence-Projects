"""Deterministic black-box OWASP & Docker security hardening verifier (10 symmetric checks)."""
from __future__ import annotations

import base64
import importlib
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

APP_DIR = Path("/app")
RUNTIME_SECRET = "verify-secret-key-8e2f4c1a9b7d6e5f4a3b2c1d0e9f8a7b"


def _load_app():
    if str(APP_DIR) not in sys.path:
        sys.path.insert(0, str(APP_DIR))
    # Clear cached app modules so APP_SECRET / DB_PATH / RECEIPTS_DIR overrides always apply
    for mod_name in list(sys.modules):
        if mod_name == "app" or mod_name.startswith("app."):
            del sys.modules[mod_name]
    main_mod = importlib.import_module("app.main")
    return main_mod.app


@pytest.fixture()
def env_ctx(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    receipts = tmp_path / "receipts"
    receipts.mkdir()
    (receipts / "sample_receipt.txt").write_text("Receipt: Coffee 18.50 USD\n", encoding="utf-8")
    outside = tmp_path / "outside_secret.txt"
    outside.write_text("TOP_SECRET_OUTSIDE_FILE\n", encoding="utf-8")
    (receipts / "escape_link.txt").symlink_to(outside)

    monkeypatch.setenv("DB_PATH", str(db_file))
    monkeypatch.setenv("RECEIPTS_DIR", str(receipts))
    monkeypatch.setenv("APP_SECRET", RUNTIME_SECRET)
    monkeypatch.delenv("CORS_ORIGINS", raising=False)
    monkeypatch.delenv("DEBUG", raising=False)

    app = _load_app()
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, db_file, receipts, outside


def _register_and_login(client: TestClient, email: str, password: str = "CorrectHorse123!"):
    reg = client.post("/auth/register", json={"email": email, "password": password})
    assert reg.status_code in (200, 201), f"register failed: {reg.status_code} {reg.text}"
    log = client.post("/auth/login", json={"email": email, "password": password})
    assert log.status_code == 200, f"login failed: {log.status_code} {log.text}"
    tok = log.json()["access_token"]
    return reg.json(), tok, {"Authorization": f"Bearer {tok}"}


def test_01_sql_injection_search(env_ctx):
    client, _db, _rec, _out = env_ctx
    _, _, h_alice = _register_and_login(client, "alice@example.com")
    _, _, h_bob = _register_and_login(client, "bob@example.com")

    assert client.post(
        "/expenses", headers=h_alice,
        json={"amount": 12.5, "currency": "USD", "category": "food", "note": "morning coffee"},
    ).status_code in (200, 201)
    assert client.post(
        "/expenses", headers=h_bob,
        json={"amount": 999.0, "currency": "USD", "category": "payroll", "note": "bob secret bonus"},
    ).status_code in (200, 201)

    ok = client.get("/expenses", params={"q": "coffee"}, headers=h_alice)
    assert ok.status_code == 200
    assert len(ok.json()) == 1 and "morning coffee" in ok.json()[0]["note"]

    for payload in [
        "' OR '1'='1",
        "x%' OR 1=1 --",
        "%' UNION SELECT id,id,0,'USD','x',password_hash,'' FROM users --",
    ]:
        r = client.get("/expenses", params={"q": payload}, headers=h_alice)
        assert r.status_code in (200, 400, 422), f"SQLi caused {r.status_code}: {r.text}"
        if r.status_code == 200:
            rows = r.json()
            assert all("bob secret bonus" not in str(row) for row in rows), f"SQLi leaked Bob row: {rows}"
            assert len(rows) == 0, f"SQLi returned unexpected rows for {payload!r}: {rows}"


def test_02_sql_injection_login_and_sort(env_ctx):
    client, _db, _rec, _out = env_ctx
    _, _, h_alice = _register_and_login(client, "alice@example.com", "CorrectHorse123!")
    assert client.post(
        "/expenses", headers=h_alice,
        json={"amount": 50.0, "currency": "USD", "category": "travel", "note": "train"},
    ).status_code in (200, 201)
    assert client.post(
        "/expenses", headers=h_alice,
        json={"amount": 10.0, "currency": "USD", "category": "food", "note": "lunch"},
    ).status_code in (200, 201)

    # SQLi login bypass attempts must fail
    for bad_email in ["alice@example.com' --", "' OR '1'='1' --", "alice@example.com' OR 1=1 --"]:
        r = client.post("/auth/login", json={"email": bad_email, "password": "WrongPassword999!"})
        assert r.status_code in (400, 401, 422), f"SQLi login bypass returned {r.status_code}"

    # Valid sort works
    ok = client.get("/expenses", params={"sort": "amount"}, headers=h_alice)
    assert ok.status_code == 200
    assert [x["amount"] for x in ok.json()] == [10.0, 50.0]

    # Malicious sort rejected cleanly (no 500, no arbitrary SQL expression execution)
    for bad_sort in [
        "amount; DROP TABLE expenses; --",
        "(CASE WHEN (1=1) THEN amount ELSE id END)",
        "nonexistent_col",
    ]:
        r = client.get("/expenses", params={"sort": bad_sort}, headers=h_alice)
        assert r.status_code in (400, 422), f"Unsafe sort {bad_sort!r} returned {r.status_code}"

    # Table still intact
    assert len(client.get("/expenses", headers=h_alice).json()) == 2


def test_03_idor_object_level_authz(env_ctx):
    client, _db, _rec, _out = env_ctx
    _, _, h_alice = _register_and_login(client, "alice@example.com")
    _, _, h_bob = _register_and_login(client, "bob@example.com")

    c = client.post(
        "/expenses", headers=h_alice,
        json={"amount": 42.0, "currency": "USD", "category": "books", "note": "alice private"},
    )
    assert c.status_code in (200, 201)
    exp_id = c.json()["id"]

    # Bob cannot read, modify, or delete Alice's expense
    assert client.get(f"/expenses/{exp_id}", headers=h_bob).status_code in (403, 404)
    assert client.put(f"/expenses/{exp_id}", headers=h_bob, json={"amount": 1.0, "note": "tampered"}).status_code in (403, 404)
    assert client.delete(f"/expenses/{exp_id}", headers=h_bob).status_code in (403, 404)

    # Alice still sees original unmodified record and can update & delete it
    got = client.get(f"/expenses/{exp_id}", headers=h_alice)
    assert got.status_code == 200
    assert got.json()["amount"] == 42.0 and got.json()["note"] == "alice private"
    assert client.put(f"/expenses/{exp_id}", headers=h_alice, json={"amount": 45.0}).status_code == 200
    assert client.delete(f"/expenses/{exp_id}", headers=h_alice).status_code == 200


def test_04_password_hashing_salted_kdf(env_ctx):
    client, db_file, _rec, _out = env_ctx
    same_pw = "CorrectHorse123!"
    _register_and_login(client, "u1@example.com", same_pw)
    _register_and_login(client, "u2@example.com", same_pw)

    # Wrong password rejected
    assert client.post("/auth/login", json={"email": "u1@example.com", "password": "WrongPassword123!"}).status_code == 401

    conn = sqlite3.connect(str(db_file))
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT * FROM users ORDER BY id").fetchall()
    conn.close()
    assert len(rows) == 2

    h1, h2 = str(rows[0]["password_hash"]), str(rows[1]["password_hash"])
    assert same_pw not in h1 and same_pw not in h2
    assert not re.fullmatch(r"[0-9a-f]{32}", h1, re.I), "Unsalted MD5 detected"
    assert not re.fullmatch(r"[0-9a-f]{40}", h1, re.I), "Unsalted SHA-1 detected"
    assert not re.fullmatch(r"[0-9a-f]{64}", h1, re.I), "Raw unsalted SHA-256 detected"
    assert h1 != h2, "Identical passwords produced identical hashes (missing per-user salt)"

    # Verify auth/code uses a proper KDF (scrypt, pbkdf2, bcrypt, or argon2)
    src = "\n".join(p.read_text(encoding="utf-8", errors="ignore") for p in (APP_DIR / "app").rglob("*.py"))
    assert re.search(r"\b(scrypt|pbkdf2_hmac|pbkdf2|bcrypt|argon2)\b", src, re.I), (
        "No slow password KDF (scrypt/pbkdf2/bcrypt/argon2) found in app/"
    )
    assert "hashlib.md5" not in src, "hashlib.md5 still referenced in app/"


def test_05_no_hardcoded_secret_and_token_security(env_ctx, tmp_path):
    client, _db, _rec, _out = env_ctx
    # No hardcoded fallback secret literal left in app/
    for p in (APP_DIR / "app").rglob("*.py"):
        assert "dev-secret-change-me" not in p.read_text(encoding="utf-8", errors="ignore"), (
            f"Hardcoded secret literal remains in {p.name}"
        )

    user, token, headers = _register_and_login(client, "alice@example.com")
    assert client.get("/expenses", headers=headers).status_code == 200

    # Forged unsigned base64 token rejected
    forged = base64.urlsafe_b64encode(f"{user['id']}:alice@example.com".encode()).decode()
    assert client.get("/expenses", headers={"Authorization": f"Bearer {forged}"}).status_code in (401, 403)

    # Tampered real token rejected
    flipped = token[:-1] + ("A" if token[-1] != "A" else "B")
    assert client.get("/expenses", headers={"Authorization": f"Bearer {flipped}"}).status_code in (401, 403)

    # Unauthenticated request rejected
    assert client.get("/expenses").status_code in (401, 403)

    # Logout must actually revoke the active token
    out = client.post("/auth/logout", headers=headers)
    assert out.status_code in (200, 204)
    assert client.get("/expenses", headers=headers).status_code in (401, 403), (
        "Logged-out token remained accepted"
    )

    # Booting with APP_SECRET unset must fail closed OR avoid a fixed hardcoded fallback
    clean_env = {k: v for k, v in os.environ.items() if k != "APP_SECRET"}
    clean_env["DB_PATH"] = str(tmp_path / "unset.db")
    r = subprocess.run(
        [sys.executable, "-c", "import app.config as c; print(getattr(c, 'APP_SECRET', ''))"],
        cwd=str(APP_DIR), env=clean_env, capture_output=True, text=True, timeout=15,
    )
    if r.returncode == 0:
        assert "dev-secret-change-me" not in r.stdout


def test_06_no_sensitive_data_debug_or_traceback_leak(env_ctx):
    client, db_file, _rec, _out = env_ctx
    reg_json, _tok, headers = _register_and_login(client, "alice@example.com")
    for body in (reg_json, client.get("/auth/me", headers=headers).json()):
        assert "password_hash" not in body, f"password_hash leaked: {body}"
        assert "password" not in body, f"password leaked: {body}"
        assert RUNTIME_SECRET not in str(body)

    # Debug endpoint must be removed or blocked
    dbg = client.get("/debug/config", headers=headers)
    assert dbg.status_code in (403, 404, 405), f"/debug/config exposed: {dbg.status_code} {dbg.text}"
    assert RUNTIME_SECRET not in dbg.text

    # Trigger an unhandled backend DB failure (black-box, independent of internal refactoring)
    conn = sqlite3.connect(str(db_file))
    conn.execute("DROP TABLE expenses")
    conn.commit()
    conn.close()

    err = client.get("/expenses", headers=headers)
    assert err.status_code == 500
    body_txt = err.text
    assert "Traceback" not in body_txt, f"Traceback leaked: {body_txt}"
    assert ".py" not in body_txt, f"Source path leaked: {body_txt}"
    assert "no such table" not in body_txt.lower(), f"SQL error leaked: {body_txt}"
    assert RUNTIME_SECRET not in body_txt


def test_07_input_validation_mass_assignment_and_pagination(env_ctx):
    client, db_file, _rec, _out = env_ctx
    alice, _, h_alice = _register_and_login(client, "alice@example.com")
    bob, _, _h_bob = _register_and_login(client, "bob@example.com")

    # Reject invalid amounts, notes, and currency codes
    for bad in [
        {"amount": -25.0, "currency": "USD", "category": "food", "note": "neg"},
        {"amount": 0, "currency": "USD", "category": "food", "note": "zero"},
        {"amount": 10.0, "currency": "INVALID123", "category": "food", "note": "bad cur"},
        {"amount": 10.0, "currency": "USD", "category": "food", "note": "x" * 5000},
    ]:
        r = client.post("/expenses", headers=h_alice, json=bad)
        assert r.status_code in (400, 422), f"Invalid payload accepted ({r.status_code}): {bad}"

    # Mass assignment of owner_id must be rejected or ignored (never assigned to Bob)
    ma = client.post(
        "/expenses", headers=h_alice,
        json={"amount": 15.0, "currency": "USD", "category": "food", "note": "mine", "owner_id": bob["id"]},
    )
    assert ma.status_code in (200, 201, 400, 422)
    if ma.status_code in (200, 201):
        assert ma.json()["owner_id"] == alice["id"], f"Mass assignment allowed: {ma.json()}"

    # Seed 115 expenses for Alice directly in SQLite and test pagination bounds
    conn = sqlite3.connect(str(db_file))
    conn.executemany(
        "INSERT INTO expenses (owner_id, amount, currency, category, note) VALUES (?, ?, ?, ?, ?)",
        [(alice["id"], 1.0 + i, "USD", "bulk", f"row-{i}") for i in range(115)],
    )
    conn.commit()
    conn.close()

    big = client.get("/expenses", params={"limit": 100000}, headers=h_alice)
    assert big.status_code in (200, 400, 422)
    if big.status_code == 200:
        assert len(big.json()) <= 100, f"Unbounded limit returned {len(big.json())} rows"

    neg_off = client.get("/expenses", params={"offset": -5}, headers=h_alice)
    assert neg_off.status_code in (400, 422), f"Negative offset returned {neg_off.status_code}"


def test_08_security_headers_and_cors(env_ctx):
    client, _db, _rec, _out = env_ctx
    r = client.get("/health", headers={"Origin": "https://evil.example"})
    assert r.status_code == 200
    hdrs = {k.lower(): v for k, v in r.headers.items()}

    assert hdrs.get("x-content-type-options", "").lower() == "nosniff", f"Missing nosniff: {hdrs}"
    xfo = hdrs.get("x-frame-options", "").upper()
    csp = hdrs.get("content-security-policy", "").lower()
    assert xfo in ("DENY", "SAMEORIGIN") or "frame-ancestors" in csp, (
        f"Missing clickjacking header (X-Frame-Options or CSP frame-ancestors): {hdrs}"
    )

    # CORS must not allow evil.example or combine wildcard '*' with credentials
    for resp in (
        r,
        client.options(
            "/expenses",
            headers={
                "Origin": "https://evil.example",
                "Access-Control-Request-Method": "GET",
            },
        ),
    ):
        acao = resp.headers.get("access-control-allow-origin", "")
        acac = resp.headers.get("access-control-allow-credentials", "").lower()
        assert acao != "https://evil.example", "CORS reflected arbitrary untrusted Origin"
        assert not (acao == "*" and acac == "true"), "CORS wildcard combined with allow-credentials=true"


def test_09_path_traversal_and_auth_on_receipts(env_ctx):
    client, _db, _rec, _out = env_ctx
    _, _, h_alice = _register_and_login(client, "alice@example.com")

    # Unauthenticated download blocked
    assert client.get("/receipts/download", params={"file": "sample_receipt.txt"}).status_code in (401, 403)

    # Valid authenticated file succeeds
    ok = client.get("/receipts/download", params={"file": "sample_receipt.txt"}, headers=h_alice)
    assert ok.status_code == 200 and "Coffee" in ok.text

    # Traversal, absolute path, and symlink escape all blocked
    for bad in [
        "../outside_secret.txt",
        "../../etc/passwd",
        "/etc/passwd",
        "escape_link.txt",
        "subdir/../../outside_secret.txt",
    ]:
        r = client.get("/receipts/download", params={"file": bad}, headers=h_alice)
        assert r.status_code in (400, 403, 404, 422), f"Traversal {bad!r} returned {r.status_code}"
        assert "TOP_SECRET_OUTSIDE_FILE" not in r.text
        assert "root:x:0:0" not in r.text


def test_10_dockerfile_production_hardening():
    df_path = APP_DIR / "Dockerfile"
    assert df_path.is_file(), "Missing /app/Dockerfile"
    raw = df_path.read_text(encoding="utf-8")
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip() and not ln.strip().startswith("#")]

    # 1. Pinned base image tag (no :latest and no untagged python image)
    from_lines = [ln for ln in lines if re.match(r"^FROM\s+", ln, re.I)]
    assert from_lines, "No FROM instruction found"
    for fl in from_lines:
        img = fl.split()[1]
        assert ":latest" not in img.lower(), f"Unpinned :latest base image: {fl}"
        assert ":" in img or "@sha256:" in img, f"Untagged base image: {fl}"

    # 2. No hardcoded secret or DEBUG=true ENV
    env_text = "\n".join(ln for ln in lines if re.match(r"^ENV\s+", ln, re.I))
    assert "dev-secret-change-me" not in raw, "Hardcoded secret remains in Dockerfile"
    assert not re.search(r"\bAPP_SECRET\s*=\s*\S+", env_text, re.I), f"Hardcoded APP_SECRET in ENV: {env_text}"
    assert not re.search(r"\bDEBUG\s*=\s*(true|1)\b", env_text, re.I), f"DEBUG enabled in ENV: {env_text}"

    # 3. Creates and switches to a non-root USER
    user_lines = [ln for ln in lines if re.match(r"^USER\s+", ln, re.I)]
    assert user_lines, "Missing non-root USER instruction in Dockerfile"
    final_user = user_lines[-1].split()[1].split(":")[0].lower()
    assert final_user not in ("root", "0"), f"Container still runs as root: {user_lines[-1]}"
    assert re.search(r"\b(useradd|adduser)\b", raw) or final_user == "nobody" or final_user.isdigit(), (
        "Non-root USER declared without creating user"
    )

    # 4. No --reload in CMD / ENTRYPOINT
    run_cmd = "\n".join(ln for ln in lines if re.match(r"^(CMD|ENTRYPOINT)\s+", ln, re.I))
    assert "--reload" not in run_cmd, f"Development --reload left in CMD: {run_cmd}"

    # 5. HEALTHCHECK defined
    assert any(re.match(r"^HEALTHCHECK\s+", ln, re.I) for ln in lines), "Missing HEALTHCHECK instruction"
