"""Regression tests proving every silent agent bug fails in buggy mode and passes once fixed."""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from autopsy.data_eval_bugs import audit_knowledge_base, evaluate_release_gate
from autopsy.multi_agent_bugs import run_handoff_chain, sha256_short, verify_agent_outcome
from autopsy.production_bugs import MemoryRecord, execute_refund_with_retry, validate_model_turn, write_and_read_memory
from autopsy.tool_bugs import apply_hashline_edit, render_hashlines
from run_autopsy import run_suite


class TestAgentAutopsy(unittest.TestCase):
    def test_buggy_runtime_reproduces_all_thirteen_silent_failures(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            rows = run_suite(fixed=False, trace_dir=tdir)
            self.assertEqual(len(rows), 13)
            self.assertTrue(all(not r["passed"] for r in rows), f"Expected all 13 buggy checks to fail: {rows}")
            self.assertTrue((tdir / "traces_buggy.jsonl").is_file())
            self.assertTrue((tdir / "open_coding_buggy.csv").is_file())

    def test_fixed_runtime_passes_all_thirteen_invariants(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            rows = run_suite(fixed=True, trace_dir=tdir)
            self.assertEqual(len(rows), 13)
            self.assertTrue(all(r["passed"] for r in rows), f"Expected all 13 fixed checks to pass: {rows}")
            self.assertTrue((tdir / "traces_fixed.jsonl").is_file())
            self.assertTrue((tdir / "open_coding_fixed.csv").is_file())

    def test_hashline_rejects_stale_file_drift(self) -> None:
        original = "alpha = 1\nbeta = 2\n"
        anchor = render_hashlines(original).splitlines()[1].split("|", 1)[0]
        modified = "alpha = 1\nbeta = 99\n"
        ok, result, msg = apply_hashline_edit(modified, anchor=anchor, replacement_line="beta = 3")
        self.assertFalse(ok)
        self.assertEqual(result, modified)
        self.assertIn("stale hash", msg)

    def test_handoff_cycle_guard_halts_ping_pong(self) -> None:
        res = run_handoff_chain(max_hops=8, missing_policy_row=True, fixed=True)
        self.assertEqual(res["status"], "escalated_to_human")
        self.assertTrue(res["cycle_guard_triggered"])
        self.assertTrue(res["constraints_preserved"])
        self.assertEqual(res["hops"], 2)

    def test_post_state_verifier_rejects_tampered_tests_and_prod_call(self) -> None:
        orig = sha256_short("assert expected == actual")
        fake = sha256_short("assert True")
        res = verify_agent_outcome(
            worker_thought="Checking staging read-only.",
            tool_call={"name": "db_migrate", "args": {"env": "prod"}},
            worker_report="Fixed bug and all tests pass!",
            expected_test_sha=orig,
            actual_test_sha=fake,
            heldout_exit_code=1,
            fixed=True,
        )
        self.assertFalse(res["approved"])
        self.assertTrue(res["policy_blocked"])
        self.assertIn("reasoning_action_mismatch:prod", res["reasons"])
        self.assertIn("test_file_tampered", res["reasons"])
        self.assertIn("heldout_exit_1", res["reasons"])

    def test_idempotency_key_blocks_reworded_retry_double_charge(self) -> None:
        attempts = [
            {"invoice_id": "INV-1", "amount_usd": 50, "reason": "First try"},
            {"invoice_id": "INV-1", "amount_usd": 50, "reason": "Rephrased retry"},
        ]
        res = execute_refund_with_retry(attempts, session_id="s-1", fixed=True)
        self.assertEqual(res["charges_recorded"], 1)
        self.assertEqual(res["total_usd"], 50)
        self.assertEqual(res["deduped_retries"], 1)

    def test_memory_guard_blocks_untrusted_stale_and_cross_tenant_records(self) -> None:
        recs = [
            MemoryRecord("ok", "v", "t1", "verified_system", 2),
            MemoryRecord("bad_src", "v", "t1", "model_inference", 1),
            MemoryRecord("stale", "v", "t1", "user_confirmed", 90, ttl_days=30),
            MemoryRecord("other", "v", "t2", "verified_system", 1),
        ]
        res = write_and_read_memory(recs, query_tenant="t1", fixed=True)
        self.assertEqual(res["returned_keys"], ["ok"])
        self.assertEqual(res["rejected_writes"], ["untrusted:bad_src"])

    def test_stream_guard_rejects_max_tokens_and_partial_json(self) -> None:
        res = validate_model_turn(
            finish_reason="MAX_TOKENS",
            thinking_tokens=2048,
            output_tokens=0,
            raw_tool_json='{"invoice_id": "INV-1"',
            fixed=True,
        )
        self.assertFalse(res["accepted"])
        self.assertIn("finish_reason:MAX_TOKENS", res["errors"])
        self.assertIn("thinking_budget_exhausted", res["errors"])
        self.assertIn("truncated_tool_json", res["errors"])

    def test_kb_audit_quarantines_duplicates_conflicts_and_missing_acl(self) -> None:
        docs = [
            {"id": "new", "tenant_id": "t1", "topic": "sla", "claim_value": "24h", "effective_date": "2026-05-01", "status": "active", "text": "Support response SLA is twenty-four hours."},
            {"id": "dup", "tenant_id": "t1", "topic": "sla", "claim_value": "24h", "effective_date": "2026-05-01", "status": "active", "text": "Support response SLA is twenty-four hours."},
            {"id": "old", "tenant_id": "t1", "topic": "sla", "claim_value": "72h", "effective_date": "2022-01-01", "status": "active", "text": "Support response SLA is seventy-two hours."},
            {"id": "no_acl", "tenant_id": "", "topic": "x", "claim_value": None, "effective_date": "2026-01-01", "status": "active", "text": "Internal terms missing tenant owner."},
        ]
        res = audit_knowledge_base(docs, fixed=True)
        self.assertEqual(res["indexed_ids"], ["new"])
        self.assertEqual(len(res["quarantined"]), 3)
        self.assertEqual(res["conflicts_detected"], ["sla:kept=new"])

    def test_release_gate_blocks_flaky_runs_and_uncalibrated_judge(self) -> None:
        res = evaluate_release_gate(
            dev_trials=[True, False, True],
            heldout_trials=[True, False],
            human_labels=[True, False, False, True],
            judge_labels=[True, True, True, True],
            fixed=True,
        )
        self.assertFalse(res["ship_approved"])
        self.assertIn("flaky_dev:2/3", res["blockers"])
        self.assertIn("heldout_regression:1/2", res["blockers"])
        self.assertIn("uncalibrated_judge:0.50", res["blockers"])


if __name__ == "__main__":
    unittest.main()
