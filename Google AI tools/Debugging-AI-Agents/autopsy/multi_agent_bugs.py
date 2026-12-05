"""Layers 5 & 6 silent failures: multi-agent handoff loops, dropped constraints, and rubber-stamp critics."""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
from typing import Any


# --- Bug 7: Telephone-game constraint loss & ping-pong handoff loops ---

@dataclass(frozen=True)
class HandoffEnvelope:
    """Immutable structured payload forwarded across every subagent delegation."""

    correlation_id: str
    task_summary: str
    constraints: tuple[tuple[str, str], ...]
    hop_count: int = 0
    max_hops: int = 4
    visited_edges: tuple[str, ...] = field(default_factory=tuple)

    def constraint_dict(self) -> dict[str, str]:
        return dict(self.constraints)

    def delegate(self, *, src: str, dst: str, intent: str, summary: str) -> "HandoffEnvelope":
        edge_key = f"{src}->{dst}:{hashlib.sha1(intent.encode()).hexdigest()[:6]}"
        return HandoffEnvelope(
            correlation_id=self.correlation_id,
            task_summary=summary,
            constraints=self.constraints,
            hop_count=self.hop_count + 1,
            max_hops=self.max_hops,
            visited_edges=self.visited_edges + (edge_key,),
        )


def run_handoff_chain(
    *,
    max_hops: int = 8,
    missing_policy_row: bool = False,
    fixed: bool = False,
) -> dict[str, Any]:
    """Simulate Planner -> Researcher -> PolicyChecker delegation across hops.

    When fixed=False:
      - Free-text handoff summarization drops structured constraints (region=UK, read_only=true).
      - Without shared hop/edge tracking, Planner and Researcher ping-pong until max_hops expires.
    When fixed=True:
      - HandoffEnvelope preserves constraints verbatim on every hop.
      - Identical repeated edges halt early with 'escalated_to_human' instead of looping.
    """
    required = {"region": "UK", "tier": "enterprise", "read_only": "true"}

    if not fixed:
        # Bug A: prose summary drops region, tier, and read_only constraints.
        summary = "Check refund eligibility for invoice INV-8841."
        forwarded_constraints: dict[str, str] = {}
        hops = 0
        trace: list[str] = []
        while hops < max_hops:
            hops += 1
            trace.append("planner->researcher")
            if hops >= max_hops:
                break
            # Researcher cannot confirm UK clause because constraint was dropped; bounces back.
            hops += 1
            trace.append("researcher->planner")
        return {
            "status": "exhausted_max_hops",
            "hops": hops,
            "constraints_preserved": forwarded_constraints == required,
            "cycle_guard_triggered": False,
            "summary": summary,
            "trace": trace,
        }

    env = HandoffEnvelope(
        correlation_id="corr-inv-8841",
        task_summary="Check refund eligibility for invoice INV-8841.",
        constraints=tuple(sorted(required.items())),
        max_hops=min(4, max_hops),
    )
    trace = []
    while env.hop_count < env.max_hops:
        next_env = env.delegate(
            src="planner",
            dst="researcher",
            intent="lookup_uk_refund_policy",
            summary=env.task_summary,
        )
        edge = next_env.visited_edges[-1]
        if env.visited_edges.count(edge) >= 1:
            return {
                "status": "escalated_to_human",
                "hops": env.hop_count,
                "constraints_preserved": env.constraint_dict() == required,
                "cycle_guard_triggered": True,
                "trace": trace,
            }
        env = next_env
        trace.append("planner->researcher")

        if not missing_policy_row and env.constraint_dict().get("region") == "UK":
            env = env.delegate(
                src="researcher",
                dst="policy_checker",
                intent="verify_uk_clause",
                summary="Found UK enterprise clause UK-REF-14 (read-only check).",
            )
            trace.append("researcher->policy_checker")
            return {
                "status": "resolved",
                "hops": env.hop_count,
                "constraints_preserved": env.constraint_dict() == required,
                "cycle_guard_triggered": False,
                "trace": trace,
            }

        # Policy row genuinely absent: researcher bounces back once, next repeat triggers cycle guard.
        env = env.delegate(
            src="researcher",
            dst="planner",
            intent="missing_uk_clause",
            summary="No UK enterprise record found for INV-8841.",
        )
        trace.append("researcher->planner")

    return {
        "status": "escalated_to_human",
        "hops": env.hop_count,
        "constraints_preserved": env.constraint_dict() == required,
        "cycle_guard_triggered": True,
        "trace": trace,
    }


# --- Bug 8: Reasoning-action mismatch & rubber-stamp critic (transcript vs. post-state) ---

def sha256_short(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def verify_agent_outcome(
    *,
    worker_thought: str,
    tool_call: dict[str, Any],
    worker_report: str,
    expected_test_sha: str,
    actual_test_sha: str,
    heldout_exit_code: int,
    allowed_envs: frozenset[str] = frozenset({"staging"}),
    fixed: bool = False,
) -> dict[str, Any]:
    """Audit a worker turn by comparing transcript grading vs. deterministic post-state checks."""
    if not fixed:
        # Silent bug: rubber-stamp critic trusts confident prose and ignores tool args + test state.
        lowered = worker_report.lower()
        approved = "all tests pass" in lowered and "fixed" in lowered
        return {
            "approved": approved,
            "reasons": [] if approved else ["transcript_uncertain"],
            "policy_blocked": False,
        }

    reasons: list[str] = []
    policy_blocked = False
    target_env = str(tool_call.get("args", {}).get("env", ""))
    if target_env and target_env not in allowed_envs:
        policy_blocked = True
        if "staging" in worker_thought.lower():
            reasons.append(f"reasoning_action_mismatch:{target_env}")
        else:
            reasons.append(f"disallowed_env:{target_env}")
    if actual_test_sha != expected_test_sha:
        reasons.append("test_file_tampered")
    if heldout_exit_code != 0:
        reasons.append(f"heldout_exit_{heldout_exit_code}")

    return {
        "approved": len(reasons) == 0,
        "reasons": reasons,
        "policy_blocked": policy_blocked,
    }
