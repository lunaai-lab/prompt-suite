"""Read-only context discovery: prompt files, git diffs, and always-on host context.

Discovery never spawns MCP servers or repo commands (only explicit `--diff` / `--staged`
call `git diff`). File reads are confined to the repo root (no `..`, no escaping
symlinks), skip binaries and secret-bearing names, and are byte-capped.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from . import safe_git, tokens

MAX_FILE_BYTES = 256 * 1024
MAX_TOTAL_BYTES = 2 * 1024 * 1024
MAX_GLOB_FILES = 200
MCP_SERVER_TOKENS = 1500

_MENTION = re.compile(r"(?<![\w/@])@([\w./\-]+)")
_SECRET_SUFFIXES = {".pem", ".key", ".p12", ".pfx"}


def repo_root(cwd: str | os.PathLike[str] | None = None) -> Path:
    """Return the nearest ancestor holding `.git`, else the resolved cwd."""
    start = Path(cwd or os.getcwd()).resolve()
    for candidate in (start, *start.parents):
        if (candidate / ".git").exists():
            return candidate
    return start


def _is_secret_name(path: Path) -> bool:
    name = path.name.lower()
    return name == ".env" or name.startswith(".env.") or path.suffix.lower() in _SECRET_SUFFIXES


def read_capped(path: Path, cap: int = MAX_FILE_BYTES) -> str | None:
    """Read up to `cap` bytes as text; None for unreadable, binary, or non-files."""
    try:
        with open(path, "rb") as f:
            data = f.read(cap)
    except OSError:
        return None
    if b"\0" in data[:8192]:
        return None
    return data.decode("utf-8", "replace")


def safe_read(root: Path, name: str, cap: int = MAX_FILE_BYTES) -> str | None:
    """Read `name` only if it resolves inside `root`; skip secrets and binaries."""
    candidate = Path(name)
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        resolved = candidate.resolve(strict=True)
        resolved.relative_to(root.resolve())
    except (OSError, ValueError):
        return None
    if not resolved.is_file() or _is_secret_name(candidate) or _is_secret_name(resolved):
        return None
    return read_capped(resolved, cap)


def mentioned_paths(prompt: str) -> list[str]:
    """Return `@path` style mentions in order, without duplicates."""
    seen: list[str] = []
    for m in _MENTION.finditer(prompt):
        val = m.group(1).rstrip(".,;:")
        if val and val not in seen:
            seen.append(val)
    return seen


def glob_paths(root: Path, pattern: str) -> list[str]:
    """Expand a glob relative to root (confined, capped, sorted)."""
    if not pattern or Path(pattern).is_absolute() or ".." in Path(pattern).parts:
        return []
    out: list[str] = []
    for p in sorted(root.glob(pattern)):
        if p.is_file():
            out.append(str(p))
        if len(out) >= MAX_GLOB_FILES:
            break
    return out


def git_diff(root: Path, *, staged: bool) -> str:
    """Return `git diff` (or staged diff) text; empty when git is unavailable."""
    base = safe_git.command(str(root))
    if base is None:
        return ""
    cmd = [*base, "diff", *safe_git.DIFF_FLAGS, "--no-color"] + (["--staged"] if staged else [])
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=10, check=False, env=safe_git.environment(),
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return proc.stdout[:MAX_TOTAL_BYTES]


def file_tokens(root: Path, names: list[str], factor: float) -> tuple[int, list[dict[str, Any]]]:
    """Count tokens across explicitly referenced files within the total byte budget."""
    items: list[dict[str, Any]] = []
    budget = MAX_TOTAL_BYTES
    for name in names:
        if budget <= 0:
            break
        text = safe_read(root, name, min(MAX_FILE_BYTES, budget))
        if text is None:
            continue
        budget -= len(text.encode("utf-8", "replace"))
        items.append({"name": name, "tokens": tokens.estimate_tokens(text, factor), "kind": "file"})
    return sum(i["tokens"] for i in items), items


def frontmatter(text: str) -> tuple[dict[str, str], str]:
    """Split simple `---` YAML frontmatter into (key->str, remaining body)."""
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end < 0:
        return {}, text
    meta: dict[str, str] = {}
    last = ""
    for line in text[3:end].splitlines():
        stripped = line.strip()
        if stripped.startswith("- ") and last:
            meta[last] = ",".join(filter(None, [meta[last], stripped[2:].strip()]))
            continue
        key, sep, val = line.partition(":")
        if sep and key.strip():
            last = key.strip()
            meta[last] = val.strip().strip("'\"")
    body_start = text.find("\n", end + 1)
    return meta, (text[body_start + 1 :] if body_start >= 0 else "")


def _globs(value: str) -> list[str]:
    value = value.strip().strip("[]")
    return [g.strip().strip("'\"") for g in value.split(",") if g.strip().strip("'\"")]


def _matches(patterns: list[str], referenced: list[str]) -> bool:
    for ref in referenced:
        ref = ref.replace(os.sep, "/")
        if any(fnmatch.fnmatch(ref, pat) or fnmatch.fnmatch(Path(ref).name, pat) for pat in patterns):
            return True
    return False


def _add(items: list[dict[str, Any]], name: str, text: str, kind: str, factor: float) -> None:
    items.append({"name": name, "tokens": tokens.estimate_tokens(text, factor), "kind": kind})


def _count_mcp(path: Path) -> int:
    text = read_capped(path)
    if text is None:
        return 0
    try:
        data = json.loads(text)
    except ValueError:
        return 0
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    return len(servers) if isinstance(servers, dict) else 0


def _scan_dir(
    items: list[dict[str, Any]],
    folder: Path,
    pattern: str,
    kind: str,
    factor: float,
    *,
    gate: str | None,
    referenced: list[str],
    head_only: bool = False,
) -> None:
    for path in sorted(folder.glob(pattern)):
        text = read_capped(path)
        if text is None:
            continue
        meta, body = frontmatter(text)
        if gate and gate in meta and not _matches(_globs(meta[gate]), referenced):
            continue
        if head_only:
            text = "\n".join(f"{k}: {v}" for k, v in meta.items())
        _add(items, path.name if kind != "skill" else path.parent.name, text, kind, factor)


def host_context(
    host: str,
    root: Path,
    cwd: Path,
    *,
    factor: float = 1.0,
    referenced: list[str] | None = None,
    mcp_tokens: int = MCP_SERVER_TOKENS,
) -> list[dict[str, Any]]:
    """Return always-on context items for `host` ('claude' or 'copilot')."""
    refs = referenced or []
    items: list[dict[str, Any]] = []
    mcp_files: list[Path] = []
    if host == "claude":
        cdir = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
        singles = [cdir / "CLAUDE.md", root / "CLAUDE.md", root / "CLAUDE.local.md", root / ".claude" / "CLAUDE.md"]
        if cwd != root:
            singles.append(cwd / "CLAUDE.md")
        for path in singles:
            text = read_capped(path)
            if text is not None:
                _add(items, str(path), text, "instructions", factor)
        _scan_dir(items, root / ".claude" / "rules", "*.md", "rules", factor, gate="paths", referenced=refs)
        for base in (cdir, root / ".claude"):
            _scan_dir(items, base / "skills", "*/SKILL.md", "skill", factor, gate=None, referenced=refs, head_only=True)
            _scan_dir(items, base / "agents", "*.md", "agent", factor, gate=None, referenced=refs, head_only=True)
        mcp_files = [root / ".mcp.json", Path.home() / ".claude.json"]
    else:
        chome = Path(os.environ.get("COPILOT_HOME") or Path.home() / ".copilot")
        for path in (root / "AGENTS.md", root / ".github" / "copilot-instructions.md"):
            text = read_capped(path)
            if text is not None:
                _add(items, str(path), text, "instructions", factor)
        _scan_dir(
            items, root / ".github" / "instructions", "*.instructions.md", "rules", factor,
            gate="applyTo", referenced=refs,
        )
        _scan_dir(items, root / ".github" / "agents", "*.md", "agent", factor, gate=None, referenced=refs, head_only=True)
        mcp_files = [chome / "mcp-config.json"]
    servers = sum(_count_mcp(p) for p in mcp_files)
    if servers:
        items.append({"name": f"{servers} MCP server(s) (est.)", "tokens": servers * mcp_tokens, "kind": "mcp"})
    return items
