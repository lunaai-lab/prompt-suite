"""Tests for the vendored hook launcher helper."""

from __future__ import annotations

import contextlib
import io
import json
import os
import runpy
import sys
import tempfile
import unittest
from unittest import mock

from promptsuite_flightlog import launcher

NAME = "promptsuite-flightlog"
MODULE = "promptsuite_flightlog"


class LauncherTests(unittest.TestCase):
    def test_python_exe_and_py_cmd(self) -> None:
        exe, args = launcher.exec_hook(MODULE, "claude")
        self.assertTrue(os.path.isabs(exe))
        self.assertEqual(args, launcher.module_args(MODULE, "hook", "claude"))
        self.assertEqual(launcher.module_argv(MODULE, "x")[1:], launcher.module_args(MODULE, "x"))
        with mock.patch.object(launcher.sys, "executable", ""), mock.patch.object(launcher.os, "name", "posix"):
            self.assertEqual(launcher.python_exe(), "python3")
        with mock.patch.object(launcher.sys, "executable", ""), mock.patch.object(launcher.os, "name", "nt"):
            self.assertEqual(launcher.python_exe(), "python")
        with mock.patch.object(launcher.os, "name", "nt"), mock.patch.object(launcher, "python_exe", return_value="C:\\Py 3\\python.exe"):
            cmd = launcher.py_cmd(MODULE, "status", "a b")
            self.assertTrue(cmd.startswith("& 'C:\\Py 3\\python.exe'"))
            self.assertIn("'a b'", cmd)
        with mock.patch.object(launcher.os, "name", "posix"), mock.patch.object(launcher.sys, "executable", "/usr/bin/python3"):
            self.assertIn(" promptsuite_flightlog status", launcher.localize("python -m promptsuite_flightlog status"))

    def test_classify_and_dead_interpreters(self) -> None:
        exe, args = launcher.exec_hook(MODULE, "claude")
        cur = {"command": exe, "args": args}
        shell_new = {"command": launcher.shell_join([exe, *args])}
        self.assertEqual(launcher.classify_hook(cur, "claude", MODULE), "current")
        self.assertEqual(launcher.classify_hook(shell_new, "claude", MODULE), "current")
        self.assertIsNone(launcher.classify_hook({"command": "other", "args": ["hook", "claude"]}, "claude", MODULE))
        self.assertIsNone(launcher.classify_hook({"command": f"/x/bin/{NAME} hook claude"}, "claude", MODULE))
        self.assertIsNone(launcher.classify_hook("nope", "claude", MODULE))
        self.assertIsNone(launcher.classify_hook({"exec": exe, "args": args}, "copilot", MODULE))
        self.assertIsNone(launcher.classify_hook({"exec": "/usr/bin/ruby", "args": ["-m", MODULE, "hook", "copilot"]}, "copilot", MODULE))

        with tempfile.TemporaryDirectory() as td:
            gone = os.path.join(td, "gone", "python.exe")
            path = os.path.join(td, "h.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "hooks": {
                            "x": [
                                {"exec": gone, "args": ["-m", MODULE]},
                                {"exec": gone, "args": ["-m", MODULE]},
                                {"exec": sys.executable, "args": []},
                                {"command": f"{gone} -m {MODULE} statusline"},
                            ]
                        }
                    },
                    f,
                )
            self.assertEqual(launcher.dead_interpreters(path, os.path.join(td, "missing.json")), [gone])

    def test_shell_join_quotes_spaces(self) -> None:
        with mock.patch.object(launcher.os, "name", "posix"):
            self.assertTrue(launcher.shell_join(["a b", "-m", "x"]).startswith("'a b'"))
        with mock.patch.object(launcher.os, "name", "nt"):
            self.assertTrue(launcher.shell_join(["a b", "-m", "x"]).startswith('"a b"'))

    def test_windows_copilot_hooks(self) -> None:
        with mock.patch.object(launcher.os, "name", "nt"):
            self.assertTrue(launcher.use_powershell())
            e = launcher.copilot_hook_entry(MODULE, "preToolUse")
            self.assertEqual(launcher.classify_hook(e, "copilot", MODULE), "current")
        with mock.patch.object(launcher.os, "name", "posix"):
            self.assertFalse(launcher.use_powershell())
            e = launcher.copilot_hook_entry(MODULE, "preToolUse", timeout=9)
            self.assertEqual(e["timeoutSec"], 9)

        exe, args = launcher.exec_hook(MODULE, "copilot", "preToolUse")
        hooks = {
            "preToolUse": [{"type": "command", "exec": exe, "args": args}],
            "sessionStart": [{"type": "command", "powershell": "Write-Host hi"}],
            "bad": "weird",
        }
        with mock.patch.object(launcher, "use_powershell", return_value=False):
            self.assertFalse(launcher.modernize_entry({"exec": exe, "args": args}, "copilot", MODULE))
        with mock.patch.object(launcher, "use_powershell", return_value=True):
            self.assertFalse(launcher.modernize_entry("x", "copilot", MODULE))
            self.assertFalse(launcher.modernize_entry({"exec": exe, "args": ["-m", "other"]}, "copilot", MODULE))
            self.assertEqual(launcher.modernize_hooks_map("x", "copilot", MODULE), [])
            self.assertEqual(launcher.modernize_hooks_map(hooks, "claude", MODULE), [])
            self.assertEqual(launcher.modernize_hooks_map(hooks, "copilot", MODULE), ["preToolUse"])
            self.assertEqual(launcher.modernize_hooks_map(hooks, "copilot", MODULE), [])

        gone = os.path.join(tempfile.gettempdir(), "gone dir", "python.exe")
        with tempfile.TemporaryDirectory() as d:
            alive = os.path.join(d, "python.exe")
            open(alive, "w").close()
            cfg = os.path.join(d, "h.json")
            with open(cfg, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "hooks": {
                            "a": [{"powershell": launcher.ps_command(gone, ["-m", "x"])}],
                            "b": [{"powershell": launcher.ps_command(alive, ["-m", "x"])}],
                            "c": [{"powershell": "Write-Host hi"}],
                            "d": [{"powershell": launcher.ps_command(gone, ["-m", "x"])}],
                        }
                    },
                    f,
                )
            self.assertEqual(launcher.dead_interpreters(cfg), [gone])


class SafeStartTests(unittest.TestCase):
    """Commands never import from the folder they start in, and old entries are upgraded."""

    def _args(self, version: tuple[int, int], user_site: bool) -> list[str]:
        with mock.patch.object(launcher.sys, "version_info", version), mock.patch.object(
            launcher.site, "ENABLE_USER_SITE", user_site
        ):
            return launcher.module_args(MODULE, "hook", "claude")

    def test_flags_per_python_version(self) -> None:
        tail = [MODULE, "hook", "claude"]
        self.assertEqual(self._args((3, 11), True), ["-E", "-P", "-m", *tail])
        self.assertEqual(self._args((3, 10), False), ["-I", "-m", *tail])
        script = os.path.join(os.path.dirname(os.path.abspath(launcher.__file__)), "safe_run.py")
        self.assertEqual(self._args((3, 10), True), ["-E", script, *tail])

    def test_every_written_form_is_current(self) -> None:
        exe = launcher.python_exe()
        for args in (self._args((3, 11), True), self._args((3, 10), False), self._args((3, 10), True)):
            for hook in (
                {"command": exe, "args": args},
                {"command": launcher.shell_join([exe, *args])},
                {"powershell": launcher.ps_command(exe, args)},
            ):
                with self.subTest(hook=hook):
                    self.assertEqual(launcher.classify_hook(hook, "claude", MODULE), "current")
                    self.assertFalse(launcher.modernize_entry(hook, "claude", MODULE))
            self.assertTrue(launcher.runs_module([exe, *args], MODULE))
        self.assertFalse(launcher.runs_module([exe, "-c", MODULE], MODULE))
        self.assertFalse(launcher.runs_module([], MODULE))

    def test_missing_safe_run_script_is_outdated(self) -> None:
        hook = {"command": launcher.python_exe(), "args": ["-E", "/gone/safe_run.py", MODULE, "hook", "claude"]}
        self.assertEqual(launcher.classify_hook(hook, "claude", MODULE), "outdated")
        self.assertTrue(launcher.modernize_entry(hook, "claude", MODULE))
        self.assertEqual(hook["args"], launcher.module_args(MODULE, "hook", "claude"))

    def test_old_entries_are_rewritten_in_place(self) -> None:
        exe, args = launcher.exec_hook(MODULE, "claude")
        foreign = {"type": "command", "command": "mine"}
        wrapper = {"command": f"sh -c 'python3 -m {MODULE} hook claude; date'"}
        hooks = {
            "A": [{"matcher": "x", "hooks": [foreign, {"command": "/old/python3", "args": ["-m", MODULE, "hook", "claude"], "timeout": 5}]}],
            "B": [{"hooks": [{"command": f"/old/python3 -m {MODULE} hook claude"}]}],
            "C": [{"hooks": [dict(wrapper)]}, "odd", {"hooks": 3}],
            "D": "odd",
        }
        self.assertEqual(launcher.modernize_hooks_map(hooks, "claude", MODULE), ["A", "B"])
        self.assertEqual(hooks["A"], [{"matcher": "x", "hooks": [foreign, {"command": exe, "args": args, "timeout": 5}]}])
        self.assertEqual(hooks["B"][0]["hooks"][0]["command"], launcher.shell_join([exe, *args]))
        self.assertEqual(hooks["C"][0]["hooks"], [wrapper])  # hand-written: reported, never rewritten
        self.assertEqual(launcher.classify_hook(wrapper, "claude", MODULE), "outdated")
        self.assertEqual(launcher.modernize_hooks_map(hooks, "claude", MODULE), [])

    def test_mixed_shapes_are_left_alone(self) -> None:
        text = f"python3 -m {MODULE} hook claude"
        for hook in ({"command": text, "args": []}, {"command": text, "args": ["x"]}):
            before = dict(hook)
            self.assertFalse(launcher.modernize_entry(hook, "claude", MODULE))
            self.assertEqual(hook, before)

    def test_old_powershell_entry_keeps_its_event(self) -> None:
        hook = {"powershell": f"& 'C:\\O''B\\python.exe' -m {MODULE} hook copilot preToolUse", "timeoutSec": 5}
        self.assertTrue(launcher.modernize_entry(hook, "copilot", MODULE))
        exe, args = launcher.exec_hook(MODULE, "copilot", "preToolUse")
        self.assertEqual(hook, {"powershell": launcher.ps_command(exe, args), "timeoutSec": 5})

    def test_statusline(self) -> None:
        old = {"statusLine": {"type": "command", "command": f"/old/python3 -m {MODULE} statusline"}}
        self.assertEqual(launcher.classify_statusline(old["statusLine"], MODULE), "outdated")
        self.assertTrue(launcher.modernize_statusline(old, MODULE))
        self.assertEqual(old["statusLine"]["command"], launcher.shell_join(launcher.module_argv(MODULE, "statusline")))
        self.assertFalse(launcher.modernize_statusline(old, MODULE))
        mixed = {"statusLine": {"command": f"cat | python3 -m {MODULE} statusline"}}
        self.assertFalse(launcher.modernize_statusline(mixed, MODULE))
        self.assertIsNone(launcher.classify_statusline({"command": "other"}, MODULE))
        self.assertIsNone(launcher.classify_statusline(None, MODULE))

    def test_safe_run_drops_its_own_folder_from_the_path(self) -> None:
        script = os.path.join(os.path.dirname(os.path.abspath(launcher.__file__)), "safe_run.py")
        path = [os.path.dirname(script), *sys.path]
        out = io.StringIO()
        with mock.patch.object(sys, "path", path), mock.patch.object(sys, "argv", [script, MODULE, "--version"]):
            with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as done:
                runpy.run_path(script, run_name="__main__")
            self.assertNotEqual(path[0], os.path.dirname(script))
        self.assertIn(done.exception.code, (0, None))
        self.assertIn(NAME, out.getvalue())

