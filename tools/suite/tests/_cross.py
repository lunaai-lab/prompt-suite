"""Subprocess harness for cross-tool integration tests.

Runs the real CLI entry points of every Python tool (shield, compact, estimate, telemetry,
library, suite) as child processes against an isolated HOME and data dirs. Tools are reached
through `python -c "... main()"` so the tests do not depend on console scripts being installed.
"""

from __future__ import annotations

import atexit
import functools
import json
import os
import shutil
import subprocess
import tempfile
import unittest
import venv
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parents[2]
PACKAGES = ("suite", "telemetry", "compact", "library", "shield", "estimate", "flightlog")
HOOK_TOOLS = ("telemetry", "compact", "shield", "estimate", "flightlog")
# A syntactically valid AWS key id from the AWS docs; never a real credential.
FAKE_SECRET = "AKIA" + "IOSFODNN7EXAMPLE"


@functools.lru_cache(maxsize=1)
def tools_python() -> str:
    """Interpreter of a venv that sees every tool's source folder, like an installed suite.

    Hooks ignore PYTHONPATH, so the packages have to be on the interpreter's own path.
    """
    root = tempfile.mkdtemp(prefix="ps-tools-")
    atexit.register(shutil.rmtree, root, ignore_errors=True)
    venv.create(root, symlinks=os.name != "nt", with_pip=False)
    python = Path(root) / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    where = "import sysconfig; print(sysconfig.get_path('purelib'))"
    site_dir = subprocess.run([str(python), "-I", "-c", where], capture_output=True, text=True, check=True).stdout.strip()
    (Path(site_dir) / "tools.pth").write_text("".join(f"{TOOLS_DIR / p}\n" for p in PACKAGES), encoding="utf-8")
    return str(python)


def make_env(root: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("PROMPTSUITE_")}
    env.update(
        HOME=str(root / "home"),
        USERPROFILE=str(root / "home"),
        XDG_DATA_HOME=str(root / "xdg"),
        CLAUDE_CONFIG_DIR=str(root / "claude"),
        COPILOT_HOME=str(root / "copilot"),
        PROMPTSUITE_HOME=str(root / "suite"),
        PROMPTSUITE_TELEMETRY_HOME=str(root / "tel"),
        PROMPTSUITE_COMPACT_HOME=str(root / "cmp"),
        PROMPTSUITE_LIBRARY_HOME=str(root / "lib"),
        PROMPTSUITE_SHIELD_HOME=str(root / "shield"),
        PROMPTSUITE_ESTIMATE_HOME=str(root / "est"),
        PROMPTSUITE_FLIGHTLOG_HOME=str(root / "fl"),
        PYTHONIOENCODING="utf-8",
    )
    env.pop("PROMPTSUITE_TELEMETRY_USER", None)
    return env


class CrossToolCase(unittest.TestCase):
    """Isolated environment plus helpers to invoke tool CLIs and run installed hook chains."""

    root_name = "root"

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve() / self.root_name
        (self.root / "home").mkdir(parents=True)
        self.env = make_env(self.root)
        self.settings = self.root / "claude" / "settings.json"

    def cli(
        self, tool: str, *args: str, stdin: str | None = None, env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        mod = "promptsuite" if tool == "suite" else f"promptsuite_{tool}"
        code = f"from {mod}.cli import main; raise SystemExit(main())"
        return subprocess.run(
            [tools_python(), "-c", code, *args],
            env=env or self.env,
            input=stdin,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
            cwd=str(self.root),
        )

    def init_all(self, *flags: str) -> None:
        for tool in HOOK_TOOLS:
            result = self.cli(tool, "init", "--claude", "--apply", *flags)
            self.assertEqual(result.returncode, 0, f"{tool}: {result.stderr}")

    def enable_all(self) -> None:
        for tool in HOOK_TOOLS:
            result = self.cli(tool, "on")
            self.assertEqual(result.returncode, 0, f"{tool}: {result.stderr}")

    def load_settings(self) -> dict[str, Any]:
        data: dict[str, Any] = json.loads(self.settings.read_text(encoding="utf-8"))
        return data

    def hook_commands(self, event: str) -> list[str]:
        out = []
        for group in self.load_settings().get("hooks", {}).get(event, []):
            for hook in group.get("hooks", []):
                out.append(self.label(hook))
        return out

    @staticmethod
    def label(hook: dict[str, Any]) -> str:
        """`promptsuite-<tool>` for a `<python> ... promptsuite_<tool> hook ...` hook, else its command."""
        for arg in hook.get("args") or []:
            if arg.startswith("promptsuite_"):
                return str(arg).replace("_", "-", 1)
        return str(hook["command"])

    def run_chain(self, event: str, payload: Any, raw: str | None = None) -> dict[str, subprocess.CompletedProcess[str]]:
        """Run every installed hook for `event` the way the host does: argv from settings, JSON on stdin."""
        results: dict[str, subprocess.CompletedProcess[str]] = {}
        body = raw if raw is not None else json.dumps(payload)
        for group in self.load_settings()["hooks"][event]:
            for hook in group["hooks"]:
                tool = self.label(hook).removeprefix("promptsuite-")
                # Exactly what the host runs: the absolute interpreter from the config, its flags and the module.
                results[tool] = subprocess.run(
                    [hook["command"], *hook["args"]],
                    env=self.env,
                    input=body,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=60,
                    cwd=str(self.root),
                )
        return results

    def payload(self, event: str, **extra: Any) -> dict[str, Any]:
        return {
            "session_id": "sess-1",
            "cwd": str(self.root),
            "transcript_path": str(self.root / "t.jsonl"),
            "hook_event_name": event,
            **extra,
        }

    def all_file_text(self) -> str:
        chunks = []
        for path in self.root.rglob("*"):
            if path.is_file():
                chunks.append(path.read_bytes().decode("utf-8", "replace"))
        return "\n".join(chunks)
