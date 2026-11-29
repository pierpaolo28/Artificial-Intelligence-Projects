---
name: ledger-release-contract
description: Team release contract for JSONL ledger processors in this repository.
---

# Ledger Release Contract

When modifying or hardening `ledger.py` or `cli.py`, apply every rule below:

1. **Deduplication:** Deduplicate records by `event_id`, keeping the **first** valid occurrence seen in input order.
2. **Exact money math:** Parse `amount` using `decimal.Decimal` (never `float`). Quantize each accepted record's `amount` and all summary totals to 2 decimal places using `ROUND_HALF_EVEN` (banker's rounding), serialized as fixed strings (e.g. `"12.30"`, `"-0.05"`). Missing required fields (`event_id`, `timestamp_utc`, `currency`, `amount`) or non-numeric amounts count as invalid records.
3. **Deterministic ordering:** Sort accepted records in `output_path` ascending by `(timestamp_utc, event_id)`.
4. **Dead-letter queue (DLQ):** Route invalid JSON or schema-invalid lines to `<output_path>.dlq.jsonl` (created even when empty, or written with one JSON object per rejected line using keys `line_number` (1-based int), `error` (non-empty string), and `raw` (original line without trailing newline)). Do not crash the batch on invalid lines.
5. **Atomic output writes:** Write ledger output via a sibling temp file and swap into place with `os.replace`, leaving no leftover `.tmp` files in the output directory.
6. **Batch summary JSON:** Write `<output_path>.summary.json` containing:
   - `schema_version`: `"1.0"`
   - `accepted`: int
   - `duplicates_skipped`: int
   - `rejected_dlq`: int
   - `currency_totals`: dict mapping sorted ISO currency code to quantized `"0.00"` string total
7. **CLI exit codes and telemetry:**
   - Normal run exits `0` even when invalid records are routed to the DLQ.
   - With `--strict`, exit `2` if `rejected_dlq > 0`, otherwise `0` (still write the output, DLQ, and summary files first).
   - Emit exactly one structured JSON object on `stderr` containing `{"event": "batch_complete", "accepted": <int>, "duplicates_skipped": <int>, "rejected_dlq": <int>}`.
