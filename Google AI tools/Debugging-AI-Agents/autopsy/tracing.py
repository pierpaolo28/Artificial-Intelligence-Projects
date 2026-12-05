"""OpenTelemetry GenAI semantic-convention JSONL tracer and open-coding CSV exporter."""
from __future__ import annotations

import csv
import json
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class SpanRecord:
    trace_id: str
    span_id: str
    parent_span_id: str | None
    name: str
    attributes: dict[str, Any]
    start_ns: int
    end_ns: int
    status: str = "OK"

    def to_dict(self) -> dict[str, Any]:
        return {
            "trace_id": self.trace_id,
            "span_id": self.span_id,
            "parent_span_id": self.parent_span_id,
            "name": self.name,
            "status": self.status,
            "duration_ms": round((self.end_ns - self.start_ns) / 1_000_000, 3),
            "attributes": self.attributes,
        }


@dataclass
class GenAITracer:
    """Minimal zero-dependency tracer emitting OTel gen_ai.* JSONL spans."""

    agent_name: str = "incident-triage-agent"
    conversation_id: str = field(default_factory=lambda: f"conv-{uuid.uuid4().hex[:8]}")
    trace_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    spans: list[SpanRecord] = field(default_factory=list)

    def record(
        self,
        name: str,
        *,
        operation: str,
        attributes: dict[str, Any] | None = None,
        parent_span_id: str | None = None,
        status: str = "OK",
    ) -> str:
        sid = uuid.uuid4().hex[:16]
        now = time.time_ns()
        attrs: dict[str, Any] = {
            "gen_ai.operation.name": operation,
            "gen_ai.agent.name": self.agent_name,
            "gen_ai.conversation.id": self.conversation_id,
        }
        if attributes:
            attrs.update(attributes)
        self.spans.append(
            SpanRecord(
                trace_id=self.trace_id,
                span_id=sid,
                parent_span_id=parent_span_id,
                name=name,
                attributes=attrs,
                start_ns=now,
                end_ns=now + 250_000,
                status=status,
            )
        )
        return sid

    def write_jsonl(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8") as fh:
            for sp in self.spans:
                fh.write(json.dumps(sp.to_dict(), sort_keys=True) + "\n")


def export_open_coding_csv(rows: list[dict[str, Any]], path: Path) -> None:
    """Export a starter spreadsheet for human open coding and axial coding of agent traces."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "case_id",
        "layer",
        "mode",
        "passed",
        "decisive_step",
        "wire_observation",
        "open_code_note",
        "axial_category",
    ]
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in fieldnames})
