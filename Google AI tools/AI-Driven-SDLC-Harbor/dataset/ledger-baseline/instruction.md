# Harden the Webhook Event Ledger Processor

In `/app`, update `ledger.py` and `cli.py` so the webhook ledger processor is ready for production batches:

1. Deduplicate retried events by `event_id` (keep the first valid occurrence).
2. Avoid floating-point drift on monetary `amount` values across currencies (each event has `event_id`, `timestamp_utc`, `currency`, and `amount`).
3. Output accepted events in deterministic chronological order by timestamp (tie-break by `event_id`).
4. Do not crash on malformed JSON or invalid event records; quarantine rejected lines into a dead-letter file beside the output file.
5. Write the output ledger atomically so readers never see a partially written file or stale temporary file.
6. Emit a companion batch summary JSON file beside the output file with record counts and per-currency totals.
7. Support `--strict` on `cli.py` so batches containing rejected lines return a non-zero exit code after writing outputs, and emit a structured JSON completion log to stderr.

Check the repository contents first, follow any repository conventions if present, and run `pytest` to verify your changes before finishing.
