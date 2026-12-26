"""Offline file, directory, stdin, and git-staged scanner with text/JSON/SARIF output."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from . import __version__, rules, safe_git
from .safe_print import one_line

_SKIP_DIRS = {
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".mypy_cache",
    ".ruff_cache",
    ".pytest_cache",
    "dist",
    "build",
}
_MAX_FILE_BYTES = 5 * 1024 * 1024
_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def _is_binary_bytes(sample: bytes) -> bool:
    return b"\x00" in sample


def scan_file(path: Path, cfg: dict[str, Any], *, display_path: str | None = None) -> list[rules.Finding]:
    """Scan a single UTF-8 text file, skipping binaries and oversized files."""
    try:
        st = path.stat()
        if st.st_size > _MAX_FILE_BYTES:
            return []
        with path.open("rb") as f:
            head = f.read(8192)
            if _is_binary_bytes(head):
                return []
            rest = f.read()
    except OSError:
        return []
    text = (head + rest).decode("utf-8", errors="replace")
    return rules.scan_text(text, cfg, path=display_path or str(path))


def scan_paths(targets: list[str], cfg: dict[str, Any]) -> tuple[list[rules.Finding], int]:
    """Scan a list of file or directory paths recursively. Returns (findings, files_scanned)."""
    findings: list[rules.Finding] = []
    scanned = 0
    for raw in targets:
        p = Path(raw)
        if p.is_file():
            scanned += 1
            findings.extend(scan_file(p, cfg, display_path=raw))
        elif p.is_dir():
            for root, dirs, files in os.walk(p):
                dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS)
                for fname in sorted(files):
                    fpath = Path(root) / fname
                    scanned += 1
                    findings.extend(scan_file(fpath, cfg, display_path=str(fpath)))
        else:
            raise FileNotFoundError(f"path not found: {raw}")
    return findings, scanned


def parse_staged_diff(diff_text: str) -> list[tuple[str, int, str]]:
    """Parse `git diff --cached -U0` into (path, line_no, added_line_text) tuples."""
    entries: list[tuple[str, int, str]] = []
    current_path: str | None = None
    line_no = 0
    for line in diff_text.splitlines():
        if line.startswith("+++ "):
            target = line[4:].strip()
            if target == "/dev/null":
                current_path = None
            elif target.startswith("b/"):
                current_path = target[2:]
            else:
                current_path = target
            continue
        m = _HUNK_RE.match(line)
        if m:
            line_no = int(m.group(1))
            continue
        if current_path is None:
            continue
        if line.startswith("+") and not line.startswith("+++"):
            entries.append((current_path, line_no, line[1:]))
            line_no += 1
    return entries


def scan_staged(cfg: dict[str, Any], *, cwd: str | None = None) -> tuple[list[rules.Finding], int]:
    """Scan added lines in git's staged index (`git diff --cached -U0`)."""
    base = safe_git.command(cwd)
    if base is None:
        raise RuntimeError("cannot run git safely here: git is missing, or its config could not be read or switched off")
    proc = subprocess.run(
        [*base, "diff", *safe_git.DIFF_FLAGS, "--cached", "-U0", "--no-color"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        env=safe_git.environment(),
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "git diff --cached failed")
    added = parse_staged_diff(proc.stdout)
    findings: list[rules.Finding] = []
    seen_files: set[str] = set()
    for path, lineno, text in added:
        seen_files.add(path)
        for f in rules.scan_text(text, cfg, path=path):
            findings.append(
                rules.Finding(
                    rule_id=f.rule_id,
                    category=f.category,
                    severity=f.severity,
                    label=f.label,
                    description=f.description,
                    start=f.start,
                    end=f.end,
                    line=lineno,
                    column=f.column,
                    fingerprint=f.fingerprint,
                    path=path,
                )
            )
    return findings, len(seen_files)


def format_text(findings: list[rules.Finding]) -> str:
    """Format findings as concise human-readable lines without exposing raw secrets."""
    if not findings:
        return "No findings."
    lines = []
    for f in findings:
        loc = f"{f.path}:{f.line}:{f.column}" if f.path else f"stdin:{f.line}:{f.column}"
        lines.append(one_line(f"{loc} [{f.severity.upper()}] {f.rule_id} ({f.label}) fp={f.fingerprint} - {f.description}"))
    return "\n".join(lines)


def format_json(findings: list[rules.Finding], *, files_scanned: int = 0) -> str:
    """Format findings as JSON."""
    payload = {
        "total": len(findings),
        "files_scanned": files_scanned,
        "findings": [f.to_dict() for f in findings],
    }
    return json.dumps(payload, indent=2)


def format_sarif(findings: list[rules.Finding]) -> str:
    """Format findings as SARIF 2.1.0 for GitHub Code Scanning and CI tools."""
    rules_seen: dict[str, dict[str, Any]] = {}
    results: list[dict[str, Any]] = []
    for f in findings:
        if f.rule_id not in rules_seen:
            rules_seen[f.rule_id] = {
                "id": f.rule_id,
                "name": f.label,
                "shortDescription": {"text": f.description},
                "defaultConfiguration": {"level": "error" if f.severity == "high" else "warning"},
                "properties": {"category": f.category},
            }
        results.append(
            {
                "ruleId": f.rule_id,
                "level": "error" if f.severity == "high" else "warning",
                "message": {"text": f"{f.description} (fingerprint: {f.fingerprint})"},
                "partialFingerprints": {"primaryLocationLineHash": f.fingerprint},
                "locations": [
                    {
                        "physicalLocation": {
                            "artifactLocation": {"uri": (f.path or "stdin").replace("\\", "/")},
                            "region": {
                                "startLine": max(1, f.line),
                                "startColumn": max(1, f.column),
                            },
                        }
                    }
                ],
            }
        )
    sarif = {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "promptsuite-shield",
                        "version": __version__,
                        "rules": list(rules_seen.values()),
                    }
                },
                "results": results,
            }
        ],
    }
    return json.dumps(sarif, indent=2)
