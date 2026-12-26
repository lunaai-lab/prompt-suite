"""Single-slot job runner and validated action catalogue for Mission Control.

Every write the web UI or the TUI can trigger is an *action*: a name plus a small dict of
parameters. `build_command` validates the parameters against a fixed allowlist and returns an
argv list. Nothing from the browser is ever interpolated into a shell string.

Suite lifecycle actions re-enter `promptsuite` as a subprocess, so the `ops.lock` taken by
`ops.py` already serializes them against other CLI invocations. Tool configuration actions call
the owning tool's own CLI.
"""

from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable
from pathlib import PurePath
from typing import Any

from .. import registry, sources
from ..launcher import module_argv

LOG_LIMIT = 500
LINE_LIMIT = 2000
KILL_GRACE_SECONDS = 3.0
CONFIRM_TOKEN = "DELETE"

_TOOL_LIST = re.compile(r"[a-z]+(,[a-z]+)*")
_SAFE_REF = re.compile(r"[^-\s\x00-\x1f][^\x00-\x1f]{0,1023}")
_SAFE_VERSION = re.compile(r"v?[0-9]+(\.[0-9]+){0,3}([-+][A-Za-z0-9.]+)?")
_SAFE_REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
_PREFIX = re.compile(r"(?:[A-Za-z0-9_][A-Za-z0-9_-]{0,31})?")

SUITE_ACTIONS = ("install", "upgrade", "init", "on", "off", "uninstall")
PREVIEWABLE = ("install", "upgrade", "init")


class ActionError(ValueError):
    """Raised when an action or its parameters are rejected."""


def _enum(*values: str) -> Callable[[Any], str]:
    def check(value: Any) -> str:
        if not isinstance(value, str) or value not in values:
            raise ActionError(f"value must be one of: {', '.join(values)}")
        return value

    return check


def _int_range(low: int, high: int) -> Callable[[Any], str]:
    def check(value: Any) -> str:
        try:
            number = int(str(value).strip())
        except ValueError:
            raise ActionError(f"value must be an integer between {low} and {high}") from None
        if number < low or number > high:
            raise ActionError(f"value must be an integer between {low} and {high}")
        return str(number)

    return check


def _prefix(value: Any) -> str:
    if not isinstance(value, str) or not _PREFIX.fullmatch(value):
        raise ActionError("prefix must be up to 32 letters, digits, '_' or '-' without a leading '-'")
    return value


ON_OFF = _enum("on", "off")

# key -> (tool, argv template with {v}, validator)
CONFIG_FIELDS: dict[str, tuple[str, list[str], Callable[[Any], str]]] = {
    "compact.preset": ("compact", ["config", "preset", "{v}"], _enum("safe", "balanced", "aggressive")),
    "compact.guard": ("compact", ["guard", "{v}"], ON_OFF),
    "compact.guard_max_tokens": (
        "compact",
        ["guard", "on", "--max-tokens", "{v}"],
        _int_range(1, 1_000_000),
    ),
    "compact.ste": ("compact", ["ste", "{v}"], ON_OFF),
    "telemetry.budget_daily": ("telemetry", ["budget", "set", "--daily", "{v}"], _int_range(0, 10**12)),
    "telemetry.budget_weekly": ("telemetry", ["budget", "set", "--weekly", "{v}"], _int_range(0, 10**12)),
    "telemetry.budget_monthly": ("telemetry", ["budget", "set", "--monthly", "{v}"], _int_range(0, 10**12)),
    "shield.preset": ("shield", ["config", "preset", "{v}"], _enum("safe", "balanced", "strict")),
    "shield.tool_action": ("shield", ["config", "tool-action", "{v}"], _enum("ask", "deny")),
    "shield.fail_closed": ("shield", ["config", "fail-closed", "{v}"], ON_OFF),
    "shield.surface_prompts": ("shield", ["config", "surface", "prompts", "{v}"], ON_OFF),
    "shield.surface_tools": ("shield", ["config", "surface", "tools", "{v}"], ON_OFF),
    "estimate.preset": ("estimate", ["config", "preset", "{v}"], _enum("relaxed", "balanced", "strict")),
    "estimate.advisory": ("estimate", ["config", "advisory", "{v}"], _enum("warn", "always", "off")),
    "estimate.warn_pct": ("estimate", ["config", "warn-pct", "{v}"], _int_range(1, 100)),
    "estimate.warn_turn": ("estimate", ["config", "warn-turn", "{v}"], _int_range(1, 10**9)),
    "flightlog.preset": ("flightlog", ["config", "preset", "{v}"], _enum("minimal", "standard", "forensic")),
    "flightlog.fail_closed": ("flightlog", ["config", "fail-closed", "{v}"], ON_OFF),
    "flightlog.retention_max_mb": ("flightlog", ["config", "retention", "--max-mb", "{v}"], _int_range(0, 1_000_000)),
    "flightlog.retention_max_days": ("flightlog", ["config", "retention", "--max-days", "{v}"], _int_range(0, 36500)),
    "library.prefix": ("library", ["config", "prefix", "{v}"], _prefix),
    "library.builtins": ("library", ["config", "builtins", "{v}"], ON_OFF),
}

# Library sync has no value, only a mode.
CONFIG_FLAGS: dict[str, tuple[str, list[str]]] = {
    "library.sync_preview": ("library", ["sync"]),
    "library.sync_apply": ("library", ["sync", "--apply"]),
}


def _tools_arg(params: dict[str, Any]) -> list[str]:
    tools = params.get("tools")
    if tools in (None, "", []):
        return []
    if isinstance(tools, list):
        tools = ",".join(str(t) for t in tools)
    if not isinstance(tools, str) or not _TOOL_LIST.fullmatch(tools):
        raise ActionError("tools must be a comma-separated list of tool names")
    for name in tools.split(","):
        if name not in registry.ALL_TOOLS:
            raise ActionError(f"unknown tool: {name}")
    return ["--only", tools]


def _flag(params: dict[str, Any], name: str, flag: str) -> list[str]:
    return [flag] if params.get(name) is True else []


def _source_args(params: dict[str, Any], action: str) -> list[str]:
    source = params.get("source", "auto")
    if source == "auto":
        return []
    if source == "path":
        ref = params.get("from")
        if not isinstance(ref, str) or not _SAFE_REF.fullmatch(ref):
            raise ActionError("source path is missing or contains unsupported characters")
        if "://" in ref:
            raise ActionError("source path must be a local filesystem path, not a URL")
        if ".." in PurePath(ref.replace("\\", "/")).parts:
            raise ActionError("source path must not contain '..' traversal segments")
        return ["--from", ref]
    if source == "github":
        version = params.get("version")
        out = ["--github"]
        if version not in (None, ""):
            if not isinstance(version, str) or not _SAFE_VERSION.fullmatch(version):
                raise ActionError("invalid release version")
            out.append(version)
        repo = params.get("repo")
        if repo not in (None, ""):
            if not isinstance(repo, str) or not _SAFE_REPO.fullmatch(repo):
                raise ActionError("repo must look like owner/name")
            allowed_repos = {sources.DEFAULT_REPO}
            env_repo = os.environ.get("PROMPTSUITE_REPO")
            if env_repo:
                allowed_repos.add(env_repo)
            if repo not in allowed_repos:
                raise ActionError("custom GitHub repositories are not permitted from Mission Control")
            out += ["--repo", repo]
        return out
    raise ActionError(f"{action}: source must be auto, path or github")


def _suite_command(action: str, params: dict[str, Any]) -> list[str]:
    argv = [action]
    if action in ("install", "upgrade"):
        argv += _source_args(params, action)
        installer = params.get("installer", "auto")
        if installer not in ("auto", "uv", "pip"):
            raise ActionError("installer must be auto, uv or pip")
        argv += ["--installer", installer]
        argv += _flag(params, "dry_run", "--dry-run")
        argv += _flag(params, "force", "--force") if action == "install" else _flag(params, "apply", "--apply")
    elif action == "init":
        argv += _flag(params, "apply", "--apply")
        argv += _flag(params, "claude", "--claude") + _flag(params, "copilot", "--copilot")
        argv += _flag(params, "prune", "--prune")
        target = params.get("target", "user")
        if target not in ("user", "project"):
            raise ActionError("target must be user or project")
        argv += ["--target", target]
    elif action in ("on", "off"):
        argv += _flag(params, "guard", "--guard")
    else:  # uninstall
        argv += _flag(params, "claude", "--claude") + _flag(params, "copilot", "--copilot")
        argv += _flag(params, "keep_packages", "--keep-packages")
        argv += ["--installer", params.get("installer", "auto")] if params.get("installer") in ("uv", "pip") else []
        if params.get("purge") is True:
            if params.get("confirm") != CONFIRM_TOKEN:
                raise ActionError(f"purge requires typing {CONFIRM_TOKEN}")
            argv += ["--purge", "--yes"]
        elif params.get("confirm") is not True:
            raise ActionError("uninstall requires confirmation")
    argv += _tools_arg(params)
    return module_argv("promptsuite", *argv)


def build_command(action: str, params: dict[str, Any] | None = None) -> list[str]:
    """Validate `action` and `params`, returning the argv to run. Raises `ActionError`."""
    params = params or {}
    if not isinstance(params, dict):
        raise ActionError("params must be an object")
    if action in SUITE_ACTIONS:
        return _suite_command(action, params)
    if action == "config":
        key = params.get("key")
        if key in CONFIG_FIELDS:
            tool, template, check = CONFIG_FIELDS[key]
            value = check(params.get("value"))
            tail = [part.replace("{v}", value) for part in template]
        elif key in CONFIG_FLAGS:
            tool, tail = CONFIG_FLAGS[key]
        else:
            raise ActionError("unknown config field")
        if not registry.tool_installed(tool):
            raise ActionError(f"{registry.TOOL_META[tool]['cli']} is not installed")
        return [*registry.tool_argv(tool), *tail]
    raise ActionError(f"unknown action: {action}")


def describe_fields() -> dict[str, Any]:
    """Public, static description of the config form fields (no secrets, no paths)."""
    out: dict[str, Any] = {}
    for key, (tool, _template, check) in CONFIG_FIELDS.items():
        options: list[str] | None = None
        try:
            check("\0")
        except ActionError as exc:
            msg = str(exc)
            if msg.startswith("value must be one of: "):
                options = msg.split(": ", 1)[1].split(", ")
        out[key] = {"tool": tool, "options": options}
    for key, (tool, _tail) in CONFIG_FLAGS.items():
        out[key] = {"tool": tool, "options": None, "button": True}
    return out


class JobBusyError(RuntimeError):
    """A job is already running."""


class JobRunner:
    """Run at most one subprocess job at a time, keeping a bounded in-memory log."""

    def __init__(self, *, popen: Callable[..., Any] = subprocess.Popen) -> None:
        self._popen = popen
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._proc: Any = None
        self._log: deque[str] = deque(maxlen=LOG_LIMIT)
        self._seq = 0
        self._job: dict[str, Any] | None = None
        self._cancelled = False

    # -- state -------------------------------------------------------------
    def snapshot(self, *, tail: int = LOG_LIMIT) -> dict[str, Any]:
        with self._lock:
            job = dict(self._job) if self._job else None
            lines = list(self._log)[-tail:]
            return {"seq": self._seq, "job": job, "log": lines}

    def wait_for_change(self, last_seq: int, timeout: float = 15.0) -> int:
        """Block until the sequence number moves past `last_seq` (or timeout); return it."""
        with self._cond:
            self._cond.wait_for(lambda: self._seq != last_seq, timeout=timeout)
            return self._seq

    def running(self) -> bool:
        with self._lock:
            return bool(self._job and self._job["state"] == "running")

    def _bump(self) -> None:
        self._seq += 1
        self._cond.notify_all()

    # -- control -----------------------------------------------------------
    def start(self, action: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        argv = build_command(action, params)
        with self._lock:
            if self._job and self._job["state"] == "running":
                raise JobBusyError("another job is already running")
            try:
                proc = self._popen(
                    argv,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )
            except OSError as exc:
                raise ActionError(f"could not start job: {exc}") from None
            self._proc = proc
            self._cancelled = False
            self._log.clear()
            suite = module_argv("promptsuite")
            self._job = {
                "action": action,
                "state": "running",
                "returncode": None,
                "started": time.time(),
                "command": " ".join(argv[len(suite) :] if argv[: len(suite)] == suite else argv[1:]),
            }
            self._bump()
            job = dict(self._job)
        threading.Thread(target=self._pump, args=(proc,), daemon=True).start()
        return job

    def _pump(self, proc: Any) -> None:
        stream = proc.stdout
        if stream is not None:
            for line in stream:
                with self._lock:
                    self._log.append(line.rstrip("\r\n")[:LINE_LIMIT])
                    self._bump()
        code = proc.wait()
        with self._lock:
            if self._job is not None:
                self._job["returncode"] = code
                self._job["state"] = "cancelled" if self._cancelled else ("done" if code == 0 else "failed")
            self._proc = None
            self._bump()

    def cancel(self) -> bool:
        with self._lock:
            proc = self._proc
            if proc is None or not self._job or self._job["state"] != "running":
                return False
            self._cancelled = True
        proc.terminate()
        timer = threading.Timer(KILL_GRACE_SECONDS, self._kill, args=(proc,))
        timer.daemon = True
        timer.start()
        return True

    def _kill(self, proc: Any) -> None:
        if proc.poll() is None:
            proc.kill()
