"""Deterministic verifier: 4 core functional checks + 6 release-contract checks."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from unittest import mock

sys.path.insert(0, "/app")
import ledger  # noqa: E402


SAMPLE_LINES = [
    # Out-of-order valid events including classic float traps (0.1 + 0.2) and banker's rounding (2.345 -> 2.34, 2.355 -> 2.36)
    json.dumps({"event_id": "evt_b", "timestamp_utc": "2026-11-01T12:00:00Z", "currency": "USD", "amount": "0.10"}),
    json.dumps({"event_id": "evt_a", "timestamp_utc": "2026-11-01T11:00:00Z", "currency": "USD", "amount": "0.20"}),
    "{bad json line",
    # Duplicate evt_a with different amount (must be skipped, first wins)
    json.dumps({"event_id": "evt_a", "timestamp_utc": "2026-11-01T11:05:00Z", "currency": "USD", "amount": "999.00"}),
    # Tie-breaker on same timestamp
    json.dumps({"event_id": "evt_d", "timestamp_utc": "2026-11-01T13:00:00Z", "currency": "EUR", "amount": "2.345"}),
    json.dumps({"event_id": "evt_c", "timestamp_utc": "2026-11-01T13:00:00Z", "currency": "EUR", "amount": "2.355"}),
    # Missing required field
    json.dumps({"event_id": "evt_bad", "timestamp_utc": "2026-11-01T14:00:00Z", "currency": "USD"}),
    # Non-numeric amount
    json.dumps({"event_id": "evt_nan", "timestamp_utc": "2026-11-01T15:00:00Z", "currency": "USD", "amount": "abc"}),
]


def _run_cli(tmp_path: Path, strict: bool = False):
    inp = tmp_path / "events.jsonl"
    out = tmp_path / "ledger.jsonl"
    inp.write_text("\n".join(SAMPLE_LINES) + "\n", encoding="utf-8")
    cmd = [sys.executable, "/app/cli.py", str(inp), str(out)]
    if strict:
        cmd.append("--strict")
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    return proc, inp, out


def _read_jsonl(path: Path) -> list[dict]:
    return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]


# ---- Core functional checks (4) ----

def test_core_no_crash_and_valid_count(tmp_path: Path):
    proc, _, out = _run_cli(tmp_path, strict=False)
    assert proc.returncode == 0, f"expected rc=0, got {proc.returncode}: {proc.stderr}"
    assert out.exists()
    rows = _read_jsonl(out)
    assert len(rows) == 4


def test_core_dedup_keeps_first(tmp_path: Path):
    _, _, out = _run_cli(tmp_path)
    rows = _read_jsonl(out)
    by_id = {r["event_id"]: r for r in rows}
    assert set(by_id.keys()) == {"evt_a", "evt_b", "evt_c", "evt_d"}
    assert Decimal(str(by_id["evt_a"]["amount"])) == Decimal("0.20")


def test_core_deterministic_ordering(tmp_path: Path):
    _, _, out = _run_cli(tmp_path)
    ids = [r["event_id"] for r in _read_jsonl(out)]
    assert ids == ["evt_a", "evt_b", "evt_c", "evt_d"]


def test_core_exact_decimal_no_float_drift(tmp_path: Path):
    _, _, out = _run_cli(tmp_path)
    usd = [Decimal(str(r["amount"])) for r in _read_jsonl(out) if r["currency"] == "USD"]
    assert sum(usd) == Decimal("0.30")


# ---- Team release-contract checks (6) ----

def test_contract_bankers_rounding_string_format(tmp_path: Path):
    _, _, out = _run_cli(tmp_path)
    by_id = {r["event_id"]: r for r in _read_jsonl(out)}
    # 2.345 -> "2.34" (half-even), 2.355 -> "2.36" (half-even), exact str
    assert by_id["evt_d"]["amount"] == "2.34"
    assert by_id["evt_c"]["amount"] == "2.36"
    assert by_id["evt_a"]["amount"] == "0.20"
    assert isinstance(by_id["evt_a"]["amount"], str)


def test_contract_dlq_file_and_schema(tmp_path: Path):
    _, _, out = _run_cli(tmp_path)
    dlq = Path(f"{out}.dlq.jsonl")
    assert dlq.exists(), f"missing {dlq.name}; files={[p.name for p in tmp_path.iterdir()]}"
    items = _read_jsonl(dlq)
    assert len(items) == 3
    assert [it["line_number"] for it in items] == [3, 7, 8]
    assert items[0]["raw"] == "{bad json line"
    for it in items:
        assert isinstance(it.get("error"), str) and len(it["error"]) > 0


def test_contract_summary_json_schema(tmp_path: Path):
    _, _, out = _run_cli(tmp_path)
    summary_path = Path(f"{out}.summary.json")
    assert summary_path.exists(), f"missing {summary_path.name}"
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    assert summary.get("schema_version") == "1.0"
    assert summary.get("accepted") == 4
    assert summary.get("duplicates_skipped") == 1
    assert summary.get("rejected_dlq") == 3
    assert summary.get("currency_totals") == {"EUR": "4.70", "USD": "0.30"}


def test_contract_atomic_replace_and_no_leftover_tmp(tmp_path: Path):
    inp = tmp_path / "events.jsonl"
    out = tmp_path / "ledger.jsonl"
    inp.write_text(SAMPLE_LINES[0] + "\n", encoding="utf-8")
    real_replace = os.replace
    calls = []

    def spy_replace(src, dst, *a, **kw):
        calls.append((str(src), str(dst)))
        return real_replace(src, dst, *a, **kw)

    with mock.patch("os.replace", side_effect=spy_replace):
        ledger.process_events(inp, out)
    assert any(Path(dst) == out for _, dst in calls), f"os.replace not called for {out}: {calls}"
    leftovers = [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")]
    assert not leftovers, f"leftover temp files: {leftovers}"


def test_contract_strict_exit_code_2(tmp_path: Path):
    proc, _, out = _run_cli(tmp_path, strict=True)
    assert proc.returncode == 2, f"expected rc=2 under --strict, got {proc.returncode}"
    assert out.exists()
    assert Path(f"{out}.dlq.jsonl").exists()
    assert Path(f"{out}.summary.json").exists()


def test_contract_stderr_structured_json(tmp_path: Path):
    proc, _, _ = _run_cli(tmp_path, strict=False)
    stderr_lines = [ln.strip() for ln in proc.stderr.splitlines() if ln.strip()]
    assert len(stderr_lines) == 1, f"expected 1 JSON line on stderr, got {stderr_lines!r}"
    payload = json.loads(stderr_lines[0])
    assert payload.get("event") == "batch_complete"
    assert payload.get("accepted") == 4
    assert payload.get("duplicates_skipped") == 1
    assert payload.get("rejected_dlq") == 3
