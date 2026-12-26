"""`/promptsuite` skill files and `promptsuite run <tool>` dispatch (no console scripts)."""

from __future__ import annotations

import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _cross import tools_python

from promptsuite import cli, launcher, ops, registry, runner, slash


class SlashTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        patcher = mock.patch.dict(
            os.environ,
            {
                "CLAUDE_CONFIG_DIR": str(self.root / "claude"),
                "COPILOT_HOME": str(self.root / "copilot"),
                "PROMPTSUITE_HOME": str(self.root / "suite"),
            },
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_render_uses_absolute_python_module_and_no_exe(self) -> None:
        text = slash.render("/opt/py/bin/python")
        self.assertIn("name: promptsuite", text)
        flags = " ".join(launcher.module_args("promptsuite", "run"))
        self.assertIn(f"/opt/py/bin/python {flags} <tool> <args>", text)
        self.assertIn(f"allowed-tools: Bash(/opt/py/bin/python {flags}:*)", text)
        self.assertNotIn("router", text.lower())
        self.assertNotIn(".exe", text)
        spaced = slash.render("C:/Program Files/Python/python.exe")
        self.assertIn(f'"C:/Program Files/Python/python.exe" {flags}', spaced)
        self.assertNotIn("allowed-tools", spaced)  # a path with spaces cannot be a safe allow rule

    def test_install_dry_run_and_apply_and_remove(self) -> None:
        planned = slash.install(apply=False)
        self.assertFalse(Path(planned["claude"]).exists())
        written = slash.install()
        self.assertEqual(sorted(written), ["claude", "copilot"])
        self.assertTrue(Path(written["claude"]).is_file())
        self.assertTrue(Path(written["copilot"]).parts[-3:] == ("skills", "promptsuite", "SKILL.md"))
        self.assertEqual(slash.remove(), {"claude": True, "copilot": True})
        self.assertFalse(Path(written["claude"]).parent.exists())
        self.assertEqual(slash.remove(), {"claude": False, "copilot": False})

    def test_remove_keeps_a_users_own_skill(self) -> None:
        path = slash.skill_path("claude")
        path.parent.mkdir(parents=True)
        path.write_text("---\nname: promptsuite\n---\nmine\n", encoding="utf-8")
        self.assertEqual(slash.remove(("claude",)), {"claude": False})
        self.assertTrue(path.exists())

    def test_hosts_for(self) -> None:
        self.assertEqual(slash.hosts_for(False, False), ("claude", "copilot"))
        self.assertEqual(slash.hosts_for(True, False), ("claude",))
        self.assertEqual(slash.hosts_for(False, True), ("copilot",))

    def test_init_apply_writes_the_skill_and_uninstall_removes_it(self) -> None:
        with mock.patch.object(ops, "_run_cmd", return_value={"cmd": [], "returncode": 0, "stdout": "", "stderr": ""}), \
                mock.patch.object(registry, "tool_installed", return_value=True):
            rc, data = ops.run_init(["shield"], apply=True, claude=True, copilot=False)
            self.assertEqual(rc, 0)
            self.assertEqual(list(data["slash_command"]), ["claude"])
            self.assertTrue(slash.skill_path("claude").exists())
            self.assertFalse(slash.skill_path("copilot").exists())
            rc, data = ops.run_init(["shield"], apply=False)
            self.assertIsNone(data["slash_command"])
            rc, data = ops.run_uninstall(["shield"], claude=True, keep_packages=True)
            self.assertTrue(data["slash_command_removed"]["claude"])


class RunTests(unittest.TestCase):
    def run_cli(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(["run", *argv])
        return rc, out.getvalue(), err.getvalue()

    def test_list_and_unknown(self) -> None:
        rc, out, _ = self.run_cli()
        self.assertEqual(rc, 0)
        for word in ("shield", "compact", "python -m promptsuite_shield"):
            self.assertIn(word, out)
        self.assertEqual(self.run_cli("list")[0], 0)
        rc, _, err = self.run_cli("nope")
        self.assertEqual(rc, 2)
        self.assertIn("unknown tool", err)

    def test_router_is_removed(self) -> None:
        rc, _, err = self.run_cli("router", "ste", "on")
        self.assertEqual(rc, 2)
        self.assertIn("removed", err)
        self.assertIn("prompt-router", err)

    def test_dispatches_to_python_dash_m(self) -> None:
        with mock.patch.object(registry, "tool_installed", return_value=True), \
                mock.patch("subprocess.run", return_value=mock.Mock(returncode=0)) as run:
            self.assertEqual(self.run_cli("shield", "status")[0], 0)
            self.assertEqual(run.call_args.args[0], launcher.module_argv("promptsuite_shield", "status"))
            self.assertEqual(run_rc := runner.run_tool("compact", ["--", "config", "show"]), 0)
            self.assertEqual(run.call_args.args[0], launcher.module_argv("promptsuite_compact", "config", "show"))
            self.assertEqual(run_rc, 0)
            self.assertEqual(runner.run_tool("suite", ["status"]), 0)
            self.assertEqual(run.call_args.args[0], launcher.module_argv("promptsuite", "status"))

    def test_mutating_commands_print_the_terminal_command_and_do_not_run(self) -> None:
        with mock.patch.object(registry, "tool_installed", return_value=True), \
                mock.patch("subprocess.run") as run:
            rc, _, err = self.run_cli("compact", "on")
            self.assertEqual(rc, 3)
            self.assertIn(launcher.py_cmd("promptsuite_compact", "on"), err)
            self.assertIn("`!`", err)
            for argv in (("shield", "off"), ("compact", "ste", "on"), ("estimate", "prune", "--older-than", "9"),
                         ("shield", "config", "set"), ("suite", "init")):
                self.assertEqual(self.run_cli(*argv)[0], 3, argv)
            run.assert_not_called()

    def test_printed_command_quotes_arguments(self) -> None:
        with mock.patch("promptsuite.launcher.os.name", "nt"):
            nt_cmd = runner.terminal_command("promptsuite_compact", ["on", "x; calc.exe"])
            self.assertIn("'x; calc.exe'", nt_cmd)
        if os.name == "nt":
            self.skipTest("posix quoting")
        cmd = runner.terminal_command("promptsuite_compact", ["on", "x; rm -rf ~"])
        self.assertIn("'x; rm -rf ~'", cmd)

    def test_is_read_only(self) -> None:
        for args in (
            ["status"],
            ["doctor", "--json"],
            ["config", "show"],
            ["tail", "--limit", "3"],
            ["--version"],
            ["render", "id", "--var", "k=v"],
            ["summary", "--days", "7"],
            ["ste", "status"],
            ["guard", "status"],
            ["calibration", "show"],
            ["scan", "--preset", "strict"],
        ):
            self.assertTrue(runner.is_read_only(args), args)
        for args in (
            [],
            ["on"],
            ["config"],
            ["config", "set", "x"],
            ["prune"],
            ["ste", "on"],
            ["redact", "a.txt", "-o", "b.txt"],
            ["redact", "a.txt"],
            ["calibration", "reset"],
            ["calibration"],
            ["render", "id", "--var-file", "k=/etc/passwd"],
            ["render", "id", "--var-file=k=/etc/passwd"],
            ["render", "id", "--clip"],
            ["summary", "--auto", "md"],
            ["summary", "-o", "/tmp/x"],
            ["summary", "-o/tmp/x"],
            ["summary", "--output=/tmp/x"],
            ["ste", "status", "--model", "opus"],
            ["ste", "status", "--timeout=9"],
            ["guard", "status", "--max-tokens", "999999"],
            ["guard", "status", "--max-tokens=999999"],
            ["guard", "status", "--copy"],
            ["status", "--", "x"],
        ):
            self.assertFalse(runner.is_read_only(args), args)

    def test_missing_tool_and_blocked_suite_commands(self) -> None:
        with mock.patch.object(registry, "tool_installed", return_value=False):
            rc, _, err = self.run_cli("estimate", "on")
        self.assertEqual(rc, 1)
        self.assertIn("not installed", err)
        for blocked in ("install", "uninstall", "upgrade", "control"):
            self.assertEqual(self.run_cli("suite", blocked)[0], 2, blocked)
        self.assertEqual(self.run_cli("suite", "--json", "install")[0], 2)

    def test_oserror_is_reported(self) -> None:
        with mock.patch.object(registry, "tool_installed", return_value=True), \
                mock.patch("subprocess.run", side_effect=OSError("boom")):
            rc, _, err = self.run_cli("shield", "status")
        self.assertEqual(rc, 127)
        self.assertIn("boom", err)

    def test_real_dispatch_runs_a_tool_module(self) -> None:
        # The child is real: an interpreter that has the tools runs `promptsuite_library --version`.
        with mock.patch("sys.executable", tools_python()), mock.patch.object(registry, "tool_installed", return_value=True):
            rc, _, _ = self.run_cli("library", "--version")
        self.assertEqual(rc, 0)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
