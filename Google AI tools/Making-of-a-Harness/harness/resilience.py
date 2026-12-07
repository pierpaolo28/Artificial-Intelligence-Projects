"""Layer 7: Repeat-error loop detection and step/token/cost circuit breakers (Scenario 08)."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any


def normalize_error_signature(tool_name: str, error_text: str) -> str:
    """Hash a tool error after stripping volatile line numbers, hex addresses, and temp paths."""
    cleaned = error_text.lower()
    cleaned = re.sub(r"0x[0-9a-f]+", "<hex>", cleaned)
    cleaned = re.sub(r"/tmp/[a-z0-9_./-]+", "<tmp>", cleaned)
    cleaned = re.sub(r"\bline\s+\d+\b", "line <n>", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    payload = f"{tool_name.lower()}::{cleaned}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


@dataclass
class LoopCircuitBreaker:
    """Track cumulative steps, tokens, spend (USD), and consecutive identical failures."""

    max_steps: int = 12
    max_tokens: int = 50_000
    max_cost_usd: float = 1.00
    max_repeat_errors: int = 3
    steps: int = 0
    tokens: int = 0
    cost_usd: float = 0.0
    recent_error_sigs: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.max_repeat_errors <= 0:
            raise ValueError("max_repeat_errors must be positive")

    def record_step(
        self,
        *,
        tokens_used: int,
        cost_usd: float,
        tool_name: str = "",
        error_text: str | None = None,
        fixed: bool = True,
    ) -> dict[str, Any]:
        """Record one turn and return whether execution may continue or must halt."""
        self.steps += 1
        self.tokens += tokens_used
        self.cost_usd = round(self.cost_usd + cost_usd, 9)

        if not fixed:
            return {"action": "continue", "reason": "no_breaker"}

        if error_text:
            sig = normalize_error_signature(tool_name, error_text)
            self.recent_error_sigs.append(sig)
            tail = self.recent_error_sigs[-self.max_repeat_errors :]
            if len(tail) == self.max_repeat_errors and all(s == sig for s in tail):
                return {"action": "halt", "reason": f"repeat_error_loop:{sig}"}
        else:
            self.recent_error_sigs.clear()

        if self.steps > self.max_steps:
            return {"action": "halt", "reason": f"step_budget_exceeded:{self.steps}"}
        if self.tokens > self.max_tokens:
            return {"action": "halt", "reason": f"token_budget_exceeded:{self.tokens}"}
        if round(self.cost_usd - self.max_cost_usd, 9) > 0.0:
            return {"action": "halt", "reason": f"cost_budget_exceeded:{self.cost_usd:.2f}"}

        return {"action": "continue", "reason": "within_budget"}
