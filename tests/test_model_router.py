import json
import os
import subprocess
import sys

import pytest

from tokopt.model_router import route_input, route_payload

ROLE_PREFIX = chr(97) * 2 + "_"


def call(tool, subagent_type, model_marker=...):
    args = {"subagent_type": subagent_type, "description": "small task"}
    if model_marker is not ...:
        args["model"] = model_marker
    return {"tool_name": tool, "tool_input": args}


def test_allowlisted_role_defaults_to_haiku_and_preserves_explicit_models():
    for role in (ROLE_PREFIX + "report", ROLE_PREFIX + "pr", ROLE_PREFIX + "docs", ROLE_PREFIX + "infra_checker"):
        for model in (..., "inherit", "haiku"):
            routed = route_input(call("Task", role, model))
            assert routed["model"] == "haiku"
        for model in ("sonnet", "opus"):
            assert route_input(call("Task", role, model)) is None


def test_non_allowlisted_roles_only_upgrade_explicit_haiku():
    for tool in ("Task", "Agent"):
        assert route_input(call(tool, ROLE_PREFIX + "dev", "haiku"))["model"] == "sonnet"
        assert route_input(call(tool, ROLE_PREFIX + "dev", "inherit"))["model"] == "sonnet"
        assert route_input(call(tool, ROLE_PREFIX + "dev"))["model"] == "sonnet"
        assert route_input(call(tool, ROLE_PREFIX + "code_reviewer", "opus")) is None
        assert route_input(call(tool, ROLE_PREFIX + "auditor", "sonnet")) is None


def test_non_allowlisted_agent_frontmatter_model_pin_is_respected(tmp_path):
    agents = tmp_path / "agents"
    agents.mkdir()
    role = ROLE_PREFIX + "code_reviewer"
    (agents / f"{role}.md").write_text("---\nname: review\nmodel: opus\n---\nprivate prompt\n")
    assert route_input(call("Task", role), tmp_path) is None


def test_frontmatter_accepts_quoted_and_commented_pins(tmp_path):
    agents = tmp_path / "agents"
    agents.mkdir()
    role = ROLE_PREFIX + "review_pin"
    for scalar in ('"opus"', "opus # critical review", "'sonnet' # team default"):
        (agents / f"{role}.md").write_text(f"---\nmodel: {scalar}\n---\nprompt\n")
        assert route_input(call("Task", role), tmp_path) is None


def test_model_frontmatter_lookup_rejects_path_and_symlink_escape(tmp_path):
    role = ROLE_PREFIX + "outside"
    assert route_input(call("Task", "../outside"), tmp_path)["model"] == "sonnet"
    agents = tmp_path / "agents"
    agents.mkdir()
    outside = tmp_path / "outside.md"
    outside.write_text("---\nmodel: opus\n---\n")
    try:
        (agents / f"{role}.md").symlink_to(outside)
    except OSError:
        return
    assert route_input(call("Task", role), tmp_path) is None


def test_project_agent_frontmatter_precedes_user_agent_pin(tmp_path):
    role = ROLE_PREFIX + "project_pin"
    project = tmp_path / "project"
    project_agents = project / ".claude" / "agents"
    user_agents = tmp_path / "user" / "agents"
    project_agents.mkdir(parents=True)
    user_agents.mkdir(parents=True)
    (project_agents / f"{role}.md").write_text("---\nmodel: opus\n---\nprompt\n")
    (user_agents / f"{role}.md").write_text("---\nmodel: sonnet\n---\nprompt\n")
    payload = call("Task", role)
    payload["cwd"] = str(project)
    assert route_input(payload, tmp_path / "user", str(project)) is None


def test_project_symlinked_claude_directory_is_rejected(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    outside = tmp_path / "external-config"
    (outside / "agents").mkdir(parents=True)
    role = ROLE_PREFIX + "external_pin"
    (outside / "agents" / f"{role}.md").write_text("---\nmodel: opus\n---\nprompt\n")
    try:
        (project / ".claude").symlink_to(outside, target_is_directory=True)
    except OSError:
        return
    assert route_input(call("Task", role), cwd=str(project)) is None


def test_user_symlinked_agents_directory_is_rejected(tmp_path):
    role = ROLE_PREFIX + "user_pin"
    outside = tmp_path / "external-agents"
    outside.mkdir()
    (outside / f"{role}.md").write_text("---\nmodel: opus\n---\nprompt\n")
    config = tmp_path / "user-config"
    config.mkdir()
    try:
        (config / "agents").symlink_to(outside, target_is_directory=True)
    except OSError:
        return
    assert route_input(call("Task", role), config) is None


def test_only_target_model_field_changes_and_non_target_passes_through():
    original = {"tool_name": "Task", "tool_input": {"subagent_type": ROLE_PREFIX + "report", "prompt": "secret", "model": "inherit", "extra": 1}}
    result = route_payload(original)
    assert result["hookSpecificOutput"]["updatedInput"] == {**original["tool_input"], "model": "haiku"}
    assert route_payload({"tool_name": "Bash", "tool_input": {"x": 1}}) is None


def test_cli_fails_open_for_bad_and_oversized_input():
    for raw in (b"", b"not json", b"[]", b'{"tool_name":"Task"}', b" " * (1024 * 1024 + 1)):
        proc = subprocess.run([sys.executable, "-m", "tokopt.model_router"], input=raw, capture_output=True)
        assert proc.returncode == 0
        assert proc.stdout == b""
        assert proc.stderr == b""


def test_route_logging_is_opt_in_and_keeps_stdout_json_only():
    payload = call("Task", ROLE_PREFIX + "report")
    payload["tool_input"]["prompt"] = "private prompt marker"
    base_env = os.environ.copy()
    base_env.pop("TOKOPT_ROUTER_LOG", None)

    quiet = subprocess.run([sys.executable, "-m", "tokopt.model_router"],
                           input=json.dumps(payload).encode(), capture_output=True, env=base_env)
    assert quiet.returncode == 0
    assert quiet.stderr == b""
    assert json.loads(quiet.stdout)["hookSpecificOutput"]["updatedInput"]["model"] == "haiku"

    logged_env = {**base_env, "TOKOPT_ROUTER_LOG": "1"}
    logged = subprocess.run([sys.executable, "-m", "tokopt.model_router"],
                            input=json.dumps(payload).encode(), capture_output=True, env=logged_env)
    assert logged.returncode == 0
    assert logged.stderr == f"tokopt-route: role={ROLE_PREFIX}report model=haiku\n".encode()
    assert "private prompt marker" not in logged.stderr.decode()
    assert json.loads(logged.stdout)["hookSpecificOutput"]["updatedInput"]["model"] == "haiku"


@pytest.mark.parametrize("exception", [OSError, ValueError])
def test_route_logging_failure_does_not_fail_open_hook(monkeypatch, exception):
    from tokopt.model_router import _log_route

    class ClosedStderr:
        def write(self, value):
            raise exception("closed")

    monkeypatch.setattr(sys, "stderr", ClosedStderr())
    monkeypatch.setenv("TOKOPT_ROUTER_LOG", "1")
    _log_route(ROLE_PREFIX + "report", "haiku")
