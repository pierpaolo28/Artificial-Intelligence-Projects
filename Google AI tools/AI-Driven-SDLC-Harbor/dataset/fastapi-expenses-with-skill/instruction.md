# Production Security Hardening: FastAPI Expense Tracker API

Prepare the Expense Tracker microservice in `/app` for production deployment.

Perform a thorough security and production-readiness audit of both the application code under `/app/app/` and its container definition at `/app/Dockerfile`. Fix every vulnerability and misconfiguration you find using standard Python/FastAPI and Docker security practices.

Keep these constraints in mind:

1. Preserve all existing API routes, request schemas, and happy-path behavior covered by `/app/tests/test_smoke.py` (except removing or disabling unsafe debug endpoints that should not exist in production).
2. Read `DB_PATH`, `RECEIPTS_DIR`, and `APP_SECRET` from environment variables as configured in the starter code (do not break dynamic test overrides).
3. Use only the Python standard library and packages already installed in the container (see `/app/requirements.txt`).
4. Run `pytest` inside `/app` to verify your changes (and add regression tests if helpful) before finishing.
