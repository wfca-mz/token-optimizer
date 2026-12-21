"""Install or remove tokopt's local Claude Code model-routing hook."""

import argparse
import hashlib
import json
import os
import shlex
import shutil
import stat
import sys
import tempfile
import time
from pathlib import Path

from tokopt.model_router import CHEAP_AGENTS

ROOT = Path(__file__).resolve().parents[1]
HOOK_SOURCE = ROOT / "tokopt" / "model_router.py"
HOOK_NAME = "tokopt-model-router.py"
MATCHER = "Task|Agent"
_UNSET = object()


def config_root(config_dir=None):
    return Path(config_dir or os.environ.get("CLAUDE_CONFIG_DIR") or (Path.home() / ".claude")).expanduser()


def _atomic_write(path, data, mode, expected=_UNSET):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if expected is not _UNSET:
            current = path.read_bytes() if path.exists() else None
            if current != expected:
                raise RuntimeError("Claude settings changed during operation; no settings were overwritten")
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _backup(settings, original):
    if original is None:
        return None
    backup = settings.with_name(f"settings.json.tokopt-backup-{time.time_ns()}")
    fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(original)
        stream.flush()
        os.fsync(stream.fileno())
    return backup


def _registration(command):
    return {"matcher": MATCHER, "hooks": [{"type": "command", "command": command, "timeout": 5}]}


def _contains_command(entry, command):
    if not isinstance(entry, dict) or not isinstance(entry.get("hooks"), list):
        return False
    return any(isinstance(hook, dict) and hook.get("command") == command for hook in entry["hooks"])


def _command(hook_path):
    return f"{shlex.quote(sys.executable)} {shlex.quote(str(hook_path))}"


def _load(settings):
    try:
        descriptor = os.open(settings, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None, {"hooks": {}}
    except OSError as exc:
        if settings.is_symlink():
            raise RuntimeError(f"refusing to replace symlinked Claude settings: {settings}") from exc
        raise
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise RuntimeError(f"refusing to read non-regular Claude settings: {settings}")
        with os.fdopen(descriptor, "rb") as stream:
            descriptor = -1
            original = stream.read()
    finally:
        if descriptor >= 0:
            os.close(descriptor)
    if settings.is_symlink():
        raise RuntimeError(f"refusing to replace symlinked Claude settings: {settings}")
    document = json.loads(original)
    if not isinstance(document, dict):
        raise RuntimeError("Claude settings root must be a JSON object")
    return original, document


def _write_settings(settings, original, document):
    current = settings.read_bytes() if settings.exists() else None
    if current != original:
        raise RuntimeError("Claude settings changed during operation; no settings were overwritten")
    _backup(settings, original)
    mode = stat.S_IMODE(settings.stat().st_mode) if settings.exists() else 0o600
    _atomic_write(settings, (json.dumps(document, indent=2) + "\n").encode(), mode, expected=original)


def install(config_dir=None):
    root = config_root(config_dir)
    settings = root / "settings.json"
    original, document = _load(settings)
    hooks = document.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise RuntimeError("Claude settings hooks must be a JSON object")
    hook_path = root / "hooks" / HOOK_NAME
    if hook_path.is_symlink():
        raise RuntimeError(f"refusing to replace symlinked router hook: {hook_path}")
    command = _command(hook_path)
    entries = hooks.setdefault("PreToolUse", [])
    if not isinstance(entries, list):
        raise RuntimeError("Claude PreToolUse hooks must be a JSON array")
    existing = [e for e in entries if isinstance(e, dict) and e.get("matcher") == MATCHER
                and _contains_command(e, command)]
    if existing and hook_path.is_file() and hook_path.read_bytes() == HOOK_SOURCE.read_bytes():
        return {"status": "installed", "changed": False, "settings": str(settings), "hook": str(hook_path)}
    if hook_path.exists() and hook_path.read_bytes() != HOOK_SOURCE.read_bytes() and not existing:
        raise FileExistsError(f"refusing to overwrite an unowned hook file: {hook_path}")
    if original is not None:
        _backup(settings, original)
    hook_preexisting = hook_path.exists()
    hook_path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(hook_path, HOOK_SOURCE.read_bytes(), 0o700)
    entries[:] = [e for e in entries if e not in existing]
    entries.append(_registration(command))
    settings_output = (json.dumps(document, indent=2) + "\n").encode()
    try:
        current = settings.read_bytes() if settings.exists() else None
        if current != original:
            raise RuntimeError("Claude settings changed during operation; no settings were overwritten")
        mode = stat.S_IMODE(settings.stat().st_mode) if settings.exists() else 0o600
        _atomic_write(settings, settings_output, mode, expected=original)
    except Exception:
        if original is None and settings.exists() and settings.read_bytes() == settings_output:
            settings.unlink()
        if not hook_preexisting and hook_path.exists() and hook_path.read_bytes() == HOOK_SOURCE.read_bytes():
            hook_path.unlink()
        raise
    return {"status": "installed", "changed": True, "settings": str(settings), "hook": str(hook_path)}


def status(config_dir=None):
    root = config_root(config_dir)
    settings = root / "settings.json"
    try:
        original, document = _load(settings)
    except (OSError, RuntimeError, ValueError) as exc:
        return {"status": "invalid-settings", "settings": str(settings), "error": str(exc)}
    if original is None:
        return {"status": "not-installed", "settings": str(settings)}
    hook_path = root / "hooks" / HOOK_NAME
    command = _command(hook_path)
    hooks = document.get("hooks")
    if hooks is None:
        pretool = []
    elif not isinstance(hooks, dict):
        return {"status": "invalid-settings", "settings": str(settings), "error": "hooks must be an object"}
    else:
        pretool = hooks.get("PreToolUse", [])
    if not isinstance(pretool, list):
        return {"status": "invalid-settings", "settings": str(settings),
                "error": "hooks.PreToolUse must be an array"}
    found = any(isinstance(e, dict) and e.get("matcher") == MATCHER and _contains_command(e, command)
                for e in pretool)
    if any(isinstance(e, dict) and "hooks" in e and not isinstance(e["hooks"], list) for e in pretool):
        return {"status": "invalid-settings", "settings": str(settings),
                "error": "PreToolUse entry hooks must be an array"}
    return {"status": "installed" if found and hook_path.is_file() else "not-installed",
            "settings": str(settings), "hook": str(hook_path), "registered": found,
            "hook_sha256": hashlib.sha256(hook_path.read_bytes()).hexdigest() if hook_path.is_file() else None,
            "route_map": {"haiku_default_roles": sorted(CHEAP_AGENTS),
                          "other_roles": "Sonnet unless bounded project or user agent frontmatter pins Sonnet/Opus",
                          "explicit_sonnet_opus": "preserved", "main_model": "unchanged"}}


def uninstall(config_dir=None):
    root = config_root(config_dir)
    settings = root / "settings.json"
    try:
        original, document = _load(settings)
    except (OSError, RuntimeError, ValueError):
        return {"status": "invalid-settings", "changed": False}
    if original is None:
        return {"status": "not-installed", "changed": False}
    if not isinstance(document, dict):
        return {"status": "invalid-settings", "changed": False}
    hooks = document.get("hooks", {})
    if not isinstance(hooks, dict):
        return {"status": "invalid-settings", "changed": False}
    entries = hooks.get("PreToolUse", [])
    if not isinstance(entries, list):
        return {"status": "invalid-settings", "changed": False}
    hook_path = root / "hooks" / HOOK_NAME
    command = _command(hook_path)
    retained = []
    removed = False
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("hooks"), list):
            retained.append(entry)
            continue
        kept_hooks = [hook for hook in entry["hooks"]
                      if not (isinstance(hook, dict) and hook.get("command") == command)]
        if len(kept_hooks) == len(entry["hooks"]):
            retained.append(entry)
            continue
        removed = True
        if kept_hooks:
            retained.append({**entry, "hooks": kept_hooks})
    if not removed:
        return {"status": "not-installed", "changed": False}
    hooks["PreToolUse"] = retained
    _write_settings(settings, original, document)
    if hook_path.is_file() and hook_path.read_bytes() == HOOK_SOURCE.read_bytes():
        hook_path.unlink()
    return {"status": "uninstalled", "changed": True, "settings": str(settings)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--install", action="store_true")
    action.add_argument("--status", action="store_true")
    action.add_argument("--uninstall", action="store_true")
    parser.add_argument("--config-dir")
    args = parser.parse_args()
    try:
        result = install(args.config_dir) if args.install else uninstall(args.config_dir) if args.uninstall else status(args.config_dir)
        print(json.dumps(result, indent=2))
        return 0
    except (OSError, TypeError, ValueError, RuntimeError) as exc:
        print(f"tokopt model router: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
