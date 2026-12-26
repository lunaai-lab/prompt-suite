"""Safe atomic `init --apply` and `uninstall` for Claude Code and Copilot CLI hooks.

- Never overwrite a settings file that cannot be parsed as a JSON object.
- Never remove or reorder user hooks; never replace an existing `statusLine`.
- Write timestamped `.bak-` backups before modifying existing files, atomically.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import time
from pathlib import Path
from typing import Any

from . import config
from .launcher import (
    classify_hook,
    classify_statusline,
    copilot_hook_entry,
    exec_hook,
    modernize_hooks_map,
    modernize_statusline,
    module_argv,
    shell_join,
)

MODULE = "promptsuite_estimate"
_PY, _CL = exec_hook(MODULE, "claude")
_, _CP = exec_hook(MODULE, "copilot")
CLAUDE_EVENTS = ("UserPromptSubmit", "Stop", "StopFailure")
COPILOT_EVENTS = ("userPromptSubmitted", "agentStop", "sessionEnd")
CLAUDE_ENTRY = {"type": "command", "command": _PY, "args": list(_CL), "timeout": 5}
STATUSLINE = {"type": "command", "command": shell_join(module_argv(MODULE, "statusline"))}


class ApplyError(Exception):
    """Raised when a settings file cannot be modified safely."""


def claude_settings_path() -> str:
    base = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
    return os.path.join(base, "settings.json")


def copilot_hooks_path() -> str:
    base = os.environ.get("COPILOT_HOME") or os.path.expanduser("~/.copilot")
    return os.path.join(base, "hooks", "promptsuite_estimate.json")


def _copilot_entry(event: str) -> dict[str, Any]:
    return copilot_hook_entry(MODULE, event)


def _is_ours(hook: Any, client: str, *, current_only: bool = False) -> bool:
    kind = classify_hook(hook, client, MODULE)
    return kind == "current" if current_only else kind is not None


def _read_json(path: str) -> dict[str, Any] | None:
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
        raise ApplyError(f"{path} is not valid JSON ({e}); fix it or edit by hand") from None
    if not isinstance(data, dict):
        raise ApplyError(f"{path} does not hold a JSON object; edit by hand")
    return data


def _write_json(path: str, data: dict[str, Any]) -> str | None:
    backup: str | None = None
    mode = 0o644
    if os.path.exists(path):
        mode = os.stat(path).st_mode & 0o777
        backup = f"{path}.bak-{time.strftime('%Y%m%d-%H%M%S')}"
        config.atomic_write_text(Path(backup), Path(path).read_text(encoding="utf-8"), mode=0o600)
    config.atomic_write_text(Path(path), json.dumps(data, indent=2) + "\n", mode=mode)
    return backup


def _groups_have_ours(groups: Any, *, current_only: bool = True) -> bool:
    return isinstance(groups, list) and any(
        isinstance(g, dict) and any(_is_ours(h, "claude", current_only=current_only) for h in g.get("hooks", []))
        for g in groups
    )


def _hooks_map(data: dict[str, Any], target: str) -> dict[str, Any]:
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ApplyError(f"{target}: 'hooks' is not a JSON object; edit by hand")
    return hooks


def _event_list(hooks: dict[str, Any], event: str, target: str) -> list[Any] | None:
    existing = hooks.get(event)
    if existing is not None and not isinstance(existing, list):
        raise ApplyError(f"{target}: hooks.{event} is not a list; edit by hand")
    return existing


def claude_missing_events(path: str | None = None) -> list[str]:
    hooks = (_read_json(path or claude_settings_path()) or {}).get("hooks", {})
    hooks = hooks if isinstance(hooks, dict) else {}
    return [ev for ev in CLAUDE_EVENTS if not _groups_have_ours(hooks.get(ev))]


def copilot_missing_events(path: str | None = None) -> list[str]:
    hooks = (_read_json(path or copilot_hooks_path()) or {}).get("hooks", {})
    hooks = hooks if isinstance(hooks, dict) else {}
    return [
        ev
        for ev in COPILOT_EVENTS
        if not (isinstance(hooks.get(ev), list) and any(_is_ours(h, "copilot", current_only=True) for h in hooks[ev]))
    ]


def apply_claude(
    path: str | None = None, *, statusline: bool = False
) -> tuple[bool, list[str], str | None]:
    """Merge hooks (and optionally a statusLine, only if none exists) into settings.json."""
    target = path or claude_settings_path()
    data = _read_json(target) or {}
    hooks = _hooks_map(data, target)
    added: list[str] = modernize_hooks_map(hooks, "claude", MODULE)
    for ev in CLAUDE_EVENTS:
        existing = _event_list(hooks, ev, target)
        if _groups_have_ours(existing, current_only=False):
            continue
        group = {"hooks": [copy.deepcopy(CLAUDE_ENTRY)]}
        hooks[ev] = [*(existing or []), group]
        added.append(ev)
    if modernize_statusline(data, MODULE):
        added.append("statusLine")
    if statusline and "statusLine" not in data:
        data["statusLine"] = dict(STATUSLINE)
        added.append("statusLine")
    if not added:
        return False, [], None
    return True, added, _write_json(target, data)


def apply_copilot(path: str | None = None) -> tuple[bool, list[str], str | None]:
    """Merge hooks into ~/.copilot/hooks/promptsuite_estimate.json."""
    target = path or copilot_hooks_path()
    data = _read_json(target) or {"version": 1}
    hooks = _hooks_map(data, target)
    added: list[str] = modernize_hooks_map(hooks, "copilot", MODULE)
    for ev in COPILOT_EVENTS:
        existing = _event_list(hooks, ev, target) or []
        if any(_is_ours(h, "copilot") for h in existing):
            continue
        hooks[ev] = [*existing, _copilot_entry(ev)]
        added.append(ev)
    if not added:
        return False, [], None
    return True, added, _write_json(target, data)


def uninstall_claude(path: str | None = None) -> tuple[bool, list[str], str | None]:
    """Remove only our hook entries (and our own statusLine) from settings.json."""
    target = path or claude_settings_path()
    data = _read_json(target) if os.path.exists(target) else None
    if data is None:
        return False, [], None
    removed: list[str] = []
    hooks: dict[str, Any] = data["hooks"] if isinstance(data.get("hooks"), dict) else {}
    for ev in list(hooks):
        groups = hooks[ev]
        if not isinstance(groups, list):
            continue
        kept_groups = []
        for group in groups:
            inner = group.get("hooks") if isinstance(group, dict) else None
            if not isinstance(inner, list):
                kept_groups.append(group)
                continue
            kept = [h for h in inner if not _is_ours(h, "claude")]
            if len(kept) != len(inner):
                if ev not in removed:
                    removed.append(ev)
            if kept:
                kept_groups.append({**group, "hooks": kept})
        if ev in removed:
            if kept_groups:
                hooks[ev] = kept_groups
            else:
                del hooks[ev]
    if _statusline_is_ours(data.get("statusLine")):
        del data["statusLine"]
        removed.append("statusLine")
    if not removed:
        return False, [], None
    if "hooks" in data and not hooks:
        del data["hooks"]
    return True, removed, _write_json(target, data)


def uninstall_copilot(path: str | None = None) -> tuple[bool, list[str], str | None]:
    """Remove our entries from the Copilot hook file (delete it when empty)."""
    target = path or copilot_hooks_path()
    data = (_read_json(target) if os.path.exists(target) else None) or {}
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return False, [], None
    removed: list[str] = []
    for ev in list(hooks):
        entries = hooks[ev]
        if not isinstance(entries, list):
            continue
        kept = [h for h in entries if not _is_ours(h, "copilot")]
        if len(kept) != len(entries):
            removed.append(ev)
            if kept:
                hooks[ev] = kept
            else:
                del hooks[ev]
    if not removed:
        return False, [], None
    if not hooks:
        os.unlink(target)
        return True, removed, None
    return True, removed, _write_json(target, data)


def _statusline_is_ours(sl: Any) -> bool:
    return classify_statusline(sl, MODULE) is not None


def statusline_owner(path: str | None = None) -> str | None:
    """Return the command of an existing statusLine setting, if any."""
    data = _read_json(path or claude_settings_path()) or {}
    sl = data.get("statusLine")
    return str(sl.get("command")) if isinstance(sl, dict) and sl.get("command") else None


def purge_data() -> bool:
    """Delete the entire promptsuite-estimate data directory."""
    folder = config.data_dir()
    reason = config.unsafe_purge_reason(folder)
    if reason:
        raise ApplyError(reason)
    if not folder.exists():
        return False
    shutil.rmtree(folder)
    return True
