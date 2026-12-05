"""Minimal OpenTelemetry gen_ai.* JSONL experiment ledger and open-coding CSV exporter."""
from __future__ import annotations

import csv
import json
import re
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class SpanRecord:
    trace_id: str
    span_id: str
    parent_span_id: str | None
    name: str
    status: str
    duration_ms: float
    attributes: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "attributes": self.attributes,
            "duration_ms": self.duration_ms,
            "name": self.name,
            "parent_span_id": self.parent_span_id,
            "span_id": self.span_id,
            "status": self.status,
            "trace_id": self.trace_id,
        }


class ExperimentLedger:
    """Writes OpenTelemetry-shaped JSONL spans plus a spreadsheet CSV for open coding."""

    def __init__(self, *, mode: str, runner_name: str = "eval-hillclimb-runner") -> None:
        self.mode = mode
        self.runner_name = runner_name
        self.trace_id = secrets.token_hex(16)
        self.root_span_id = secrets.token_hex(8)
        self.spans: list[SpanRecord] = [
            SpanRecord(
                trace_id=self.trace_id,
                span_id=self.root_span_id,
                parent_span_id=None,
                name=f"invoke_eval_suite hillclimb-{mode}",
                status="OK",
                duration_ms=0.35,
                attributes={
                    "eval.mode": mode,
                    "gen_ai.agent.name": runner_name,
                    "gen_ai.conversation.id": f"hillclimb-{mode}",
                    "gen_ai.operation.name": "invoke_agent",
                },
            )
        ]
        self.rows: list[dict[str, Any]] = []

    def record(
        self,
        *,
        check_id: str,
        stage: str,
        name: str,
        passed: bool,
        metric: str,
        observation: str,
        extra_attrs: dict[str, Any] | None = None,
    ) -> None:
        attrs: dict[str, Any] = {
            "eval.check_id": check_id,
            "eval.stage": stage,
            "gen_ai.agent.name": self.runner_name,
            "gen_ai.conversation.id": f"hillclimb-{self.mode}",
            "gen_ai.operation.name": "evaluation",
        }
        if extra_attrs:
            attrs.update(extra_attrs)
        slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
        self.spans.append(
            SpanRecord(
                trace_id=self.trace_id,
                span_id=secrets.token_hex(8),
                parent_span_id=self.root_span_id,
                name=f"check_{check_id}_{slug}",
                status="OK" if passed else "ERROR",
                duration_ms=0.25,
                attributes=attrs,
            )
        )
        self.rows.append({
            "case_id": f"trap_{check_id}_{self.mode}",
            "stage": stage,
            "mode": self.mode,
            "passed": passed,
            "metric": metric,
            "observation": observation,
            "open_code_note": "" if passed else f"False-green eval trap in {stage}: {name}",
            "axial_category": stage,
        })

    def export(self, out_dir: Path) -> tuple[Path, Path]:
        out_dir.mkdir(parents=True, exist_ok=True)
        jsonl_path = out_dir / f"ledger_{self.mode}.jsonl"
        csv_path = out_dir / f"open_coding_{self.mode}.csv"

        with jsonl_path.open("w", encoding="utf-8") as fh:
            for sp in self.spans:
                fh.write(json.dumps(sp.to_dict(), sort_keys=True) + "\n")

        fieldnames = [
            "case_id",
            "stage",
            "mode",
            "passed",
            "metric",
            "observation",
            "open_code_note",
            "axial_category",
        ]
        with csv_path.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(self.rows)

        return jsonl_path, csv_path
