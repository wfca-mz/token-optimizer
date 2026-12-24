"""Fail-open Claude Code Task/Agent model routing hook."""

import json
import os
import re
import sys
from pathlib import Path

MAX_INPUT_BYTES = 1024 * 1024
TARGET_TOOLS = {"Task", "Agent"}
_AGENT_PREFIX = "a" * 2 + "_"
_UNREADABLE = object()
CHEAP_AGENTS = {_AGENT_PREFIX + name for name in ("report", "pr", "docs", "infra_checker")}


def _frontmatter_model(path):
    """Read only a bounded model frontmatter field from one regular file."""
    if path.is_symlink():
        return True, _UNREADABLE
    if not path.exists():
        return False, None
    if not path.is_file():
        return True, _UNREADABLE
    try:
        with path.open("rb") as stream:
            first = stream.readline(4097)
            if first != b"---\n":
                return True, _UNREADABLE
            raw = bytearray()
            while len(raw) <= 4096:
                line = stream.readline(4097 - len(raw))
                if not line:
                    return True, _UNREADABLE
                raw.extend(line)
                if line == b"---\n":
                    break
    except OSError:
        return True, _UNREADABLE
    if len(raw) > 4096:
        return True, _UNREADABLE
    try:
        text = bytes(raw).decode("utf-8")
    except UnicodeDecodeError:
        return True, _UNREADABLE
    if not text.endswith("---\n"):
        return True, _UNREADABLE
    for line in text[:-4].splitlines():
        key, separator, value = line.partition(":")
        if separator and key.strip() == "model":
            scalar = value.strip().split(" #", 1)[0].strip()
            if len(scalar) >= 2 and scalar[0] == scalar[-1] and scalar[0] in "\"'":
                scalar = scalar[1:-1]
            scalar = scalar.lower()
            return (True, scalar) if scalar in {"haiku", "sonnet", "opus", "inherit"} else (True, _UNREADABLE)
    return True, None


def configured_model(role, config_dir=None, cwd=None):
    """Read only the bounded model frontmatter of the applicable local agent."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", role):
        return False, None
    if isinstance(cwd, str) and cwd.startswith("/"):
        project_root = Path(cwd)
        project_claude = project_root / ".claude"
        project_agents = project_claude / "agents"
        if project_root.is_symlink() or project_claude.is_symlink() or project_agents.is_symlink():
            return True, _UNREADABLE
        found, model = _frontmatter_model(project_agents / f"{role}.md")
        if found:
            return found, model
    root = Path(config_dir or os.environ.get("CLAUDE_CONFIG_DIR") or (Path.home() / ".claude"))
    agents = root / "agents"
    path = agents / f"{role}.md"
    if agents.is_symlink():
        return True, _UNREADABLE
    return _frontmatter_model(path)


def route_input(payload, config_dir=None, cwd=None):
    """Return a copied tool input with only its model field routed."""
    if not isinstance(payload, dict) or payload.get("tool_name") not in TARGET_TOOLS:
        return None
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return None
    role = tool_input.get("subagent_type")
    if not isinstance(role, str):
        return None
    model = tool_input.get("model")
    if role in CHEAP_AGENTS and model in (None, "inherit", "haiku"):
        return {**tool_input, "model": "haiku"}
    if role in CHEAP_AGENTS:
        return None
    if model in ("sonnet", "opus"):
        return None
    if model in (None, "inherit"):
        found, pin = configured_model(role, config_dir, cwd)
        if found and pin is _UNREADABLE:
            return None
        if found and pin in ("sonnet", "opus"):
            return None
    if model == "haiku" or model in (None, "inherit"):
        return {**tool_input, "model": "sonnet"}
    return None


def route_payload(payload, config_dir=None):
    updated = route_input(payload, config_dir, payload.get("cwd") if isinstance(payload, dict) else None)
    if updated is None:
        return None
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "updatedInput": updated}}


def _log_route(role, model):
    """Write an opt-in, sanitized model-routing diagnostic to stderr."""
    if os.environ.get("TOKOPT_ROUTER_LOG") != "1":
        return
    safe_role = (
        role if isinstance(role, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", role) else "unknown"
    )
    if model not in {"haiku", "sonnet"}:
        return
    try:
        sys.stderr.write(f"tokopt-route: role={safe_role} model={model}\n")
    except (OSError, ValueError):
        # Diagnostics must never interfere with Claude's tool call.
        return


def main():
    raw = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
    if len(raw) > MAX_INPUT_BYTES:
        return 0
    try:
        payload = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return 0
    output = route_payload(payload)
    if output is not None:
        tool_input = payload["tool_input"]
        _log_route(
            tool_input.get("subagent_type"),
            output["hookSpecificOutput"]["updatedInput"]["model"],
        )
        sys.stdout.write(json.dumps(output, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
