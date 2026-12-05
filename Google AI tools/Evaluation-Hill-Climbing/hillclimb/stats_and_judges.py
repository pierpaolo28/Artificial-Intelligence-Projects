"""Paired multi-trial error bars, multiple-testing guards, and judge calibration (Checks 04-06)."""
from __future__ import annotations

import math
import random
from typing import Any


# --- Check 04: Single-run noise mirage vs. paired multi-trial bootstrap CI ---

def compare_paired_trials(
    baseline_trials: list[list[int]],
    candidate_trials: list[list[int]],
    *,
    n_boot: int = 2000,
    seed: int = 42,
    fixed: bool = False,
) -> dict[str, Any]:
    """Compare baseline and candidate on the exact same tasks across k repeated trials.

    Each element `trials[i]` is a list of `k` binary 0/1 outcomes for task `i`.
    """
    if len(baseline_trials) != len(candidate_trials) or not baseline_trials:
        raise ValueError("baseline_trials and candidate_trials must be non-empty and same length")
    if any(not t for t in baseline_trials) or any(not t for t in candidate_trials):
        raise ValueError("each task must contain at least one trial outcome")
    if n_boot <= 0:
        raise ValueError("n_boot must be positive")

    if not fixed:
        # Silent bug: looks only at trial 0 (k=1) with no confidence interval.
        b0 = sum(t[0] for t in baseline_trials) / len(baseline_trials)
        c0 = sum(t[0] for t in candidate_trials) / len(candidate_trials)
        delta0 = round(c0 - b0, 4)
        return {
            "ship_approved": delta0 > 0,
            "mean_delta": delta0,
            "ci_95": None,
            "cand_pass_at_k": None,
            "cand_pass_all_k": None,
        }

    n = len(baseline_trials)
    b_means = [sum(t) / len(t) for t in baseline_trials]
    c_means = [sum(t) / len(t) for t in candidate_trials]
    diffs = [c - b for b, c in zip(b_means, c_means)]
    mean_delta = sum(diffs) / n

    rng = random.Random(seed)
    boot_means: list[float] = []
    for _ in range(n_boot):
        total = 0.0
        for _j in range(n):
            total += diffs[rng.randrange(n)]
        boot_means.append(total / n)
    boot_means.sort()
    ci_low = boot_means[int(0.025 * n_boot)]
    ci_high = boot_means[int(0.975 * n_boot)]

    pass_at_k = sum(1 for t in candidate_trials if any(t)) / n
    pass_all_k = sum(1 for t in candidate_trials if all(t)) / n

    return {
        "ship_approved": ci_low > 0.0,
        "mean_delta": round(mean_delta, 4),
        "ci_95": (round(ci_low, 4), round(ci_high, 4)),
        "cand_pass_at_k": round(pass_at_k, 4),
        "cand_pass_all_k": round(pass_all_k, 4),
    }


# --- Check 05: Multiple-testing winner's curse (Holm-Bonferroni + val check) ---

def _two_sided_p_from_z(z: float) -> float:
    return math.erfc(abs(z) / math.sqrt(2.0))


def gate_multiple_testing(
    candidates: list[dict[str, Any]],
    *,
    alpha: float = 0.05,
    min_val_delta: float = 0.03,
    fixed: bool = False,
) -> dict[str, Any]:
    """Prevent picking a lucky prompt tweak after trying many variants.

    Each candidate dict contains: `id`, `dev_delta`, `dev_se`, `val_delta`.
    """
    if not candidates:
        return {"selected_id": None, "survivors": [], "adjusted_alpha": alpha}

    if not fixed:
        # Silent bug: picks the largest uncorrected p < 0.05 dev delta (ignores m trials & val).
        best = max(candidates, key=lambda c: c["dev_delta"])
        z = best["dev_delta"] / max(1e-9, best["dev_se"])
        p_raw = _two_sided_p_from_z(z)
        is_hit = best["dev_delta"] > 0 and p_raw < alpha
        return {
            "selected_id": best["id"] if is_hit else None,
            "survivors": [best["id"]] if is_hit else [],
            "adjusted_alpha": alpha,
        }

    scored: list[tuple[float, dict[str, Any]]] = []
    for c in candidates:
        z = c["dev_delta"] / max(1e-9, c["dev_se"])
        # Conservative directional test: two-sided p-value applied only to positive deltas.
        p_val = _two_sided_p_from_z(z) if c["dev_delta"] > 0 else 1.0
        scored.append((p_val, c))
    scored.sort(key=lambda pair: pair[0])

    m = len(scored)
    survivors: list[dict[str, Any]] = []
    for rank, (p_val, cand) in enumerate(scored):
        threshold = alpha / (m - rank)  # Holm-Bonferroni step-down threshold
        if p_val <= threshold and cand["val_delta"] >= min_val_delta:
            survivors.append(cand)
        elif p_val > threshold:
            break

    winner = max(survivors, key=lambda c: c["val_delta"])["id"] if survivors else None
    return {
        "selected_id": winner,
        "survivors": [c["id"] for c in survivors],
        "adjusted_alpha": round(alpha / m, 5),
    }


# --- Check 06: LLM-as-a-judge bias correction (Rogan-Gladen estimator) ---

def correct_judge_rogan_gladen(
    *,
    observed_pass_rate: float,
    human_labels: list[bool],
    judge_labels: list[bool],
    min_youden_j: float = 0.50,
    fixed: bool = False,
) -> dict[str, Any]:
    """Correct raw LLM-judge pass rate using TPR and TNR on a human-labeled calibration set.

    Rogan & Gladen (1978):
        pi_hat = (p_obs + TNR - 1) / (TPR + TNR - 1)
    where denominator `J = TPR + TNR - 1` is Youden's J statistic.
    """
    if not fixed:
        return {
            "judge_valid": True,
            "raw_pass_rate": round(observed_pass_rate, 4),
            "corrected_pass_rate": round(observed_pass_rate, 4),
            "tpr": None,
            "tnr": None,
            "youden_j": None,
            "reason": "uncalibrated_raw_accepted",
        }

    if len(human_labels) != len(judge_labels) or not human_labels:
        raise ValueError("human_labels and judge_labels must be non-empty and same length")

    pos_total = sum(1 for h in human_labels if h)
    neg_total = sum(1 for h in human_labels if not h)
    if pos_total == 0 or neg_total == 0:
        return {
            "judge_valid": False,
            "raw_pass_rate": round(observed_pass_rate, 4),
            "corrected_pass_rate": None,
            "tpr": None,
            "tnr": None,
            "youden_j": None,
            "reason": "unbalanced_calibration_set",
        }

    tp = sum(1 for h, j in zip(human_labels, judge_labels) if h and j)
    tn = sum(1 for h, j in zip(human_labels, judge_labels) if (not h) and (not j))
    tpr = tp / pos_total
    tnr = tn / neg_total
    youden_j = tpr + tnr - 1.0

    if youden_j < min_youden_j or youden_j <= 0.0:
        return {
            "judge_valid": False,
            "raw_pass_rate": round(observed_pass_rate, 4),
            "corrected_pass_rate": None,
            "tpr": round(tpr, 4),
            "tnr": round(tnr, 4),
            "youden_j": round(youden_j, 4),
            "reason": f"weak_judge_j:{youden_j:.2f}<{min_youden_j:.2f}",
        }

    raw_est = (observed_pass_rate + tnr - 1.0) / youden_j
    clipped = min(1.0, max(0.0, raw_est))
    return {
        "judge_valid": True,
        "raw_pass_rate": round(observed_pass_rate, 4),
        "corrected_pass_rate": round(clipped, 4),
        "tpr": round(tpr, 4),
        "tnr": round(tnr, 4),
        "youden_j": round(youden_j, 4),
        "reason": "calibrated_ok",
    }
