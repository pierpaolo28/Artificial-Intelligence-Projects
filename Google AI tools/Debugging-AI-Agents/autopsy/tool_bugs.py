"""Layer 3 silent failures: head-only log truncation and whitespace-fragile code edits."""
from __future__ import annotations

import hashlib


def truncate_tool_output(
    text: str,
    *,
    exit_code: int,
    max_chars: int = 420,
    fixed: bool = False,
) -> str:
    """Budget a long terminal log before appending it to the agent context."""
    if len(text) <= max_chars:
        return text
    if not fixed:
        # Silent bug: head-only slice drops the exit code and the actual traceback at the bottom.
        return text[:max_chars]

    # Fixed: keep head, tail, exit code, and an explicit count of omitted characters.
    header = f"[exit_code={exit_code} total_chars={len(text)}]\n"
    budget = max(80, max_chars - len(header) - 48)
    head_n = budget // 3
    tail_n = budget - head_n
    omitted = len(text) - head_n - tail_n
    return f"{header}{text[:head_n]}\n... [{omitted} chars truncated] ...\n{text[-tail_n:]}"


def _line_hash(line: str) -> str:
    return hashlib.blake2b(line.encode("utf-8"), digest_size=1).hexdigest()


def render_hashlines(source: str) -> str:
    """Tag each line with a 1-based index and a 2-character content hash (hashline style)."""
    out = []
    for idx, line in enumerate(source.splitlines(), start=1):
        out.append(f"{idx}:{_line_hash(line)}| {line}")
    return "\n".join(out)


def apply_str_replace(source: str, old_block: str, new_block: str) -> tuple[bool, str, str]:
    """Fragile exact-text patcher that fails on whitespace drift or ambiguous duplicates."""
    count = source.count(old_block)
    if count == 0:
        return False, source, "no exact match (whitespace or indentation drift)"
    if count > 1:
        return False, source, f"ambiguous target ({count} identical occurrences)"
    return True, source.replace(old_block, new_block, 1), "patched"


def apply_hashline_edit(
    source: str,
    *,
    anchor: str,
    replacement_line: str,
) -> tuple[bool, str, str]:
    """Patch one line by '<lineno>:<2-char-hash>' anchor; reject cleanly if the file drifted."""
    lines = source.splitlines()
    try:
        num_str, expected_hash = anchor.split(":", 1)
        lineno = int(num_str)
    except ValueError:
        return False, source, f"invalid anchor syntax: {anchor}"
    if lineno < 1 or lineno > len(lines):
        return False, source, f"line {lineno} out of range"

    current = lines[lineno - 1]
    actual_hash = _line_hash(current)
    if actual_hash != expected_hash:
        return False, source, f"stale hash at line {lineno}: expected {expected_hash}, got {actual_hash}"

    lines[lineno - 1] = replacement_line
    trailing_nl = "\n" if source.endswith("\n") else ""
    return True, "\n".join(lines) + trailing_nl, "patched"
