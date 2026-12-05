"""Layer 1-2: Core multi-turn inference and tool-execution loop (Scenario 01)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Protocol


@dataclass(frozen=True)
class ToolCall:
    """Single structured action requested by the model."""

    call_id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class TurnDecision:
    """Model output for one step: either a final answer or tool calls."""

    thought: str
    tool_calls: tuple[ToolCall, ...] = ()
    final_answer: str | None = None
    tokens_used: int = 0
    cost_usd: float = 0.0


class ModelBackend(Protocol):
    """Minimal adapter protocol so any real LLM SDK can replace the offline fixture."""

    def decide(self, messages: list[dict[str, Any]], *, step: int) -> TurnDecision:
        """Return the next TurnDecision given the current message history."""


@dataclass
class LoopResult:
    """Structured outcome returned by run_agent_loop."""

    status: str
    final_answer: str
    steps_taken: int
    tool_calls_run: int
    messages: list[dict[str, Any]] = field(default_factory=list)


def run_agent_loop(
    goal: str,
    model: ModelBackend,
    execute_tool: Callable[[ToolCall], dict[str, Any]],
    *,
    system_prompt: str = "Solve the task using the provided tools.",
    max_steps: int = 8,
    fixed: bool = True,
) -> LoopResult:
    """Run either a naive single-shot call or a multi-turn ReAct agent loop.

    In naive mode (`fixed=False`), the runner calls the model once and never feeds
    tool observations back, leaving multi-step tasks unresolved.
    """
    if max_steps <= 0:
        raise ValueError("max_steps must be positive")

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_prompt, "pinned": True},
        {"role": "user", "content": goal, "pinned": True},
    ]
    tool_calls_run = 0

    if not fixed:
        decision = model.decide(messages, step=1)
        answer = decision.final_answer or f"unexecuted_tool_request:{len(decision.tool_calls)}"
        return LoopResult(
            status="incomplete_single_shot" if decision.tool_calls else "completed",
            final_answer=answer,
            steps_taken=1,
            tool_calls_run=0,
            messages=messages,
        )

    for step in range(1, max_steps + 1):
        decision = model.decide(messages, step=step)
        messages.append({
            "role": "assistant",
            "thought": decision.thought,
            "tool_calls": [tc.name for tc in decision.tool_calls],
            "content": decision.final_answer or "",
        })
        if decision.final_answer is not None and not decision.tool_calls:
            return LoopResult(
                status="completed",
                final_answer=decision.final_answer,
                steps_taken=step,
                tool_calls_run=tool_calls_run,
                messages=messages,
            )
        if not decision.tool_calls:
            return LoopResult(
                status="stalled_empty_turn",
                final_answer="",
                steps_taken=step,
                tool_calls_run=tool_calls_run,
                messages=messages,
            )
        for tc in decision.tool_calls:
            obs = execute_tool(tc)
            tool_calls_run += 1
            messages.append({
                "role": "tool",
                "call_id": tc.call_id,
                "name": tc.name,
                "content": obs,
            })

    return LoopResult(
        status="max_steps_reached",
        final_answer="",
        steps_taken=max_steps,
        tool_calls_run=tool_calls_run,
        messages=messages,
    )
