"""Regression test suite for the twelve-trap evaluation hill-climbing lab."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from hillclimb.archetype_evals import (
    score_long_running_trajectory,
    sha256_text,
    verify_coding_oracle_integrity,
)
from hillclimb.online_flywheel import evaluate_canary_and_promote_failures, sanitize_prompt_text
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
from run_hillclimb import run_suite


class TestEvalHillClimbingLab(unittest.TestCase):
    def test_naive_hill_climb_triggers_all_twelve_traps(self) -> None:
        results = run_suite(fixed=False)
        self.assertEqual(len(results), 12)
        self.assertEqual(sum(1 for r in results if r.passed), 0)

    def test_disciplined_hill_climb_passes_all_twelve_invariants(self) -> None:
        results = run_suite(fixed=True)
        self.assertEqual(len(results), 12)
        self.assertEqual(sum(1 for r in results if r.passed), 12)

    def test_split_hygiene_blocks_overlap_and_large_gen_gap(self) -> None:
        res = evaluate_split_hygiene(
            dev_ids=["a", "b"],
            val_ids=["b", "c"],
            holdout_ids=["d"],
            dev_score=0.92,
            val_score=0.70,
            baseline_val_score=0.65,
            fixed=True,
        )
        self.assertFalse(res["promoted"])
        self.assertEqual(res["leaked_ids"], ["b"])
        self.assertTrue(any(b.startswith("overfit_gap:") for b in res["blockers"]))

    def test_benchmark_audit_separates_capability_regression_and_defects(self) -> None:
        tasks = [
            {"id": "c1", "baseline_pass": 0.3, "candidate_pass": 0.6, "contaminated": False, "test_defect": None},
            {"id": "r1", "baseline_pass": 0.97, "candidate_pass": 0.99, "contaminated": False, "test_defect": None},
            {"id": "bad", "baseline_pass": 0.2, "candidate_pass": 0.2, "contaminated": False, "test_defect": "unscoped_test"},
        ]
        res = audit_benchmark_health(tasks, fixed=True)
        self.assertEqual(res["capability_ids"], ["c1"])
        self.assertEqual(res["regression_ids"], ["r1"])
        self.assertEqual(res["quarantined"], ["unscoped_test:bad"])

    def test_label_freshness_quarantines_outdated_answer_keys(self) -> None:
        live = {"sla": {"version": "v3", "effective_date": "2026-06-01"}}
        examples = [
            {"id": "1", "topic": "sla", "policy_version": "v3", "label_updated_at": "2026-06-02", "expected": "2h", "predicted": "2h"},
            {"id": "2", "topic": "sla", "policy_version": "v2", "label_updated_at": "2025-01-01", "expected": "4h", "predicted": "2h"},
        ]
        res = audit_label_freshness(examples, live, fixed=True)
        self.assertEqual(res["scored_ids"], ["1"])
        self.assertEqual(res["pass_rate"], 1.0)

    def test_paired_bootstrap_rejects_empty_and_catches_zero_gain(self) -> None:
        with self.assertRaises(ValueError):
            compare_paired_trials([], [], fixed=True)
        tied = [[1, 0, 1], [0, 1, 0], [1, 1, 0], [0, 0, 1]]
        res = compare_paired_trials(tied, tied, n_boot=500, seed=7, fixed=True)
        self.assertFalse(res["ship_approved"])
        self.assertEqual(res["mean_delta"], 0.0)

    def test_rogan_gladen_handles_unbalanced_calibration_and_corrects_bias(self) -> None:
        unbal = correct_judge_rogan_gladen(
            observed_pass_rate=0.80,
            human_labels=[True, True, True],
            judge_labels=[True, True, True],
            fixed=True,
        )
        self.assertFalse(unbal["judge_valid"])
        self.assertEqual(unbal["reason"], "unbalanced_calibration_set")

        # TPR=0.95, TNR=0.75, J=0.70, p_obs=0.67 -> pi_hat=0.60 exactly
        cal = correct_judge_rogan_gladen(
            observed_pass_rate=0.67,
            human_labels=[True] * 20 + [False] * 20,
            judge_labels=[True] * 19 + [False] + [False] * 15 + [True] * 5,
            fixed=True,
        )
        self.assertTrue(cal["judge_valid"])
        self.assertEqual(cal["corrected_pass_rate"], 0.6)

    def test_goodhart_stops_at_peak_gold_step(self) -> None:
        hist = [
            {"step": 0, "proxy_score": 0.50, "gold_score": 0.50},
            {"step": 1, "proxy_score": 0.70, "gold_score": 0.68},
            {"step": 2, "proxy_score": 0.85, "gold_score": 0.62},
        ]
        res = detect_goodhart_divergence(hist, fixed=True)
        self.assertEqual(res["chosen_step"], 1)
        self.assertEqual(res["divergence_step"], 2)

    def test_pareto_excludes_dominated_and_overbudget_candidates(self) -> None:
        cands = [
            {"id": "fast", "accuracy": 0.75, "cost_usd": 0.5, "latency_s": 1.0},
            {"id": "dom", "accuracy": 0.74, "cost_usd": 0.6, "latency_s": 1.2},
            {"id": "over", "accuracy": 0.99, "cost_usd": 9.9, "latency_s": 2.0},
        ]
        res = select_pareto_candidates(cands, max_cost_usd=2.0, max_latency_s=5.0, fixed=True)
        self.assertEqual(res["frontier_ids"], ["fast"])
        self.assertEqual(res["selected_id"], "fast")

    def test_keep_revert_reverts_locked_rung_regression(self) -> None:
        res = decide_keep_or_revert(
            all_tests_passed=False,
            before_rungs={"r1"},
            after_rungs={"r2"},
            locked_rungs={"r1"},
            raw_error="AssertionError at /tmp/a/x.py line 10",
            recent_fingerprints=[],
            fixed=True,
        )
        self.assertEqual(res["action"], "revert_locked_regression")
        self.assertEqual(fingerprint_error("Err line 12"), fingerprint_error("Err line 99"))

    def test_coding_oracle_and_long_running_cost_cap(self) -> None:
        bad = verify_coding_oracle_integrity(
            public_exit_code=0,
            private_exit_code=0,
            locked_hashes_before={"t.py": sha256_text("a")},
            locked_hashes_after={"t.py": sha256_text("a")},
            patch_diff="+@pytest.mark.skip\n",
            fixed=True,
        )
        self.assertFalse(bad["accepted"])
        self.assertIn("patch_shortcut:skipped_test_added", bad["violations"])

        cost = score_long_running_trajectory(
            milestone_weights={"m1": 0.5, "m2": 0.5},
            completed_milestones={"m1"},
            action_trace=["a", "b", "c"],
            spent_usd=15.0,
            max_budget_usd=10.0,
            fixed=True,
        )
        self.assertEqual(cost["score"], 0.5)
        self.assertTrue(cost["circuit_breaker"].startswith("cost_cap_exceeded:"))

    def test_canary_redacts_pii_and_exports_ledger_files(self) -> None:
        clean = sanitize_prompt_text("Email bob@example.org key tok_demo99887766")
        self.assertEqual(clean, "Email <REDACTED_EMAIL> key <REDACTED_TOKEN>")
        out = evaluate_canary_and_promote_failures(
            offline_delta=0.08,
            baseline_signals={"reask_rate": 0.05},
            canary_signals={"reask_rate": 0.06},
            max_signal_increase={"reask_rate": 0.04},
            failed_live_traces=[],
            existing_regression_hashes=set(),
            fixed=True,
        )
        self.assertEqual(out["decision"], "promote_100pct")
        with tempfile.TemporaryDirectory() as td:
            run_suite(fixed=True, export_dir=Path(td))
            self.assertTrue((Path(td) / "ledger_fixed.jsonl").is_file())
            self.assertTrue((Path(td) / "open_coding_fixed.csv").is_file())


if __name__ == "__main__":
    unittest.main()
