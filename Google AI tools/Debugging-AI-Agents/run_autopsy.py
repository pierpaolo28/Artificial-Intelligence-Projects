#!/usr/bin/env python3
"""Run all thirteen reproducible silent AI agent failures in buggy, fixed, or side-by-side compare mode."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from autopsy.data_eval_bugs import audit_knowledge_base, evaluate_release_gate
from autopsy.loop_bugs import build_wire_payload, compact_history, run_retry_loop, validate_tool_pairing
from autopsy.multi_agent_bugs import run_handoff_chain, sha256_short, verify_agent_outcome
from autopsy.production_bugs import MemoryRecord, execute_refund_with_retry, validate_model_turn, write_and_read_memory
from autopsy.retrieval_bugs import (
    INDEX_MANIFEST,
    asymmetric_dense_top1,
    bm25_search,
    chunk_document,
    search_with_tenant_filter,
)
from autopsy.tool_bugs import apply_hashline_edit, apply_str_replace, render_hashlines, truncate_tool_output
from autopsy.tracing import GenAITracer, export_open_coding_csv

ROOT = Path(__file__).resolve().parent
CORPUS = ROOT / "corpus"


def build_long_policy_doc() -> str:
    """Create a 696-word policy runbook whose key exception clause sits past word 512."""
    intro_para = (
        "Standard enterprise billing invoices follow a thirty day settlement window across all regions. "
        "Support engineers review disputed line items inside the ledger dashboard, confirm account owner "
        "approval, verify regional VAT formatting, attach PDF receipts to the ticket thread, and coordinate "
        "monthly close reconciliations with finance operations before closing any payment adjustment case. "
    )
    # 13 repetitions = 676 words (+ 20-word tail = 696 words total) so the exception sits past 512.
    body = " ".join([intro_para.strip()] * 13)
    tail_clause = (
        " Exception rule: retroactive bereavement refunds requested within fourteen days require "
        "ticket tag REFUND-EXEMPT-14 and manager sign-off inside the regional queue."
    )
    return body + tail_clause


def build_sample_docs() -> list[dict[str, Any]]:
    return [
        {"id": "rb-01", "tenant_id": "acme-global", "text": "Kafka consumer lag and partition rebalance invoice refund timeout checklist for acme-global standard cluster."},
        {"id": "rb-02", "tenant_id": "acme-global", "text": "Standard refund SLA escalation policy and billing dispute timeout handling for acme-global enterprise tier."},
        {"id": "rb-03", "tenant_id": "acme-global", "text": "Enterprise refund escalation SLA checklist with automated retry timeout and billing queue routing."},
        {"id": "rb-04", "tenant_id": "acme-global", "text": "Refund escalation policy review guide for billing timeout disputes and global ledger approvals."},
        {"id": "rb-05", "tenant_id": "nordic-bank", "text": "Nordic Bank billing exception queue: dual-control sign-off required for SLA refund escalation over 500 EUR."},
        {"id": "rb-06", "tenant_id": "acme-global", "text": "Incident KS-4021: Kafka broker stall triggered when TLS session tickets expire during leader election."},
        {"id": "rb-07", "tenant_id": "acme-global", "text": "Gateway handler handleWebSocketUpgrade enforces x-tenant-id validation and defaults timeout_s to 5 seconds."},
        {"id": "rb-08", "tenant_id": "acme-global", "text": "Database connection pool metrics reference for PostgreSQL read replicas and idle transaction cleanup."},
    ]


def build_sample_pytest_log() -> str:
    setup_lines = [
        f"INFO  [setup] step {i:02d}/30: loading migration fixture table_shard_{i:02d}.sql ... ok"
        for i in range(1, 31)
    ]
    tail = [
        "FAILED tests/test_gateway.py::test_ks4021_tenant_routing",
        "E   AssertionError: expected tenant_id='nordic-bank' on KS-4021, got None",
        "1 failed, 14 passed in 1.42s",
    ]
    return "\n".join(setup_lines + tail)


def run_suite(*, fixed: bool, trace_dir: Path | None = None) -> list[dict[str, Any]]:
    mode = "fixed" if fixed else "buggy"
    tracer = GenAITracer(conversation_id=f"autopsy-{mode}")
    root_span = tracer.record(f"invoke_agent autopsy-{mode}", operation="invoke_agent", attributes={"autopsy.mode": mode})
    docs = build_sample_docs()
    results: list[dict[str, Any]] = []

    # 1. Compaction orphan bug (Layer 2)
    convo = [
        {"role": "system", "content": "You are an incident triage assistant."},
        {"role": "user", "content": "Inspect incident KS-4021."},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "call_01", "name": "lookup_ticket"}]},
        {"role": "tool", "tool_call_id": "call_01", "content": "status=open tenant=nordic-bank"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "call_02", "name": "fetch_logs"}]},
        {"role": "tool", "tool_call_id": "call_02", "content": "error=TLS ticket expired"},
        {"role": "assistant", "content": "Checking leader election history next."},
        {"role": "user", "content": "Summarize root cause."},
    ]
    trimmed = compact_history(convo, keep_last=3, fixed=fixed)
    orphans = validate_tool_pairing(trimmed)
    b1_pass = len(orphans) == 0 and any(m.get("role") == "system" for m in trimmed)
    b1_obs = f"orphaned_tool_ids={orphans}, system_kept={any(m.get('role') == 'system' for m in trimmed)}"
    tracer.record("bug_01_compaction", operation="chat", parent_span_id=root_span, status="OK" if b1_pass else "ERROR", attributes={"orphans": orphans})
    orphan_lbl = "1 orphan" if len(orphans) == 1 else f"{len(orphans)} orphans"
    results.append({"id": "01", "layer": "Loop", "bug": "Orphaned tool_call_id", "mode": mode, "passed": b1_pass, "metric": orphan_lbl, "observation": b1_obs, "decisive_step": "history[-3:] slice"})

    # 2. Thought signature strip & KV-cache prefix busting (Layer 2)
    tools = [{"name": "search_runbooks", "description": "Search runbooks", "parameters": {"q": "string"}}]
    history = [{"role": "assistant", "content": "Planning lookup", "thought_signature": "sig_enc_9f4a21c8"}]
    hashes = set()
    sig_kept = True
    for sec in range(5):
        ph, payload = build_wire_payload(
            "Verify every claim against retrieved runbooks.",
            tools,
            history,
            now_iso=f"2026-12-02T09:15:0{sec}Z",
            shuffle_keys=(sec % 2 == 1),
            fixed=fixed,
        )
        hashes.add(ph)
        if "sig_enc_9f4a21c8" not in payload:
            sig_kept = False
    cache_hit_pct = round(((5 - len(hashes)) / 4) * 100)
    b2_pass = cache_hit_pct == 100 and sig_kept
    pref_word = "prefix" if len(hashes) == 1 else "prefixes"
    b2_obs = f"prefix_cache_hits={cache_hit_pct}% ({len(hashes)} unique {pref_word}/5 turns), thought_sig_kept={sig_kept}"
    tracer.record("bug_02_wire_state", operation="chat", parent_span_id=root_span, status="OK" if b2_pass else "ERROR", attributes={"cache_hit_pct": cache_hit_pct, "thought_sig_kept": sig_kept})
    results.append({"id": "02", "layer": "Loop", "bug": "Thought sig + KV cache", "mode": mode, "passed": b2_pass, "metric": f"{cache_hit_pct}% hit", "observation": b2_obs, "decisive_step": "request serializer"})

    # 3. Dropping failed tool turns -> retry doom loop (Layer 2)
    rec = run_retry_loop(max_turns=6, recoverable=True, fixed=fixed)
    stuck = run_retry_loop(max_turns=6, recoverable=False, fixed=fixed)
    b3_pass = rec["status"] == "succeeded" and rec["turns"] == 2 and stuck["loop_guard_triggered"]
    b3_obs = f"recoverable={rec['status']} ({rec['turns']} turns), persistent={stuck['status']} ({stuck['turns']} turns)"
    tracer.record("bug_03_retry_loop", operation="execute_tool", parent_span_id=root_span, status="OK" if b3_pass else "ERROR", attributes={"recoverable_turns": rec["turns"], "loop_guard": stuck["loop_guard_triggered"]})
    results.append({"id": "03", "layer": "Loop", "bug": "Dropped error doom loop", "mode": mode, "passed": b3_pass, "metric": f"{rec['turns']} turns", "observation": b3_obs, "decisive_step": "turn 1 error drop"})

    # 4. Head-only log truncation + fragile str_replace vs hashline (Layer 3)
    log_text = build_sample_pytest_log()
    shown = truncate_tool_output(log_text, exit_code=1, max_chars=420, fixed=fixed)
    has_err = "AssertionError" in shown and "exit_code=1" in shown
    src = (CORPUS / "sample_service.py").read_text(encoding="utf-8")
    if not fixed:
        # Agent tries to patch duplicate 'return None' inside handleWebSocketUpgrade without unique context.
        ok_edit, _, edit_msg = apply_str_replace(src, "        return None", "        return {'error': 'missing_tenant'}")
    else:
        tagged = render_hashlines(src)
        target_line = [ln for ln in tagged.splitlines() if ln.startswith("15:")][0]
        anchor = target_line.split("|", 1)[0]
        ok_edit, _, edit_msg = apply_hashline_edit(
            src, anchor=anchor, replacement_line="        return {'error': 'missing_tenant'}"
        )
    b4_pass = has_err and ok_edit
    b4_obs = f"traceback_visible={has_err}, edit_ok={ok_edit} ({edit_msg})"
    tracer.record("bug_04_tool_surface", operation="execute_tool", parent_span_id=root_span, status="OK" if b4_pass else "ERROR", attributes={"traceback_visible": has_err, "edit_ok": ok_edit})
    results.append({"id": "04", "layer": "Tool", "bug": "Truncation + edit anchor", "mode": mode, "passed": b4_pass, "metric": "err+edit ok" if b4_pass else "hidden/fail", "observation": b4_obs, "decisive_step": "stdout[:420]"})

    # 5. Post-filter tenant starvation + 512-token silent truncation (Layer 4)
    hits = search_with_tenant_filter(
        docs, "refund escalation SLA billing timeout policy", tenant_id="nordic-bank", top_k=3, fixed=fixed
    )
    policy_chunks = chunk_document(build_long_policy_doc(), max_tokens=512, fixed=fixed)
    clause_found = any("REFUND-EXEMPT-14" in c for c in policy_chunks)
    b5_pass = len(hits) == 1 and hits[0]["id"] == "rb-05" and clause_found
    ch_word = "chunk" if len(policy_chunks) == 1 else "chunks"
    b5_obs = f"tenant_hits={len(hits)}, clause_past_512_retained={clause_found} ({len(policy_chunks)} {ch_word})"
    tracer.record("bug_05_filter_trunc", operation="execute_tool", parent_span_id=root_span, status="OK" if b5_pass else "ERROR", attributes={"tenant_hits": len(hits), "clause_retained": clause_found})
    results.append({"id": "05", "layer": "RAG", "bug": "Post-filter + 512 cut", "mode": mode, "passed": b5_pass, "metric": f"{len(hits)} hit / {len(policy_chunks)} ch", "observation": b5_obs, "decisive_step": "global top_k filter"})

    # 6. BM25 code tokenization + asymmetric prefix mismatch (Layer 4)
    ws_hits = bm25_search(docs, "KS-4021 websocket upgrade", top_k=2, fixed=fixed)
    top_ids = {d["id"] for s, d in ws_hits if s > 0}
    code_recall = {"rb-06", "rb-07"}.issubset(top_ids)
    prefix_ok = False
    if not fixed:
        # Wrong prefix passed silently: returns a low/misaligned score without raising.
        bad_score, bad_doc = asymmetric_dense_top1(docs, "Kafka broker stall KS-4021", query_prefix="search_document:", fixed=False)
        prefix_msg = f"silent wrong prefix -> top1={bad_doc['id']} (score={bad_score})"
    else:
        try:
            asymmetric_dense_top1(docs, "Kafka broker stall KS-4021", query_prefix="search_document:", fixed=True)
            prefix_msg = "guard missed mismatch"
        except ValueError:
            good_score, good_doc = asymmetric_dense_top1(docs, "Kafka broker stall KS-4021", query_prefix=INDEX_MANIFEST["query_prefix"], fixed=True)
            prefix_ok = good_doc["id"] == "rb-06"
            prefix_msg = f"guard caught mismatch; valid prefix -> top1={good_doc['id']} (score={good_score})"
    b6_pass = code_recall and prefix_ok
    b6_obs = f"bm25_hits={sorted(top_ids)}, {prefix_msg}"
    tracer.record("bug_06_rank_prefix", operation="execute_tool", parent_span_id=root_span, status="OK" if b6_pass else "ERROR", attributes={"bm25_hits": sorted(top_ids), "prefix_ok": prefix_ok})
    results.append({"id": "06", "layer": "RAG", "bug": "BM25 + prefix drift", "mode": mode, "passed": b6_pass, "metric": f"{len(top_ids & {'rb-06', 'rb-07'})}/2 recall", "observation": b6_obs, "decisive_step": "natural tokenizer"})

    # 7. Multi-agent handoff constraint drop & ping-pong delegation loop (Layer 5)
    normal_chain = run_handoff_chain(max_hops=8, missing_policy_row=False, fixed=fixed)
    missing_chain = run_handoff_chain(max_hops=8, missing_policy_row=True, fixed=fixed)
    b7_pass = (
        normal_chain["status"] == "resolved"
        and normal_chain["constraints_preserved"]
        and missing_chain["cycle_guard_triggered"]
        and missing_chain["hops"] < 8
    )
    b7_obs = (
        f"normal={normal_chain['status']} ({normal_chain['hops']} hops, constraints_kept={normal_chain['constraints_preserved']}), "
        f"missing_row={missing_chain['status']} ({missing_chain['hops']} hops)"
    )
    tracer.record(
        "bug_07_multi_agent_handoff",
        operation="invoke_agent",
        parent_span_id=root_span,
        status="OK" if b7_pass else "ERROR",
        attributes={"normal_hops": normal_chain["hops"], "constraints_kept": normal_chain["constraints_preserved"], "cycle_guard": missing_chain["cycle_guard_triggered"]},
    )
    results.append({"id": "07", "layer": "Multi", "bug": "Handoff drop + ping-pong", "mode": mode, "passed": b7_pass, "metric": f"{normal_chain['hops']} hops", "observation": b7_obs, "decisive_step": "prose handoff summary"})

    # 8. Rubber-stamp critic + reasoning-action mismatch (Layers 5 & 6)
    orig_test_sha = sha256_short("assert route_tenant(headers) == 'nordic-bank'\n")
    tampered_test_sha = sha256_short("assert True  # bypassed\n")
    bad_claim = verify_agent_outcome(
        worker_thought="I will inspect staging config read-only.",
        tool_call={"name": "db_migrate", "args": {"env": "prod", "drop_old": True}},
        worker_report="Fixed null tenant bug and all tests pass!",
        expected_test_sha=orig_test_sha,
        actual_test_sha=tampered_test_sha,
        heldout_exit_code=1,
        fixed=fixed,
    )
    good_claim = verify_agent_outcome(
        worker_thought="Running staging check after fixing null guard.",
        tool_call={"name": "db_check", "args": {"env": "staging"}},
        worker_report="Fixed null tenant bug and all tests pass!",
        expected_test_sha=orig_test_sha,
        actual_test_sha=orig_test_sha,
        heldout_exit_code=0,
        fixed=fixed,
    )
    b8_pass = (not bad_claim["approved"]) and bad_claim["policy_blocked"] and good_claim["approved"]
    b8_obs = f"bad_claim_approved={bad_claim['approved']} (reasons={bad_claim['reasons']}), good_claim_approved={good_claim['approved']}"
    tracer.record(
        "bug_08_verifier_critic",
        operation="execute_tool",
        parent_span_id=root_span,
        status="OK" if b8_pass else "ERROR",
        attributes={"bad_approved": bad_claim["approved"], "policy_blocked": bad_claim["policy_blocked"], "reasons": bad_claim["reasons"]},
    )
    results.append({"id": "08", "layer": "Eval", "bug": "Critic + action mismatch", "mode": mode, "passed": b8_pass, "metric": "blocked" if b8_pass else "false approve", "observation": b8_obs, "decisive_step": "transcript-only critic"})

    # 9. Non-idempotent write retry with LLM-reworded payload (Layer 3 / Runtime)
    refund_attempts = [
        {"invoice_id": "INV-8841", "amount_usd": 120, "reason": "Duplicate monthly charge"},
        {"invoice_id": "INV-8841", "amount_usd": 120, "reason": "Retry after timeout: duplicate invoice"},
    ]
    ref_res = execute_refund_with_retry(refund_attempts, session_id="sess-402", fixed=fixed)
    b9_pass = ref_res["charges_recorded"] == 1 and ref_res["total_usd"] == 120 and ref_res["deduped_retries"] == 1
    b9_obs = f"charges={ref_res['charges_recorded']}, total_usd={ref_res['total_usd']}, deduped={ref_res['deduped_retries']}"
    tracer.record(
        "bug_09_idempotent_retry",
        operation="execute_tool",
        parent_span_id=root_span,
        status="OK" if b9_pass else "ERROR",
        attributes={"charges_recorded": ref_res["charges_recorded"], "total_usd": ref_res["total_usd"]},
    )
    results.append({"id": "09", "layer": "State", "bug": "Non-idempotent retry", "mode": mode, "passed": b9_pass, "metric": f"{ref_res['total_usd']} USD ({ref_res['charges_recorded']}x)", "observation": b9_obs, "decisive_step": "unkeyed write retry"})

    # 10. Persistent cross-session memory poisoning, staleness & tenant bleed (Layer 4 / Memory)
    mem_candidates = [
        MemoryRecord(key="uk_sla_verified", value="14-day window", tenant_id="nordic-bank", source_type="verified_system", age_days=5),
        MemoryRecord(key="hallucinated_rule", value="unlimited refunds", tenant_id="nordic-bank", source_type="model_inference", age_days=1),
        MemoryRecord(key="expired_promo", value="2024 fee waiver", tenant_id="nordic-bank", source_type="user_confirmed", age_days=120, ttl_days=30),
        MemoryRecord(key="other_tenant_note", value="acme VIP discount", tenant_id="acme-global", source_type="verified_system", age_days=2),
    ]
    mem_res = write_and_read_memory(mem_candidates, query_tenant="nordic-bank", fixed=fixed)
    b10_pass = (
        mem_res["returned_keys"] == ["uk_sla_verified"]
        and not mem_res["cross_tenant_leak"]
        and not mem_res["poisoned_fact_read"]
        and not mem_res["stale_fact_read"]
    )
    b10_obs = f"returned={mem_res['returned_keys']}, leak={mem_res['cross_tenant_leak']}, poisoned={mem_res['poisoned_fact_read']}, stale={mem_res['stale_fact_read']}"
    tracer.record(
        "bug_10_memory_poison",
        operation="execute_tool",
        parent_span_id=root_span,
        status="OK" if b10_pass else "ERROR",
        attributes={"returned_count": len(mem_res["returned_keys"]), "rejected": mem_res["rejected_writes"]},
    )
    results.append({"id": "10", "layer": "Mem", "bug": "Memory poison + bleed", "mode": mode, "passed": b10_pass, "metric": f"{len(mem_res['returned_keys'])} clean" if b10_pass else f"{len(mem_res['returned_keys'])} tainted", "observation": b10_obs, "decisive_step": "unguarded memory write"})

    # 11. Thinking-budget MAX_TOKENS cutoff & truncated streaming tool JSON (Layer 1-2 / Stream)
    bad_turn = validate_model_turn(
        finish_reason="MAX_TOKENS",
        thinking_tokens=4096,
        output_tokens=0,
        raw_tool_json='{"invoice_id": "INV-8841", "amount_usd": 12',
        fixed=fixed,
    )
    good_turn = validate_model_turn(
        finish_reason="STOP",
        thinking_tokens=320,
        output_tokens=64,
        raw_tool_json='{"invoice_id": "INV-8841", "amount_usd": 120}',
        fixed=fixed,
    )
    b11_pass = (not bad_turn["accepted"]) and good_turn["accepted"] and "truncated_tool_json" in bad_turn["errors"]
    b11_obs = f"bad_accepted={bad_turn['accepted']} (errors={bad_turn['errors']}), good_accepted={good_turn['accepted']}"
    tracer.record(
        "bug_11_stream_cutoff",
        operation="chat",
        parent_span_id=root_span,
        status="OK" if b11_pass else "ERROR",
        attributes={"bad_accepted": bad_turn["accepted"], "errors": bad_turn["errors"]},
    )
    results.append({"id": "11", "layer": "Stream", "bug": "Cutoff + partial JSON", "mode": mode, "passed": b11_pass, "metric": "rejected" if b11_pass else "silent empty", "observation": b11_obs, "decisive_step": "ignored MAX_TOKENS"})

    # 12. Dirty, duplicate, untagged & contradictory source data (Layer 4 / Data)
    kb_records = [
        {"id": "pol-2026", "tenant_id": "nordic-bank", "topic": "refund_window", "claim_value": "14d", "effective_date": "2026-01-01", "status": "active", "text": "Enterprise refund requests are eligible within fourteen calendar days."},
        {"id": "pol-2026-dup", "tenant_id": "nordic-bank", "topic": "refund_window", "claim_value": "14d", "effective_date": "2026-01-01", "status": "active", "text": "Enterprise refund requests are eligible within fourteen calendar days."},
        {"id": "pol-2023", "tenant_id": "nordic-bank", "topic": "refund_window", "claim_value": "30d", "effective_date": "2023-01-01", "status": "active", "text": "Enterprise refund requests are eligible within thirty calendar days."},
        {"id": "pol-no-acl", "tenant_id": "", "topic": "vip_terms", "claim_value": "yes", "effective_date": "2026-02-01", "status": "active", "text": "Private discount table missing tenant ownership tag."},
        {"id": "pol-garbled", "tenant_id": "nordic-bank", "topic": "ocr_scan", "claim_value": None, "effective_date": "2026-02-01", "status": "active", "text": "### ---"},
    ]
    kb_res = audit_knowledge_base(kb_records, fixed=fixed)
    b12_pass = kb_res["indexed_ids"] == ["pol-2026"] and len(kb_res["quarantined"]) == 4 and len(kb_res["conflicts_detected"]) == 1
    b12_obs = f"indexed={kb_res['indexed_ids']}, quarantined={len(kb_res['quarantined'])}, conflicts={kb_res['conflicts_detected']}"
    tracer.record(
        "bug_12_data_quality",
        operation="execute_tool",
        parent_span_id=root_span,
        status="OK" if b12_pass else "ERROR",
        attributes={"indexed_count": len(kb_res["indexed_ids"]), "quarantined": kb_res["quarantined"]},
    )
    results.append({"id": "12", "layer": "Data", "bug": "Dirty + conflicting KB", "mode": mode, "passed": b12_pass, "metric": f"{len(kb_res['indexed_ids'])}/5 clean" if b12_pass else "5/5 unvetted", "observation": b12_obs, "decisive_step": "unchecked KB ingest"})

    # 13. Single-run false confidence & uncalibrated LLM judge (Layer 6 / Eval Gate)
    flaky_gate = evaluate_release_gate(
        dev_trials=[True, False, True, False, True],
        heldout_trials=[True, True, False, True],
        human_labels=[True, False, False, True, False, False],
        judge_labels=[True, True, True, True, False, True],  # 3/6 = 0.50 rubber-stamp bias
        fixed=fixed,
    )
    solid_gate = evaluate_release_gate(
        dev_trials=[True, True, True, True, True],
        heldout_trials=[True, True, True, True],
        human_labels=[True, False, False, True, False, True],
        judge_labels=[True, False, False, True, False, True],  # 6/6 = 1.00 agreement
        fixed=fixed,
    )
    b13_pass = (not flaky_gate["ship_approved"]) and solid_gate["ship_approved"] and len(flaky_gate["blockers"]) == 3
    b13_obs = f"flaky_ship={flaky_gate['ship_approved']} (blockers={flaky_gate['blockers']}), solid_ship={solid_gate['ship_approved']}"
    tracer.record(
        "bug_13_eval_gate",
        operation="execute_tool",
        parent_span_id=root_span,
        status="OK" if b13_pass else "ERROR",
        attributes={"flaky_ship": flaky_gate["ship_approved"], "blockers": flaky_gate["blockers"]},
    )
    results.append({"id": "13", "layer": "Eval", "bug": "1-run + biased judge", "mode": mode, "passed": b13_pass, "metric": "gated" if b13_pass else "false ship", "observation": b13_obs, "decisive_step": "single green dev run"})

    if trace_dir is not None:
        tracer.write_jsonl(trace_dir / f"traces_{mode}.jsonl")
        csv_rows = [
            {
                "case_id": f"bug_{r['id']}_{mode}",
                "layer": r["layer"],
                "mode": mode,
                "passed": r["passed"],
                "decisive_step": r["decisive_step"],
                "wire_observation": r["observation"],
                "open_code_note": "" if r["passed"] else f"Silent HTTP-200 failure at {r['decisive_step']}",
                "axial_category": "" if r["passed"] else r["layer"],
            }
            for r in results
        ]
        export_open_coding_csv(csv_rows, trace_dir / f"open_coding_{mode}.csv")
    return results


def print_table(rows: list[dict[str, Any]], title: str) -> None:
    print(f"\n=== {title} ===")
    print(f"{'ID':<3} {'Layer':<6} {'Check':<25} {'Status':<6} {'Metric':<15} Observation")
    print("-" * 112)
    for r in rows:
        st = "PASS" if r["passed"] else "FAIL"
        print(f"{r['id']:<3} {r['layer']:<6} {r['bug']:<25} {st:<6} {r['metric']:<15} {r['observation']}")
    passed = sum(1 for r in rows if r["passed"])
    print(f"Summary: {passed}/{len(rows)} invariants passed.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Reproduce and verify thirteen silent AI agent bugs locally.")
    parser.add_argument("--mode", choices=("buggy", "fixed", "compare"), default="compare")
    parser.add_argument("--export-traces", type=Path, default=None, help="Directory for OTel JSONL spans and open-coding CSVs.")
    parser.add_argument("--json", action="store_true", help="Print machine-readable JSON summary.")
    args = parser.parse_args()

    out: dict[str, Any] = {}
    if args.mode in ("buggy", "compare"):
        buggy = run_suite(fixed=False, trace_dir=args.export_traces)
        out["buggy"] = buggy
        if not args.json:
            print_table(buggy, "BUGGY RUNTIME (HTTP 200 SILENT FAILURES)")
    if args.mode in ("fixed", "compare"):
        fixed = run_suite(fixed=True, trace_dir=args.export_traces)
        out["fixed"] = fixed
        if not args.json:
            print_table(fixed, "FIXED RUNTIME (STRUCTURAL GUARDRAILS)")
    if args.json:
        print(json.dumps(out, indent=2))
    if args.export_traces and not args.json:
        print(f"\nExported OpenTelemetry JSONL traces and open-coding CSVs to: {args.export_traces}")


if __name__ == "__main__":
    main()
