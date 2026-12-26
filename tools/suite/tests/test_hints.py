"""Hints name the interpreter that is running, not a bare `python` that may be a different install."""

from __future__ import annotations

import os
import shlex
import sys
import unittest
from unittest import mock

from promptsuite import launcher


class LocalizeTests(unittest.TestCase):
    def test_hint_uses_running_interpreter(self) -> None:
        out = launcher.localize("Run `python -m promptsuite_shield on` then `python -m pip uninstall x`")
        self.assertNotIn("`python -m", out)
        self.assertIn(" promptsuite_shield on", out)
        self.assertIn(" pip uninstall x", out)

    def test_path_with_spaces_is_quoted(self) -> None:
        with mock.patch.object(sys, "executable", "/opt/my python/bin/python3"), mock.patch("os.name", "posix"):
            exe = os.path.abspath("/opt/my python/bin/python3")
            self.assertEqual(launcher.py_cmd("promptsuite", "on"), f"'{exe}' {shlex.join(launcher.module_args('promptsuite', 'on'))}")


if __name__ == "__main__":
    unittest.main()


class HookDetectionTests(unittest.TestCase):
    """`status` must recognise the hooks that `init` writes, and flag the ones older versions wrote."""

    def test_old_forms_are_detected_as_outdated(self) -> None:
        from promptsuite import registry

        py = "/Library/Frameworks/Python.framework/Versions/3.14/bin/python3.14"
        for name in ("promptsuite-estimate", "promptsuite-flightlog"):
            mod = name.replace("-", "_")
            cases = [
                ({"type": "command", "command": f"{py} -m {mod} hook claude"}, "claude"),
                ({"type": "command", "command": f"'{py}' -m {mod} hook claude UserPromptSubmit"}, "claude"),
                ({"type": "command", "exec": py, "args": ["-m", mod, "hook", "copilot", "x"]}, "copilot"),
                ({"type": "command", "powershell": f"& '{py}' -m {mod} hook copilot x"}, "copilot"),
                ({"type": "command", "bash": f"{py} -m {mod} hook copilot x"}, "copilot"),
            ]
            for entry, client in cases:
                self.assertEqual(registry._entry_state([entry], client, (name,)), "outdated", entry)
        shield = {"command": f"{py} -m promptsuite_shield hook claude"}
        self.assertIsNone(registry._entry_state([shield], "claude", ("promptsuite-estimate",)))

    def test_current_and_mixed_states(self) -> None:
        from promptsuite import registry

        exe, args = launcher.exec_hook("promptsuite_shield", "claude")
        new, old = {"command": exe, "args": args}, {"command": exe, "args": ["-m", *args[-3:]]}
        names = ("promptsuite-shield",)
        self.assertEqual(registry._entry_state([new], "claude", names), "current")
        self.assertEqual(registry._entry_state([new, old], "claude", names), "outdated")
        self.assertEqual(registry._hook_state(["current", "current"]), "installed")
        self.assertEqual(registry._hook_state(["current", None]), "partial (1/2)")
        self.assertEqual(registry._hook_state([None, None]), "not installed")
        self.assertEqual(registry._hook_state(["current", "outdated"]), registry.OUTDATED_HOOKS)


class ProbeTests(unittest.TestCase):
    def test_failed_probe_never_leaks_a_traceback(self) -> None:
        import subprocess

        from promptsuite import registry

        bad = subprocess.CompletedProcess([], 1, "", "Traceback (most recent call last):\n  boom")
        with mock.patch.object(registry.subprocess, "run", return_value=bad):
            info = registry.probe_cli("compact")
        self.assertNotIn("Traceback", str(info["version"]))
