"""Stdlib workflow guard for .github/workflows (no YAML library, no network).

Fails (exit 1) when a workflow:
  - pins an external action to anything but a full 40-hex commit SHA;
  - uses pull_request_target (runs untrusted PR code with secrets);
  - has no top-level `permissions:` block (default token scope is too broad);
  - runs actions/checkout without `persist-credentials: false`.

Line-based on purpose: the workflows in this repo use a small, regular YAML subset.
Run: python3 -I .github/scripts/check_workflows.py [workflow_dir]
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

SHA_PIN = re.compile(r"@[0-9a-f]{40}\b")
USES = re.compile(r"^\s*-?\s*uses:\s*(\S+)")
CHECKOUT = re.compile(r"^\s*-?\s*uses:\s*actions/checkout@")
PERSIST_OFF = re.compile(r"persist-credentials:\s*false\b")
TOP_PERMISSIONS = re.compile(r"^permissions:", re.MULTILINE)
WORKFLOW_CALL = re.compile(r"^\s+workflow_call:", re.MULTILINE)
TRIGGER = re.compile(
    r"^\s+(push|pull_request|pull_request_target|schedule|workflow_dispatch|merge_group):",
    re.MULTILINE,
)
PRT = re.compile(
    r"^\s*pull_request_target\s*:|\[\s*pull_request_target\s*\]|-\s*pull_request_target\s*$",
    re.MULTILINE,
)


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _step_block(lines: list[str], index: int) -> list[str]:
    """Lines of the YAML list item (step) that contains lines[index].

    The item starts at the nearest `- ` line at or above index and ends before the next
    line at the same or lower indent that is not blank or a comment.
    """
    start = index
    while start > 0 and not lines[start].lstrip().startswith("- "):
        start -= 1
    base = _indent(lines[start])
    end = start + 1
    while end < len(lines):
        line = lines[end]
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and _indent(line) <= base:
            break
        end += 1
    return lines[start:end]


def _reusable_only(text: str) -> bool:
    """True for a workflow that is only called (`workflow_call`). Its token scope comes from the
    calling job, and a top-level `permissions:` here would override the caller's grant."""
    return bool(WORKFLOW_CALL.search(text)) and not TRIGGER.search(text)


def check_file(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    problems: list[str] = []
    rel = path.as_posix()
    if PRT.search(text):
        problems.append(f"{rel}: uses pull_request_target (forbidden)")
    if not TOP_PERMISSIONS.search(text) and not _reusable_only(text):
        problems.append(f"{rel}: no top-level `permissions:` block")
    for number, line in enumerate(lines, start=1):
        match = USES.match(line)
        if not match:
            continue
        target = match.group(1).strip("'\"")
        if target.startswith("./"):
            continue
        if not SHA_PIN.search(target):
            problems.append(f"{rel}:{number}: action not pinned to a full commit SHA: {target}")
        if CHECKOUT.match(line):
            block = _step_block(lines, number - 1)
            if not any(PERSIST_OFF.search(b) for b in block):
                problems.append(
                    f"{rel}:{number}: actions/checkout without `persist-credentials: false`"
                )
    return problems


def main(argv: list[str]) -> int:
    root = Path(argv[1]) if len(argv) > 1 else Path(".github/workflows")
    files = sorted([*root.glob("*.yml"), *root.glob("*.yaml")])
    if not files:
        print(f"no workflows found in {root}", file=sys.stderr)
        return 1
    problems: list[str] = []
    for path in files:
        problems.extend(check_file(path))
    for problem in problems:
        print(problem)
    print(f"checked {len(files)} workflow(s): {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
