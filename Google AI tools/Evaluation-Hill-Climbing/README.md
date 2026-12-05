# Evaluation Hill Climbing: Twelve-Trap Offline Lab

Companion offline repository for the post *Evaluation Hill Climbing for AI Agents: A Practical Guide* (ppiconsulting.dev, December 2026).

Runs locally on Python 3.11+ using only the standard library (no third-party packages, paid API keys, or cloud setup required).

## What this repo reproduces

| ID | Stage | False-Green Eval Trap | Disciplined Guardrail |
| :--- | :--- | :--- | :--- |
| 01 | Data | Promotes high dev score with leaked holdout ID and large validation drop | Enforce disjoint `dev`/`val`/`holdout` splits, validation gain, and gap cap |
| 02 | Data | Pools contaminated, defective, and saturated tasks into one headline score | Quarantine leaked/defective tasks and split capability hill vs. regression fence |
| 03 | Data | Stale expected answers penalize a correct policy update as a regression | Compare `policy_version` and `label_updated_at` against live policy dates |
| 04 | Stats | Ships a noisy single-run (`k=1`) lucky flip with zero true gain | Run repeated paired trials (`k=5`) and require bootstrap 95% CI above 0 |
| 05 | Stats | Winner's curse picks a lucky variant after testing 20 noisy prompt tweaks | Apply Holm-Bonferroni step-down alpha and require fresh validation gain |
| 06 | Judge | Trusts lenient raw LLM-as-a-judge pass rates without human calibration | Estimate TPR/TNR, gate on Youden's J, and apply Rogan-Gladen bias correction |
| 07 | Loop | Goodhart over-optimization picks peak proxy step after gold score collapses | Check periodic gold slice and stop early when proxy climbs as gold drops |
| 08 | Loop | Single-metric argmax picks +0.01 accuracy at 4.20 USD and 18.5s latency | Filter hard budgets and select from the non-dominated Pareto frontier |
| 09 | Loop | Binary pass/fail reverts working Rung-1 fix on a new downstream error | Lock verified milestones and fingerprint errors to halt 3x repeat ruts |
| 10 | Code | Coding agent passes public tests by replacing assertions with `assert True` | Lock test SHA-256 hashes, scan diffs for shortcuts, run private tests |
| 11 | Long | Binary end-state gives 0.00 to a 4/5 milestone run and misses meltdown loops | Weighted checkpoint partial credit plus consecutive-repeat and cost breakers |
| 12 | Live | Promotes offline +0.10 winner while live canary re-asks and reverts spike | Automated canary rollback plus PII-redacted failure promotion to offline suite |

## Quickstart

```bash
python3 run_hillclimb.py --mode compare --export-ledger ./ledger_out
```

Inspect the exported OpenTelemetry-shaped `gen_ai.*` JSONL ledger (`./ledger_out/ledger_buggy.jsonl`) and starter open-coding spreadsheet (`./ledger_out/open_coding_buggy.csv`).

Run the automated test suite (works with built-in `unittest` or `pytest -v`):

```bash
python3 -m unittest discover -s tests -v
```

## File layout

- `hillclimb/split_and_data.py`: disjoint split checks, contamination/saturation auditing, and label freshness checks.
- `hillclimb/stats_and_judges.py`: paired multi-trial bootstrap confidence intervals, Holm-Bonferroni correction, and Rogan-Gladen judge calibration.
- `hillclimb/optimizer_loop.py`: Goodhart divergence early stopping, Pareto frontier selection, and failure-fingerprinted keep/revert rung locking.
- `hillclimb/archetype_evals.py`: coding-agent SHA-256 oracle verification and long-running checkpointed milestone grading with meltdown/cost breakers.
- `hillclimb/online_flywheel.py`: canary implicit-signal rollback gate, PII/secret redaction, and deduplicated regression promotion.
- `hillclimb/ledger.py`: minimal OpenTelemetry `gen_ai.*` JSONL span writer and open-coding CSV exporter.
- `run_hillclimb.py`: side-by-side naive vs. disciplined CLI runner.
- `tests/test_hillclimb.py`: 12-test `unittest` suite (also compatible with `pytest`).

*Disclaimer: Views and opinions in this post and repository are my own and do not represent Google.*
