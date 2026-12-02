"""Layer 2 silent failures: compaction orphans, cache/thought-signature loss, and retry doom loops."""
from __future__ import annotations

import hashlib
import json
from typing import Any


# --- Bug 1: Orphaned tool_call_id during sliding-window compaction ---

def compact_history(messages: list[dict[str, Any]], keep_last: int, *, fixed: bool = False) -> list[dict[str, Any]]:
    """Trim conversation history while optionally preserving atomic tool_use/tool_result pairs."""
    if len(messages) <= keep_last:
        return list(messages)
    start = len(messages) - keep_last
    if not fixed:
        # Silent bug: raw slice cuts right between an assistant tool_use and its tool_result.
        return list(messages[start:])

    # Fixed: keep system prompt pinned (if present) and move cut point backward until
    # no tool_result at the front of the window is missing its paired assistant tool_use.
    head = [messages[0]] if messages and messages[0].get("role") == "system" else []
    body_start = max(len(head), start)
    while body_start > len(head) and messages[body_start].get("role") == "tool":
        body_start -= 1
    return head + list(messages[body_start:])


def validate_tool_pairing(messages: list[dict[str, Any]]) -> list[str]:
    """Return any orphaned tool_result IDs whose matching tool_use was stripped."""
    seen_calls: set[str] = set()
    orphans: list[str] = []
    for msg in messages:
        if msg.get("role") == "assistant":
            for call in msg.get("tool_calls", []):
                seen_calls.add(call["id"])
        elif msg.get("role") == "tool":
            cid = msg.get("tool_call_id", "")
            if cid not in seen_calls:
                orphans.append(cid)
    return orphans


# --- Bug 2: Stripped thought signatures & KV-cache prefix busting ---

def build_wire_payload(
    system_prompt: str,
    tools: list[dict[str, Any]],
    history: list[dict[str, Any]],
    *,
    now_iso: str,
    shuffle_keys: bool = True,
    fixed: bool = False,
) -> tuple[str, str]:
    """Serialize the outgoing stateless model request and return (prefix_hash, payload_json)."""
    if not fixed:
        # Bug A: second-level timestamp at the top of the system prompt busts the KV cache every turn.
        sys_text = f"[clock={now_iso}] {system_prompt}"
        # Bug B: stripping encrypted thought blocks breaks stateless multi-turn reasoning continuity.
        cleaned_history = []
        for msg in history:
            item = {k: v for k, v in msg.items() if k != "thought_signature"}
            cleaned_history.append(item)
        # Bug C: unstable key order in tool schemas breaks autoregressive token prefix reuse.
        wire_tools = [
            dict(reversed(list(t.items()))) if shuffle_keys else dict(t)
            for t in tools
        ]
        prefix_obj = {"system": sys_text, "tools": wire_tools}
        prefix_json = json.dumps(prefix_obj, sort_keys=False)
        full_json = json.dumps({"system": sys_text, "tools": wire_tools, "messages": cleaned_history}, sort_keys=False)
        return hashlib.sha256(prefix_json.encode()).hexdigest()[:12], full_json

    # Fixed: keep the static prefix immutable (date only if needed), sort JSON keys deterministically,
    # and resend every thought_signature block verbatim across stateless multi-turn calls.
    date_only = now_iso[:10]
    prefix_obj = {"system": f"[date={date_only}] {system_prompt}", "tools": tools}
    prefix_json = json.dumps(prefix_obj, sort_keys=True)
    full_json = json.dumps(
        {"system": prefix_obj["system"], "tools": tools, "messages": history},
        sort_keys=True,
    )
    return hashlib.sha256(prefix_json.encode()).hexdigest()[:12], full_json


# --- Bug 3: Dropping failed tool turns causes silent retry doom loops ---

def run_retry_loop(
    *,
    max_turns: int = 6,
    recoverable: bool = True,
    fixed: bool = False,
) -> dict[str, Any]:
    """Simulate a tool-calling agent debugging a port flag error.

    The deterministic stub mirrors real LLM behavior observed in the Manus engineering post:
    when the failed stderr observation remains in context, the model corrects its argument on
    turn 2; when the framework hides failed turns to "keep context clean", the model repeats
    the identical failing call until max_turns runs out.
    """
    context: list[dict[str, str]] = [
        {"role": "user", "content": "Restart the telemetry collector and verify health."}
    ]
    call_history: list[str] = []
    consecutive_same = 0
    last_sig = ""
    loop_guard_triggered = False

    for turn in range(1, max_turns + 1):
        saw_flag_error = any("--metrics-port" in m["content"] for m in context)
        if recoverable and saw_flag_error:
            cmd = "collector --metrics-port 9108 --check"
        else:
            cmd = "collector --port 9108 --check"

        sig = hashlib.sha1(cmd.encode()).hexdigest()[:10]
        if fixed and sig == last_sig:
            consecutive_same += 1
            if consecutive_same >= 2:
                loop_guard_triggered = True
                return {
                    "status": "halted_loop_guard",
                    "turns": turn,
                    "calls": call_history,
                    "loop_guard_triggered": True,
                }
        else:
            consecutive_same = 0
        last_sig = sig
        call_history.append(cmd)

        if cmd == "collector --metrics-port 9108 --check":
            context.append({"role": "tool", "content": "exit=0 status=healthy port=9108"})
            return {
                "status": "succeeded",
                "turns": turn,
                "calls": call_history,
                "loop_guard_triggered": False,
            }

        err_text = "exit=2 stderr='unknown flag: --port (did you mean --metrics-port?)'"
        if fixed:
            # Keep the wrong turn and raw stderr observation so the model updates its next action.
            context.append({"role": "assistant", "content": f"call:{cmd}"})
            context.append({"role": "tool", "content": err_text})
        else:
            # Silent bug: harness drops failed tool turns to save tokens.
            pass

    return {
        "status": "exhausted_max_turns",
        "turns": max_turns,
        "calls": call_history,
        "loop_guard_triggered": loop_guard_triggered,
    }
