"""Claude Code Stop hook: run the repository's unit tests before Claude stops.

Runs the repo-level guardrail tests (scripts/tests) and the unit tests of every
tool under tools/<name>/tests. Uses pytest when it is installed and falls back
to the stdlib unittest runner otherwise (pytest is optional, never required).
Output is printed only when something fails.

Exit codes (as used by Claude Code):
  0  tests passed, or this hook already continued once (stop_hook_active)
  1  tests failed; .claude/settings.json turns this into exit 2, which blocks the
     stop and feeds this output back to Claude

Stdlib only. Commands are passed as argument lists (no shell).
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TIMEOUT_SECONDS = 900
TAIL_LINES = 60


def read_payload() -> dict:
    try:
        data = json.load(sys.stdin)
    except (ValueError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def suites() -> list[tuple[str, Path]]:
    """Return (label, working directory) for every test suite in the repo."""
    found: list[tuple[str, Path]] = []
    scripts_tests = ROOT / "scripts" / "tests"
    if scripts_tests.is_dir():
        found.append(("scripts", ROOT))
    tools = ROOT / "tools"
    if tools.is_dir():
        for tool in sorted(p for p in tools.iterdir() if p.is_dir()):
            if (tool / "tests").is_dir():
                found.append((f"tools/{tool.name}", tool))
    return found


def have_pytest() -> bool:
    """True when pytest is importable by this interpreter."""
    return importlib.util.find_spec("pytest") is not None


def test_command(test_dir: str) -> list[str]:
    """Use pytest when installed, else the stdlib unittest runner."""
    if have_pytest():
        return [sys.executable, "-m", "pytest", "-q", test_dir]
    return [sys.executable, "-m", "unittest", "discover", "-s", test_dir]


def run_suite(label: str, cwd: Path) -> tuple[bool, str]:
    """Run one suite. Returns (passed, combined output)."""
    test_dir = "scripts/tests" if label == "scripts" else "tests"
    command = test_command(test_dir)
    try:
        result = subprocess.run(
            command,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False, f"timed out after {TIMEOUT_SECONDS} seconds"
    except OSError as exc:
        return False, f"could not start tests: {exc}"
    output = (result.stdout or "") + (result.stderr or "")
    return result.returncode == 0, output


def main() -> int:
    payload = read_payload()
    if payload.get("stop_hook_active"):
        # Claude already continued because of this hook. Let it stop so a
        # persistent failure cannot loop forever.
        return 0

    failures: list[tuple[str, str]] = []
    for label, cwd in suites():
        passed, output = run_suite(label, cwd)
        if not passed:
            failures.append((label, output))

    if not failures:
        return 0

    lines = [
        f"Stop blocked: {len(failures)} test suite(s) failed. "
        "Fix the failures below, then try to finish again.",
    ]
    for label, output in failures:
        tail = output.rstrip().splitlines()[-TAIL_LINES:]
        lines.append("")
        lines.append(f"--- {label} ---")
        lines.extend(tail)
    sys.stderr.write("\n".join(lines) + "\n")
    return 1


if __name__ == "__main__":
    sys.exit(main())
