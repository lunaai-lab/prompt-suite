"""Read-only tool discovery, hook inspection, and tool selection helpers."""

from __future__ import annotations

import importlib.metadata
import importlib.util
import json
import re
import shutil
import sqlite3
import subprocess
from pathlib import Path
from typing import Any

from . import paths
from .launcher import classify_hook, localize, module_argv

# Hooks written before the safe flags existed: a file in the open project could run (see launcher.py).
OUTDATED_HOOKS = localize("outdated (unsafe; run `python -m promptsuite init --apply`)")

ALL_TOOLS = ("telemetry", "compact", "library", "shield", "estimate", "flightlog")
PYTHON_TOOLS = ("telemetry", "compact", "library", "shield", "estimate", "flightlog")

TOOL_META: dict[str, dict[str, str]] = {
    "telemetry": {
        "package": "promptsuite-telemetry",
        "cli": "python -m promptsuite_telemetry",
        "wheel": "promptsuite_telemetry",
        "description": "Local SQLite token, tool, and latency telemetry",
    },
    "compact": {
        "package": "promptsuite-compact",
        "cli": "python -m promptsuite_compact",
        "wheel": "promptsuite_compact",
        "description": "Deterministic local compaction for tool outputs and pasted prompts",
    },
    "library": {
        "package": "promptsuite-library",
        "cli": "python -m promptsuite_library",
        "wheel": "promptsuite_library",
        "description": "Markdown prompt template library with Claude/Copilot sync",
    },
    "shield": {
        "package": "promptsuite-shield",
        "cli": "python -m promptsuite_shield",
        "wheel": "promptsuite_shield",
        "description": "Deterministic local secret/PII leak blocker and tool-call guardrail",
    },
    "estimate": {
        "package": "promptsuite-estimate",
        "cli": "python -m promptsuite_estimate",
        "wheel": "promptsuite_estimate",
        "description": "Deterministic local pre-flight full-turn token estimator",
    },
    "flightlog": {
        "package": "promptsuite-flightlog",
        "cli": "python -m promptsuite_flightlog",
        "wheel": "promptsuite_flightlog",
        "description": "Local-first tamper-evident AI flight recorder and evidence bundler",
    },
}

_VERSION_RE = re.compile(r"\b(\d+\.\d+\.\d+(?:[.\w+-]*)?)\b")
_TELEMETRY_CLAUDE_EVENTS = ("UserPromptSubmit", "Stop", "StopFailure", "SubagentStop", "SessionEnd")
_TELEMETRY_COPILOT_EVENTS = ("userPromptSubmitted", "agentStop", "sessionEnd")
_COMPACT_CLAUDE_EVENTS = ("PreToolUse", "UserPromptSubmit")
_COMPACT_COPILOT_EVENTS = ("preToolUse", "userPromptSubmitted")
_SHIELD_CLAUDE_EVENTS = ("UserPromptSubmit", "PreToolUse")
_SHIELD_COPILOT_EVENTS = ("userPromptSubmitted", "preToolUse")
_ESTIMATE_CLAUDE_EVENTS = ("UserPromptSubmit", "Stop", "StopFailure")
_ESTIMATE_COPILOT_EVENTS = ("userPromptSubmitted", "agentStop", "sessionEnd")
_FLIGHTLOG_CLAUDE_EVENTS = (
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
_FLIGHTLOG_COPILOT_EVENTS = (
    "sessionStart",
    "userPromptSubmitted",
    "preToolUse",
    "postToolUse",
    "agentStop",
    "sessionEnd",
    "errorOccurred",
)


def _parse_tool_items(items: list[str] | None) -> set[str]:
    selected: set[str] = set()
    if not items:
        return selected
    for raw in items:
        for part in raw.split(","):
            name = part.strip().lower()
            if not name:
                continue
            if name == "router":
                raise ValueError(
                    "the router tool was removed from PromptSuite; "
                    "uninstall the plugin with `/plugin uninstall prompt-router@prompt-suite` (Claude Code) "
                    "or `copilot plugin uninstall prompt-router` (Copilot CLI)"
                )
            if name not in ALL_TOOLS:
                raise ValueError(
                    f"unknown tool {name!r}; expected one of: {', '.join(ALL_TOOLS)}"
                )
            selected.add(name)
    return selected


def resolve_tools(only: list[str] | None = None, skip: list[str] | None = None) -> list[str]:
    """Resolve active tool list in canonical order from --only and --skip flags."""
    only_set = _parse_tool_items(only)
    skip_set = _parse_tool_items(skip)
    tools = [t for t in ALL_TOOLS if not only_set or t in only_set]
    return [t for t in tools if t not in skip_set]


def tool_argv(tool: str) -> list[str]:
    """Argv prefix that runs a Python tool as a module (no console-script exe)."""
    return module_argv(TOOL_META[tool]["wheel"])


def tool_installed(tool: str) -> bool:
    """True if the tool's package is importable by the interpreter running the suite."""
    try:
        return importlib.util.find_spec(TOOL_META[tool]["wheel"]) is not None
    except (ImportError, ValueError):
        return False


def probe_cli(tool: str) -> dict[str, Any]:
    """Check whether the tool's package is installed and read its `--version` output.

    `tool` is the suite tool name (`shield`) or its dist name (`promptsuite-shield`).
    """
    tool = tool.removeprefix("promptsuite-")
    if tool not in TOOL_META or not tool_installed(tool):
        return {"installed": False, "path": None, "version": None}
    spec = importlib.util.find_spec(TOOL_META[tool]["wheel"])
    path = spec.origin if spec is not None else None
    version: str | None = None
    try:
        proc = subprocess.run(
            [*tool_argv(tool), "--version"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        first = (proc.stdout or "").strip().splitlines()
        match = _VERSION_RE.search(first[0]) if first else None
        version = match.group(1) if match else None
    except (OSError, subprocess.SubprocessError):
        version = None
    if version is None:  # the probe failed: never show its stderr (a traceback) as the version
        try:
            version = importlib.metadata.version(TOOL_META[tool]["package"])
        except importlib.metadata.PackageNotFoundError:
            version = None
    return {"installed": True, "path": path, "version": version}


def _read_json_obj(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    if not path.exists():
        return (None, None)
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        return (None, str(exc))
    if not raw.strip():
        return (None, None)
    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        return (None, f"invalid JSON: {exc}")
    if not isinstance(parsed, dict):
        return (None, "expected JSON object")
    return (parsed, None)


def _entry_state(entries: list[Any], client: str, names: tuple[str, ...]) -> str | None:
    """'outdated' if any of our entries runs without the safe flags, 'current' if ours are all fine, else None."""
    modules = {n.replace("-", "_") for n in names}
    kinds = {classify_hook(e, client, m) for e in entries for m in modules}
    return "outdated" if "outdated" in kinds else ("current" if "current" in kinds else None)


def _hook_state(states: list[str | None]) -> str:
    present = sum(1 for s in states if s)
    if "outdated" in states:
        return OUTDATED_HOOKS
    if present == 0:
        return "not installed"
    return "installed" if present == len(states) else f"partial ({present}/{len(states)})"


def _claude_hook_status(events: tuple[str, ...], names: tuple[str, ...]) -> dict[str, str]:
    settings_path = paths.claude_config_dir() / "settings.json"
    data, err = _read_json_obj(settings_path)
    if err:
        return {"path": str(settings_path), "status": f"error ({err})"}
    if not data or not isinstance(data.get("hooks"), dict):
        return {"path": str(settings_path), "status": "not installed"}
    hooks_map = data["hooks"]
    states = []
    for ev in events:
        blocks = hooks_map.get(ev)
        groups = [b.get("hooks") for b in blocks if isinstance(b, dict)] if isinstance(blocks, list) else []
        states.append(_entry_state([h for g in groups if isinstance(g, list) for h in g], "claude", names))
    return {"path": str(settings_path), "status": _hook_state(states)}


def _copilot_hook_status(
    filename: str, events: tuple[str, ...], names: tuple[str, ...]
) -> dict[str, str]:
    hook_path = paths.copilot_home_dir() / "hooks" / filename
    data, err = _read_json_obj(hook_path)
    if err:
        return {"path": str(hook_path), "status": f"error ({err})"}
    if not data or not isinstance(data.get("hooks"), dict):
        return {"path": str(hook_path), "status": "not installed"}
    hooks_map = data["hooks"]
    states = []
    for ev in events:
        items = hooks_map.get(ev)
        states.append(_entry_state(items if isinstance(items, list) else [], "copilot", names))
    return {"path": str(hook_path), "status": _hook_state(states)}


def inspect_telemetry() -> dict[str, Any]:
    """Inspect PromptSuite Telemetry installation, config, database, and hooks read-only."""
    cli = probe_cli("promptsuite-telemetry")
    home = paths.telemetry_home()
    cfg, cfg_err = _read_json_obj(home / "config.json")
    db_file = home / "promptsuite-telemetry.db"
    jsonl_file = home / "prompts.jsonl"
    has_data = db_file.exists() or jsonl_file.exists()
    enabled_val = cfg.get("enabled") if cfg else None
    enabled = enabled_val if isinstance(enabled_val, bool) else has_data
    capture = str(cfg.get("capture", "on")) if cfg else "on"
    claude_hooks = _claude_hook_status(
        _TELEMETRY_CLAUDE_EVENTS, ("promptsuite-telemetry", "promptsuite_telemetry")
    )
    copilot_hooks = _copilot_hook_status(
        "promptsuite_telemetry.json", _TELEMETRY_COPILOT_EVENTS, ("promptsuite-telemetry", "promptsuite_telemetry")
    )
    issues = [f"config.json: {cfg_err}"] if cfg_err else []
    return {
        "tool": "telemetry",
        "installed": cli["installed"],
        "path": cli["path"],
        "version": cli["version"],
        "enabled": enabled,
        "capture": capture,
        "data_dir": str(home),
        "db_exists": db_file.exists(),
        "db_bytes": db_file.stat().st_size if db_file.exists() else 0,
        "jsonl_exists": jsonl_file.exists(),
        "hooks": {"claude_code": claude_hooks, "copilot_cli": copilot_hooks},
        "issues": issues,
    }


def inspect_compact() -> dict[str, Any]:
    """Inspect PromptSuite Compact installation, config, database, raw cache, and hooks read-only."""
    cli = probe_cli("promptsuite-compact")
    home = paths.compact_home()
    cfg, cfg_err = _read_json_obj(home / "config.json")
    db_file = home / "promptsuite-compact.db"
    raw_dir = home / "raw"
    raw_count = sum(1 for p in raw_dir.iterdir() if p.is_file()) if raw_dir.is_dir() else 0
    enabled = bool(cfg.get("enabled", False)) if cfg else False
    preset = str(cfg.get("preset", "balanced")) if cfg else "balanced"
    guard_raw = cfg.get("guard") if cfg else None
    guard: dict[str, Any] = guard_raw if isinstance(guard_raw, dict) else {}
    guard_enabled = bool(guard.get("enabled", False))
    guard_max_tokens = guard.get("max_tokens", 2000)
    claude_hooks = _claude_hook_status(_COMPACT_CLAUDE_EVENTS, ("promptsuite-compact",))
    copilot_hooks = _copilot_hook_status(
        "promptsuite_compact.json", _COMPACT_COPILOT_EVENTS, ("promptsuite-compact",)
    )
    issues = [f"config.json: {cfg_err}"] if cfg_err else []
    return {
        "tool": "compact",
        "installed": cli["installed"],
        "path": cli["path"],
        "version": cli["version"],
        "enabled": enabled,
        "preset": preset,
        "guard_enabled": guard_enabled,
        "guard_max_tokens": guard_max_tokens if isinstance(guard_max_tokens, int) else 2000,
        "data_dir": str(home),
        "db_exists": db_file.exists(),
        "db_bytes": db_file.stat().st_size if db_file.exists() else 0,
        "raw_failures": raw_count,
        "hooks": {"claude_code": claude_hooks, "copilot_cli": copilot_hooks},
        "issues": issues,
    }


def _find_project_library_dir(cwd: str | Path | None = None) -> Path | None:
    start = Path(cwd or ".").resolve()
    for candidate in (start, *start.parents):
        probe = candidate / ".promptsuite-library"
        if probe.is_dir():
            return probe
        if (candidate / ".git").exists():
            return None
    return None


def inspect_library(cwd: str | Path | None = None) -> dict[str, Any]:
    """Inspect PromptSuite Library installation, templates, config, and sync manifest read-only."""
    cli = probe_cli("promptsuite-library")
    home = paths.library_home()
    cfg, cfg_err = _read_json_obj(home / "config.json")
    manifest, man_err = _read_json_obj(home / "sync-manifest.json")
    entries_raw = manifest.get("entries") if manifest else None
    entries: dict[str, Any] = entries_raw if isinstance(entries_raw, dict) else {}
    synced_paths = [Path(p) for p in entries]
    missing = sum(1 for p in synced_paths if not p.exists())
    claude_synced = sum(1 for p in entries if p.endswith("SKILL.md"))
    copilot_synced = sum(1 for p in entries if p.endswith(".prompt.md"))
    user_dir = home / "templates"
    user_templates = len(list(user_dir.glob("*.md"))) if user_dir.is_dir() else 0
    proj_dir = _find_project_library_dir(cwd)
    project_templates = len(list(proj_dir.glob("*.md"))) if proj_dir else 0
    prefix = str(cfg.get("prefix", "pl-")) if cfg else "pl-"
    include_builtins = bool(cfg.get("include_builtins", True)) if cfg else True
    issues = [msg for msg in (cfg_err and f"config.json: {cfg_err}", man_err and f"sync-manifest.json: {man_err}") if msg]
    return {
        "tool": "library",
        "installed": cli["installed"],
        "path": cli["path"],
        "version": cli["version"],
        "data_dir": str(home),
        "prefix": prefix,
        "include_builtins": include_builtins,
        "user_templates": user_templates,
        "project_templates": project_templates,
        "project_dir": str(proj_dir) if proj_dir else None,
        "synced_total": len(entries),
        "claude_synced": claude_synced,
        "copilot_synced": copilot_synced,
        "missing_synced": missing,
        "issues": issues,
    }


def _find_claude_router() -> dict[str, Any]:
    cdir = paths.claude_config_dir()
    settings, err = _read_json_obj(cdir / "settings.json")
    enabled_plugins = settings.get("enabledPlugins") if settings else None
    claude_enabled = (
        isinstance(enabled_plugins, dict)
        and any("prompt-router" in k and bool(v) for k, v in enabled_plugins.items())
    )
    plugins_dir = cdir / "plugins"
    manifest_version: str | None = None
    found_path: str | None = None
    installed_json, _ = _read_json_obj(plugins_dir / "installed_plugins.json")
    if installed_json and "prompt-router" in json.dumps(installed_json):
        found_path = str(plugins_dir / "installed_plugins.json")
    if plugins_dir.is_dir():
        for match in sorted(plugins_dir.rglob("plugin.json")):
            if "prompt-router" in match.parts:
                pdata, _ = _read_json_obj(match)
                if pdata and pdata.get("name") == "prompt-router":
                    manifest_version = str(pdata.get("version") or "") or None
                    found_path = str(match.parent.parent if match.parent.name == ".claude-plugin" else match.parent)
                    break
    return {
        "detected": bool(claude_enabled or found_path),
        "enabled": claude_enabled,
        "path": found_path,
        "version": manifest_version,
        "error": err,
    }


def _find_copilot_router() -> dict[str, Any]:
    hdir = paths.copilot_home_dir()
    found_path: str | None = None
    manifest_version: str | None = None
    for rel in (
        Path("plugins") / "prompt-router" / "plugin.json",
        Path("installed-plugins") / "prompt-router" / "plugin.json",
    ):
        cand = hdir / rel
        pdata, _ = _read_json_obj(cand)
        if pdata and pdata.get("name") == "prompt-router":
            found_path = str(cand.parent)
            manifest_version = str(pdata.get("version") or "") or None
            break
    if not found_path:
        inst, _ = _read_json_obj(hdir / "installed_plugins.json")
        if inst and "prompt-router" in json.dumps(inst):
            found_path = str(hdir / "installed_plugins.json")
    return {
        "cli_available": shutil.which("copilot") is not None,
        "detected": bool(found_path),
        "path": found_path,
        "version": manifest_version,
    }


def legacy_router_leftovers() -> dict[str, Any]:
    """Detect leftovers of the removed Prompt Router plugin (read-only; never modifies anything)."""
    stage = paths.legacy_router_stage_dir()
    claude = _find_claude_router()
    copilot = _find_copilot_router()
    return {
        "staged": stage.exists() or stage.is_symlink(),
        "stage_path": str(stage),
        "claude_plugin": bool(claude["detected"]),
        "copilot_plugin": bool(copilot["detected"]),
        "found": bool(stage.exists() or stage.is_symlink() or claude["detected"] or copilot["detected"]),
    }


def inspect_shield() -> dict[str, Any]:
    """Inspect PromptSuite Shield installation, config, JSONL event log, and hooks read-only."""
    cli = probe_cli("promptsuite-shield")
    home = paths.shield_home()
    cfg, cfg_err = _read_json_obj(home / "config.json")
    events_file = home / "events.jsonl"
    events_count = 0
    if events_file.is_file():
        try:
            events_count = sum(1 for ln in events_file.read_text(encoding="utf-8").splitlines() if ln.strip())
        except OSError:
            events_count = 0
    enabled = bool(cfg.get("enabled", False)) if cfg else False
    preset = str(cfg.get("preset", "balanced")) if cfg else "balanced"
    tool_action = str(cfg.get("tool_action", "ask")) if cfg else "ask"
    fail_closed = bool(cfg.get("fail_closed", False)) if cfg else False
    claude_hooks = _claude_hook_status(_SHIELD_CLAUDE_EVENTS, ("promptsuite-shield",))
    copilot_hooks = _copilot_hook_status(
        "promptsuite_shield.json", _SHIELD_COPILOT_EVENTS, ("promptsuite-shield",)
    )
    issues = [f"config.json: {cfg_err}"] if cfg_err else []
    return {
        "tool": "shield",
        "installed": cli["installed"],
        "path": cli["path"],
        "version": cli["version"],
        "enabled": enabled,
        "preset": preset,
        "tool_action": tool_action,
        "fail_closed": fail_closed,
        "data_dir": str(home),
        "events_exists": events_file.exists(),
        "events_count": events_count,
        "hooks": {"claude_code": claude_hooks, "copilot_cli": copilot_hooks},
        "issues": issues,
    }


def _estimate_row_count(db_file: Path) -> int | None:
    if not db_file.exists():
        return None
    try:
        conn = sqlite3.connect(f"{db_file.resolve().as_uri()}?mode=ro", uri=True, timeout=2.0)
    except sqlite3.Error:
        return None
    try:
        row = conn.execute("SELECT COUNT(*) FROM estimates").fetchone()
        return int(row[0]) if row else 0
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def inspect_estimate() -> dict[str, Any]:
    """Inspect PromptSuite Estimate installation, config, database, and hooks read-only."""
    cli = probe_cli("promptsuite-estimate")
    home = paths.estimate_home()
    cfg, cfg_err = _read_json_obj(home / "config.json")
    db_file = home / "promptsuite-estimate.db"
    count = _estimate_row_count(db_file)
    claude_hooks = _claude_hook_status(_ESTIMATE_CLAUDE_EVENTS, ("promptsuite-estimate",))
    copilot_hooks = _copilot_hook_status(
        "promptsuite_estimate.json", _ESTIMATE_COPILOT_EVENTS, ("promptsuite-estimate",)
    )
    issues = [f"config.json: {cfg_err}"] if cfg_err else []
    return {
        "tool": "estimate",
        "installed": cli["installed"],
        "path": cli["path"],
        "version": cli["version"],
        "enabled": bool(cfg.get("enabled", False)) if cfg else False,
        "preset": str(cfg.get("preset", "balanced")) if cfg else "balanced",
        "advisory": str(cfg.get("advisory", "warn")) if cfg else "warn",
        "data_dir": str(home),
        "db_exists": db_file.exists(),
        "estimates_count": count or 0,
        "hooks": {"claude_code": claude_hooks, "copilot_cli": copilot_hooks},
        "issues": issues,
    }


def _flightlog_counts(db_file: Path) -> tuple[int, int] | None:
    if not db_file.exists():
        return None
    try:
        conn = sqlite3.connect(f"{db_file.resolve().as_uri()}?mode=ro", uri=True, timeout=2.0)
    except sqlite3.Error:
        return None
    try:
        row = conn.execute(
            "SELECT (SELECT COUNT(*) FROM events), (SELECT COUNT(*) FROM flights WHERE flight_id <> 'system')"
        ).fetchone()
        return (int(row[0]), int(row[1])) if row else (0, 0)
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def inspect_flightlog() -> dict[str, Any]:
    """Inspect PromptSuite Flightlog installation, config, index DB, and hooks read-only."""
    cli = probe_cli("promptsuite-flightlog")
    home = paths.flightlog_home()
    cfg, cfg_err = _read_json_obj(home / "config.json")
    pins, _ = _read_json_obj(home / "pins.json")
    db_file = home / "index.db"
    counts = _flightlog_counts(db_file)
    claude_hooks = _claude_hook_status(_FLIGHTLOG_CLAUDE_EVENTS, ("promptsuite-flightlog",))
    copilot_hooks = _copilot_hook_status(
        "promptsuite_flightlog.json", _FLIGHTLOG_COPILOT_EVENTS, ("promptsuite-flightlog",)
    )
    pinned_flights = pins.get("flights") if pins else None
    issues = [f"config.json: {cfg_err}"] if cfg_err else []
    return {
        "tool": "flightlog",
        "installed": cli["installed"],
        "path": cli["path"],
        "version": cli["version"],
        "enabled": bool(cfg.get("enabled", False)) if cfg else False,
        "preset": str(cfg.get("preset", "standard")) if cfg else "standard",
        "fail_closed": bool(cfg.get("fail_closed", False)) if cfg else False,
        "data_dir": str(home),
        "db_exists": db_file.exists(),
        "events_count": counts[0] if counts else 0,
        "flights_count": counts[1] if counts else 0,
        "pinned_count": len(pinned_flights) if isinstance(pinned_flights, dict) else 0,
        "hooks": {"claude_code": claude_hooks, "copilot_cli": copilot_hooks},
        "issues": issues,
    }


def inspect_all(
    tools: list[str] | None = None, *, cwd: str | Path | None = None
) -> dict[str, dict[str, Any]]:
    """Inspect all requested tools read-only and return keyed status dicts."""
    selected = list(ALL_TOOLS) if tools is None else tools
    out: dict[str, dict[str, Any]] = {}
    for tool in selected:
        if tool == "telemetry":
            out[tool] = inspect_telemetry()
        elif tool == "compact":
            out[tool] = inspect_compact()
        elif tool == "library":
            out[tool] = inspect_library(cwd=cwd)
        elif tool == "shield":
            out[tool] = inspect_shield()
        elif tool == "estimate":
            out[tool] = inspect_estimate()
        elif tool == "flightlog":
            out[tool] = inspect_flightlog()
    return out
