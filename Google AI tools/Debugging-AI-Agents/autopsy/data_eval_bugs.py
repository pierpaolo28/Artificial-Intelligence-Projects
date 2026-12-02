"""Data-layer quality audits and offline/online evaluation calibration checks (Checks 12 & 13)."""
from __future__ import annotations

from collections import defaultdict
import hashlib
from typing import Any


# --- Bug 12: Dirty, contradictory, duplicate, or untagged source data ---

def audit_knowledge_base(
    records: list[dict[str, Any]],
    *,
    fixed: bool = False,
) -> dict[str, Any]:
    """Screen raw knowledge-base docs before indexing into a RAG vector store.

    Catches four common source-data bugs:
      1. Missing access-control / tenant metadata (`tenant_id`).
      2. Empty or garbled ingestion text (under 12 non-space characters).
      3. Exact duplicate boilerplate documents flooding top-k retrieval.
      4. Conflicting active policy docs for the same topic with no superseded status.
    """
    if not fixed:
        # Silent bug: ingests every document straight into the index with zero checks.
        return {
            "indexed_ids": [r["id"] for r in records],
            "quarantined": [],
            "conflicts_detected": [],
        }

    indexed: list[dict[str, Any]] = []
    quarantined: list[str] = []
    seen_hashes: set[str] = set()
    active_by_topic: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)

    for rec in records:
        rid = rec["id"]
        text = str(rec.get("text", "")).strip()
        if not rec.get("tenant_id"):
            quarantined.append(f"missing_tenant:{rid}")
            continue
        if len("".join(text.split())) < 12:
            quarantined.append(f"empty_or_garbled:{rid}")
            continue
        if rec.get("status") == "superseded":
            quarantined.append(f"superseded:{rid}")
            continue
        digest = hashlib.sha256(" ".join(text.lower().split()).encode("utf-8")).hexdigest()[:12]
        if digest in seen_hashes:
            quarantined.append(f"duplicate:{rid}")
            continue
        seen_hashes.add(digest)
        topic = rec.get("topic")
        if topic:
            active_by_topic[(str(rec["tenant_id"]), str(topic))].append(rec)
        indexed.append(rec)

    conflicts: list[str] = []
    for (_tenant, topic), items in sorted(active_by_topic.items()):
        claims = {it.get("claim_value") for it in items if it.get("claim_value") is not None}
        if len(claims) > 1:
            # Keep only the newest dated doc and quarantine older conflicting active versions.
            items_sorted = sorted(items, key=lambda x: str(x.get("effective_date", "")), reverse=True)
            newest_id = items_sorted[0]["id"]
            for stale in items_sorted[1:]:
                quarantined.append(f"conflict_older:{stale['id']}")
                indexed = [d for d in indexed if d["id"] != stale["id"]]
            conflicts.append(f"{topic}:kept={newest_id}")

    return {
        "indexed_ids": [r["id"] for r in indexed],
        "quarantined": quarantined,
        "conflicts_detected": conflicts,
    }


# --- Bug 13: Single-run false confidence & uncalibrated LLM judge ---

def evaluate_release_gate(
    *,
    dev_trials: list[bool],
    heldout_trials: list[bool],
    human_labels: list[bool],
    judge_labels: list[bool],
    min_heldout_pass_all: bool = True,
    min_judge_agreement: float = 0.85,
    fixed: bool = False,
) -> dict[str, Any]:
    """Decide whether a fix is safe to ship based on repeated trials and judge calibration.

    When fixed=False:
      - Ships as soon as the first dev run passes (`dev_trials[0]`), ignoring repeated failures,
        held-out test regressions, and a biased LLM judge that disagrees with humans.
    When fixed=True:
      - Requires non-empty passing dev trials, all held-out checks to pass (when set),
        and LLM judge agreement with human labels of at least `min_judge_agreement`.
    """
    if not fixed:
        return {
            "ship_approved": bool(dev_trials and dev_trials[0]),
            "dev_pass_rate": round(sum(dev_trials) / max(1, len(dev_trials)), 2),
            "heldout_pass_all": all(heldout_trials),
            "judge_agreement": None,
            "blockers": [],
        }

    blockers: list[str] = []
    dev_rate = round(sum(dev_trials) / max(1, len(dev_trials)), 2)
    heldout_all = bool(heldout_trials) and all(heldout_trials)

    if not (dev_trials and all(dev_trials)):
        blockers.append(f"flaky_dev:{sum(dev_trials)}/{len(dev_trials)}")
    if min_heldout_pass_all and not heldout_all:
        blockers.append(f"heldout_regression:{sum(heldout_trials)}/{len(heldout_trials)}")

    pairs = list(zip(human_labels, judge_labels))
    agreement = round(sum(1 for h, j in pairs if h == j) / max(1, len(pairs)), 2)
    if agreement < min_judge_agreement:
        blockers.append(f"uncalibrated_judge:{agreement:.2f}")

    return {
        "ship_approved": len(blockers) == 0,
        "dev_pass_rate": dev_rate,
        "heldout_pass_all": heldout_all,
        "judge_agreement": agreement,
        "blockers": blockers,
    }
