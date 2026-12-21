import json
import os
import shlex
import stat
from pathlib import Path

import pytest

from scripts.install_model_router import HOOK_NAME, install, status, uninstall


def test_installer_honors_config_dir_and_preserves_settings(tmp_path, monkeypatch):
    config = tmp_path / "custom claude"
    settings = config / "settings.json"
    original = {"model": "haiku", "mcpServers": {"tastytrade": {"enabled": True}},
                "hooks": {"SessionStart": [{"hooks": [{"command": "leave-me"}]}], "PreToolUse": []}}
    settings.parent.mkdir()
    settings.write_text(json.dumps(original))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))

    result = install()
    assert result["changed"] is True
    live = json.loads(settings.read_text())
    assert live["model"] == "haiku"
    assert live["mcpServers"] == original["mcpServers"]
    assert live["hooks"]["SessionStart"] == original["hooks"]["SessionStart"]
    assert len(live["hooks"]["PreToolUse"]) == 1
    backups = list(config.glob("settings.json.tokopt-backup-*"))
    assert len(backups) == 1
    assert stat.S_IMODE(backups[0].stat().st_mode) == 0o600
    assert json.loads(backups[0].read_text()) == original
    assert status()["status"] == "installed"
    assert status()["route_map"]["main_model"] == "unchanged"
    assert len(status()["route_map"]["haiku_default_roles"]) == 4
    command = live["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    assert Path(shlex.split(command)[1]) == config / "hooks" / HOOK_NAME
    assert install()["changed"] is False


def test_fake_home_backup_precedes_settings_write(tmp_path, monkeypatch):
    fake_home = tmp_path / "fake-home"
    config = fake_home / ".claude"
    settings = config / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text('{"model":"haiku"}')
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)

    from scripts import install_model_router
    events = []
    original_backup = install_model_router._backup
    original_write = install_model_router._atomic_write

    def tracked_backup(path, original):
        result = original_backup(path, original)
        events.append("backup")
        return result

    def tracked_write(path, data, mode, expected=install_model_router._UNSET):
        if path == settings:
            events.append("settings-write")
        return original_write(path, data, mode, expected=expected)

    monkeypatch.setattr(install_model_router, "_backup", tracked_backup)
    monkeypatch.setattr(install_model_router, "_atomic_write", tracked_write)
    assert install()["changed"] is True
    assert events.index("backup") < events.index("settings-write")
    backup = next(config.glob("settings.json.tokopt-backup-*"))
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600


def test_uninstall_removes_only_router_and_hook(tmp_path):
    config = tmp_path / "claude"
    settings = config / "settings.json"
    settings.parent.mkdir()
    settings.write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"command": "other"}]}]}}))
    installed = install(config)
    hook_path = Path(installed["hook"])
    assert hook_path.exists()
    live = json.loads(settings.read_text())
    live["hooks"]["PreToolUse"][-1]["hooks"].append({"type": "command", "command": "shared-hook"})
    settings.write_text(json.dumps(live))

    result = uninstall(config)
    assert result["changed"] is True
    assert not hook_path.exists()
    live = json.loads(settings.read_text())
    assert live["hooks"]["PreToolUse"] == [
        {"matcher": "Bash", "hooks": [{"command": "other"}]},
        {"matcher": "Task|Agent", "hooks": [{"type": "command", "command": "shared-hook"}]},
    ]
    assert status(config)["status"] == "not-installed"


def test_install_refuses_to_overwrite_unowned_hook_file(tmp_path):
    config = tmp_path / "claude"
    hook_path = config / "hooks" / HOOK_NAME
    hook_path.parent.mkdir(parents=True)
    hook_path.write_text("operator file")
    with pytest.raises(FileExistsError):
        install(config)
    assert hook_path.read_text() == "operator file"


def test_settings_concurrent_edit_is_not_overwritten(tmp_path, monkeypatch):
    config = tmp_path / "claude"
    settings = config / "settings.json"
    settings.parent.mkdir()
    settings.write_text('{"model":"haiku"}')
    from scripts import install_model_router

    def raced_write(path, data, mode, expected=None):
        if path == settings:
            settings.write_text('{"model":"opus"}')
            return original_write(path, data, mode, expected=expected)
        original_write(path, data, mode, expected=expected)

    original_write = install_model_router._atomic_write
    monkeypatch.setattr(install_model_router, "_atomic_write", raced_write)
    with pytest.raises(RuntimeError, match="changed during operation"):
        install(config)
    assert json.loads(settings.read_text()) == {"model": "opus"}


def test_status_reports_malformed_hook_shapes(tmp_path):
    config = tmp_path / "claude"
    config.mkdir()
    settings = config / "settings.json"
    settings.write_text(json.dumps({"hooks": {"PreToolUse": {"bad": True}}}))
    assert status(config)["status"] == "invalid-settings"
    settings.write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "Task", "hooks": None}]}}))
    assert status(config)["status"] == "invalid-settings"


def test_settings_root_must_be_an_object(tmp_path):
    config = tmp_path / "claude"
    config.mkdir()
    settings = config / "settings.json"
    settings.write_text("[]")

    with pytest.raises(RuntimeError, match="root must be a JSON object"):
        install(config)
    assert status(config)["status"] == "invalid-settings"
    assert uninstall(config)["status"] == "invalid-settings"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="named pipes are unavailable")
def test_settings_fifo_is_rejected_without_reading(tmp_path):
    config = tmp_path / "claude"
    config.mkdir()
    settings = config / "settings.json"
    os.mkfifo(settings)

    with pytest.raises(RuntimeError, match="non-regular Claude settings"):
        install(config)
    assert status(config)["status"] == "invalid-settings"
