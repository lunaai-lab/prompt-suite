# Vendored from tools/_shared/safe_git.py. Edit that file, then run `python tools/_shared/sync.py`.
"""Run read-only git commands in a repository that is not trusted.

A repository's own `.git/config` can name programs that `git status` and `git diff` start: a file
system monitor, hooks, clean filters, external diff and text conversion tools, and transports for a
partial clone. `command` switches all of them off for one call.
"""

from __future__ import annotations

import os
import subprocess
from typing import Any

# After `diff`: no external diff or text conversion program, and nothing run inside submodules.
DIFF_FLAGS = ("--no-ext-diff", "--no-textconv", "--ignore-submodules=dirty", "--submodule=short")
STATUS_FLAGS = ("--ignore-submodules=dirty",)


def git_exe() -> str | None:
    """`git`, or on Windows its full path from PATH: a bare name also matches the current folder."""
    if os.name != "nt":
        return "git"
    for folder in os.get_exec_path():
        path = os.path.join(folder, "git.exe")
        if os.path.isabs(folder) and os.path.isfile(path):
            return path
    return None


def environment() -> dict[str, str]:
    """The current environment, with fetching of missing objects switched off."""
    return {**os.environ, "GIT_ALLOW_PROTOCOL": "none", "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"}


def command(repo: str | None, *, runner: Any = subprocess.run, timeout: float = 5) -> list[str] | None:
    """Start of a git argument list for `repo` (None: current folder), or None if git cannot be used safely.

    Filters are switched off by name, so their names are read first; reading config runs nothing.
    """
    exe = git_exe()
    if exe is None:
        return None
    base = [exe, *(["-C", repo] if repo else []), "--no-optional-locks"]
    base += ["-c", "core.fsmonitor=", "-c", f"core.hooksPath={os.devnull}"]
    try:
        proc = runner(
            [*base, "config", "--name-only", "-z", "--get-regexp", r"^filter\."],
            capture_output=True, text=True, encoding="utf-8", errors="surrogateescape",
            timeout=timeout, check=False, env=environment(),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode not in (0, 1):  # 1: no filters configured
        return None
    names = {key.rpartition(".")[0] for key in proc.stdout.split("\0") if key.count(".") >= 2}
    for name in sorted(names):
        if "=" in name:  # `-c` would split the name there and leave the filter on
            return None
        base += ["-c", f"{name}.clean=", "-c", f"{name}.process=", "-c", f"{name}.required=false"]
    return base
