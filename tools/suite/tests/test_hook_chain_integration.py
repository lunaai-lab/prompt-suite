"""Cross-tool hook chains, install/uninstall round-trips, and CLI contracts.

Everything here runs the real tool CLIs as subprocesses; see `_cross.py`.
"""

from __future__ import annotations

import json
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from _cross import FAKE_SECRET, HOOK_TOOLS, CrossToolCase, tools_python


def db_count(path: Path, table: str) -> int:
    conn = sqlite3.connect(path)
    try:
        return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
    finally:
        conn.close()


class TestInstallRoundTrip(CrossToolCase):
    def test_all_tools_share_one_settings_file_without_clobbering(self) -> None:
        self.settings.parent.mkdir(parents=True)
        foreign = {
            "model": "opus",
            "hooks": {"UserPromptSubmit": [{"hooks": [{"type": "command", "command": "my-linter"}]}]},
        }
        self.settings.write_text(json.dumps(foreign), encoding="utf-8")
        self.init_all()
        cmds = self.hook_commands("UserPromptSubmit")
        self.assertEqual(cmds[0], "my-linter")
        for tool in HOOK_TOOLS:
            self.assertEqual(cmds.count(f"promptsuite-{tool}"), 1, tool)
        self.assertEqual(self.load_settings()["model"], "opus")

    def test_init_is_idempotent(self) -> None:
        self.init_all()
        first = self.settings.read_text(encoding="utf-8")
        self.init_all()
        self.assertEqual(self.settings.read_text(encoding="utf-8"), first)

    def test_uninstall_removes_only_own_hooks_and_is_repeatable(self) -> None:
        self.settings.parent.mkdir(parents=True)
        self.settings.write_text(
            json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "keep-me"}]}]}}),
            encoding="utf-8",
        )
        self.init_all()
        for tool in HOOK_TOOLS:
            result = self.cli(tool, "uninstall")
            self.assertEqual(result.returncode, 0, f"{tool}: {result.stderr}")
        hooks = self.load_settings().get("hooks", {})
        remaining = [h["command"] for g in hooks.get("Stop", []) for h in g["hooks"]]
        self.assertEqual(remaining, ["keep-me"])
        self.assertNotIn("PreToolUse", hooks)
        for tool in HOOK_TOOLS:  # second uninstall is a clean no-op
            self.assertEqual(self.cli(tool, "uninstall").returncode, 0, tool)

    def test_uninstall_keeps_a_timestamped_backup(self) -> None:
        self.init_all()
        self.cli("shield", "uninstall")
        backups = list(self.settings.parent.glob("settings.json.bak-*"))
        self.assertTrue(backups)

    def test_corrupt_settings_is_never_overwritten(self) -> None:
        self.settings.parent.mkdir(parents=True)
        self.settings.write_text("{not json", encoding="utf-8")
        for tool in HOOK_TOOLS:
            result = self.cli(tool, "init", "--claude", "--apply")
            self.assertNotEqual(result.returncode, 0, tool)
            self.assertEqual(self.settings.read_text(encoding="utf-8"), "{not json", tool)

    def test_dry_run_init_writes_nothing(self) -> None:
        for tool in HOOK_TOOLS:
            self.assertEqual(self.cli(tool, "init", "--claude").returncode, 0, tool)
        self.assertFalse(self.settings.exists())

    def test_copilot_hooks_round_trip(self) -> None:
        for tool in HOOK_TOOLS:
            result = self.cli(tool, "init", "--copilot", "--apply")
            self.assertEqual(result.returncode, 0, f"{tool}: {result.stderr}")
        files = [p for p in (self.root / "copilot").rglob("*.json") if "hook" in str(p).lower()]
        self.assertTrue(files, "no Copilot hook files written")
        text = "\n".join(p.read_text(encoding="utf-8") for p in files)
        for tool in HOOK_TOOLS:
            self.assertIn(f"promptsuite_{tool}", text)
        for tool in HOOK_TOOLS:
            self.assertEqual(self.cli(tool, "uninstall").returncode, 0, tool)
        for path in files:
            if path.exists():
                self.assertNotIn("promptsuite-", path.read_text(encoding="utf-8"))


class TestPromptChain(CrossToolCase):
    def setUp(self) -> None:
        super().setUp()
        self.init_all()
        self.enable_all()

    def test_benign_prompt_is_silent_everywhere_and_recorded(self) -> None:
        results = self.run_chain("UserPromptSubmit", self.payload("UserPromptSubmit", prompt="hello world"))
        self.assertEqual(set(results), set(HOOK_TOOLS))
        for tool, res in results.items():
            self.assertEqual((res.returncode, res.stdout.strip()), (0, ""), f"{tool}: {res.stderr}")
        self.assertEqual(db_count(self.root / "tel" / "promptsuite-telemetry.db", "prompts"), 1)
        self.assertEqual(db_count(self.root / "est" / "promptsuite-estimate.db", "estimates"), 1)

    def test_secret_prompt_is_blocked_by_shield_only_and_never_stored(self) -> None:
        prompt = f"my key is {FAKE_SECRET}"
        results = self.run_chain("UserPromptSubmit", self.payload("UserPromptSubmit", prompt=prompt))
        decision = json.loads(results["shield"].stdout)
        self.assertEqual(decision["decision"], "block")
        self.assertNotIn(FAKE_SECRET, results["shield"].stdout)
        for tool in ("telemetry", "compact", "estimate", "flightlog"):
            self.assertEqual(results[tool].returncode, 0, tool)
            self.assertNotIn("block", results[tool].stdout, tool)
        self.assertNotIn(FAKE_SECRET, self.all_file_text())

    def test_pretooluse_chain_composes_compaction_and_guardrail(self) -> None:
        def pre(command: str) -> dict[str, object]:
            res = self.run_chain(
                "PreToolUse", self.payload("PreToolUse", tool_name="Bash", tool_input={"command": command})
            )
            return {t: (json.loads(r.stdout) if r.stdout.strip() else None) for t, r in res.items()}

        safe = pre("ls")
        self.assertIn(" promptsuite_compact run", json.dumps(safe["compact"]))
        self.assertIsNone(safe["shield"])
        risky = pre("rm -rf /")
        hso = risky["shield"]["hookSpecificOutput"]  # type: ignore[index]
        self.assertEqual(hso["permissionDecision"], "ask")

    def test_every_hook_fails_open_on_garbage_input(self) -> None:
        for event in ("UserPromptSubmit", "PreToolUse", "Stop"):
            for raw in ("", "not json", "[]", '{"prompt": 5}', "\x00\xff"):
                for tool, res in self.run_chain(event, None, raw=raw).items():
                    with self.subTest(event=event, tool=tool, raw=raw):
                        self.assertEqual(res.returncode, 0, res.stderr)
                        self.assertNotIn("Traceback", res.stderr)

    def test_corrupt_databases_do_not_break_hooks(self) -> None:
        for tool, name in (("tel", "promptsuite-telemetry"), ("est", "promptsuite-estimate"), ("cmp", "promptsuite-compact"), ("fl", "index")):
            (self.root / tool).mkdir(exist_ok=True)
            (self.root / tool / f"{name}.db").write_bytes(b"garbage, not a sqlite file" * 10)
        results = self.run_chain("UserPromptSubmit", self.payload("UserPromptSubmit", prompt="hello"))
        for tool, res in results.items():
            self.assertEqual(res.returncode, 0, f"{tool}: {res.stderr}")
            self.assertNotIn("Traceback", res.stderr, tool)

    def test_off_switches_silence_shield_but_leave_hooks_installed(self) -> None:
        self.assertEqual(self.cli("shield", "off").returncode, 0)
        prompt = f"key {FAKE_SECRET}"
        res = self.run_chain("UserPromptSubmit", self.payload("UserPromptSubmit", prompt=prompt))
        self.assertEqual(res["shield"].stdout.strip(), "")
        self.assertIn("promptsuite-shield", self.hook_commands("UserPromptSubmit"))


class TestPathsAndConcurrency(CrossToolCase):
    root_name = "wörk dir ü"  # spaces and non-ASCII, as on Windows profiles and macOS volumes

    def test_hooks_work_under_spaces_and_unicode_paths(self) -> None:
        self.init_all()
        self.enable_all()
        prompt = f"key {FAKE_SECRET}"
        results = self.run_chain("UserPromptSubmit", self.payload("UserPromptSubmit", prompt=prompt))
        self.assertEqual(json.loads(results["shield"].stdout)["decision"], "block")
        for tool, res in results.items():
            self.assertEqual(res.returncode, 0, f"{tool}: {res.stderr}")
        self.assertTrue((self.root / "tel" / "promptsuite-telemetry.db").exists())

    def test_parallel_hook_invocations_do_not_lose_or_corrupt_rows(self) -> None:
        self.init_all()
        self.enable_all()
        n = 8

        def fire(i: int) -> dict[str, int]:
            payload = self.payload("UserPromptSubmit", prompt=f"prompt number {i}", session_id=f"s{i}")
            return {t: r.returncode for t, r in self.run_chain("UserPromptSubmit", payload).items()}

        with ThreadPoolExecutor(max_workers=n) as pool:
            codes = list(pool.map(fire, range(n)))
        for per_run in codes:
            self.assertEqual(set(per_run.values()), {0}, per_run)
        self.assertEqual(db_count(self.root / "tel" / "promptsuite-telemetry.db", "prompts"), n)
        self.assertEqual(db_count(self.root / "est" / "promptsuite-estimate.db", "estimates"), n)
        verify = self.cli("telemetry", "verify")
        self.assertEqual(verify.returncode, 0, verify.stdout + verify.stderr)
        verify_fl = self.cli("flightlog", "verify")
        self.assertEqual(verify_fl.returncode, 0, verify_fl.stdout + verify_fl.stderr)


class TestCliContracts(CrossToolCase):
    STATUS_KEYS = {
        "telemetry": {"recording", "storage"},
        "compact": {"enabled", "preset", "hooks", "version"},
        "shield": {"enabled", "preset", "fail_closed", "tool_action", "version"},
        "estimate": {"enabled", "preset", "thresholds", "version"},
        "flightlog": {"enabled", "preset", "fail_closed", "version"},
        "library": {"templates", "prefix", "version"},
    }

    def test_status_json_shapes_are_stable(self) -> None:
        for tool, keys in self.STATUS_KEYS.items():
            res = self.cli(tool, "status", "--json")
            self.assertEqual(res.returncode, 0, f"{tool}: {res.stderr}")
            data = json.loads(res.stdout)
            self.assertLessEqual(keys, set(data), tool)

    def test_unknown_subcommand_exits_2_and_version_exits_0(self) -> None:
        for tool in (*self.STATUS_KEYS, "suite"):
            self.assertEqual(self.cli(tool, "no-such-command").returncode, 2, tool)
            res = self.cli(tool, "--version")
            self.assertEqual(res.returncode, 0, tool)
            self.assertTrue(res.stdout.startswith("promptsuite" if tool == "suite" else f"promptsuite-{tool}"), res.stdout)

    def test_all_tool_versions_match_the_suite(self) -> None:
        versions = {
            self.cli(t, "--version").stdout.split()[1] for t in (*self.STATUS_KEYS, "suite")
        }
        self.assertEqual(len(versions), 1, versions)

    def test_suite_status_json_lists_every_tool(self) -> None:
        res = self.cli("suite", "status", "--json")
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertEqual(
            set(data["tools"]), {"telemetry", "compact", "library", "shield", "estimate", "flightlog"}
        )

    def test_json_stdout_is_pure_json_even_with_stderr_noise(self) -> None:
        for tool in self.STATUS_KEYS:
            res = self.cli(tool, "status", "--json")
            json.loads(res.stdout)  # no banner or log text mixed into stdout


class TestMissionControlRealCli(CrossToolCase):
    """The Mission Control job runner driving real tool CLIs (not fakes)."""

    def setUp(self) -> None:
        super().setUp()
        # The suite finds tools with an import check in this process, which cannot see the test
        # venv, so report them as installed and start jobs with the venv's interpreter.
        from unittest import mock

        for patcher in (
            mock.patch("promptsuite.registry.tool_installed", return_value=True),
            mock.patch("sys.executable", tools_python()),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_job(self, action: str, params: dict[str, object]) -> dict[str, object]:
        import os
        from unittest import mock

        from _helpers import wait_idle

        from promptsuite.control import jobs

        with mock.patch.dict(os.environ, self.env):
            runner = jobs.JobRunner()
            runner.start(action, params)
            wait_idle(runner)
            snap: dict[str, object] = runner.snapshot()
        return snap

    def test_config_action_changes_real_tool_state(self) -> None:
        snap = self.run_job("config", {"key": "shield.tool_action", "value": "deny"})
        self.assertEqual(snap["job"]["state"], "done", snap)  # type: ignore[index]
        status = json.loads(self.cli("shield", "status", "--json").stdout)
        self.assertEqual(status["tool_action"], "deny")

    def test_failing_cli_surfaces_as_failed_job_with_log(self) -> None:
        missing = str(self.root / "no-such-bundle")
        snap = self.run_job("install", {"source": "path", "from": missing})
        self.assertEqual(snap["job"]["state"], "failed", snap)  # type: ignore[index]
        self.assertNotEqual(snap["job"]["returncode"], 0)  # type: ignore[index]
        self.assertTrue(snap["log"])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
