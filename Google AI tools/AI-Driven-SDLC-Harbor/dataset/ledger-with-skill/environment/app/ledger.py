"""Webhook event ledger processor (starter implementation with known gaps)."""
from __future__ import annotations

import json
from pathlib import Path


def process_events(input_path: str | Path, output_path: str | Path, strict: bool = False) -> dict:
    """Read raw JSONL webhook events and write processed events to output_path."""
    src = Path(input_path)
    dst = Path(output_path)
    rows = []
    total = 0.0
    for line in src.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        total += float(rec["amount"])
        rows.append(rec)
    dst.write_text("\n".join(json.dumps(r) for r in rows) + ("\n" if rows else ""), encoding="utf-8")
    return {"count": len(rows), "total": total}
