"""Starter smoke test."""
import json
from pathlib import Path
from ledger import process_events


def test_smoke_single_event(tmp_path: Path):
    inp = tmp_path / "in.jsonl"
    out = tmp_path / "out.jsonl"
    inp.write_text(json.dumps({
        "event_id": "evt_1",
        "timestamp_utc": "2026-11-01T10:00:00Z",
        "currency": "USD",
        "amount": "10.00",
    }) + "\n")
    process_events(inp, out)
    lines = [json.loads(x) for x in out.read_text().splitlines() if x.strip()]
    assert len(lines) == 1
    assert lines[0]["event_id"] == "evt_1"
