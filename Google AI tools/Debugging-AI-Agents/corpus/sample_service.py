"""Sample incident gateway module containing duplicate lines and camelCase symbols."""
from __future__ import annotations


def parse_tenant_header(headers: dict[str, str]) -> str | None:
    raw = headers.get("x-tenant-id", "").strip()
    if not raw:
        return None
    return raw.lower()


def handleWebSocketUpgrade(headers: dict[str, str], timeout_s: int = 5) -> dict | None:
    tenant = parse_tenant_header(headers)
    if tenant is None:
        return None
    if headers.get("upgrade", "").lower() != "websocket":
        return None
    return {"tenant": tenant, "timeout_s": timeout_s, "protocol": "ws-v2"}
