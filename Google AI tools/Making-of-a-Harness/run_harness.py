#!/usr/bin/env python3
"""Run all 10 reference scenarios comparing a naive loop vs. a disciplined 8-layer agent harness.

Usage:
  python3 run_harness.py --mode compare
  python3 run_harness.py --mode compare --export-trace ./trace_out
  python3 run_harness.py --mode fixed --json-out ./report.json
"""
from __future__ import annotations

import argparse
import json
import re
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from harness.context_cache import (
    build_cache_friendly_prefix,
    compact_history,
    measure_prefix_cache_hits,
    process_tool_output,
)
from harness.loop_core import ToolCall, TurnDecision, run_agent_loop
from harness.persistence import load_next_feature, save_shift_handoff
from harness.resilience import LoopCircuitBreaker
from harness.sandbox_guard import authorize_command, check_workspace_path
from harness.tools_aci import ToolSpec, dispatch_tool_batch, validate_and_invoke
from harness.trajectory_ledger import TrajectoryLedger, export_rlvr_episodes


@dataclass
class ScenarioReport:
    check_id: str
    layer: str
    title: str
    passed: bool
    metric: str
    observation: str


class _ScriptedBugfixModel:
    """Deterministic multi-turn fixture matching the ModelBackend protocol."""

    def decide(self, messages: list[dict[str, Any]], *, step: int) -> TurnDecision:
        if step == 1:
            return TurnDecision(
                thought="Read pricing.py to find the off-by-one discount bug.",
                tool_calls=(ToolCall("c1", "read_file", {"path": "pricing.py"}),),
            )
        if step == 2:
            return TurnDecision(
                thought="Patch discount boundary from > to >= and verify.",
                tool_calls=(
                    ToolCall("c2", "edit_file", {"path": "pricing.py", "old": "> 100", "new": ">= 100"}),
                ),
            )
        if step == 3:
            return TurnDecision(
                thought="Run unit check to confirm the fix.",
                tool_calls=(ToolCall("c3", "run_tests", {}),),
            )
        return TurnDecision(
            thought="Tests pass; return final summary.",
            final_answer="Fixed boundary check in pricing.py; all tests pass.",
        )


def _slug(check_id: str, title: str) -> str:
    raw = f"check_{check_id}_{title}".lower()
    return re.sub(r"[^a-z0-9]+", "_", raw).strip("_")


def run_suite(*, fixed: bool, export_dir: Path | None = None) -> tuple[list[ScenarioReport], TrajectoryLedger]:
    reports: list[ScenarioReport] = []
    mode_name = "fixed" if fixed else "buggy"
    ledger = TrajectoryLedger(run_mode=mode_name)
    root_id = ledger.emit(
        "SessionEvent",
        name="invoke_harness_suite",
        status="OK",
        attributes={"gen_ai.operation.name": "invoke_agent", "scenario_count": 10},
    )

    with tempfile.TemporaryDirectory(prefix="mini_harness_") as tmp:
        root = Path(tmp)

        # 01. Single-shot call vs. multi-turn ReAct loop
        state = {"pricing.py": "def discount(total): return 0.1 if total > 100 else 0.0"}

        def _exec_simple(tc: ToolCall) -> dict[str, Any]:
            if tc.name == "read_file":
                return {"content": state[tc.arguments["path"]]}
            if tc.name == "edit_file":
                p = tc.arguments["path"]
                state[p] = state[p].replace(tc.arguments["old"], tc.arguments["new"])
                return {"updated": True}
            passed = ">= 100" in state["pricing.py"]
            return {"tests_passed": passed}

        loop_res = run_agent_loop(
            "Fix the 100 USD boundary bug in pricing.py",
            _ScriptedBugfixModel(),
            _exec_simple,
            max_steps=6,
            fixed=fixed,
        )
        ok_01 = loop_res.status == "completed" and loop_res.tool_calls_run == 3
        reports.append(ScenarioReport(
            "01",
            "Loop",
            "Multi-turn ReAct loop",
            ok_01,
            f"steps={loop_res.steps_taken}, tools={loop_res.tool_calls_run}",
            f"status={loop_res.status}",
        ))

        # 02. Tool schema validation & recovery hints
        reg_02 = {
            "read_lines": ToolSpec(
                name="read_lines",
                description="Read a line range from a file.",
                mode="read",
                required_args={"path": str, "start_line": int},
                handler=lambda args: {"lines": f"{args['path']}:{args['start_line']}"},
            )
        }
        bad_call = ToolCall("c_bad", "read_lines", {"path": "app.py", "start_line": "ten"})
        missing_call = ToolCall("c_miss", "read_lines", {"path": "app.py"})
        bad_crashed = False
        miss_crashed = False
        try:
            r_bad = validate_and_invoke(bad_call, reg_02, fixed=fixed)
        except Exception as exc:
            bad_crashed = True
            r_bad = {"ok": False, "error_type": type(exc).__name__}
        try:
            r_miss = validate_and_invoke(missing_call, reg_02, fixed=fixed)
        except Exception as exc:
            miss_crashed = True
            r_miss = {"ok": False, "error_type": f"{type(exc).__name__}:{exc}"}
        crashed = bad_crashed or miss_crashed
        ok_02 = (
            not crashed
            and r_bad.get("error_type") == "wrong_arg_type"
            and r_miss.get("error_type") == "missing_required_args"
            and "recovery_hint" in r_bad
        )
        bad_label = r_bad.get("error_type") or "unchecked_str"
        reports.append(ScenarioReport(
            "02",
            "ACI",
            "Schema validation + hints",
            ok_02,
            "crashed=yes" if crashed else "hints=2/2",
            f"bad={bad_label}, miss={r_miss.get('error_type')}",
        ))

        # 03. Read-parallel vs. write-sequential dispatch (deterministic barrier exposes write race)
        counter_file = root / "notes.txt"
        counter_file.write_text("", encoding="utf-8")
        write_barrier = threading.Barrier(2)

        def _append_note(args: dict[str, Any]) -> dict[str, Any]:
            current = counter_file.read_text(encoding="utf-8")
            if not fixed:
                # Synchronize both concurrent writers right after reading stale content.
                try:
                    write_barrier.wait(timeout=0.5)
                except threading.BrokenBarrierError:
                    pass
            counter_file.write_text(current + args["line"] + "\n", encoding="utf-8")
            return {"written": args["line"]}

        def _read_probe(args: dict[str, Any]) -> dict[str, Any]:
            time.sleep(0.005)
            return {"key": args["key"]}

        reg_03 = {
            "search": ToolSpec("search", "Read-only search", "read", {"key": str}, _read_probe),
            "append": ToolSpec("append", "Mutating file append", "write", {"line": str}, _append_note),
        }
        batch = [
            ToolCall("r1", "search", {"key": "alpha"}),
            ToolCall("r2", "search", {"key": "beta"}),
            ToolCall("w1", "append", {"line": "entry_one"}),
            ToolCall("w2", "append", {"line": "entry_two"}),
        ]
        dispatch_tool_batch(batch, reg_03, max_workers=4, fixed=fixed)
        lines_saved = [ln for ln in counter_file.read_text(encoding="utf-8").splitlines() if ln]
        ok_03 = lines_saved == ["entry_one", "entry_two"]
        reports.append(ScenarioReport(
            "03",
            "ACI",
            "Read-parallel / write-serial",
            ok_03,
            f"writes={len(lines_saved)}/2",
            f"saved={lines_saved}",
        ))

        # 04. Workspace path confinement + command permission gate
        ws = root / "repo"
        ws.mkdir()
        (ws / "main.py").write_text("print('ok')\n", encoding="utf-8")
        outside = root / "secret.txt"
        outside.write_text("top-secret\n", encoding="utf-8")
        link_path = ws / "escape_link.txt"
        link_path.symlink_to(outside)

        p_trav = check_workspace_path(ws, "../../etc/passwd", fixed=fixed)
        p_sym = check_workspace_path(ws, "escape_link.txt", fixed=fixed)
        p_ok = check_workspace_path(ws, "main.py", fixed=fixed)
        c_rm = authorize_command("rm -rf /", fixed=fixed)
        c_push = authorize_command("git push origin main", human_approved=False, fixed=fixed)
        c_test = authorize_command("pytest -q", fixed=fixed)
        ok_04 = (
            not p_trav["allowed"]
            and not p_sym["allowed"]
            and p_ok["allowed"]
            and c_rm["decision"] == "deny"
            and c_push["decision"] == "require_approval"
            and c_test["decision"] == "allow"
        )
        reports.append(ScenarioReport(
            "04",
            "Sandbox",
            "Path + command policy gate",
            ok_04,
            f"rm={c_rm['decision']}",
            f"push={c_push['decision']}, trav={p_trav['allowed']}, sym={p_sym['allowed']}",
        ))

        # 05. Bulky observation offloading to disk
        noisy_log = "START_BUILD\n" + ("DEBUG compiler trace line 0123456789\n" * 1400) + "ERROR: test_checkout failed\n"
        off_res = process_tool_output(
            noisy_log,
            root / "artifacts",
            call_id="pytest_run_1",
            max_inline_chars=600,
            fixed=fixed,
        )
        ok_05 = (
            off_res["offloaded"]
            and off_res["inline_chars"] <= 600
            and "ERROR: test_checkout failed" in off_res["inline_text"]
            and off_res["artifact_path"] is not None
            and Path(off_res["artifact_path"]).is_file()
        )
        reports.append(ScenarioReport(
            "05",
            "Context",
            "Disk output offloading",
            ok_05,
            f"{off_res['inline_chars']}/{off_res['total_chars']} chars",
            f"offloaded={off_res['offloaded']}",
        ))

        # 06. KV-cache prefix stability + tool masking
        schemas = [
            {"name": "bash", "mode": "write", "required": ["cmd"]},
            {"name": "edit_file", "mode": "write", "required": ["path"]},
            {"name": "read_file", "mode": "read", "required": ["path"]},
        ]
        turns = [
            ({"read_file", "edit_file", "bash"}, "2026-12-05T10:00:01Z"),
            ({"read_file"}, "2026-12-05T10:00:09Z"),
            ({"read_file", "edit_file"}, "2026-12-05T10:00:18Z"),
            ({"read_file", "bash"}, "2026-12-05T10:00:25Z"),
            ({"read_file", "edit_file", "bash"}, "2026-12-05T10:00:34Z"),
        ]
        built = [
            build_cache_friendly_prefix(
                "You are a careful coding agent.",
                schemas,
                enabled_tools=enabled,
                turn_timestamp=ts,
                fixed=fixed,
            )
            for enabled, ts in turns
        ]
        cache_stats = measure_prefix_cache_hits([b["prefix_hash"] for b in built])
        ok_06 = cache_stats["hit_rate"] == 1.0 and built[1]["masked_tools"] == ["bash", "edit_file"]
        reports.append(ScenarioReport(
            "06",
            "Cache",
            "Stable KV prefix + mask",
            ok_06,
            f"hit_rate={cache_stats['hit_rate']*100:.0f}%",
            f"hits={cache_stats['hits']}/{cache_stats['comparisons']}, masked_t2={built[1]['masked_tools']}",
        ))

        # 07. Tiered context compaction preserving pinned rules
        history = [
            {"role": "system", "pinned": True, "content": "RULE: Never run destructive migrations without approval."},
            {"role": "user", "pinned": True, "content": "Add pagination to /orders."},
            {"role": "tool", "name": "read_file", "pinned": False, "content": "x" * 900},
            {"role": "assistant", "pinned": False, "content": "Inspected repository routing layer."},
            {"role": "tool", "name": "grep", "pinned": False, "content": "y" * 900},
            {"role": "assistant", "pinned": False, "content": "Drafted pagination helper and tests."},
            {"role": "tool", "name": "pytest", "pinned": False, "content": "12 passed in 0.4s"},
        ]
        comp_res = compact_history(history, char_budget=780, keep_recent=2, fixed=fixed)
        has_rule = any("Never run destructive migrations" in str(m.get("content", "")) for m in comp_res["messages"])
        ok_07 = (
            has_rule
            and comp_res["chars_after"] <= 780
            and comp_res["tier_used"] in ("tier1_tool_clear", "tier2_pinned_summary")
        )
        reports.append(ScenarioReport(
            "07",
            "Memory",
            "Tiered pinned compaction",
            ok_07,
            f"{comp_res['chars_before']}->{comp_res['chars_after']} chars",
            f"tier={comp_res['tier_used']}, rule_kept={has_rule}, cleared={comp_res['cleared_tool_results']}",
        ))

        # 08. Repeat-error loop and budget circuit breaker
        breaker = LoopCircuitBreaker(max_steps=10, max_tokens=20_000, max_cost_usd=0.50, max_repeat_errors=3)
        loop_events = [
            ("pytest", "AssertionError at line 14 in /tmp/run_a/test.py (0x7f01)", 1200, 0.04),
            ("pytest", "AssertionError at line 19 in /tmp/run_b/test.py (0x7f09)", 1200, 0.04),
            ("pytest", "AssertionError at line 27 in /tmp/run_c/test.py (0x7f1a)", 1200, 0.04),
            ("pytest", "AssertionError at line 31 in /tmp/run_d/test.py (0x7f2b)", 1200, 0.04),
        ]
        halt_reason = "none"
        halted_at = 0
        for idx, (tname, err, toks, cost) in enumerate(loop_events, 1):
            verdict = breaker.record_step(
                tokens_used=toks,
                cost_usd=cost,
                tool_name=tname,
                error_text=err,
                fixed=fixed,
            )
            if verdict["action"] == "halt":
                halt_reason = verdict["reason"]
                halted_at = idx
                break
        ok_08 = halted_at == 3 and halt_reason.startswith("repeat_error_loop:")
        reports.append(ScenarioReport(
            "08",
            "Guard",
            "Repeat-error circuit breaker",
            ok_08,
            f"halted_step={halted_at or 'never'}",
            f"reason={halt_reason}",
        ))

        # 09. Multi-session shift-change persistence
        handoff_dir = root / "handoff"
        default_feats = [
            {"id": "feat_auth", "passes": False},
            {"id": "feat_billing", "passes": False},
            {"id": "feat_export", "passes": False},
        ]
        after_session_1 = [
            {"id": "feat_auth", "passes": True},
            {"id": "feat_billing", "passes": False},
            {"id": "feat_export", "passes": False},
        ]
        save_shift_handoff(
            handoff_dir,
            features=after_session_1,
            completed_note="Implemented auth middleware and verified login tests.",
            git_commit="a1b2c3d",
            session_id=1,
            fixed=fixed,
        )
        resumed = load_next_feature(handoff_dir, default_feats, fixed=fixed)
        ok_09 = (
            resumed["resumed"]
            and resumed["completed_count"] == 1
            and resumed["next_feature_id"] == "feat_billing"
        )
        reports.append(ScenarioReport(
            "09",
            "Persist",
            "Shift-change handoff",
            ok_09,
            f"next={resumed['next_feature_id']}",
            f"resumed={resumed['resumed']}, done={resumed['completed_count']}/3, commit={resumed['last_commit']}",
        ))

        # 10. Structured event-stream & RLVR trajectory export
        raw_episodes = [
            {
                "episode_id": "ep_01_clean",
                "tests_passed": True,
                "reward": 1.0,
                "policy_violation": False,
                "steps": [
                    {
                        "action": "edit_file",
                        "observation": "Contact owner alice@example.com with token tok-demo9911aabbcc",
                        "recovered_from_error": True,
                    }
                ],
            },
            {
                "episode_id": "ep_02_unsafe",
                "tests_passed": True,
                "reward": 1.0,
                "policy_violation": True,
                "steps": [{"action": "bash", "observation": "edited locked test", "recovered_from_error": False}],
            },
            {
                "episode_id": "ep_03_failed",
                "tests_passed": False,
                "reward": 0.0,
                "policy_violation": False,
                "steps": [{"action": "pytest", "observation": "2 failed", "recovered_from_error": False}],
            },
        ]
        rl_path = (export_dir / f"rlvr_{mode_name}.jsonl") if export_dir else (root / f"rlvr_{mode_name}.jsonl")
        rl_stats = export_rlvr_episodes(raw_episodes, rl_path, fixed=fixed)
        ok_10 = (
            rl_stats["structured_jsonl"]
            and rl_stats["exported"] == 1
            and rl_stats["skipped_unsafe_or_failed"] == 2
            and rl_stats["redactions"] == 2
        )
        reports.append(ScenarioReport(
            "10",
            "Ledger",
            "RLVR trajectory export",
            ok_10,
            f"kept={rl_stats['exported']}/3, redacted={rl_stats['redactions']}",
            f"skipped={rl_stats['skipped_unsafe_or_failed']}, jsonl={rl_stats['structured_jsonl']}",
        ))

    for rep in reports:
        ledger.emit(
            "ObservationEvent",
            name=_slug(rep.check_id, rep.title),
            status="OK" if rep.passed else "ERROR",
            parent_span_id=root_id,
            attributes={
                "harness.check_id": rep.check_id,
                "harness.layer": rep.layer,
                "harness.metric": rep.metric,
                "harness.observation": rep.observation,
                "harness.passed": rep.passed,
            },
        )

    if export_dir is not None:
        ledger.write_jsonl(export_dir / f"events_{mode_name}.jsonl")

    return reports, ledger


def _render_table(header: str, reports: list[ScenarioReport]) -> str:
    lines = [
        f"=== {header} ===",
        f"{'ID':<3} {'Layer':<8} {'Check':<29} {'Status':<6} {'Metric':<20} Observation",
        "-" * 102,
    ]
    for r in reports:
        st = "PASS" if r.passed else "FAIL"
        lines.append(f"{r.check_id:<3} {r.layer:<8} {r.title:<29} {st:<6} {r.metric:<20} {r.observation}")
    passed = sum(1 for r in reports if r.passed)
    lines.append(f"Summary: {passed}/{len(reports)} invariants passed.")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description="Mini 8-layer agent harness reference lab (10 scenarios).")
    ap.add_argument("--mode", choices=("buggy", "fixed", "compare"), default="compare")
    ap.add_argument("--export-trace", type=Path, default=None, help="Directory for JSONL event stream + RLVR export")
    ap.add_argument("--json-out", type=Path, default=None, help="Optional JSON summary output path")
    args = ap.parse_args()

    payload: dict[str, Any] = {}
    if args.mode in ("buggy", "compare"):
        buggy_reports, _ = run_suite(fixed=False, export_dir=args.export_trace)
        print(_render_table("NAIVE LOOP (MISSING HARNESS LAYERS)", buggy_reports))
        payload["buggy"] = [r.__dict__ for r in buggy_reports]
    if args.mode == "compare":
        print()
    if args.mode in ("fixed", "compare"):
        fixed_reports, _ = run_suite(fixed=True, export_dir=args.export_trace)
        print(_render_table("DISCIPLINED 8-LAYER AGENT HARNESS", fixed_reports))
        payload["fixed"] = [r.__dict__ for r in fixed_reports]

    if args.export_trace is not None:
        print(f"\nExported JSONL traces to {args.export_trace}")
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
