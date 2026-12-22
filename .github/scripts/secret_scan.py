"""Secret scan over every tracked file (stdlib only, no network).

Runs in every repo, because GitHub's own secret scanning is a paid product on private repos.
It looks for well-known credential formats only, so it is a safety net, not a full replacement:
it does not read git history. Findings never print the value.
Exceptions: "secret_exceptions" in .github/repo-standard.json, {"path/prefix": "reason"}.
Managed by lunacloud-repo-template. Run: python3 -I .github/scripts/secret_scan.py [root]
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

CONFIG = Path(".github") / "repo-standard.json"
MAX_BYTES = 2_000_000
PATTERNS = {
    "private key": r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----",
    "GitHub token": r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{60,})",
    "AWS access key": r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b",
    "Anthropic key": r"\bsk-ant-[A-Za-z0-9_-]{32,}",
    "OpenAI key": r"\bsk-(?:proj|svcacct|admin)-[A-Za-z0-9_-]{32,}",
    "Google API key": r"\bAIza[A-Za-z0-9_-]{35}",
    "Slack token": r"\bxox[abeoprs]-[A-Za-z0-9-]{20,}",
    "Stripe live key": r"\b[rs]k_live_[A-Za-z0-9]{20,}",
    "npm token": r"\bnpm_[A-Za-z0-9]{36}\b",
    "PyPI token": r"\bpypi-AgEI[A-Za-z0-9_-]{50,}",
}
COMPILED = {name: re.compile(pattern) for name, pattern in PATTERNS.items()}


def scan_text(text: str) -> list[tuple[int, str]]:
    return [
        (number, name)
        for number, line in enumerate(text.splitlines(), start=1)
        for name, pattern in COMPILED.items()
        if pattern.search(line)
    ]


def exceptions(root: Path) -> tuple[str, ...]:
    path = root / CONFIG
    if not path.is_file():
        return ()
    listed: dict[str, str] = json.loads(path.read_text(encoding="utf-8")).get(
        "secret_exceptions", {}
    )
    if not all(listed.values()) or "" in listed:
        raise SystemExit(f"{CONFIG}: every secret exception needs a path and a reason")
    return tuple(listed)


def main(argv: list[str]) -> int:
    root = Path(argv[1]) if len(argv) > 1 else Path(".")
    skip = exceptions(root)
    out = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z"], capture_output=True, text=True, check=True
    ).stdout
    count = 0
    for name in filter(None, out.split("\0")):
        path = root / name
        if name.startswith(skip) or path.is_symlink() or not path.is_file():
            continue
        if path.stat().st_size > MAX_BYTES:
            continue
        for line, kind in scan_text(path.read_text(encoding="utf-8", errors="ignore")):
            print(f"::error file={name},line={line}::possible {kind}; revoke it, then remove it")
            count += 1
    print(f"secret scan: {count} finding(s)")
    return 1 if count else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
