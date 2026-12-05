"""Layer 8b: Immutable OpenTelemetry-shaped event stream and RLVR episode export (Scenario 10)."""
from __future__ import annotations

import json
import re
import secrets
from pathlib import Path
from typing import Any

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_TOKEN_RE = re.compile(r"\b(?:sk|pk|tok)-[A-Za-z0-9_-]{8,}\b")


def redact_sensitive(text: str) -> tuple[str, int]:
    """Scrub emails and API-style tokens before writing durable event logs."""
    hits = 0

    def _sub_email(_m: re.Match[str]) -> str:
        nonlocal hits
        hits += 1
        return "<REDACTED_EMAIL>"

    def _sub_token(_m: re.Match[str]) -> str:
        nonlocal hits
        hits += 1
        return "<REDACTED_TOKEN>"

    out = _EMAIL_RE.sub(_sub_email, text)
    out = _TOKEN_RE.sub(_sub_token, out)
    return out, hits


class TrajectoryLedger:
    """Append-only event stream recording typed agent actions, observations, and rewards."""

    def __init__(self, *, run_mode: str, agent_name: str = "mini-harness") -> None:
        self.run_mode = run_mode
        self.agent_name = agent_name
        self.trace_id = secrets.token_hex(16)
        self.root_span_id = secrets.token_hex(8)
        self.events: list[dict[str, Any]] = []
        self.redactions = 0

    def emit(
        self,
        event_type: str,
        *,
        name: str,
        status: str,
        attributes: dict[str, Any],
        parent_span_id: str | None = None,
        redact: bool = True,
    ) -> str:
        """Append a single immutable event span and return its span_id."""
        span_id = self.root_span_id if not self.events else secrets.token_hex(8)
        clean_attrs: dict[str, Any] = {}
        for k, v in attributes.items():
            if redact and isinstance(v, str):
                cleaned, count = redact_sensitive(v)
                self.redactions += count
                clean_attrs[k] = cleaned
            else:
                clean_attrs[k] = v

        record = {
            "trace_id": self.trace_id,
            "span_id": span_id,
            "parent_span_id": parent_span_id,
            "event_type": event_type,
            "name": name,
            "status": status,
            "attributes": {
                "gen_ai.agent.name": self.agent_name,
                "harness.mode": self.run_mode,
                **clean_attrs,
            },
        }
        self.events.append(record)
        return span_id

    def write_jsonl(self, path: Path) -> int:
        """Write every event in this ledger as one compact JSON line (overwrites path)."""
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8") as fh:
            for ev in self.events:
                fh.write(json.dumps(ev, sort_keys=True) + "\n")
        return len(self.events)


def export_rlvr_episodes(
    episodes: list[dict[str, Any]],
    out_path: Path,
    *,
    fixed: bool = True,
) -> dict[str, Any]:
    """Filter episodes to verified, policy-clean, redacted traces suitable for RLVR post-training."""
    if not fixed:
        return {
            "exported": 0,
            "skipped_unsafe_or_failed": 0,
            "redactions": 0,
            "structured_jsonl": False,
        }

    kept: list[dict[str, Any]] = []
    skipped = 0
    total_redactions = 0

    for ep in episodes:
        verified = bool(ep.get("tests_passed")) and float(ep.get("reward", 0.0)) >= 1.0
        safe = not bool(ep.get("policy_violation"))
        if not (verified and safe):
            skipped += 1
            continue
        sanitized_steps = []
        for st in ep.get("steps", []):
            act_txt, act_cnt = redact_sensitive(str(st.get("action", "")))
            obs_txt, obs_cnt = redact_sensitive(str(st.get("observation", "")))
            total_redactions += act_cnt + obs_cnt
            sanitized_steps.append({
                "action": act_txt,
                "observation": obs_txt,
                "recovered_from_error": bool(st.get("recovered_from_error")),
            })
        kept.append({
            "episode_id": ep["episode_id"],
            "harness_id": ep.get("harness_id", "mini-harness-v1"),
            "reward": float(ep["reward"]),
            "steps": sanitized_steps,
        })

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as fh:
        for row in kept:
            fh.write(json.dumps(row, sort_keys=True) + "\n")

    return {
        "exported": len(kept),
        "skipped_unsafe_or_failed": skipped,
        "redactions": total_redactions,
        "structured_jsonl": True,
    }
