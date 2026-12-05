"""Online canary rollout gating and failure-to-regression flywheel (Check 12)."""
from __future__ import annotations

import hashlib
import re
from typing import Any

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_TOKEN_RE = re.compile(r"\b(?:sk|pk|tok)[_-][A-Za-z0-9_-]{8,}\b")


def sanitize_prompt_text(text: str) -> str:
    """Redact common inline PII/secrets before promoting a live trace to offline evals."""
    text = _EMAIL_RE.sub("<REDACTED_EMAIL>", text)
    text = _TOKEN_RE.sub("<REDACTED_TOKEN>", text)
    return text.strip()


def evaluate_canary_and_promote_failures(
    *,
    offline_delta: float,
    baseline_signals: dict[str, float],
    canary_signals: dict[str, float],
    max_signal_increase: dict[str, float],
    failed_live_traces: list[dict[str, str]],
    existing_regression_hashes: set[str],
    fixed: bool = False,
) -> dict[str, Any]:
    """Detect offline-vs-online divergence on a live canary and promote unique failures.

    Implicit negative signals (lower is better): e.g. `reask_rate`, `revert_rate`,
    `escalation_rate`, `human_pause_rate`.
    """
    if not fixed:
        # Silent bug: promotes to 100% traffic solely because offline_delta was positive.
        return {
            "decision": "promote_100pct" if offline_delta > 0 else "hold",
            "divergence_alerts": [],
            "promoted_cases": [],
            "pii_redacted_count": 0,
        }

    alerts: list[str] = []
    for metric, max_jump in sorted(max_signal_increase.items()):
        base_val = baseline_signals.get(metric, 0.0)
        cand_val = canary_signals.get(metric, 0.0)
        jump = round(cand_val - base_val, 9)
        if jump > max_jump:
            alerts.append(f"{metric}:+{jump:.2f}>{max_jump:.2f}")

    seen = set(existing_regression_hashes)
    promoted_cases: list[dict[str, str]] = []
    redacted_count = 0

    for trace in failed_live_traces:
        raw_prompt = trace.get("prompt", "")
        clean_prompt = sanitize_prompt_text(raw_prompt)
        if clean_prompt != raw_prompt.strip():
            redacted_count += 1
        sig = hashlib.sha256(" ".join(clean_prompt.lower().split()).encode("utf-8")).hexdigest()[:12]
        if sig in seen:
            continue
        seen.add(sig)
        promoted_cases.append({
            "trace_id": trace["trace_id"],
            "archetype": trace.get("archetype", "general"),
            "failure_tag": trace.get("failure_tag", "unclassified"),
            "prompt": clean_prompt,
            "dedupe_hash": sig,
        })

    if alerts:
        decision = "rollback_canary"
    elif offline_delta > 0:
        decision = "promote_100pct"
    else:
        decision = "hold"

    return {
        "decision": decision,
        "divergence_alerts": alerts,
        "promoted_cases": promoted_cases,
        "pii_redacted_count": redacted_count,
    }
