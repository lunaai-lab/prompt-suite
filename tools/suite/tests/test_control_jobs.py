"""Tests for the Mission Control job runner and action catalogue."""

from __future__ import annotations

import subprocess
import sys
import threading
import unittest
from unittest import mock

from _helpers import FakeProc, wait_idle, which_patch

from promptsuite import launcher, registry
from promptsuite.control import jobs


class TestBuildCommand(unittest.TestCase):
    def test_suite_actions(self) -> None:
        base = launcher.module_argv("promptsuite")
        self.assertEqual(
            jobs.build_command("install", {"dry_run": True, "force": True, "tools": ["telemetry", "shield"]}),
            [*base, "install", "--installer", "auto", "--dry-run", "--force", "--only", "telemetry,shield"],
        )
        self.assertEqual(
            jobs.build_command("upgrade", {"source": "github", "version": "v1.2.3", "repo": "lunacloud-ai-dev/prompt-suite", "apply": True, "installer": "uv"}),
            [*base, "upgrade", "--github", "v1.2.3", "--repo", "lunacloud-ai-dev/prompt-suite", "--installer", "uv", "--apply"],
        )
        with mock.patch.dict("os.environ", {"PROMPTSUITE_REPO": "org/fork"}):
            self.assertEqual(
                jobs.build_command("install", {"source": "github", "repo": "org/fork"})[len(base) :][:4],
                ["install", "--github", "--repo", "org/fork"],
            )
        self.assertEqual(
            jobs.build_command("install", {"source": "github"})[len(base) :][:3], ["install", "--github", "--installer"]
        )
        self.assertEqual(
            jobs.build_command("install", {"source": "path", "from": "/tmp/bundle"})[len(base) :][:3],
            ["install", "--from", "/tmp/bundle"],
        )
        self.assertEqual(
            jobs.build_command("init", {"apply": True, "claude": True, "prune": True, "target": "project", "tools": "library"}),
            [*base, "init", "--apply", "--claude", "--prune", "--target", "project", "--only", "library"],
        )
        self.assertEqual(jobs.build_command("on", {"guard": True}), [*base, "on", "--guard"])
        self.assertEqual(jobs.build_command("off"), [*base, "off"])

    def test_uninstall_confirmation(self) -> None:
        with self.assertRaises(jobs.ActionError):
            jobs.build_command("uninstall", {})
        ok = jobs.build_command("uninstall", {"confirm": True, "copilot": True, "keep_packages": True, "installer": "pip"})
        self.assertIn("--keep-packages", ok)
        self.assertIn("pip", ok)
        self.assertNotIn("--purge", ok)
        with self.assertRaises(jobs.ActionError):
            jobs.build_command("uninstall", {"purge": True, "confirm": True})
        with self.assertRaises(jobs.ActionError):
            jobs.build_command("uninstall", {"purge": True, "confirm": "delete"})
        purge = jobs.build_command("uninstall", {"purge": True, "confirm": "DELETE"})
        self.assertEqual(purge[-2:], ["--purge", "--yes"])

    def test_rejects_bad_input(self) -> None:
        bad = [
            ("rm", {}),
            ("install", {"source": "ftp"}),
            ("install", {"source": "path", "from": "-rf"}),
            ("install", {"source": "path", "from": "https://evil.example/bundle.tar.gz"}),
            ("install", {"source": "path", "from": "/tmp/../etc"}),
            ("install", {"source": "path", "from": "..\\evil"}),
            ("install", {"source": "path"}),
            ("install", {"source": "github", "version": "1; rm"}),
            ("install", {"source": "github", "version": "1.2.3\n"}),
            ("install", {"source": "github", "repo": "nope"}),
            ("install", {"source": "github", "repo": "attacker/evil"}),
            ("install", {"installer": "conda"}),
            ("install", {"tools": "telemetry;ls"}),
            ("install", {"tools": "telemetry\n"}),
            ("install", {"tools": "ghost"}),
            ("install", {"tools": 5}),
            ("init", {"target": "etc"}),
            ("config", {"key": "nope"}),
            ("config", {"key": "compact.preset", "value": "wild"}),
            ("config", {"key": "estimate.warn_pct", "value": "abc"}),
            ("config", {"key": "estimate.warn_pct", "value": "500"}),
            ("config", {"key": "library.prefix", "value": "a b"}),
            ("config", {"key": "library.prefix", "value": "-evil"}),
            ("config", {"key": "library.prefix", "value": "pl-\n"}),
            ("config", {"key": "library.prefix", "value": 3}),
        ]
        for action, params in bad:
            with self.subTest(action=action, params=params), self.assertRaises(jobs.ActionError):
                jobs.build_command(action, params)
        with self.assertRaises(jobs.ActionError):
            jobs.build_command("on", params=[1])  # type: ignore[arg-type]

    def test_config_commands(self) -> None:
        with which_patch(side_effect=lambda n: f"/bin/{n}"):
            self.assertEqual(
                jobs.build_command("config", {"key": "shield.tool_action", "value": "deny"}),
                [*registry.tool_argv("shield"), "config", "tool-action", "deny"],
            )
            self.assertEqual(
                jobs.build_command("config", {"key": "estimate.warn_pct", "value": " 80 "}),
                [*registry.tool_argv("estimate"), "config", "warn-pct", "80"],
            )
            self.assertEqual(
                jobs.build_command("config", {"key": "library.sync_apply"}),
                [*registry.tool_argv("library"), "sync", "--apply"],
            )
            self.assertEqual(
                jobs.build_command("config", {"key": "library.prefix", "value": ""})[-1], ""
            )
        with which_patch(return_value=None), self.assertRaises(jobs.ActionError):
            jobs.build_command("config", {"key": "compact.ste", "value": "on"})

    def test_describe_fields(self) -> None:
        fields = jobs.describe_fields()
        self.assertEqual(fields["shield.preset"]["options"], ["safe", "balanced", "strict"])
        self.assertIsNone(fields["telemetry.budget_daily"]["options"])
        self.assertTrue(fields["library.sync_apply"]["button"])


class TestJobRunner(unittest.TestCase):
    def test_runs_streams_and_finishes(self) -> None:
        runner = jobs.JobRunner(popen=lambda *a, **k: FakeProc(["one", "two\n"], code=0))
        self.assertEqual(runner.snapshot()["job"], None)
        job = runner.start("on", {})
        self.assertEqual(job["state"], "running")
        wait_idle(runner)
        snap = runner.snapshot(tail=10)
        self.assertEqual(snap["job"]["state"], "done")
        self.assertEqual(snap["log"], ["one", "two"])
        self.assertFalse(runner.cancel())

    def test_failure_state_and_log_ring(self) -> None:
        lines = [f"l{i}" for i in range(jobs.LOG_LIMIT + 5)]
        runner = jobs.JobRunner(popen=lambda *a, **k: FakeProc(lines, code=3))
        runner.start("off", {})
        wait_idle(runner)
        snap = runner.snapshot()
        self.assertEqual(snap["job"]["state"], "failed")
        self.assertEqual(snap["job"]["returncode"], 3)
        self.assertEqual(len(snap["log"]), jobs.LOG_LIMIT)
        self.assertEqual(snap["log"][-1], lines[-1])

    def test_one_at_a_time_and_cancel(self) -> None:
        proc = FakeProc(["working"], block=True)
        runner = jobs.JobRunner(popen=lambda *a, **k: proc)
        runner.start("on", {})
        with self.assertRaises(jobs.JobBusyError):
            runner.start("off", {})
        self.assertTrue(runner.cancel())
        wait_idle(runner)
        self.assertEqual(runner.snapshot()["job"]["state"], "cancelled")
        self.assertTrue(proc.terminated)
        # a new job may start afterwards
        runner._popen = lambda *a, **k: FakeProc([])
        runner.start("on", {})

    def test_kill_after_grace(self) -> None:
        proc = mock.Mock()
        proc.poll.return_value = None
        runner = jobs.JobRunner()
        runner._kill(proc)
        proc.kill.assert_called_once()
        done = mock.Mock()
        done.poll.return_value = 0
        runner._kill(done)
        done.kill.assert_not_called()

    def test_popen_failure_and_bad_action(self) -> None:
        def boom(*a: object, **k: object) -> None:
            raise OSError("nope")

        runner = jobs.JobRunner(popen=boom)
        with self.assertRaises(jobs.ActionError):
            runner.start("on", {})
        with self.assertRaises(jobs.ActionError):
            runner.start("zzz", {})
        self.assertFalse(runner.running())

    def test_real_subprocess(self) -> None:
        runner = jobs.JobRunner()
        with mock.patch.object(jobs, "build_command", return_value=[sys.executable, "-c", "print('hi')"]):
            runner.start("on", {})
        done = threading.Event()

        def wait() -> None:
            while runner.running():
                runner.wait_for_change(-1, 0.05)
            done.set()

        threading.Thread(target=wait, daemon=True).start()
        self.assertTrue(done.wait(20))
        self.assertEqual(runner.snapshot()["log"], ["hi"])
        self.assertEqual(subprocess.DEVNULL, subprocess.DEVNULL)


if __name__ == "__main__":
    unittest.main()
