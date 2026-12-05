# Making of a Harness: Reference 8-Layer Mini Agent Harness

Companion offline Python repository for **The Making of a Harness: Inside Modern AI Agents** (`ppiconsulting.dev`, December 2026).

Runs completely offline using Python 3.11+ standard library only (zero third-party packages, zero paid API keys) inside an isolated temporary directory. Implement the `ModelBackend` protocol in `harness/loop_core.py` to swap the deterministic fixture for any live LLM SDK.

## Quickstart

```bash
python3 run_harness.py --mode compare --export-trace ./trace_out
python3 -m unittest discover -s tests -v
```

Expected compare summary: `0/10` invariants passed in naive mode (`--mode buggy`) versus `10/10` invariants passed in disciplined mode (`--mode fixed`).

## The 10 scenarios

| ID | Module | Naive loop (`0/10`) | Disciplined 8-layer harness (`10/10`) |
| :--- | :--- | :--- | :--- |
| 01 | `loop_core.py` | Single-shot call ignores tool requests | Multi-turn ReAct loop with explicit stop state |
| 02 | `tools_aci.py` | Accepts wrong type; `KeyError` on missing arg | Schema validation with model-readable recovery hints |
| 03 | `tools_aci.py` | Concurrent edits overwrite shared file state | Read-only batch parallel; mutating writes serialized |
| 04 | `sandbox_guard.py` | Allows `../../etc/passwd`, symlinks, `rm -rf` | `resolve()` path confinement + deny/approval gate |
| 05 | `context_cache.py` | Inlines ~50 KB raw compiler dump into prompt | Offloads log to disk artifact with head/tail pointer |
| 06 | `context_cache.py` | Prepends volatile timestamp & drops tool schemas | Frozen prefix + tool mask (`100%` KV-cache hit rate) |
| 07 | `context_cache.py` | Tail-slices history and drops pinned safety rule | Tier 1 tool clear + Tier 2 pinned summary |
| 08 | `resilience.py` | Repeats identical failing command indefinitely | Normalized error signature breaker + budget cap |
| 09 | `persistence.py` | Fresh session restarts at feature #1 | `feature_list.json` + `progress.txt` handoff |
| 10 | `trajectory_ledger.py` | No structured replay or RL training export | OpenTelemetry-shaped JSONL + redacted RLVR export |

## Layout

```text
Making-of-a-Harness/
├── harness/
│   ├── __init__.py
│   ├── loop_core.py
│   ├── tools_aci.py
│   ├── sandbox_guard.py
│   ├── context_cache.py
│   ├── resilience.py
│   ├── persistence.py
│   └── trajectory_ledger.py
├── tests/
│   └── test_harness.py
├── run_harness.py
└── README.md
```

*Disclaimer: Views and opinions in this repository and companion post are my own and do not represent Google.*
