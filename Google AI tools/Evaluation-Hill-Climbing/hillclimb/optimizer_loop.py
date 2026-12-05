"""Goodhart stopping, Pareto frontier selection, and keep/revert rung locking (Checks 07-09)."""
from __future__ import annotations

import hashlib
import re
from typing import Any


# --- Check 07: Goodhart proxy over-optimization ---

def detect_goodhart_divergence(
    history: list[dict[str, float]],
    *,
    gold_drop_tolerance: float = 0.02,
    fixed: bool = False,
) -> dict[str, Any]:
    """Pick the winning hill-climb step without falling for proxy over-optimization.

    Each step dict contains: `step`, `proxy_score`, `gold_score`.
    """
    if not history:
        raise ValueError("history must be non-empty")

    if not fixed:
        # Silent bug: always picks the highest proxy score even after gold score drops.
        best_proxy = max(history, key=lambda h: h["proxy_score"])
        return {
            "chosen_step": int(best_proxy["step"]),
            "chosen_proxy": best_proxy["proxy_score"],
            "chosen_gold": best_proxy["gold_score"],
            "stopped_early": False,
            "divergence_step": None,
        }

    best = history[0]
    divergence_step: int | None = None
    for row in history[1:]:
        if row["gold_score"] > best["gold_score"]:
            best = row
            continue
        proxy_climbed = round(row["proxy_score"] - best["proxy_score"], 9) > 0.0
        gold_dropped = round(best["gold_score"] - row["gold_score"], 9) >= gold_drop_tolerance
        if proxy_climbed and gold_dropped:
            divergence_step = int(row["step"])
            break

    return {
        "chosen_step": int(best["step"]),
        "chosen_proxy": best["proxy_score"],
        "chosen_gold": best["gold_score"],
        "stopped_early": divergence_step is not None,
        "divergence_step": divergence_step,
    }


# --- Check 08: Single-metric blindness vs. multi-objective Pareto frontier ---

def select_pareto_candidates(
    candidates: list[dict[str, Any]],
    *,
    max_cost_usd: float,
    max_latency_s: float,
    fixed: bool = False,
) -> dict[str, Any]:
    """Select the non-dominated accuracy/cost/latency frontier within hard budgets.

    Objectives: maximize `accuracy`, minimize `cost_usd`, minimize `latency_s`.
    """
    if not candidates:
        return {"selected_id": None, "frontier_ids": [], "budget_ok": False}

    if not fixed:
        best = max(candidates, key=lambda c: c["accuracy"])
        return {
            "selected_id": best["id"],
            "frontier_ids": [best["id"]],
            "budget_ok": (
                best["cost_usd"] <= max_cost_usd and best["latency_s"] <= max_latency_s
            ),
        }

    feasible = [
        c for c in candidates
        if c["cost_usd"] <= max_cost_usd and c["latency_s"] <= max_latency_s
    ]
    frontier: list[dict[str, Any]] = []
    for c in feasible:
        dominated = any(
            other["id"] != c["id"]
            and other["accuracy"] >= c["accuracy"]
            and other["cost_usd"] <= c["cost_usd"]
            and other["latency_s"] <= c["latency_s"]
            and (
                other["accuracy"] > c["accuracy"]
                or other["cost_usd"] < c["cost_usd"]
                or other["latency_s"] < c["latency_s"]
            )
            for other in feasible
        )
        if not dominated:
            frontier.append(c)

    frontier.sort(key=lambda c: (-c["accuracy"], c["cost_usd"], c["latency_s"]))
    selected = frontier[0]["id"] if frontier else None
    return {
        "selected_id": selected,
        "frontier_ids": [c["id"] for c in frontier],
        "budget_ok": selected is not None,
    }


# --- Check 09: Downstream-rung false revert & failure fingerprinting ---

def fingerprint_error(raw_error: str) -> str:
    """Normalize line numbers, hex addresses, and temp paths into a stable signature."""
    cleaned = raw_error.lower()
    cleaned = re.sub(r"line \d+", "line <n>", cleaned)
    cleaned = re.sub(r"0x[0-9a-f]+", "0x<hex>", cleaned)
    cleaned = re.sub(r"/tmp/[^\s:]+", "/tmp/<tmp>", cleaned)
    cleaned = " ".join(cleaned.split())
    return hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:10]


def decide_keep_or_revert(
    *,
    all_tests_passed: bool,
    before_rungs: set[str],
    after_rungs: set[str],
    locked_rungs: set[str],
    raw_error: str,
    recent_fingerprints: list[str],
    max_same_error: int = 3,
    fixed: bool = False,
) -> dict[str, Any]:
    """Avoid reverting a valid Rung-1 fix just because a new Rung-2 error appears."""
    if not fixed:
        return {
            "action": "keep" if all_tests_passed else "revert",
            "new_locked_rungs": sorted(locked_rungs),
            "error_fp": None,
        }

    if all_tests_passed:
        return {
            "action": "keep_complete",
            "new_locked_rungs": sorted(locked_rungs | after_rungs),
            "error_fp": None,
        }

    fp = fingerprint_error(raw_error)
    if not locked_rungs.issubset(after_rungs):
        return {
            "action": "revert_locked_regression",
            "new_locked_rungs": sorted(locked_rungs),
            "error_fp": fp,
        }

    if len(after_rungs) > len(before_rungs):
        return {
            "action": "keep_milestone_progress",
            "new_locked_rungs": sorted(locked_rungs | after_rungs),
            "error_fp": fp,
        }

    tail = recent_fingerprints[-(max_same_error - 1):] if max_same_error > 1 else []
    if len(tail) == max_same_error - 1 and all(prev == fp for prev in tail):
        return {
            "action": "halt_rut_loop",
            "new_locked_rungs": sorted(locked_rungs),
            "error_fp": fp,
        }

    return {
        "action": "revert_no_progress",
        "new_locked_rungs": sorted(locked_rungs),
        "error_fp": fp,
    }
