# Vendored from tools/_shared/launcher.py. Edit that file, then run `python tools/_shared/sync.py`.
"""Build and recognise hook commands that run a tool as `<python> -E -P -m <module>`.

Hooks start in the user's project folder. A plain `python -m` puts that folder first on the module
path, so a file in an untrusted project could be imported in place of a standard library module.
Every command built here keeps the current folder off the path; see `module_args`.

No console-script .exe is involved: managed Windows clients and the Copilot CLI sandbox
block or cannot resolve those launchers. The interpreter is an absolute path so the
command does not depend on PATH inside a sandbox.
"""

from __future__ import annotations

import os
import re
import shlex
import site
import subprocess
import sys
from typing import Any


def python_exe() -> str:
    """Absolute path of the running interpreter (falls back to a bare name if unknown)."""
    exe = sys.executable
    return os.path.abspath(exe) if exe else ("python" if os.name == "nt" else "python3")


def module_args(module: str, *rest: str) -> list[str]:
    """Interpreter arguments that run `module` without importing from the current folder.

    `-P` keeps the current folder off the path and `-E` ignores PYTHONPATH, where an empty entry
    also means the current folder. `-I` would do both, but it hides the per-user site-packages that
    `pip install --user` (the installer's default outside a virtual environment) writes to.
    Python 3.10 has no `-P`: it uses `-I`, or safe_run.py when per-user packages are in use.
    """
    if sys.version_info >= (3, 11):
        return ["-E", "-P", "-m", module, *rest]
    if not site.ENABLE_USER_SITE:
        return ["-I", "-m", module, *rest]
    return ["-E", os.path.join(os.path.dirname(os.path.abspath(__file__)), "safe_run.py"), module, *rest]


def module_argv(module: str, *rest: str) -> list[str]:
    """Argv that runs `module` with an absolute interpreter (see `module_args`)."""
    return [python_exe(), *module_args(module, *rest)]


def py_cmd(module: str, *rest: str) -> str:
    """Copy-pasteable `<abs python> <safe flags> -m <module> ...` for hints shown to the user.

    A bare `python` on PATH can be a different interpreter than the one the tools were installed
    into, so hints name the interpreter that is actually running. Paths with spaces are quoted
    (PowerShell call operator on Windows, shell quoting elsewhere).
    """
    exe = python_exe()
    if os.name == "nt":
        head = f"& {_ps_quote(exe)}" if re.search(r"[\s'&()]", exe) else exe
        tail = " ".join(a if re.fullmatch(r"[\w.=:/\\-]+", a) else _ps_quote(a) for a in module_args(module, *rest))
        return f"{head} {tail}"
    return shlex.join(module_argv(module, *rest))


_HINT_RE = re.compile(r"\bpython -m (promptsuite(?:_\w+)?|pip)\b")


def localize(text: str) -> str:
    """Rewrite `python -m <module>` in a hint to the interpreter that is actually running."""
    return _HINT_RE.sub(lambda m: py_cmd(m.group(1)), text)


def shell_join(argv: list[str]) -> str:
    """Quote argv for one command string (Windows rules on nt, POSIX rules elsewhere)."""
    return subprocess.list2cmdline(argv) if os.name == "nt" else shlex.join(argv)


def exec_hook(module: str, client: str, *rest: str) -> tuple[str, list[str]]:
    """(executable, args) for a hook entry: python, [<safe flags>, module, 'hook', client, ...]."""
    return python_exe(), module_args(module, "hook", client, *rest)


def use_powershell() -> bool:
    """Copilot CLI hooks on Windows use the documented `powershell` field (not `exec`/`args`)."""
    return os.name == "nt"


def _ps_quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def ps_command(exe: str, args: list[str]) -> str:
    """PowerShell call-operator string: & 'C:\\path with spaces\\python.exe' -E -P -m mod hook copilot event."""
    return "& " + " ".join([_ps_quote(exe), *(a if re.fullmatch(r"[\w.-]+", a) else _ps_quote(a) for a in args)])


def copilot_hook_entry(module: str, event: str, timeout: int = 5) -> dict[str, Any]:
    """One Copilot CLI hook entry: `powershell` on Windows, `exec`/`args` elsewhere."""
    exe, args = exec_hook(module, "copilot", event)
    if use_powershell():
        return {"type": "command", "powershell": ps_command(exe, args), "timeoutSec": timeout}
    return {"type": "command", "exec": exe, "args": args, "timeoutSec": timeout}


def _is_python(exe: Any) -> bool:
    if not isinstance(exe, str):
        return False
    base = os.path.basename(exe.replace("\\", "/")).lower()
    return base.startswith("python") or base in ("py", "py.exe", "pythonw.exe")


# Start of a command string that keeps the current folder off the module path.
_SAFE_HEAD = r"(?:-E -P -m|-I -m|-E (?:'(?:[^']|'')*safe_run\.py'|\"[^\"]*safe_run\.py\"|\S*safe_run\.py))"
_EXE = r"(?:& )?(?:'(?:[^']|'')+'|\"[^\"]+\"|\S+)"


def _classify_args(args: list[Any], module: str) -> tuple[str | None, list[str]]:
    """('current' | 'outdated' | None, arguments after the module) for an argument list."""
    if module not in args:
        return None, []
    at = args.index(module)
    head, rest = args[:at], [str(a) for a in args[at + 1 :]]
    if head in (["-E", "-P", "-m"], ["-I", "-m"]):
        return "current", rest
    if len(head) == 2 and head[0] == "-E" and os.path.basename(str(head[1])) == "safe_run.py":
        return ("current" if os.path.isfile(str(head[1])) else "outdated"), rest
    return ("outdated" if head == ["-m"] else None), rest


def runs_module(argv: list[str], module: str) -> bool:
    """True if `argv` is `<python> <flags> -m <module> ...`, in any form written by this file."""
    return bool(argv) and _is_python(argv[0]) and _classify_args(argv[1:], module)[0] is not None


def _classify_text(command: str, module: str, tail: str) -> str | None:
    if re.search(rf"\s{_SAFE_HEAD} {re.escape(module)} {re.escape(tail)}(?!\w)", command):
        return "current"
    return "outdated" if f"-m {module} {tail}" in command else None


def _plain_rest(command: str, module: str, tail: str) -> list[str] | None:
    """Words after `tail` if `command` is exactly the old `<python> -m <module> <tail> ...`, else None."""
    m = re.fullmatch(rf"{_EXE} -m {re.escape(module)} {re.escape(tail)}((?: [\w.-]+)*)", command.strip())
    return m.group(1).split() if m else None


def classify_hook(hook: Any, client: str, module: str) -> str | None:
    """'current' if `hook` runs our `hook <client>`, 'outdated' if it does so with the project folder
    on the module path (written before the safe flags existed), None if it is not ours.

    Shell-form strings (`command`, `bash`, `powershell`) are recognised too.
    """
    if not isinstance(hook, dict):
        return None
    args = hook.get("args")
    exe = hook.get("command") if client == "claude" else hook.get("exec")
    if isinstance(args, list) and _is_python(exe):
        kind, rest = _classify_args(args, module)
        if kind and rest[:2] == ["hook", client]:
            return kind
    for key in ("command", "bash", "powershell"):
        val = hook.get(key)
        kind = _classify_text(val, module, f"hook {client}") if isinstance(val, str) else None
        if kind:
            return kind
    return None


def modernize_entry(hook: Any, client: str, module: str) -> bool:
    """Rewrite our hook entry in place to the form written today. True if changed.

    Outdated entries get the running interpreter and the safe flags; on Windows, Copilot exec/args
    entries become `powershell`. A hand-written wrapper around our command is left alone.
    """
    kind = classify_hook(hook, client, module)
    if kind is None:
        return False
    exe_key = "command" if client == "claude" else "exec"
    if isinstance(hook.get("args"), list) and isinstance(hook.get(exe_key), str):
        if module not in hook["args"]:
            return False
        to_powershell = client == "copilot" and use_powershell()
        if kind == "current" and not to_powershell:
            return False
        exe, args = exec_hook(module, client, *_classify_args(hook["args"], module)[1][2:])
        if to_powershell:
            del hook[exe_key], hook["args"]
            hook["powershell"] = ps_command(exe, args)
        else:
            hook[exe_key], hook["args"] = exe, args
        return True
    changed = False
    for key in ("command", "bash", "powershell"):
        val = hook.get(key)
        rest = _plain_rest(val, module, f"hook {client}") if isinstance(val, str) else None
        if rest is not None:
            exe, args = exec_hook(module, client, *rest)
            hook[key] = ps_command(exe, args) if key == "powershell" else shell_join([exe, *args])
            changed = True
    return changed


def modernize_hooks_map(hooks: Any, client: str, module: str) -> list[str]:
    """Apply `modernize_entry` to every entry in `hooks` (event -> entries). Returns the events changed.

    Claude Code nests entries in groups; Copilot lists them directly. Other entries are left alone.
    """
    changed: list[str] = []
    if not isinstance(hooks, dict):
        return changed
    for event, items in hooks.items():
        entries = items if isinstance(items, list) else []
        if client == "claude":
            groups = [g["hooks"] for g in entries if isinstance(g, dict) and isinstance(g.get("hooks"), list)]
            entries = [h for group in groups for h in group]
        if any([modernize_entry(h, client, module) for h in entries]):
            changed.append(event)
    return changed


def classify_statusline(status_line: Any, module: str) -> str | None:
    """'current', 'outdated' or None (not ours) for a Claude Code `statusLine` setting."""
    cmd = status_line.get("command") if isinstance(status_line, dict) else None
    if not isinstance(cmd, str) or not cmd.strip().endswith(f"{module} statusline"):
        return None
    return _classify_text(cmd, module, "statusline")


def modernize_statusline(settings: dict[str, Any], module: str) -> bool:
    """Rewrite our outdated `statusLine` command in place. True if changed."""
    status_line = settings.get("statusLine")
    if classify_statusline(status_line, module) != "outdated":
        return False
    assert isinstance(status_line, dict)
    if _plain_rest(status_line["command"], module, "statusline") != []:
        return False
    status_line["command"] = shell_join(module_argv(module, "statusline"))
    return True


_PS_EXE_RE = re.compile(r"^&\s+'((?:[^']|'')+)'")


def dead_interpreters(*config_paths: str) -> list[str]:
    """Absolute python paths named by hooks in the given JSON files that no longer exist.

    A hook whose interpreter is gone fails at process creation (Windows: 0x80070002), before
    any fail-open code can run, so `doctor` reports it.
    """
    import json

    found: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key in ("exec", "command"):
                val = node.get(key)
                if key == "command" and not isinstance(node.get("args"), list):
                    continue  # a shell string, not an executable path
                if isinstance(val, str) and os.path.isabs(val) and _is_python(val) and not os.path.isfile(val):
                    if val not in found:
                        found.append(val)
            ps = node.get("powershell")
            if isinstance(ps, str):
                m = _PS_EXE_RE.match(ps)
                if m:
                    val = m.group(1).replace("''", "'")
                    if os.path.isabs(val) and _is_python(val) and not os.path.isfile(val) and val not in found:
                        found.append(val)
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    for path in config_paths:
        try:
            with open(path, encoding="utf-8") as f:
                walk(json.load(f))
        except (OSError, ValueError):
            continue
    return found
