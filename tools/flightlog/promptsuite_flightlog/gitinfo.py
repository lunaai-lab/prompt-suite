"""Local-only git checkpoints and workspace file hashing (zero network operations)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from . import redact, safe_git


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _resolve_git_dir(repo_root: Path) -> Path | None:
    dot_git = repo_root / ".git"
    if dot_git.is_dir():
        return dot_git
    if dot_git.is_file():
        text = (_read_text(dot_git) or "").strip()
        if text.startswith("gitdir:"):
            raw = text.removeprefix("gitdir:").strip()
            target = Path(raw)
            return target if target.is_absolute() else (repo_root / target).resolve()
    return None


def _read_ref_sha(git_dir: Path, ref: str) -> str | None:
    ref_file = git_dir / ref
    if ref_file.is_file():
        raw = _read_text(ref_file)
        return raw.strip() or None if raw is not None else None
    packed = git_dir / "packed-refs"
    if packed.is_file():
        text = _read_text(packed) or ""
        for line in text.splitlines():
            if not line or line.startswith(("#", "^")):
                continue
            parts = line.split(" ", 1)
            if len(parts) == 2 and parts[1].strip() == ref:
                return parts[0].strip()
    return None


def read_git_meta(cwd: str | None) -> dict[str, Any]:
    """Read repo name, branch, and HEAD SHA directly from `.git` without spawning git."""
    if not cwd:
        return {"repo_root": None, "repo": None, "branch": None, "head": None}
    cur = Path(cwd).resolve()
    if cur.is_file():
        cur = cur.parent
    for candidate in (cur, *cur.parents):
        git_dir = _resolve_git_dir(candidate)
        if git_dir is None:
            continue
        branch: str | None = None
        head_sha: str | None = None
        head_raw = (_read_text(git_dir / "HEAD") or "").strip()
        if head_raw.startswith("ref:"):
            ref = head_raw.removeprefix("ref:").strip()
            branch = ref.removeprefix("refs/heads/") if ref.startswith("refs/heads/") else ref.rsplit("/", 1)[-1]
            head_sha = _read_ref_sha(git_dir, ref)
        elif head_raw:
            head_sha = head_raw
        return {
            "repo_root": str(candidate),
            "repo": candidate.name,
            "branch": branch,
            "head": head_sha,
        }
    return {"repo_root": None, "repo": Path(cwd).resolve().name, "branch": None, "head": None}


def _run_git(base: list[str], args: list[str], *, runner: Any = subprocess.run) -> str | None:
    try:
        proc = runner(
            [*base, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=2,
            check=False,
            env=safe_git.environment(),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout


def git_checkpoint(
    cwd: str | None,
    *,
    include_diff: bool = False,
    max_diff_bytes: int = 32768,
    runner: Any = subprocess.run,
) -> dict[str, Any]:
    """Capture a local git checkpoint (branch, HEAD, dirty state, diffstat, optional scrubbed diff)."""
    meta = read_git_meta(cwd)
    snap: dict[str, Any] = {
        "repo": meta["repo"],
        "branch": meta["branch"],
        "head": meta["head"],
        "dirty": None,
        "changed_files": [],
        "diff_stat": None,
    }
    root = meta["repo_root"]
    if not root:
        return snap
    base = safe_git.command(root, runner=runner, timeout=2)
    if base is None:
        return snap

    status_out = _run_git(base, ["status", "--porcelain", *safe_git.STATUS_FLAGS], runner=runner)
    if status_out is not None:
        lines = [ln for ln in status_out.splitlines() if ln.strip()]
        snap["dirty"] = bool(lines)
        snap["changed_files"] = [ln[3:].strip() for ln in lines[:50]]

    diff = ["diff", *safe_git.DIFF_FLAGS]
    stat_out = _run_git(base, [*diff, "--stat", "HEAD"], runner=runner)
    if stat_out is None:
        stat_out = _run_git(base, [*diff, "--stat"], runner=runner)
    if stat_out:
        scrubbed_stat, _ = redact.scrub_text(stat_out.strip())
        snap["diff_stat"] = scrubbed_stat[:2000]

    if include_diff:
        diff_out = _run_git(base, [*diff, "--no-color", "HEAD"], runner=runner)
        if diff_out is None:
            diff_out = _run_git(base, [*diff, "--no-color"], runner=runner)
        if diff_out:
            scrubbed, redactions = redact.scrub_text(diff_out)
            encoded = scrubbed.encode("utf-8", "replace")
            truncated = len(encoded) > max_diff_bytes
            if truncated:
                scrubbed = encoded[:max_diff_bytes].decode("utf-8", "ignore")
            snap["diff"] = scrubbed
            snap["diff_truncated"] = truncated
            snap["diff_redactions"] = redactions
    return snap


def hash_workspace_file(path_str: str, cwd: str | None) -> dict[str, Any]:
    """Resolve `path_str` against `cwd` and return `{path, exists, size, sha256}`.

    Paths that resolve outside the repository root (or outside `cwd` when there is
    no repository, or when `cwd` is unknown) are not read: the result carries
    `outside_workspace=True` and no hash, size or existence probe.
    """
    outside: dict[str, Any] = {"path": path_str, "exists": None, "size": None, "sha256": None, "outside_workspace": True}
    if not cwd:
        return outside
    meta = read_git_meta(cwd)
    boundary = Path(meta["repo_root"]).resolve() if meta.get("repo_root") else Path(cwd).expanduser().resolve()
    raw_path = Path(path_str).expanduser()
    candidate = raw_path if raw_path.is_absolute() else (Path(cwd).expanduser() / raw_path)
    resolved = candidate.resolve()  # follows symlinks, so a link pointing outside fails confinement
    if not resolved.is_relative_to(boundary):
        return {**outside, "path": str(candidate)}
    digest, size = redact.sha256_file(resolved)
    return {
        "path": str(resolved),
        "exists": resolved.exists(),
        "size": size,
        "sha256": digest,
    }
