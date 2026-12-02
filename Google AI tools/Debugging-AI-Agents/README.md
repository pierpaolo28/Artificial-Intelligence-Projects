# Debugging AI Agents: Thirteen-Bug Autopsy Lab

Companion offline repository for the post *Debugging AI Agents: Why They Fail and How to Fix Them* (ppiconsulting.dev, December 2026).

Runs completely locally on Python 3.11+ using only the standard library (no third-party packages, paid API keys, or cloud setup required).

## What this repo reproduces

| ID | Layer | Silent Failure Mode | Structural Fix |
| :--- | :--- | :--- | :--- |
| 01 | Loop | Sliding-window compaction leaves an orphaned `tool_result` ID | Expand window cut backward across atomic `tool_use` / `tool_result` pairs and pin system prompt |
| 02 | Loop | Stripped `thought_signature`, ticking timestamp, and unstable JSON keys | Preserve `thought_signature` verbatim, move timestamp out of static prefix, sort JSON keys |
| 03 | Loop | Dropping failed tool turns triggers a retry doom loop | Retain raw error observations in context and add 3-strike call-signature fingerprinting |
| 04 | Tool | Head-only stdout truncation hides `AssertionError`; duplicate `str_replace` fails | Keep head, tail, and exit code with truncation marker; patch via content-hash line anchors |
| 05 | RAG | Global top-K followed by tenant post-filtering starves rare tenants; 512-token tail cut | Pre-filter by tenant before ranking; use overlapping chunks capped below 512 tokens |
| 06 | RAG | Natural-language BM25 breaks `handleWebSocketUpgrade` and `KS-4021`; wrong query prefix | Dual code-aware tokenizer plus query-time index manifest prefix assertion |
| 07 | Multi | Free-text handoff drops `region`/`read_only` constraints and loops `Planner <-> Researcher` | Forward an immutable `HandoffEnvelope` and halt repeated delegation edges early |
| 08 | Eval | Transcript-only critic approves fake `"all tests pass"` report and misses prod write mismatch | Block disallowed tool arguments by policy and verify test SHA-256 plus real exit code |
| 09 | State | Timeout retry with reworded refund reason double-charges 120 USD (240 USD total) | Derive durable idempotency key from `(session_id, action, target_id)` |
| 10 | Mem | Persistent memory stores unverified inference, expires nothing, leaks across tenants | Gate writes to trusted sources, namespace by `tenant_id`, and enforce TTL expiry |
| 11 | Stream | `MAX_TOKENS` thinking exhaustion and truncated streaming JSON degrade silently to `{}` | Reject non-`STOP` `finish_reason`, alert on empty output, enforce strict JSON schema |
| 12 | Data | Knowledge base ingests duplicate, garbled, missing-ACL, and conflicting policy docs | Quarantine untagged/empty/duplicate docs and flag conflicting active versions before indexing |
| 13 | Eval | Release ships after 1 green dev run, ignoring flaky repeats, held-out failures, and biased judge | Require multi-trial consistency, clean held-out pass, and calibrated judge-vs-human agreement |

## Quickstart

```bash
python3 run_autopsy.py --mode compare --export-traces ./trace_out
```

Inspect the exported OpenTelemetry-shaped `gen_ai.*` JSONL spans (`./trace_out/traces_buggy.jsonl`) and the starter spreadsheet for manual open coding (`./trace_out/open_coding_buggy.csv`).

Run the regression tests (works with standard library `unittest` or `pytest -v`):

```bash
python3 -m unittest discover -s tests -v
```

## File layout

- `autopsy/loop_bugs.py`: history compaction, wire-payload serialization, and retry loop detection.
- `autopsy/tool_bugs.py`: head/tail output budgeting and `hashline`-style content-hash line edits.
- `autopsy/retrieval_bugs.py`: tenant pre/post-filtering, chunk token caps, code-aware BM25, and asymmetric prefix validation.
- `autopsy/multi_agent_bugs.py`: immutable `HandoffEnvelope`, delegation cycle guard, tool-policy mismatch check, and post-state verification.
- `autopsy/production_bugs.py`: intent-scoped idempotency keys, persistent memory provenance/TTL/tenant guard, and `finish_reason`/partial-JSON stream validation.
- `autopsy/data_eval_bugs.py`: pre-index knowledge-base quality/conflict auditor and multi-trial release gate with judge-vs-human calibration.
- `autopsy/tracing.py`: minimal OpenTelemetry `gen_ai.*` JSONL span writer and open-coding CSV exporter.
- `corpus/sample_service.py`: realistic incident gateway helper with duplicate `return None` lines and `camelCase` identifiers.
- `run_autopsy.py`: side-by-side buggy vs. fixed CLI runner.
- `tests/test_autopsy.py`: `unittest` verification suite (also compatible with `pytest`).

*Disclaimer: Views and opinions in this post and repository are my own and do not represent Google.*
