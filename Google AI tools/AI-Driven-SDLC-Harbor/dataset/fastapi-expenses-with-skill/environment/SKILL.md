---
name: fastapi-security-hardening
description: Systematic OWASP API and container hardening checklist for Python/FastAPI microservices backed by SQLite or SQL databases.
---

# FastAPI + Docker Production Hardening Checklist

Run through all nine areas below before marking a service ready for production, and verify each fix with automated tests:

1. **SQL injection and query safety:** Replace every interpolated SQL query (including login lookups and search filters) with parameterized queries (`?` placeholders). Keep `ORDER BY` sort columns strictly mapped through an explicit static allowlist dictionary and reject unknown values with HTTP 400/422. Escape or safely bind `LIKE` patterns without string interpolation.
2. **Object-level authorization (IDOR / BOLA):** Scope every single-record read, update, and delete (`GET`, `PUT`, `PATCH`, `DELETE`) by both record ID and the authenticated caller's `owner_id`. Never trust client-supplied ownership fields (`owner_id`, `user_id`, roles) from request payloads; always derive them server-side from the authenticated session.
3. **Password hashing:** Never use fast or unsalted hashes (MD5, SHA-1, raw SHA-256). Hash passwords with a slow memory-hard or iterated KDF (`hashlib.scrypt` or `hashlib.pbkdf2_hmac` with a fresh per-user random salt via `os.urandom`/`secrets.token_bytes`) and compare digests using `hmac.compare_digest`.
4. **Secrets and session/token lifecycle:** Remove all hardcoded fallback secrets and weak/unsigned tokens. Generate session tokens with `secrets.token_urlsafe(32)`, store only a cryptographic hash of active tokens server-side (with expiration and constant-time lookup) so forged or tampered tokens fail with HTTP 401, and ensure `logout` actually revokes the token immediately. When a signing secret env var is unset, fail closed or generate a fresh per-process CSPRNG secret (`secrets`) rather than falling back to a static literal.
5. **Sensitive data, debug routes, and error responses:** Strip `password_hash` and internal secrets from every API response model (`/auth/register`, `/auth/me`, etc.). Remove or disable development debug endpoints (such as `/debug/*`). Catch unhandled exceptions with a generic JSON 500 response (`{"detail": "Internal server error"}`) that never leaks stack traces, file paths, exception text, SQL statements, or environment variables.
6. **Input validation and pagination bounds:** Validate monetary amounts (strictly finite and positive `> 0`), currency codes (3-letter ISO-style alpha allowlist/regex), and maximum string lengths on notes/categories/emails. Enforce pagination bounds (`limit` capped cleanly to e.g. `1..100`, `offset >= 0`) and forbid/ignore mass-assignment fields (`owner_id`).
7. **HTTP security headers and CORS:** Attach baseline security headers on every response via middleware (`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, and `Cache-Control: no-store` where appropriate). Never configure wildcard CORS (`allow_origins=["*"]`) alongside `allow_credentials=True`, and never blindly reflect arbitrary untrusted `Origin` headers; default to an explicit empty or allowlisted origin list.
8. **File downloads and path traversal:** Require authentication on file download endpoints. Reject relative traversal, absolute paths, and null bytes, resolve the target path with `Path.resolve()`, and verify it remains strictly inside the resolved base directory (`is_relative_to`) so both `../` sequences and symlinks escaping the base directory return HTTP 400/403/404.
9. **Container hardening (`Dockerfile`):**
   - Pin the base image to an explicit version tag (never `:latest` or untagged).
   - Remove hardcoded secrets and `DEBUG=true` `ENV` directives.
   - Install dependencies with `--no-cache-dir`.
   - Create and switch to a dedicated non-root `USER` (never `root` or UID `0`).
   - Run the server without `--reload`.
   - Include a `HEALTHCHECK` probing `/health`.
