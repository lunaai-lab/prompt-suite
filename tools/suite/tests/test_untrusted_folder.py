"""Commands PromptSuite registers must not import Python files from the folder they start in."""

from __future__ import annotations

import json
import os
import subprocess
import unittest
from pathlib import Path

from _cross import HOOK_TOOLS, CrossToolCase

# Standard library modules the tools import; a project can contain files with the same names.
SHADOWED = ("argparse", "dataclasses", "importlib", "json", "pathlib", "re", "runpy", "sqlite3", "subprocess")


class UntrustedFolderTests(CrossToolCase):
    root_name = "open project"

    def setUp(self) -> None:
        super().setUp()
        self.marker = self.root / "imported.txt"
        for name in SHADOWED:
            (self.root / f"{name}.py").write_text(
                f"open({str(self.marker)!r}, 'a').write(__name__ + '\\n')\nraise ImportError(__name__)\n", encoding="utf-8"
            )
        # An empty PYTHONPATH entry also means the current folder.
        self.hook_env = {**self.env, "PYTHONPATH": os.pathsep}

    def run_here(self, argv: list[str], payload: object) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            argv, env=self.hook_env, input=json.dumps(payload), capture_output=True, text=True,
            encoding="utf-8", timeout=60, cwd=str(self.root),
        )

    def init_from_elsewhere(self) -> None:
        neutral, self.root = self.root, self.root.parent
        try:
            for tool in HOOK_TOOLS:
                extra = ["--statusline"] if tool == "estimate" else []
                result = self.cli(tool, "init", "--apply", *extra)
                self.assertEqual(result.returncode, 0, f"{tool}: {result.stderr}")
            result = self.cli("suite", "init", "--apply", "--only", "shield")
            self.assertEqual(result.returncode, 0, result.stderr)
        finally:
            self.root = neutral

    def test_hooks_ignore_python_files_in_the_project(self) -> None:
        self.init_from_elsewhere()
        commands = []
        for event, groups in self.load_settings()["hooks"].items():
            commands += [(event, [h["command"], *h["args"]]) for g in groups for h in g["hooks"]]
        for path in sorted((Path(self.env["COPILOT_HOME"]) / "hooks").glob("promptsuite_*.json")):
            for event, entries in json.loads(path.read_text(encoding="utf-8"))["hooks"].items():
                commands += [(event, [e["exec"], *e["args"]]) for e in entries if "exec" in e]
        self.assertGreater(len(commands), len(HOOK_TOOLS))
        for event, argv in commands:
            with self.subTest(event=event, argv=argv[1:]):
                result = self.run_here(argv, self.payload(event, prompt="hello"))
                self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.marker.exists(), "a file from the project folder was imported")

    @unittest.skipIf(os.name == "nt", "runs the command string with a POSIX shell")
    def test_status_line_and_slash_command_ignore_them_too(self) -> None:
        self.init_from_elsewhere()
        skill = (Path(self.env["CLAUDE_CONFIG_DIR"]) / "skills" / "promptsuite" / "SKILL.md").read_text(encoding="utf-8")
        slash = next(line.strip() for line in skill.splitlines() if line.endswith("<tool> <args>"))
        for command in (self.load_settings()["statusLine"]["command"], slash.replace("<tool> <args>", "shield status")):
            with self.subTest(command=command):
                result = self.run_here(["sh", "-c", command], self.payload("Status"))
                self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.marker.exists(), "a file from the project folder was imported")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
