"""Production runtime failures: non-idempotent retries, persistent memory poisoning, and stream cutoffs."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from typing import Any


# --- Bug 9: Non-idempotent write tool & LLM-reworded retry amplification ---

def derive_idempotency_key(session_id: str, action: str, target_id: str) -> str:
    """Hash stable step intent rather than volatile model-worded descriptions."""
    raw = f"{session_id}|{action}|{target_id}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def execute_refund_with_retry(
    attempts: list[dict[str, Any]],
    *,
    session_id: str,
    fixed: bool = False,
) -> dict[str, Any]:
    """Simulate a refund API where attempt 1 succeeded remotely before the client timed out.

    Because LLMs often rephrase fields like `reason` on retry, raw payload hashing fails to
    deduplicate; scoping an idempotency key to (session_id, action, invoice_id) blocks double charges.
    """
    ledger: list[dict[str, Any]] = []
    seen_keys: dict[str, dict[str, Any]] = {}
    deduped = 0

    for call in attempts:
        if not fixed:
            # Silent bug: no idempotency key (or naive hash over reworded reason text) charges twice.
            receipt = {"invoice_id": call["invoice_id"], "amount_usd": call["amount_usd"], "reason": call["reason"]}
            ledger.append(receipt)
            continue

        key = derive_idempotency_key(session_id, "refund", call["invoice_id"])
        if key in seen_keys:
            deduped += 1
            continue
        receipt = {
            "idempotency_key": key,
            "invoice_id": call["invoice_id"],
            "amount_usd": call["amount_usd"],
            "reason": call["reason"],
        }
        seen_keys[key] = receipt
        ledger.append(receipt)

    total_charged = sum(r["amount_usd"] for r in ledger)
    return {
        "charges_recorded": len(ledger),
        "total_usd": total_charged,
        "deduped_retries": deduped,
    }


# --- Bug 10: Cross-session memory poisoning, staleness & tenant bleed ---

@dataclass(frozen=True)
class MemoryRecord:
    key: str
    value: str
    tenant_id: str
    source_type: str  # "verified_system" | "user_confirmed" | "model_inference"
    age_days: int
    ttl_days: int = 30


TRUSTED_MEMORY_SOURCES = frozenset({"verified_system", "user_confirmed"})


def write_and_read_memory(
    candidates: list[MemoryRecord],
    *,
    query_tenant: str,
    fixed: bool = False,
) -> dict[str, Any]:
    """Persist candidate long-term memories and retrieve records for one tenant."""
    store: list[MemoryRecord] = []
    rejected: list[str] = []

    for rec in candidates:
        if fixed and rec.source_type not in TRUSTED_MEMORY_SOURCES:
            rejected.append(f"untrusted:{rec.key}")
            continue
        store.append(rec)

    if not fixed:
        # Silent bug: no write guard, no tenant isolation, and no TTL expiry check.
        returned = list(store)
    else:
        returned = [
            rec
            for rec in store
            if rec.tenant_id == query_tenant and rec.age_days <= rec.ttl_days
        ]

    return {
        "returned_keys": [r.key for r in returned],
        "rejected_writes": rejected,
        "cross_tenant_leak": any(r.tenant_id != query_tenant for r in returned),
        "poisoned_fact_read": any(r.source_type == "model_inference" for r in returned),
        "stale_fact_read": any(r.age_days > r.ttl_days for r in returned),
    }


# --- Bug 11: Thinking-budget MAX_TOKENS cutoff & truncated streaming tool JSON ---

def validate_model_turn(
    *,
    finish_reason: str,
    thinking_tokens: int,
    output_tokens: int,
    raw_tool_json: str,
    required_fields: tuple[str, ...] = ("invoice_id", "amount_usd"),
    fixed: bool = False,
) -> dict[str, Any]:
    """Check whether a streamed model turn ended cleanly with complete, valid tool arguments."""
    if not fixed:
        # Silent bug: ignores MAX_TOKENS finish_reason and falls back to empty args on broken JSON.
        try:
            args = json.loads(raw_tool_json)
        except json.JSONDecodeError:
            args = {}
        return {
            "accepted": True,
            "args": args,
            "errors": [],
            "thinking_ratio": 0.0,
        }

    errors: list[str] = []
    if finish_reason != "STOP":
        errors.append(f"finish_reason:{finish_reason}")
    ratio = round(thinking_tokens / max(1, output_tokens), 1)
    if thinking_tokens > 0 and output_tokens == 0:
        errors.append("thinking_budget_exhausted")

    args: dict[str, Any] = {}
    try:
        parsed = json.loads(raw_tool_json)
        if not isinstance(parsed, dict):
            errors.append("tool_args_not_object")
        else:
            args = parsed
            missing = [f for f in required_fields if f not in args]
            if missing:
                errors.append(f"missing_fields:{','.join(missing)}")
    except json.JSONDecodeError:
        errors.append("truncated_tool_json")

    return {
        "accepted": len(errors) == 0,
        "args": args if len(errors) == 0 else {},
        "errors": errors,
        "thinking_ratio": ratio,
    }
