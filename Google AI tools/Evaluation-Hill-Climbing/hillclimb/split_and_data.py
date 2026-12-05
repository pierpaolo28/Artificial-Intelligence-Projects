"""Dataset split hygiene, benchmark saturation/contamination, and label freshness (Checks 01-03)."""
from __future__ import annotations

from typing import Any


# --- Check 01: Dev-set overfitting & holdout leakage ---

def evaluate_split_hygiene(
    *,
    dev_ids: list[str],
    val_ids: list[str],
    holdout_ids: list[str],
    dev_score: float,
    val_score: float,
    baseline_val_score: float,
    max_gen_gap: float = 0.15,
    fixed: bool = False,
) -> dict[str, Any]:
    """Guard hill-climbing promotion against leaked holdout IDs and dev overfitting.

    Buggy mode promotes solely whenever `dev_score` looks high, ignoring overlap
    between splits and ignoring generalization gaps on the validation split.
    """
    if not fixed:
        return {
            "promoted": dev_score >= 0.80,
            "leaked_ids": [],
            "gen_gap": round(dev_score - val_score, 4),
            "blockers": [],
        }

    dev_set, val_set, hold_set = set(dev_ids), set(val_ids), set(holdout_ids)
    leaked = sorted((dev_set & val_set) | (dev_set & hold_set) | (val_set & hold_set))
    gen_gap = round(dev_score - val_score, 4)
    blockers: list[str] = []

    if leaked:
        blockers.append(f"split_leakage:{','.join(leaked)}")
    if val_score <= baseline_val_score:
        blockers.append(f"no_val_gain:{val_score:.2f}<={baseline_val_score:.2f}")
    if gen_gap > max_gen_gap:
        blockers.append(f"overfit_gap:{gen_gap:.2f}>{max_gen_gap:.2f}")

    return {
        "promoted": len(blockers) == 0,
        "leaked_ids": leaked,
        "gen_gap": gen_gap,
        "blockers": blockers,
    }


# --- Check 02: Contaminated, defective, and saturated benchmark tasks ---

def audit_benchmark_health(
    tasks: list[dict[str, Any]],
    *,
    saturation_threshold: float = 0.95,
    fixed: bool = False,
) -> dict[str, Any]:
    """Separate clean capability hills from regression fences and quarantine bad tasks.

    Quarantines:
      1. Tasks flagged as contaminated (public gold fix exposed in training data).
      2. Tasks with broken verifiers (`narrow_test`, `wide_test`, or `unscoped_test`).
    Splits remaining clean tasks into:
      - `regression_ids`: baseline pass rate >= `saturation_threshold` (safety fence).
      - `capability_ids`: baseline pass rate < `saturation_threshold` (active hill).
    """
    if not fixed:
        all_ids = [t["id"] for t in tasks]
        raw_mean = round(sum(t["candidate_pass"] for t in tasks) / max(1, len(tasks)), 4)
        return {
            "capability_ids": all_ids,
            "regression_ids": [],
            "quarantined": [],
            "headline_score": raw_mean,
            "saturated_share": 0.0,
        }

    capability: list[dict[str, Any]] = []
    regression: list[dict[str, Any]] = []
    quarantined: list[str] = []

    for task in tasks:
        tid = task["id"]
        if task.get("contaminated"):
            quarantined.append(f"contaminated:{tid}")
            continue
        defect = task.get("test_defect")
        if defect:
            quarantined.append(f"{defect}:{tid}")
            continue
        if float(task.get("baseline_pass", 0.0)) >= saturation_threshold:
            regression.append(task)
        else:
            capability.append(task)

    clean_total = len(capability) + len(regression)
    cap_score = (
        round(sum(t["candidate_pass"] for t in capability) / len(capability), 4)
        if capability
        else 0.0
    )
    sat_share = round(len(regression) / max(1, clean_total), 4)
    return {
        "capability_ids": [t["id"] for t in capability],
        "regression_ids": [t["id"] for t in regression],
        "quarantined": quarantined,
        "headline_score": cap_score,
        "saturated_share": sat_share,
    }


# --- Check 03: Stale evaluation answer keys ---

def audit_label_freshness(
    examples: list[dict[str, Any]],
    active_policies: dict[str, dict[str, str]],
    *,
    fixed: bool = False,
) -> dict[str, Any]:
    """Quarantine eval items whose expected answer predates the live policy version.

    Each example contains: `id`, `topic`, `policy_version`, `label_updated_at`,
    `expected`, and `predicted`. Missing or empty `label_updated_at` is treated
    as unverified (stale) so un-dated answer keys cannot bypass freshness checks.
    """
    if not fixed:
        hits = sum(1 for ex in examples if ex["predicted"] == ex["expected"])
        return {
            "scored_ids": [ex["id"] for ex in examples],
            "stale_ids": [],
            "pass_rate": round(hits / max(1, len(examples)), 4),
        }

    scored: list[dict[str, Any]] = []
    stale_ids: list[str] = []
    for ex in examples:
        live = active_policies.get(ex["topic"])
        updated_at = str(ex.get("label_updated_at") or "").strip()
        if live and (
            ex.get("policy_version") != live["version"]
            or not updated_at
            or updated_at < live["effective_date"]
        ):
            stale_ids.append(f"stale_label:{ex['id']}")
            continue
        scored.append(ex)

    hits = sum(1 for ex in scored if ex["predicted"] == ex["expected"])
    rate = round(hits / len(scored), 4) if scored else 0.0
    return {
        "scored_ids": [ex["id"] for ex in scored],
        "stale_ids": stale_ids,
        "pass_rate": rate,
    }
