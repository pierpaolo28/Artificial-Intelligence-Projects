"""Layer 5-6: Observation offloading, KV-cache prefix stability, and tiered compaction (Scenarios 05-07)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any


def process_tool_output(
    raw_output: str,
    artifact_dir: Path,
    *,
    call_id: str,
    max_inline_chars: int = 600,
    head_chars: int = 200,
    tail_chars: int = 200,
    fixed: bool = True,
) -> dict[str, Any]:
    """Offload bulky tool outputs to disk so the active context window stays lean."""
    if not fixed or len(raw_output) <= max_inline_chars:
        return {
            "offloaded": False,
            "inline_text": raw_output,
            "inline_chars": len(raw_output),
            "total_chars": len(raw_output),
            "artifact_path": None,
        }

    artifact_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(raw_output.encode("utf-8")).hexdigest()[:12]
    safe_id = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in call_id)
    out_file = artifact_dir / f"{safe_id}_{digest}.log"
    out_file.write_text(raw_output, encoding="utf-8")

    eff_head = max(0, head_chars)
    eff_tail = max(0, tail_chars)
    marker_budget = 96
    max_preview = max(0, max_inline_chars - marker_budget)
    if eff_head + eff_tail > min(len(raw_output), max_preview):
        half = min(len(raw_output), max_preview) // 2
        eff_head = min(eff_head, half)
        eff_tail = min(eff_tail, half)

    omitted = max(0, len(raw_output) - eff_head - eff_tail)
    head_part = raw_output[:eff_head] if eff_head > 0 else ""
    tail_part = raw_output[-eff_tail:] if eff_tail > 0 else ""
    preview = (
        f"{head_part}\n"
        f"... [{omitted} chars offloaded to {out_file.name}; inspect with read_file] ...\n"
        f"{tail_part}"
    )
    return {
        "offloaded": True,
        "inline_text": preview,
        "inline_chars": len(preview),
        "total_chars": len(raw_output),
        "artifact_path": str(out_file),
    }


def build_cache_friendly_prefix(
    system_prompt: str,
    tool_schemas: list[dict[str, Any]],
    *,
    enabled_tools: set[str],
    turn_timestamp: str,
    fixed: bool = True,
) -> dict[str, Any]:
    """Assemble prompt prefix and tool availability mask across turns.

    Naive mode (`fixed=False`) prepends a dynamic timestamp and deletes disabled tool
    definitions from the schema list, invalidating the KV-cache on every turn.
    Disciplined mode keeps the prefix byte-identical and restricts tools via a mask.
    """
    ordered = sorted(tool_schemas, key=lambda s: s["name"])
    if not fixed:
        active_schemas = [s for s in ordered if s["name"] in enabled_tools]
        prefix = f"[ts={turn_timestamp}]\n{system_prompt}\n" + json.dumps(
            active_schemas, sort_keys=True
        )
        return {
            "prefix_text": prefix,
            "prefix_hash": hashlib.sha256(prefix.encode("utf-8")).hexdigest()[:16],
            "suffix_meta": "",
            "masked_tools": [],
        }

    prefix = f"{system_prompt}\n" + json.dumps(ordered, sort_keys=True)
    masked = sorted(s["name"] for s in ordered if s["name"] not in enabled_tools)
    return {
        "prefix_text": prefix,
        "prefix_hash": hashlib.sha256(prefix.encode("utf-8")).hexdigest()[:16],
        "suffix_meta": f"[turn_time={turn_timestamp}]",
        "masked_tools": masked,
    }


def measure_prefix_cache_hits(prefix_hashes: list[str]) -> dict[str, Any]:
    """Compute KV-cache prefix hit rate across sequential agent turns."""
    if len(prefix_hashes) <= 1:
        return {"comparisons": 0, "hits": 0, "hit_rate": 1.0}
    hits = sum(
        1 for prev, curr in zip(prefix_hashes, prefix_hashes[1:]) if prev == curr
    )
    comparisons = len(prefix_hashes) - 1
    return {
        "comparisons": comparisons,
        "hits": hits,
        "hit_rate": round(hits / comparisons, 4),
    }


def _estimate_chars(messages: list[dict[str, Any]]) -> int:
    return sum(len(json.dumps(m, sort_keys=True)) for m in messages)


def compact_history(
    messages: list[dict[str, Any]],
    *,
    char_budget: int,
    keep_recent: int = 2,
    fixed: bool = True,
) -> dict[str, Any]:
    """Shrink message history to fit char_budget without dropping pinned rules.

    Tier 1 clears stale re-fetchable tool payloads first. Tier 2 summarizes older
    non-pinned turns only if Tier 1 is still over budget. Pinned messages are always
    retained verbatim even if pinned content plus recent turns exceed char_budget.
    """
    if char_budget <= 0:
        raise ValueError("char_budget must be positive")

    initial_chars = _estimate_chars(messages)
    if initial_chars <= char_budget:
        return {
            "messages": [dict(m) for m in messages],
            "tier_used": "none",
            "cleared_tool_results": 0,
            "summarized_turns": 0,
            "chars_before": initial_chars,
            "chars_after": initial_chars,
        }

    if not fixed:
        trimmed = [dict(m) for m in messages[-keep_recent:]] if keep_recent > 0 else []
        return {
            "messages": trimmed,
            "tier_used": "naive_tail_slice",
            "cleared_tool_results": 0,
            "summarized_turns": len(messages) - len(trimmed),
            "chars_before": initial_chars,
            "chars_after": _estimate_chars(trimmed),
        }

    # Tier 1: replace stale tool outputs outside the recent tail with tiny markers.
    working = [dict(m) for m in messages]
    cutoff = max(0, len(working) - keep_recent)
    cleared = 0
    for idx in range(cutoff):
        msg = working[idx]
        if msg.get("role") == "tool" and not msg.get("pinned"):
            if len(str(msg.get("content", ""))) > 80:
                msg["content"] = f"[cleared stale output for {msg.get('name', 'tool')}]"
                cleared += 1

    tier1_chars = _estimate_chars(working)
    if tier1_chars <= char_budget:
        return {
            "messages": working,
            "tier_used": "tier1_tool_clear",
            "cleared_tool_results": cleared,
            "summarized_turns": 0,
            "chars_before": initial_chars,
            "chars_after": tier1_chars,
        }

    # Tier 2: preserve all pinned messages and the recent tail; fold middle turns.
    pinned = [m for m in working if m.get("pinned")]
    non_pinned = [m for m in working if not m.get("pinned")]
    recent = non_pinned[-keep_recent:] if keep_recent > 0 else []
    older = non_pinned[:-keep_recent] if keep_recent > 0 else non_pinned

    summary_items = [
        f"{m.get('role')}:{m.get('name', 'msg')}" for m in older
    ]
    summary_msg = {
        "role": "system",
        "pinned": False,
        "content": (
            f"[compacted {len(older)} earlier turns: "
            + ", ".join(summary_items[:6])
            + ("..." if len(summary_items) > 6 else "")
            + "]"
        ),
    }
    compacted = pinned + ([summary_msg] if older else []) + recent
    return {
        "messages": compacted,
        "tier_used": "tier2_pinned_summary",
        "cleared_tool_results": cleared,
        "summarized_turns": len(older),
        "chars_before": initial_chars,
        "chars_after": _estimate_chars(compacted),
    }
