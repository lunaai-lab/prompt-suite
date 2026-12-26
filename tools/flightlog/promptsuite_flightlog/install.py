"""Safe atomic `init --apply` and `uninstall` for Claude Code and Copilot CLI hooks.

Safety guarantees:
- Never overwrite a settings file that cannot be parsed as a JSON object.
- Never remove or reorder existing user hooks.
- Write timestamped `.bak-YYYYMMDD-HHMMSS` backups (`0600`) before modifying existing files.
- Write atomically via temp file + os.replace.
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
from .launcher import classify_hook, copilot_hook_entry, exec_hook, modernize_hooks_map

MODULE = "promptsuite_flightlog"
CLAUDE_EVENTS = (
    "SessionStart",
    "UserPromptSubmit",
    "PreToolUse",
    "PostToolUse",
    "PostToolUseFailure",
    "Stop",
    "StopFailure",
    "SubagentStart",
    "SubagentStop",
    "SessionEnd",
)
COPILOT_EVENTS = (
    "sessionStart",
    "userPromptSubmitted",
    "preToolUse",
    "postToolUse",
    "agentStop",
    "sessionEnd",
    "errorOccurred",
)

_PY, _CL = exec_hook(MODULE, "claude")
_CLAUDE_GROUP: dict[str, Any] = {
    "hooks": [{"type": "command", "command": _PY, "args": list(_CL), "timeout": 5}],
}


class ApplyError(Exception):
    """Raised when a settings file cannot be modified safely."""


def claude_settings_path() -> str:
    base = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")
    return os.path.join(base, "settings.json")


def copilot_hooks_path() -> str:
    base = os.environ.get("COPILOT_HOME") or os.path.expanduser("~/.copilot")
    return os.path.join(base, "hooks", "promptsuite_flightlog.json")


def _is_ours(hook: Any, client: str, *, current_only: bool = False) -> bool:
    kind = classify_hook(hook, client, MODULE)
    return kind == "current" if current_only else kind is not None


def _read_json(path: str) -> dict[str, Any] | None:
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ApplyError(f"cannot read {path}: {exc}") from None
    if not text.strip():
        return None
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ApplyError(f"{path} is not valid JSON ({exc}); fix it or edit by hand") from None
    if not isinstance(data, dict):
        raise ApplyError(f"{path} does not hold a JSON object; edit by hand")
    return data


def _write_json(path: str, data: dict[str, Any]) -> str | None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    backup: str | None = None
    mode = 0o644
    if os.path.exists(path):
        mode = os.stat(path).st_mode & 0o777
        backup = f"{path}.bak-{time.strftime('%Y%m%d-%H%M%S')}"
        config.atomic_write_text(Path(backup), Path(path).read_text(encoding="utf-8"), mode=0o600)
    config.atomic_write_text(Path(path), json.dumps(data, indent=2) + "\n", mode=mode)
    return backup


def _hooks_object(data: dict[str, Any], target: str) -> dict[str, Any]:
    hooks = data.get("hooks")
    if hooks is None:
        hooks = {}
        data["hooks"] = hooks
    if not isinstance(hooks, dict):
        raise ApplyError(f"{target}: 'hooks' is not a JSON object; edit by hand")
    return hooks


def _claude_has_event(settings: dict[str, Any], event: str, *, current_only: bool = True) -> bool:
    groups = settings.get("hooks", {}).get(event, [])
    if not isinstance(groups, list):
        return False
    for group in groups:
        if not isinstance(group, dict):
            continue
        for h in group.get("hooks", []):
            if _is_ours(h, "claude", current_only=current_only):
                return True
    return False


def claude_missing_events(path: str | None = None) -> list[str]:
    data = _read_json(path or claude_settings_path()) or {}
    return [ev for ev in CLAUDE_EVENTS if not _claude_has_event(data, ev)]


def copilot_missing_events(path: str | None = None) -> list[str]:
    data = _read_json(path or copilot_hooks_path()) or {}
    hooks = data.get("hooks", {})
    if not isinstance(hooks, dict):
        return list(COPILOT_EVENTS)
    missing: list[str] = []
    for ev in COPILOT_EVENTS:
        entries = hooks.get(ev, [])
        if not isinstance(entries, list) or not any(_is_ours(h, "copilot", current_only=True) for h in entries):
            missing.append(ev)
    return missing


def hook_status() -> dict[str, dict[str, Any]]:
    """Inspect Claude Code and Copilot CLI hook installation status without writing."""
    c_path = claude_settings_path()
    cp_path = copilot_hooks_path()
    out: dict[str, dict[str, Any]] = {}
    try:
        c_missing = claude_missing_events(c_path)
        c_present = len(CLAUDE_EVENTS) - len(c_missing)
        c_status = "installed" if c_present == len(CLAUDE_EVENTS) else ("not installed" if c_present == 0 else f"partial ({c_present}/{len(CLAUDE_EVENTS)})")
        out["claude_code"] = {"path": c_path, "status": c_status, "missing": c_missing}
    except ApplyError as exc:
        out["claude_code"] = {"path": c_path, "status": f"error ({exc})", "missing": list(CLAUDE_EVENTS)}
    try:
        cp_missing = copilot_missing_events(cp_path)
        cp_present = len(COPILOT_EVENTS) - len(cp_missing)
        cp_status = "installed" if cp_present == len(COPILOT_EVENTS) else ("not installed" if cp_present == 0 else f"partial ({cp_present}/{len(COPILOT_EVENTS)})")
        out["copilot_cli"] = {"path": cp_path, "status": cp_status, "missing": cp_missing}
    except ApplyError as exc:
        out["copilot_cli"] = {"path": cp_path, "status": f"error ({exc})", "missing": list(COPILOT_EVENTS)}
    return out


def apply_claude(path: str | None = None) -> tuple[bool, list[str], str | None]:
    """Merge PromptSuite Flightlog hooks into Claude Code settings.json."""
    target = path or claude_settings_path()
    data = _read_json(target) or {}
    hooks = _hooks_object(data, target)

    added: list[str] = modernize_hooks_map(hooks, "claude", MODULE)
    for ev in CLAUDE_EVENTS:
        existing = hooks.get(ev)
        if existing is None:
            hooks[ev] = [copy.deepcopy(_CLAUDE_GROUP)]
            added.append(ev)
            continue
        if not isinstance(existing, list):
            raise ApplyError(f"{target}: hooks.{ev} is not a list; edit by hand")
        if not _claude_has_event(data, ev, current_only=False):
            added.append(ev)
            existing.append(copy.deepcopy(_CLAUDE_GROUP))

    if not added:
        return False, [], None
    backup = _write_json(target, data)
    return True, added, backup


def apply_copilot(path: str | None = None) -> tuple[bool, list[str], str | None]:
    """Merge PromptSuite Flightlog hooks into ~/.copilot/hooks/promptsuite_flightlog.json."""
    target = path or copilot_hooks_path()
    data = _read_json(target) or {"version": 1, "hooks": {}}
    hooks = _hooks_object(data, target)

    added: list[str] = modernize_hooks_map(hooks, "copilot", MODULE)
    for ev in COPILOT_EVENTS:
        existing = hooks.get(ev)
        desired = [copilot_hook_entry(MODULE, ev)]
        if existing is None:
            hooks[ev] = desired
            added.append(ev)
            continue
        if not isinstance(existing, list):
            raise ApplyError(f"{target}: hooks.{ev} is not a list; edit by hand")
        if not any(_is_ours(h, "copilot") for h in existing):
            existing.extend(desired)
            added.append(ev)

    if not added:
        return False, [], None
    backup = _write_json(target, data)
    return True, added, backup


def uninstall_claude(path: str | None = None) -> tuple[bool, list[str], str | None]:
    """Remove only PromptSuite Flightlog hooks from Claude Code settings.json."""
    target = path or claude_settings_path()
    if not os.path.exists(target):
        return False, [], None
    data = _read_json(target)
    if data is None or not isinstance(data.get("hooks"), dict):
        return False, [], None

    hooks = data["hooks"]
    removed: list[str] = []
    for ev in list(hooks):
        groups = hooks[ev]
        if not isinstance(groups, list):
            continue
        new_groups = []
        changed = False
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                new_groups.append(group)
                continue
            kept = [h for h in group["hooks"] if not _is_ours(h, "claude")]
            if len(kept) != len(group["hooks"]):
                changed = True
            if kept:
                g2 = dict(group)
                g2["hooks"] = kept
                new_groups.append(g2)
        if changed:
            removed.append(ev)
            if new_groups:
                hooks[ev] = new_groups
            else:
                del hooks[ev]

    if not removed:
        return False, [], None
    if not hooks:
        del data["hooks"]
    backup = _write_json(target, data)
    return True, removed, backup


def uninstall_copilot(path: str | None = None) -> tuple[bool, list[str], str | None]:
    """Remove PromptSuite Flightlog hooks from Copilot hook file (delete if empty)."""
    target = path or copilot_hooks_path()
    if not os.path.exists(target):
        return False, [], None
    data = _read_json(target)
    if data is None or not isinstance(data.get("hooks"), dict):
        return False, [], None

    hooks = data["hooks"]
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
    backup = _write_json(target, data)
    return True, removed, backup


def init_hooks(*, claude: bool = True, copilot: bool = True, apply: bool = False) -> dict[str, Any]:
    """Preview or apply Claude/Copilot hooks and return summary dict."""
    res: dict[str, Any] = {"apply": apply, "claude": None, "copilot": None}
    if apply:
        config.ensure_dirs()
        if not config.config_path().exists():
            config.save_config(config.load_config())
        if claude:
            res["claude"] = apply_claude()
        if copilot:
            res["copilot"] = apply_copilot()
    else:
        if claude:
            res["claude"] = {"path": claude_settings_path(), "missing": claude_missing_events()}
        if copilot:
            res["copilot"] = {"path": copilot_hooks_path(), "missing": copilot_missing_events()}
    return res


def uninstall_hooks(*, claude: bool = True, copilot: bool = True) -> dict[str, Any]:
    """Remove Flightlog hooks from requested hosts."""
    res: dict[str, Any] = {}
    if claude:
        res["claude"] = uninstall_claude()
    if copilot:
        res["copilot"] = uninstall_copilot()
    return res


def purge_data() -> bool:
    """Delete the entire promptsuite-flightlog data directory."""
    folder = config.data_dir()
    reason = config.unsafe_purge_reason(folder)
    if reason:
        raise ApplyError(reason)
    if not folder.exists():
        return False
    shutil.rmtree(folder)
    return True
