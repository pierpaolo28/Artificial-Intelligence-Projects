"""Layer 8a: Multi-session shift-change persistence via durable workspace files (Scenario 09)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def save_shift_handoff(
    state_dir: Path,
    *,
    features: list[dict[str, Any]],
    completed_note: str,
    git_commit: str,
    session_id: int,
    fixed: bool = True,
) -> dict[str, Any]:
    """Write durable feature_list.json and append a shift entry to progress.txt."""
    if not fixed:
        return {"saved": False, "feature_file": None, "progress_file": None}

    state_dir.mkdir(parents=True, exist_ok=True)
    feature_file = state_dir / "feature_list.json"
    progress_file = state_dir / "progress.txt"

    payload = {
        "session_id": session_id,
        "git_commit": git_commit,
        "features": features,
    }
    feature_file.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    entry = f"[session-{session_id}] commit={git_commit} | {completed_note}\n"
    with progress_file.open("a", encoding="utf-8") as fh:
        fh.write(entry)

    return {
        "saved": True,
        "feature_file": str(feature_file),
        "progress_file": str(progress_file),
    }


def load_next_feature(
    state_dir: Path,
    default_features: list[dict[str, Any]],
    *,
    fixed: bool = True,
) -> dict[str, Any]:
    """Select the next unfinished feature when a fresh context window starts.

    Naive mode (`fixed=False`) ignores disk artifacts and restarts from feature #1,
    redoing work already committed in the prior session.
    """
    feature_file = state_dir / "feature_list.json"
    progress_file = state_dir / "progress.txt"

    if not fixed or not feature_file.is_file():
        first = default_features[0]["id"] if default_features else None
        return {
            "resumed": False,
            "completed_count": 0,
            "next_feature_id": first,
            "last_commit": None,
            "progress_lines": 0,
        }

    data = json.loads(feature_file.read_text(encoding="utf-8"))
    features = data.get("features", [])
    completed = [f["id"] for f in features if f.get("passes")]
    pending = [f["id"] for f in features if not f.get("passes")]
    lines = (
        len(progress_file.read_text(encoding="utf-8").splitlines())
        if progress_file.is_file()
        else 0
    )
    return {
        "resumed": True,
        "completed_count": len(completed),
        "next_feature_id": pending[0] if pending else None,
        "last_commit": data.get("git_commit"),
        "progress_lines": lines,
    }
