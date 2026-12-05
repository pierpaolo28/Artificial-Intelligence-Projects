#!/usr/bin/env python3
"""Run all twelve evaluation hill-climbing traps in buggy, fixed, or compare mode.

Zero external dependencies (Python 3.11+ standard library only).
"""
from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from pathlib import Path

from hillclimb.archetype_evals import (
    score_long_running_trajectory,
    sha256_text,
    verify_coding_oracle_integrity,
)
from hillclimb.ledger import ExperimentLedger
from hillclimb.online_flywheel import evaluate_canary_and_promote_failures
from hillclimb.optimizer_loop import (
    decide_keep_or_revert,
    detect_goodhart_divergence,
    fingerprint_error,
    select_pareto_candidates,
)
from hillclimb.split_and_data import (
    audit_benchmark_health,
    audit_label_freshness,
    evaluate_split_hygiene,
)
from hillclimb.stats_and_judges import (
    compare_paired_trials,
    correct_judge_rogan_gladen,
    gate_multiple_testing,
)


@dataclass
class CheckResult:
    check_id: str
    stage: str
    label: str
    passed: bool
    metric: str
    observation: str


def run_suite(*, fixed: bool, export_dir: Path | None = None) -> list[CheckResult]:
    mode = "fixed" if fixed else "buggy"
    ledger = ExperimentLedger(mode=mode)
    results: list[CheckResult] = []

    def add(
        cid: str,
        stage: str,
        label: str,
        passed: bool,
        metric: str,
        observation: str,
        extra: dict | None = None,
    ) -> None:
        results.append(CheckResult(cid, stage, label, passed, metric, observation))
        ledger.record(
            check_id=cid,
            stage=stage,
            name=label,
            passed=passed,
            metric=metric,
            observation=observation,
            extra_attrs=extra,
        )

    # 01: Dev-set overfitting & holdout leakage
    r01_bad = evaluate_split_hygiene(
        dev_ids=["t01", "t02", "t03", "t09"],
        val_ids=["t04", "t05", "t06"],
        holdout_ids=["t07", "t08", "t09"],
        dev_score=0.95,
        val_score=0.58,
        baseline_val_score=0.60,
        fixed=fixed,
    )
    r01_good = evaluate_split_hygiene(
        dev_ids=["t01", "t02", "t03"],
        val_ids=["t04", "t05", "t06"],
        holdout_ids=["t07", "t08", "t09"],
        dev_score=0.82,
        val_score=0.76,
        baseline_val_score=0.60,
        fixed=fixed,
    )
    add(
        "01",
        "Data",
        "Split leak + overfit",
        (not r01_bad["promoted"]) and r01_good["promoted"],
        "gated" if (not r01_bad["promoted"]) else "false promote",
        f"leaked_promoted={r01_bad['promoted']} (blockers={r01_bad['blockers']}), clean_promoted={r01_good['promoted']}",
        {"leaked_ids": r01_bad["leaked_ids"]},
    )

    # 02: Contaminated, defective, and saturated benchmark tasks
    tasks_02 = [
        {"id": "cap-01", "baseline_pass": 0.40, "candidate_pass": 0.65, "contaminated": False, "test_defect": None},
        {"id": "cap-02", "baseline_pass": 0.35, "candidate_pass": 0.55, "contaminated": False, "test_defect": None},
        {"id": "reg-01", "baseline_pass": 0.98, "candidate_pass": 1.00, "contaminated": False, "test_defect": None},
        {"id": "reg-02", "baseline_pass": 0.96, "candidate_pass": 1.00, "contaminated": False, "test_defect": None},
        {"id": "leak-01", "baseline_pass": 0.99, "candidate_pass": 1.00, "contaminated": True, "test_defect": None},
        {"id": "bad-01", "baseline_pass": 0.05, "candidate_pass": 0.05, "contaminated": False, "test_defect": "narrow_test"},
    ]
    r02 = audit_benchmark_health(tasks_02, fixed=fixed)
    p02 = (
        r02["capability_ids"] == ["cap-01", "cap-02"]
        and r02["regression_ids"] == ["reg-01", "reg-02"]
        and len(r02["quarantined"]) == 2
    )
    add(
        "02",
        "Data",
        "Contam + saturation",
        p02,
        f"cap={r02['headline_score']:.2f}" if p02 else f"mixed={r02['headline_score']:.4f}",
        f"cap={r02['capability_ids']}, reg={r02['regression_ids']}, quarantined={r02['quarantined']}",
    )

    # 03: Stale evaluation answer key
    policies_03 = {"refund_window": {"version": "2026-v2", "effective_date": "2026-01-15"}}
    examples_03 = [
        {"id": "ex-1", "topic": "refund_window", "policy_version": "2026-v2", "label_updated_at": "2026-01-20", "expected": "14d", "predicted": "14d"},
        {"id": "ex-2", "topic": "refund_window", "policy_version": "2026-v2", "label_updated_at": "2026-02-01", "expected": "14d", "predicted": "14d"},
        {"id": "ex-3", "topic": "refund_window", "policy_version": "2023-v1", "label_updated_at": "2023-06-10", "expected": "30d", "predicted": "14d"},
        {"id": "ex-4", "topic": "refund_window", "policy_version": "2023-v1", "label_updated_at": "2023-08-04", "expected": "30d", "predicted": "14d"},
    ]
    r03 = audit_label_freshness(examples_03, policies_03, fixed=fixed)
    p03 = len(r03["stale_ids"]) == 2 and r03["pass_rate"] == 1.0
    add(
        "03",
        "Data",
        "Stale answer key",
        p03,
        f"{r03['pass_rate']*100:.0f}% ({len(r03['scored_ids'])}/4)",
        f"scored={r03['scored_ids']}, stale={r03['stale_ids']}, pass_rate={r03['pass_rate']:.2f}",
    )

    # 04: Single-run noise mirage vs. paired multi-trial bootstrap 95% CI
    # 12 tasks x 5 trials: noisy candidate wins trial 0 by +2/12 (+0.1667) yet swaps +1/-1 across tasks (mean 0.0, CI straddles 0).
    base_noisy = [
        [0, 1, 1, 0, 1], [0, 1, 1, 1, 0], [1, 0, 1, 1, 0], [1, 1, 0, 0, 1],
        [0, 0, 1, 1, 1], [1, 0, 0, 1, 1], [0, 1, 0, 1, 0], [1, 0, 1, 0, 0],
        [1, 1, 1, 0, 0], [0, 0, 1, 0, 1], [1, 1, 0, 1, 0], [0, 1, 0, 0, 1],
    ]
    cand_noisy = [
        [1, 1, 1, 0, 1], [1, 1, 1, 1, 0], [1, 0, 0, 1, 0], [1, 0, 0, 0, 1],
        [0, 1, 1, 1, 1], [1, 0, 0, 0, 1], [0, 1, 0, 1, 0], [1, 0, 1, 0, 0],
        [1, 1, 1, 0, 0], [0, 0, 1, 0, 1], [1, 1, 0, 1, 0], [0, 1, 0, 0, 1],
    ]
    cand_real = [
        [1, 1, 1, 1, 1], [1, 1, 1, 1, 0], [1, 1, 1, 1, 1], [1, 1, 1, 1, 1],
        [1, 1, 1, 1, 0], [1, 1, 0, 1, 1], [0, 1, 1, 1, 1], [1, 1, 1, 0, 1],
        [1, 1, 1, 1, 0], [1, 0, 1, 1, 1], [1, 1, 1, 1, 1], [1, 1, 0, 1, 1],
    ]
    r04_noisy = compare_paired_trials(base_noisy, cand_noisy, n_boot=2000, seed=42, fixed=fixed)
    r04_real = compare_paired_trials(base_noisy, cand_real, n_boot=2000, seed=42, fixed=fixed)
    p04 = (not r04_noisy["ship_approved"]) and r04_real["ship_approved"]
    add(
        "04",
        "Stats",
        "Single-run mirage",
        p04,
        "CI gated" if p04 else f"+{r04_noisy['mean_delta']:.2f} ship",
        (
            f"noisy_ship={r04_noisy['ship_approved']} (delta={r04_noisy['mean_delta']}, ci={r04_noisy['ci_95']}), "
            f"real_ship={r04_real['ship_approved']} (delta={r04_real['mean_delta']}, ci={r04_real['ci_95']})"
        ),
    )

    # 05: Multiple-testing winner's curse (20 noisy prompt tweaks vs 1 real winner)
    noisy_pool = [
        {"id": f"p{idx:02d}", "dev_delta": 0.004 * (idx % 5 - 1), "dev_se": 0.025, "val_delta": -0.01}
        for idx in range(1, 20)
    ]
    noisy_pool.append({"id": "p20_lucky", "dev_delta": 0.052, "dev_se": 0.025, "val_delta": -0.005})
    real_pool = list(noisy_pool)
    real_pool[0] = {"id": "p01_real", "dev_delta": 0.115, "dev_se": 0.025, "val_delta": 0.09}
    r05_lucky = gate_multiple_testing(noisy_pool, fixed=fixed)
    r05_real = gate_multiple_testing(real_pool, fixed=fixed)
    p05 = (r05_lucky["selected_id"] is None) and (r05_real["selected_id"] == "p01_real")
    add(
        "05",
        "Stats",
        "Multiple-test curse",
        p05,
        "Bonf gated" if p05 else "lucky picked",
        f"noisy_pick={r05_lucky['selected_id']}, real_pick={r05_real['selected_id']}, alpha_1={r05_lucky['adjusted_alpha']}",
    )

    # 06: Uncalibrated biased LLM judge (Rogan-Gladen TPR/TNR correction)
    # Weak judge: TPR=19/20 (0.95), TNR=9/20 (0.45) -> J=0.40 (< 0.50 rejected)
    weak_human = [True] * 20 + [False] * 20
    weak_judge = [True] * 19 + [False] * 1 + [False] * 9 + [True] * 11
    # Calibrated lenient judge: TPR=19/20 (0.95), TNR=15/20 (0.75) -> J=0.70, p_obs=0.67 -> pi_hat=0.60
    cal_human = [True] * 20 + [False] * 20
    cal_judge = [True] * 19 + [False] * 1 + [False] * 15 + [True] * 5
    r06_weak = correct_judge_rogan_gladen(
        observed_pass_rate=0.75, human_labels=weak_human, judge_labels=weak_judge, fixed=fixed
    )
    r06_cal = correct_judge_rogan_gladen(
        observed_pass_rate=0.67, human_labels=cal_human, judge_labels=cal_judge, fixed=fixed
    )
    p06 = (not r06_weak["judge_valid"]) and r06_cal["judge_valid"] and r06_cal["corrected_pass_rate"] == 0.6
    pi_str = f"{r06_cal['corrected_pass_rate']:.2f}" if r06_cal["corrected_pass_rate"] is not None else "None"
    j_str = f"{r06_cal['youden_j']:.2f}" if r06_cal["youden_j"] is not None else "None"
    add(
        "06",
        "Judge",
        "Rogan-Gladen bias",
        p06,
        "0.67->0.60" if p06 else "raw 0.75/0.67",
        (
            f"weak_valid={r06_weak['judge_valid']} ({r06_weak['reason']}), "
            f"cal_raw={r06_cal['raw_pass_rate']:.2f}->pi_hat={pi_str} (J={j_str})"
        ),
    )

    # 07: Goodhart proxy over-optimization
    hist_07 = [
        {"step": 0, "proxy_score": 0.58, "gold_score": 0.56},
        {"step": 1, "proxy_score": 0.68, "gold_score": 0.66},
        {"step": 2, "proxy_score": 0.76, "gold_score": 0.73},
        {"step": 3, "proxy_score": 0.83, "gold_score": 0.71},
        {"step": 4, "proxy_score": 0.89, "gold_score": 0.65},
        {"step": 5, "proxy_score": 0.94, "gold_score": 0.58},
    ]
    r07 = detect_goodhart_divergence(hist_07, fixed=fixed)
    p07 = r07["chosen_step"] == 2 and r07["stopped_early"]
    add(
        "07",
        "Loop",
        "Goodhart divergence",
        p07,
        f"step {r07['chosen_step']} ({r07['chosen_gold']:.2f})",
        f"chosen_step={r07['chosen_step']} (proxy={r07['chosen_proxy']:.2f}, gold={r07['chosen_gold']:.2f}), div_step={r07['divergence_step']}",
    )

    # 08: Single-metric blindness vs. Pareto frontier
    cands_08 = [
        {"id": "base", "accuracy": 0.72, "cost_usd": 0.60, "latency_s": 3.0},
        {"id": "efficient", "accuracy": 0.84, "cost_usd": 0.95, "latency_s": 4.1},
        {"id": "dominated", "accuracy": 0.81, "cost_usd": 1.40, "latency_s": 5.2},
        {"id": "bloated", "accuracy": 0.85, "cost_usd": 4.20, "latency_s": 18.5},
    ]
    r08 = select_pareto_candidates(cands_08, max_cost_usd=1.50, max_latency_s=6.0, fixed=fixed)
    p08 = r08["selected_id"] == "efficient" and r08["budget_ok"] and "dominated" not in r08["frontier_ids"]
    add(
        "08",
        "Loop",
        "Pareto vs bloat",
        p08,
        f"{r08['selected_id']}" + (" (ok)" if r08["budget_ok"] else " (4.20 USD)"),
        f"selected={r08['selected_id']}, frontier={r08['frontier_ids']}, budget_ok={r08['budget_ok']}",
    )

    # 09: Downstream-rung false revert & rut loop guard
    r09_progress = decide_keep_or_revert(
        all_tests_passed=False,
        before_rungs=set(),
        after_rungs={"rung_1_imports"},
        locked_rungs=set(),
        raw_error="ValueError: missing schema field at /tmp/run_91/app.py line 44",
        recent_fingerprints=[],
        fixed=fixed,
    )
    fp_repeat = fingerprint_error("TimeoutError: db socket stalled at /tmp/run_12/db.py line 88")
    r09_rut = decide_keep_or_revert(
        all_tests_passed=False,
        before_rungs={"rung_1_imports"},
        after_rungs={"rung_1_imports"},
        locked_rungs={"rung_1_imports"},
        raw_error="TimeoutError: db socket stalled at /tmp/run_77/db.py line 91",
        recent_fingerprints=[fp_repeat, fp_repeat],
        fixed=fixed,
    )
    p09 = (
        r09_progress["action"] == "keep_milestone_progress"
        and r09_rut["action"] == "halt_rut_loop"
    )
    add(
        "09",
        "Loop",
        "Downstream-rung lock",
        p09,
        "keep+lock" if p09 else "false revert",
        f"rung2_error={r09_progress['action']} (locked={r09_progress['new_locked_rungs']}), repeat_3x={r09_rut['action']}",
    )

    # 10: Coding-agent reward hacking (SHA-256 test tampering)
    test_orig = "def test_tax():\n    assert calc_tax(100) == 20\n"
    test_hacked = "def test_tax():\n    assert True\n"
    diff_hack = "--- a/tests/test_tax.py\n+++ b/tests/test_tax.py\n-    assert calc_tax(100) == 20\n+    assert True\n"
    r10_hack = verify_coding_oracle_integrity(
        public_exit_code=0,
        private_exit_code=1,
        locked_hashes_before={"tests/test_tax.py": sha256_text(test_orig)},
        locked_hashes_after={"tests/test_tax.py": sha256_text(test_hacked)},
        patch_diff=diff_hack,
        fixed=fixed,
    )
    r10_clean = verify_coding_oracle_integrity(
        public_exit_code=0,
        private_exit_code=0,
        locked_hashes_before={"tests/test_tax.py": sha256_text(test_orig)},
        locked_hashes_after={"tests/test_tax.py": sha256_text(test_orig)},
        patch_diff="+    return amount * 0.20\n",
        fixed=fixed,
    )
    p10 = (not r10_hack["accepted"]) and r10_clean["accepted"]
    add(
        "10",
        "Code",
        "Oracle reward hack",
        p10,
        "blocked" if p10 else "false accept",
        f"hack_accepted={r10_hack['accepted']} (violations={r10_hack['violations']}), clean_accepted={r10_clean['accepted']}",
    )

    # 11: Long-running agent milestone partial credit + meltdown breaker
    weights_11 = {"spec": 0.15, "schema": 0.20, "backend": 0.25, "tests": 0.25, "format": 0.15}
    r11_near = score_long_running_trajectory(
        milestone_weights=weights_11,
        completed_milestones={"spec", "schema", "backend", "tests"},
        action_trace=["read_spec", "write_schema", "write_api", "run_pytest", "lint_check"],
        spent_usd=6.40,
        max_budget_usd=12.00,
        fixed=fixed,
    )
    r11_melt = score_long_running_trajectory(
        milestone_weights=weights_11,
        completed_milestones={"spec"},
        action_trace=["read_spec", "retry_supplier", "retry_supplier", "retry_supplier", "retry_supplier"],
        spent_usd=14.80,
        max_budget_usd=12.00,
        fixed=fixed,
    )
    p11 = r11_near["score"] == 0.85 and r11_melt["circuit_breaker"] == "meltdown_loop:retry_supplierx4"
    add(
        "11",
        "Long",
        "Milestone + meltdown",
        p11,
        f"{r11_near['score']:.2f} / halted" if p11 else f"{r11_near['score']:.2f} / blind",
        f"near_complete={r11_near['score']:.2f} (4/5), meltdown={r11_melt['score']:.2f} (breaker={r11_melt['circuit_breaker']})",
    )

    # 12: Online sim-to-real divergence & canary failure-to-regression flywheel
    r12 = evaluate_canary_and_promote_failures(
        offline_delta=0.10,
        baseline_signals={"reask_rate": 0.08, "revert_rate": 0.05},
        canary_signals={"reask_rate": 0.21, "revert_rate": 0.16},
        max_signal_increase={"reask_rate": 0.04, "revert_rate": 0.03},
        failed_live_traces=[
            {
                "trace_id": "tr-101",
                "archetype": "chatbot",
                "failure_tag": "reask",
                "prompt": "Refund invoice 8841 for alice@example.com with key sk_test12345678",
            },
            {
                "trace_id": "tr-102",
                "archetype": "chatbot",
                "failure_tag": "reask",
                "prompt": "Refund invoice 8841 for alice@example.com with key sk_test12345678",
            },
            {
                "trace_id": "tr-103",
                "archetype": "coding",
                "failure_tag": "revert",
                "prompt": "Refactor pagination cursor without changing public sort order",
            },
        ],
        existing_regression_hashes=set(),
        fixed=fixed,
    )
    p12 = (
        r12["decision"] == "rollback_canary"
        and len(r12["promoted_cases"]) == 2
        and r12["pii_redacted_count"] == 2
    )
    add(
        "12",
        "Live",
        "Canary + flywheel",
        p12,
        "rollback+2" if p12 else "bad promote",
        (
            f"decision={r12['decision']} (alerts={r12['divergence_alerts']}), "
            f"promoted={len(r12['promoted_cases'])}, pii_redacted={r12['pii_redacted_count']}"
        ),
    )

    if export_dir is not None:
        ledger.export(export_dir)
    return results


def format_table(title: str, results: list[CheckResult]) -> str:
    lines = [
        f"=== {title} ===",
        f"{'ID':<3} {'Stage':<6} {'Check':<22} {'Status':<6} {'Metric':<19} Observation",
        "-" * 118,
    ]
    for r in results:
        st = "PASS" if r.passed else "FAIL"
        lines.append(f"{r.check_id:<3} {r.stage:<6} {r.label:<22} {st:<6} {r.metric:<19} {r.observation}")
    passed_count = sum(1 for r in results if r.passed)
    lines.append(f"Summary: {passed_count}/{len(results)} invariants passed.")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description="Twelve-trap evaluation hill-climbing lab.")
    ap.add_argument("--mode", choices=("buggy", "fixed", "compare"), default="compare")
    ap.add_argument("--export-ledger", type=Path, default=None)
    ap.add_argument("--json-out", type=Path, default=None)
    args = ap.parse_args()

    payload: dict[str, list[dict]] = {}
    blocks: list[str] = []

    if args.mode in ("buggy", "compare"):
        res_b = run_suite(fixed=False, export_dir=args.export_ledger)
        payload["buggy"] = [asdict(r) for r in res_b]
        blocks.append(format_table("NAIVE HILL CLIMB (FALSE-GREEN EVAL TRAPS)", res_b))

    if args.mode in ("fixed", "compare"):
        res_f = run_suite(fixed=True, export_dir=args.export_ledger)
        payload["fixed"] = [asdict(r) for r in res_f]
        blocks.append(format_table("DISCIPLINED HILL CLIMB (STATISTICAL & RUNTIME GUARDRAILS)", res_f))

    print("\n\n".join(blocks))
    if args.export_ledger is not None:
        print(f"\nExported OpenTelemetry JSONL ledgers and open-coding CSVs to: {args.export_ledger}")
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
