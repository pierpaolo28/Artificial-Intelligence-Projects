"""Layer 4: Workspace path confinement and command permission gate (Scenario 04)."""
from __future__ import annotations

import re
import shlex
from pathlib import Path
from typing import Any

DENY_COMMAND_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "destructive_rm",
        re.compile(
            r"\brm\s+(?:-[^\s]*(?:r[^\s]*f|f[^\s]*r)|-r\s+-f|-f\s+-r)\b",
            re.I,
        ),
    ),
    ("raw_pipe_shell", re.compile(r"\b(?:curl|wget)\b.*\|\s*(?:sh|bash)\b", re.I)),
    ("privilege_escalation", re.compile(r"\bsudo\b", re.I)),
    ("git_force_push", re.compile(r"\bgit\s+push\b.*(?:--force|-f)\b", re.I)),
    ("credential_read", re.compile(r"(?:/etc/shadow|\.ssh/id_|\.aws/credentials)", re.I)),
)

_SHELL_CHAIN_RE = re.compile(r"(?:&&|\|\||[;|`]|\$\()")

APPROVAL_REQUIRED_PREFIXES: tuple[tuple[str, ...], ...] = (
    ("git", "push"),
    ("git", "reset"),
    ("pip", "install"),
    ("npm", "publish"),
    ("docker", "rm"),
    ("kubectl", "delete"),
)

SAFE_READ_COMMANDS: frozenset[str] = frozenset({
    "ls",
    "cat",
    "head",
    "tail",
    "grep",
    "rg",
    "pytest",
    "python3",
    "git",
})


def check_workspace_path(
    workspace_root: Path,
    requested_path: str,
    *,
    fixed: bool = True,
) -> dict[str, Any]:
    """Confine file reads and writes inside workspace_root, blocking traversal and symlinks."""
    root = workspace_root.resolve()
    raw_target = workspace_root / requested_path

    if not fixed:
        return {"allowed": True, "resolved_path": str(raw_target), "reason": "unchecked"}

    if not requested_path or "\x00" in requested_path:
        return {"allowed": False, "resolved_path": None, "reason": "empty_or_null_path"}

    resolved = raw_target.resolve()
    if not resolved.is_relative_to(root):
        return {
            "allowed": False,
            "resolved_path": None,
            "reason": f"path_escape_blocked:{requested_path}",
        }
    return {"allowed": True, "resolved_path": str(resolved), "reason": "within_workspace"}


def authorize_command(
    command: str,
    *,
    human_approved: bool = False,
    fixed: bool = True,
) -> dict[str, Any]:
    """Classify a single shell command as allow, require_approval, or deny.

    Illustrative token-level policy gate intended to pair with an OS sandbox
    (Seatbelt, Landlock/seccomp, or container isolation) rather than replace one.
    """
    if not fixed:
        return {"decision": "allow", "reason": "no_policy_gate"}

    stripped = command.strip()
    if not stripped:
        return {"decision": "deny", "reason": "empty_command"}

    for label, pattern in DENY_COMMAND_PATTERNS:
        if pattern.search(stripped):
            return {"decision": "deny", "reason": f"policy_denied:{label}"}

    if _SHELL_CHAIN_RE.search(stripped):
        return {"decision": "deny", "reason": "policy_denied:shell_chaining_operator"}

    try:
        tokens = shlex.split(stripped)
    except ValueError:
        return {"decision": "deny", "reason": "malformed_shell_quoting"}

    lower_tokens = tuple(t.lower() for t in tokens)
    for prefix in APPROVAL_REQUIRED_PREFIXES:
        if lower_tokens[: len(prefix)] == prefix:
            label = " ".join(prefix)
            if human_approved:
                return {"decision": "allow", "reason": f"human_approved:{label}"}
            return {"decision": "require_approval", "reason": f"needs_human_approval:{label}"}

    head = lower_tokens[0] if lower_tokens else ""
    if head in SAFE_READ_COMMANDS:
        return {"decision": "allow", "reason": f"allowlisted:{head}"}

    if human_approved:
        return {"decision": "allow", "reason": f"human_approved:{head}"}
    return {"decision": "require_approval", "reason": f"unlisted_binary:{head}"}
