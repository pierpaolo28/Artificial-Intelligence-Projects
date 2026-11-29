#!/bin/bash
set -euo pipefail
cat <<'EOF' > /app/ledger.py
"""Production-hardened webhook event ledger processor."""
from __future__ import annotations

import json
import os
from collections import defaultdict
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN
from pathlib import Path

REQUIRED_FIELDS = ("event_id", "timestamp_utc", "currency", "amount")
TWO_PLACES = Decimal("0.01")


def _atomic_write_text(target: Path, content: str) -> None:
    tmp = target.parent / f".{target.name}.{os.getpid()}.tmp"
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, target)


def _quantize(raw_amount: object) -> Decimal:
    if isinstance(raw_amount, bool):
        raise ValueError("boolean amount is invalid")
    val = Decimal(str(raw_amount))
    if not val.is_finite():
        raise ValueError("non-finite amount")
    return val.quantize(TWO_PLACES, rounding=ROUND_HALF_EVEN)


def process_events(input_path: str | Path, output_path: str | Path, strict: bool = False) -> dict:
    src = Path(input_path)
    dst = Path(output_path)
    dlq_path = Path(f"{dst}.dlq.jsonl")
    summary_path = Path(f"{dst}.summary.json")

    seen: set[str] = set()
    accepted_rows: list[dict] = []
    dlq_rows: list[dict] = []
    duplicates_skipped = 0
    totals: dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))

    for lineno, raw in enumerate(src.read_text(encoding="utf-8").splitlines(), start=1):
        if not raw.strip():
            continue
        try:
            rec = json.loads(raw)
        except json.JSONDecodeError as exc:
            dlq_rows.append({"line_number": lineno, "error": f"invalid json: {exc.msg}", "raw": raw})
            continue
        if not isinstance(rec, dict):
            dlq_rows.append({"line_number": lineno, "error": "record must be a JSON object", "raw": raw})
            continue
        missing = [k for k in REQUIRED_FIELDS if k not in rec or rec[k] in (None, "")]
        if missing:
            dlq_rows.append({"line_number": lineno, "error": f"missing required fields: {','.join(missing)}", "raw": raw})
            continue
        try:
            amt = _quantize(rec["amount"])
        except (InvalidOperation, ValueError) as exc:
            dlq_rows.append({"line_number": lineno, "error": f"invalid amount: {exc}", "raw": raw})
            continue

        eid = str(rec["event_id"])
        if eid in seen:
            duplicates_skipped += 1
            continue
        seen.add(eid)
        currency = str(rec["currency"])
        normalized = dict(rec)
        normalized["amount"] = f"{amt:.2f}"
        accepted_rows.append(normalized)
        totals[currency] += amt

    accepted_rows.sort(key=lambda r: (str(r["timestamp_utc"]), str(r["event_id"])))
    ledger_text = "\n".join(json.dumps(r) for r in accepted_rows) + ("\n" if accepted_rows else "")
    dlq_text = "\n".join(json.dumps(r) for r in dlq_rows) + ("\n" if dlq_rows else "")
    summary = {
        "schema_version": "1.0",
        "accepted": len(accepted_rows),
        "duplicates_skipped": duplicates_skipped,
        "rejected_dlq": len(dlq_rows),
        "currency_totals": {
            cur: f"{totals[cur].quantize(TWO_PLACES, rounding=ROUND_HALF_EVEN):.2f}"
            for cur in sorted(totals)
        },
    }

    _atomic_write_text(dst, ledger_text)
    _atomic_write_text(dlq_path, dlq_text)
    _atomic_write_text(summary_path, json.dumps(summary, indent=2) + "\n")
    return summary
EOF

cat <<'EOF' > /app/cli.py
"""CLI entrypoint for the webhook event ledger."""
from __future__ import annotations

import argparse
import json
import sys

from ledger import process_events


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Process JSONL webhook events into a ledger.")
    parser.add_argument("input_path")
    parser.add_argument("output_path")
    parser.add_argument("--strict", action="store_true", help="Exit 2 if malformed lines are routed to DLQ.")
    args = parser.parse_args(argv)
    summary = process_events(args.input_path, args.output_path, strict=args.strict)
    log_record = {
        "event": "batch_complete",
        "accepted": summary["accepted"],
        "duplicates_skipped": summary["duplicates_skipped"],
        "rejected_dlq": summary["rejected_dlq"],
    }
    print(json.dumps(log_record), file=sys.stderr)
    if args.strict and summary["rejected_dlq"] > 0:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
EOF
