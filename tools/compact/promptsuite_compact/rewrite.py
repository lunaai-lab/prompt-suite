"""Conservative PreToolUse command parser and allowlist rewriter.

Only rewrites recognized, non-interactive commands on the allowlist. Safely preserves
a leading `cd <dir> &&` prefix and simple `VAR=val` env assignments. Never rewrites
commands containing pipes, redirects, heredocs, subshells, backgrounding, semicolons,
`||`, or unknown executables.
"""

from __future__ import annotations

import os
import re
import shlex
from dataclasses import dataclass

from .launcher import module_argv, runs_module

# Shell metacharacters/operators that disqualify automatic rewriting.
_UNSAFE_RAW_TOKENS = (
    "\n",
    "\r",
    "|",
    ">",
    "<",
    ";",
    "`",
    "$(",
    "(",
    ")",
    "{",
    "}",
)
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*$")

# Interactive or mutating flags that disqualify rewriting even on allowlisted commands.
_GIT_INTERACTIVE_FLAGS = {"-p", "--patch", "-i", "--interactive"}
_FIND_UNSAFE_FLAGS = {"-exec", "-execdir", "-ok", "-okdir", "-delete"}


@dataclass(frozen=True)
class RewritePlan:
    """Result of evaluating a shell command for PreToolUse rewriting."""

    rewritten: str
    command_key: str
    family: str


def _contains_unsafe_shell_syntax(command: str) -> bool:
    """Check for pipes, redirects, subshells, expansions, unquoted globs, comments, or multiline."""
    if "\n" in command or "\r" in command:
        return True
    in_single = False
    in_double = False
    escaped = False
    i = 0
    n = len(command)
    while i < n:
        ch = command[i]
        if escaped:
            escaped = False
            i += 1
            continue
        if ch == "\\" and not in_single:
            escaped = True
            i += 1
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
            i += 1
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            i += 1
            continue
        if in_double:
            if ch in "`$":
                return True
            i += 1
            continue
        if in_single:
            i += 1
            continue
        # Outside quotes: reject operators, expansions, unquoted globs, comments, history
        if ch in "|><;`(){}$*?[]~#!":
            return True
        if ch == "&":
            if i + 1 < n and command[i + 1] == "&":
                i += 2
                continue
            return True  # single & (backgrounding)
        i += 1
    return in_single or in_double


def _split_top_level_and(command: str) -> list[str]:
    """Split a shell command on top-level `&&` operators outside quotes."""
    parts: list[str] = []
    buf: list[str] = []
    in_single = False
    in_double = False
    escaped = False
    i = 0
    n = len(command)
    while i < n:
        ch = command[i]
        if escaped:
            buf.append(ch)
            escaped = False
            i += 1
            continue
        if ch == "\\" and not in_single:
            buf.append(ch)
            escaped = True
            i += 1
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
            buf.append(ch)
            i += 1
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            buf.append(ch)
            i += 1
            continue
        if not in_single and not in_double and ch == "&" and i + 1 < n and command[i + 1] == "&":
            parts.append("".join(buf).strip())
            buf = []
            i += 2
            continue
        buf.append(ch)
        i += 1
    parts.append("".join(buf).strip())
    return parts


def _is_compact_module_call(argv: list[str]) -> bool:
    """True for `<python> <flags> -m promptsuite_compact ...` (already wrapped; never wrap twice)."""
    return runs_module(argv, "promptsuite_compact")


def classify_argv(argv: list[str]) -> tuple[str, str] | None:
    """Return (command_key, family) if argv is an allowlisted command, else None."""
    if not argv:
        return None
    exe = os.path.basename(argv[0]).lower().removesuffix(".exe")
    rest = argv[1:]

    if exe == "promptsuite-compact" or _is_compact_module_call(argv):
        return None

    # Git: allow only read-only status, diff, log (and git -C <dir> status/diff/log)
    if exe == "git":
        idx = 0
        while idx < len(rest):
            tok = rest[idx]
            if tok in ("-C", "--git-dir", "--work-tree", "-c"):
                idx += 2
                continue
            if tok in ("--no-pager", "--paginate"):
                idx += 1
                continue
            break
        if idx >= len(rest):
            return None
        sub = rest[idx]
        sub_args = rest[idx + 1 :]
        if sub in ("status", "diff", "log"):
            if any(a in _GIT_INTERACTIVE_FLAGS for a in sub_args):
                return None
            return (f"git {sub}", "git")
        return None

    # Python test runners: pytest, python -m pytest, python -m unittest
    if exe in ("pytest", "py.test"):
        return ("pytest", "tests")
    if exe in ("python", "python3") and len(rest) >= 2 and rest[0] == "-m":
        mod = rest[1]
        if mod == "pytest":
            return ("pytest", "tests")
        if mod == "unittest":
            return ("unittest", "tests")
        return None

    # JS/TS test & build runners
    if exe in ("jest", "vitest"):
        return (exe, "tests")
    if exe == "npx" and rest:
        tool = rest[0]
        if tool in ("jest", "vitest"):
            return (tool, "tests")
        if tool in ("eslint", "tsc"):
            return (tool, "lint")
        return None
    if exe in ("npm", "pnpm", "yarn") and rest:
        sub = rest[0]
        if sub == "test" or (sub == "run" and len(rest) >= 2 and rest[1] == "test"):
            return (f"{exe} test", "tests")
        if sub == "build" or (sub == "run" and len(rest) >= 2 and rest[1] == "build"):
            return (f"{exe} build", "build")
        return None

    # Go & Rust
    if exe == "go" and rest and rest[0] == "test":
        return ("go test", "tests")
    if exe == "cargo" and rest:
        sub = rest[0]
        if sub == "test":
            return ("cargo test", "tests")
        if sub in ("build", "clippy", "check"):
            return (f"cargo {sub}", "build")
        return None

    # Search & listing
    if exe in ("rg", "grep"):
        return (exe, "search")
    if exe == "ls":
        return ("ls", "search")
    if exe == "find":
        if any(a in _FIND_UNSAFE_FLAGS for a in rest):
            return None
        return ("find", "search")

    # Linters & typecheckers
    if exe in ("ruff", "mypy", "eslint", "tsc"):
        return (exe, "lint")

    return None


def _is_disabled(command_key: str, family: str, disabled: list[str]) -> bool:
    if not disabled:
        return False
    norm = {d.strip().lower() for d in disabled if d.strip()}
    base = command_key.split(" ", 1)[0].lower()
    return (
        command_key.lower() in norm
        or base in norm
        or family.lower() in norm
    )


def _quote_env_assign(assign: str) -> str:
    key, val = assign.split("=", 1)
    return f"{key}={shlex.quote(val)}"


def plan_rewrite(command: str, disabled_commands: list[str] | None = None) -> RewritePlan | None:
    """Return a RewritePlan if `command` is safe and allowlisted, else None."""
    raw = command.strip()
    if not raw:
        return None
    if os.name == "nt" and "\\" in raw:
        return None
    if _contains_unsafe_shell_syntax(raw):
        return None

    segments = _split_top_level_and(raw)
    if any(not s for s in segments):
        return None

    cd_prefix: str | None = None
    if len(segments) == 2:
        first_tokens = shlex.split(segments[0])
        if first_tokens[0] != "cd" or len(first_tokens) > 2:
            return None
        cd_prefix = segments[0]
        target_seg = segments[1]
    elif len(segments) == 1:
        target_seg = segments[0]
    else:
        return None

    tokens = shlex.split(target_seg)

    env_prefix: list[str] = []
    idx = 0
    while idx < len(tokens) and _ENV_ASSIGN_RE.match(tokens[idx]):
        env_prefix.append(tokens[idx])
        idx += 1
    cmd_tokens = tokens[idx:]
    classified = classify_argv(cmd_tokens)
    if classified is None:
        return None
    command_key, family = classified
    if _is_disabled(command_key, family, disabled_commands or []):
        return None

    wrapped = shlex.join(module_argv("promptsuite_compact", "run", "--", *cmd_tokens))
    if env_prefix:
        wrapped = f"{' '.join(_quote_env_assign(e) for e in env_prefix)} {wrapped}"
    if cd_prefix:
        wrapped = f"{cd_prefix} && {wrapped}"
    return RewritePlan(rewritten=wrapped, command_key=command_key, family=family)
