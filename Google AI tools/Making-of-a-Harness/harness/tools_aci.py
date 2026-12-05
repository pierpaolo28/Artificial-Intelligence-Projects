"""Layer 3: Agent-Computer Interface (ACI) schema validation and read/write routing (Scenarios 02-03)."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable

from harness.loop_core import ToolCall


@dataclass(frozen=True)
class ToolSpec:
    """Typed tool declaration distinguishing parallel-safe reads from mutating writes."""

    name: str
    description: str
    mode: str  # "read" or "write"
    required_args: dict[str, type]
    handler: Callable[[dict[str, Any]], dict[str, Any]]
    optional_args: dict[str, type] | None = None

    def to_schema(self) -> dict[str, Any]:
        """Serialize a deterministic schema dictionary for stable prompt prefixes."""
        props: dict[str, str] = {
            k: v.__name__ for k, v in sorted(self.required_args.items())
        }
        if self.optional_args:
            for k, v in sorted(self.optional_args.items()):
                props[k] = f"optional {v.__name__}"
        return {
            "name": self.name,
            "mode": self.mode,
            "description": self.description,
            "required": sorted(self.required_args.keys()),
            "properties": props,
        }


def validate_and_invoke(
    call: ToolCall,
    registry: dict[str, ToolSpec],
    *,
    fixed: bool = True,
) -> dict[str, Any]:
    """Validate arguments before invoking a tool, returning model-readable hints on error."""
    if not fixed:
        spec = registry[call.name]
        return spec.handler(call.arguments)

    spec = registry.get(call.name)
    if spec is None:
        return {
            "ok": False,
            "error_type": "unknown_tool",
            "message": f"Tool '{call.name}' is not registered.",
            "recovery_hint": f"Choose one of: {', '.join(sorted(registry.keys()))}.",
        }

    if not isinstance(call.arguments, dict):
        return {
            "ok": False,
            "error_type": "invalid_arguments",
            "message": "Tool arguments must be a JSON object.",
            "recovery_hint": f"Pass a dict containing: {', '.join(sorted(spec.required_args))}.",
        }

    missing = [k for k in sorted(spec.required_args) if k not in call.arguments]
    if missing:
        return {
            "ok": False,
            "error_type": "missing_required_args",
            "message": f"Missing required argument(s) for '{call.name}': {', '.join(missing)}.",
            "recovery_hint": f"Provide all required keys: {sorted(spec.required_args)}.",
        }

    allowed = dict(spec.required_args)
    if spec.optional_args:
        allowed.update(spec.optional_args)

    unknown = [k for k in sorted(call.arguments) if k not in allowed]
    if unknown:
        return {
            "ok": False,
            "error_type": "unexpected_args",
            "message": f"Unexpected argument(s) for '{call.name}': {', '.join(unknown)}.",
            "recovery_hint": f"Allowed keys are: {sorted(allowed)}.",
        }

    for key, expected_type in allowed.items():
        if key not in call.arguments:
            continue
        val = call.arguments[key]
        # In Python bool is a subclass of int; reject bool where int is required.
        bad_bool = expected_type is int and isinstance(val, bool)
        if bad_bool or not isinstance(val, expected_type):
            return {
                "ok": False,
                "error_type": "wrong_arg_type",
                "message": f"Argument '{key}' expected {expected_type.__name__}, got {type(val).__name__}.",
                "recovery_hint": f"Retry '{call.name}' with '{key}' as {expected_type.__name__}.",
            }

    try:
        result = spec.handler(call.arguments)
        return {"ok": True, **result}
    except Exception as exc:
        return {
            "ok": False,
            "error_type": type(exc).__name__,
            "message": str(exc),
            "recovery_hint": "Inspect the error message, adjust inputs, and retry once.",
        }


def dispatch_tool_batch(
    calls: list[ToolCall],
    registry: dict[str, ToolSpec],
    *,
    max_workers: int = 4,
    fixed: bool = True,
) -> list[dict[str, Any]]:
    """Execute read-only calls in parallel while serializing mutating write calls.

    Naive mode (`fixed=False`) runs every call concurrently in a thread pool, which
    exposes shared-file read-modify-write races when two edits target the same path.
    """
    if max_workers <= 0:
        raise ValueError("max_workers must be positive")
    if not calls:
        return []

    if not fixed:
        with ThreadPoolExecutor(max_workers=min(max_workers, len(calls))) as pool:
            return list(pool.map(lambda c: validate_and_invoke(c, registry, fixed=True), calls))

    results: list[dict[str, Any] | None] = [None] * len(calls)
    read_indices: list[int] = []

    def _flush_reads() -> None:
        if not read_indices:
            return
        if len(read_indices) == 1:
            idx = read_indices[0]
            results[idx] = validate_and_invoke(calls[idx], registry, fixed=True)
        else:
            with ThreadPoolExecutor(max_workers=min(max_workers, len(read_indices))) as pool:
                batch_out = list(
                    pool.map(
                        lambda i: validate_and_invoke(calls[i], registry, fixed=True),
                        read_indices,
                    )
                )
            for idx, out in zip(read_indices, batch_out):
                results[idx] = out
        read_indices.clear()

    for idx, call in enumerate(calls):
        spec = registry.get(call.name)
        if spec is not None and spec.mode == "read":
            read_indices.append(idx)
        else:
            _flush_reads()
            results[idx] = validate_and_invoke(call, registry, fixed=True)

    _flush_reads()
    return [r for r in results if r is not None]
