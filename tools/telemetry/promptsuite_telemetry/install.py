"""`init --apply` and `uninstall`: merge the hook config into, or remove it from, the user's
Claude Code and Copilot CLI settings.

Safety rules: never write a file we could not parse, never remove or reorder existing entries,
back up a file before changing it, and write atomically so a crash cannot leave half a file.
"""
from __future__ import annotations

import copy
import json
import os
import tempfile
import time

from .cli import CLAUDE_HOOKS, COPILOT_HOOKS
from .launcher import (
    classify_hook,
    classify_statusline,
    modernize_hooks_map,
    modernize_statusline,
)


class ApplyError(Exception):
    """A settings file could not be changed safely; nothing was written."""


def claude_settings_path() -> str:
    base = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
    return os.path.join(base, "settings.json")


def copilot_hooks_path() -> str:
    base = os.environ.get("COPILOT_HOME") or os.path.expanduser("~/.copilot")
    return os.path.join(base, "hooks", "promptsuite_telemetry.json")


MODULE = "promptsuite_telemetry"


def _is_ours(hook, client: str) -> bool:
    return classify_hook(hook, client, MODULE) is not None


def _is_current(hook, client: str) -> bool:
    return classify_hook(hook, client, MODULE) == "current"


def _statusline_ours(settings: dict) -> bool:
    return classify_statusline(settings.get("statusLine"), MODULE) is not None


def _statusline_mentions_us(settings: dict) -> bool:
    sl = settings.get("statusLine")
    cmd = sl.get("command") if isinstance(sl, dict) else None
    return isinstance(cmd, str) and MODULE in cmd


def _read_json(path: str) -> dict | None:
    """Parsed JSON object, None if the file is missing or empty; ApplyError if it is not a JSON object."""
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        return None
    except OSError as e:
        raise ApplyError(f"cannot read {path}: {e}") from None
    if not text.strip():
        return None
    try:
        data = json.loads(text)
    except ValueError as e:
        raise ApplyError(f"{path} is not valid JSON ({e}); fix it or add the snippet by hand") from None
    if not isinstance(data, dict):
        raise ApplyError(f"{path} does not hold a JSON object; add the snippet by hand")
    return data


def _backup_private(src: str, dst: str) -> None:
    with open(src, "rb") as rf:
        data = rf.read()
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(dst) or ".", prefix=".promptsuite_telemetry-bak-")
    try:
        with os.fdopen(fd, "wb") as wf:
            wf.write(data)
        os.chmod(tmp, 0o600)
        os.replace(tmp, dst)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _write_json(path: str, data: dict) -> str | None:
    """Atomically replace path, keeping its mode; returns the backup path if a file was replaced."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    backup = None
    mode = None
    if os.path.exists(path):
        mode = os.stat(path).st_mode & 0o777
        backup = f"{path}.bak-{time.strftime('%Y%m%d-%H%M%S')}"
        _backup_private(path, backup)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".promptsuite_telemetry-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
        os.chmod(tmp, mode if mode is not None else 0o644)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return backup


def claude_missing_events(settings: dict | None, matches=_is_current) -> list[str]:
    """Hook events from CLAUDE_HOOKS that have no up-to-date promptsuite_telemetry entry in settings."""
    hooks = (settings or {}).get("hooks")
    hooks = hooks if isinstance(hooks, dict) else {}
    missing = []
    for event in CLAUDE_HOOKS["hooks"]:
        groups = hooks.get(event)
        groups = groups if isinstance(groups, list) else []
        entries = [h for g in groups if isinstance(g, dict) and isinstance(g.get("hooks"), list)
                   for h in g["hooks"]]
        if not any(matches(h, "claude") for h in entries):
            missing.append(event)
    return missing


def copilot_missing_events(config: dict | None) -> list[str]:
    hooks = (config or {}).get("hooks")
    hooks = hooks if isinstance(hooks, dict) else {}
    missing = []
    for event in COPILOT_HOOKS["hooks"]:
        entries = hooks.get(event)
        entries = entries if isinstance(entries, list) else []
        if not any(_is_current(h, "copilot") for h in entries):
            missing.append(event)
    return missing


def apply_claude(path: str | None = None) -> tuple[str, list[str], str | None]:
    """Add missing promptsuite_telemetry hooks to Claude Code settings. Returns (path, added events, backup)."""
    path = path or claude_settings_path()
    settings = _read_json(path) or {}
    hooks = settings.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ApplyError(f'"hooks" in {path} is not an object; add the snippet by hand')
    changed = modernize_hooks_map(hooks, "claude", MODULE)
    if modernize_statusline(settings, MODULE):
        changed.append("statusLine")
    added = claude_missing_events(settings, _is_ours)
    for event in added:
        groups = hooks.setdefault(event, [])
        if not isinstance(groups, list):
            raise ApplyError(f'"hooks.{event}" in {path} is not a list; add the snippet by hand')
        groups.extend(copy.deepcopy(CLAUDE_HOOKS["hooks"][event]))
    changed += added
    backup = _write_json(path, settings) if changed else None
    return path, changed, backup


def apply_copilot(path: str | None = None) -> tuple[str, list[str], str | None]:
    """Write the Copilot CLI hooks file (promptsuite_telemetry owns it). Returns (path, events written, backup)."""
    path = path or copilot_hooks_path()
    current = _read_json(path)  # an old file naming `promptsuite_telemetry` differs, so it is rewritten
    if current == COPILOT_HOOKS:
        return path, [], None
    backup = _write_json(path, copy.deepcopy(COPILOT_HOOKS))
    return path, list(COPILOT_HOOKS["hooks"]), backup


# ---- uninstall -----------------------------------------------------------

def _strip_ours(entries, client: str) -> tuple[list, int]:
    return [h for h in entries if not _is_ours(h, client)], sum(_is_ours(h, client) for h in entries)


def remove_claude(path: str | None = None) -> tuple[str, list[str], bool, str | None]:
    """Remove our hooks and status line from Claude Code settings, leaving everything else.
    Returns (path, events removed, status line removed, backup); nothing is written if nothing is ours."""
    path = path or claude_settings_path()
    settings = _read_json(path)
    if settings is None:
        return path, [], False, None
    removed = []
    hooks = settings.get("hooks")
    if isinstance(hooks, dict):
        for event in list(hooks):
            groups = hooks[event]
            if not isinstance(groups, list):
                continue
            hit, kept_groups = 0, []
            for g in groups:
                if isinstance(g, dict) and isinstance(g.get("hooks"), list):
                    g["hooks"], n = _strip_ours(g["hooks"], "claude")
                    hit += n
                    if not g["hooks"] and n:
                        continue  # the group held only our hooks
                kept_groups.append(g)
            if hit:
                removed.append(event)
                if kept_groups:
                    hooks[event] = kept_groups
                else:
                    del hooks[event]
        if not hooks and removed:
            del settings["hooks"]
    status = _statusline_ours(settings)
    if status:
        del settings["statusLine"]
    backup = _write_json(path, settings) if (removed or status) else None
    return path, removed, status, backup


def claude_statusline_note(path: str | None = None) -> bool:
    """True if the status line is a wrapper that still mentions promptsuite-telemetry (left untouched)."""
    try:
        settings = _read_json(path or claude_settings_path())
    except ApplyError:
        return False
    return settings is not None and not _statusline_ours(settings) and _statusline_mentions_us(settings)


def remove_copilot(path: str | None = None) -> tuple[str, list[str], str | None]:
    """Remove our entries from the Copilot CLI hooks file; delete the file if nothing else is left.
    Returns (path, events removed, backup)."""
    path = path or copilot_hooks_path()
    config = _read_json(path)
    if config is None:
        return path, [], None
    removed = []
    hooks = config.get("hooks")
    if isinstance(hooks, dict):
        for event in list(hooks):
            if isinstance(hooks[event], list):
                hooks[event], n = _strip_ours(hooks[event], "copilot")
                if n:
                    removed.append(event)
                    if not hooks[event]:
                        del hooks[event]
    if not removed:
        return path, [], None
    if not hooks and set(config) <= {"version", "hooks"}:
        backup = f"{path}.bak-{time.strftime('%Y%m%d-%H%M%S')}"
        _backup_private(path, backup)
        os.unlink(path)
        return path, removed, backup
    return path, removed, _write_json(path, config)
