"""`--version`, `--info`, `uninstall`, and migrating hooks that still call the removed `promptsuite_telemetry` command."""
import json
import os
import sqlite3
from pathlib import Path
from unittest import mock

import recording_on  # noqa: F401
from test_features import SandboxCase

from promptsuite_telemetry import __version__, cli, db, info

STATUSLINE = {"type": "command", "command": "python3 -m promptsuite_telemetry statusline"}


class VersionInfoTests(SandboxCase):
    def test_version_without_database(self):
        rc, out, _ = self.run_cli(["--version"])
        self.assertEqual(rc, 0)
        self.assertIn(f"promptsuite-telemetry {__version__}", out)
        self.assertIn("no database yet", out)
        self.assertFalse(Path(db.db_path()).exists())  # read-only: nothing created

    def test_version_with_current_and_old_schema(self):
        self.run_cli(["init"])
        self.assertIn(f"database schema: {db.SCHEMA_VERSION} (current)", self.run_cli(["-V"])[1])
        conn = sqlite3.connect(db.db_path())
        conn.execute("PRAGMA user_version=5")
        conn.close()
        self.assertIn("5 (upgrades to", self.run_cli(["--version"])[1])
        conn = sqlite3.connect(db.db_path())
        conn.execute(f"PRAGMA user_version={db.SCHEMA_VERSION + 1}")
        conn.close()
        self.assertIn("newer than", self.run_cli(["--version"])[1])

    def test_version_with_unreadable_database(self):
        Path(db.db_path()).parent.mkdir(parents=True)
        Path(db.db_path()).write_text("not a database")
        self.assertIn("unreadable", self.run_cli(["--version"])[1])

    def test_info_empty_install(self):
        rc, out, _ = self.run_cli(["--info"])
        self.assertEqual(rc, 0)
        for want in ("Install", "package:", "not created yet", "Claude Code: not installed",
                     "Copilot CLI: not installed", "not set"):
            self.assertIn(want, out)

    def test_info_with_data_hooks_and_anchor(self):
        self.run_cli(["init", "--apply"])
        conn = db.connect()
        db.upsert_session(conn, "s1", "claude-code", "2026-01-01T00:00:00Z", username="ann")
        db.upsert_session(conn, "s2", "copilot-cli", "2026-01-02T00:00:00Z", username="bob")
        for i, (sid, client) in enumerate((("s1", "claude-code"), ("s2", "copilot-cli"))):
            conn.execute("INSERT INTO prompts(prompt_id, session_id, client, started_at, status, kind) "
                         "VALUES(?,?,?,?,'done','user')", (f"p{i}", sid, client, f"2026-01-0{i + 1}T00:00:00Z"))
        conn.close()
        self.run_cli(["anchor", "set", "--file", str(self.tmp / "a" / "anchors.jsonl")])
        self.run_cli(["anchor"])
        rc, out, _ = self.run_cli(["--info"])
        self.assertEqual(rc, 0)
        self.assertIn("prompts:     2", out)
        self.assertIn("users:       2", out)
        self.assertIn("claude-code, copilot-cli", out)
        self.assertIn("Claude Code: installed", out)
        self.assertIn("Copilot CLI: installed", out)
        self.assertIn("last anchor: #2", out)
        data = json.loads(self.run_cli(["--info", "--json"])[1])
        self.assertEqual(data["stats"]["prompts"], 2)
        self.assertEqual(data["schema_version"], db.SCHEMA_VERSION)
        self.assertTrue(data["database_bytes"] > 0)

    def test_info_partial_unreadable_and_odd_states(self):
        self.settings.parent.mkdir(parents=True)
        self.settings.write_text(json.dumps({"hooks": {"Stop": cli.CLAUDE_HOOKS["hooks"]["Stop"]}}))
        self.copilot.parent.mkdir(parents=True)
        self.copilot.write_text("{bad")
        out = self.run_cli(["--info"])[1]
        self.assertIn("Claude Code: partial (missing", out)
        self.assertIn("Copilot CLI: unreadable", out)
        # a database that is not SQLite: info still answers
        Path(db.db_path()).parent.mkdir(parents=True, exist_ok=True)
        Path(db.db_path()).write_text("junk")
        self.assertIn("unreadable", self.run_cli(["--info"])[1])
        # old schema without integrity_log: sealed shows as n/a
        Path(db.db_path()).unlink()
        conn = sqlite3.connect(db.db_path())
        conn.executescript("CREATE TABLE prompts(prompt_id, started_at, client); CREATE TABLE sessions(username);")
        conn.close()
        self.assertIn("n/a (older schema)", self.run_cli(["--info"])[1])

    def test_info_jsonl_store_and_human_sizes(self):
        with mock.patch.dict(os.environ, {"PROMPTSUITE_TELEMETRY_STORE": "jsonl"}):
            self.assertIsNone(info.collect()["stats"])
        self.assertEqual(info.human(10), "10 B")
        self.assertEqual(info.human(2048), "2.0 KB")
        self.assertEqual(info.human(5 * 1024 ** 3), "5.0 GB")
        self.assertEqual(info.human(5 * 1024 ** 4), "5120.0 GB")

    def test_info_anchor_with_nothing_written_and_file_stat_error(self):
        self.run_cli(["anchor", "set", "--file", str(self.tmp / "anchors.jsonl")])
        self.assertIn("none written yet", self.run_cli(["--info"])[1])
        with mock.patch.object(info.os.path, "getsize", side_effect=OSError):
            self.assertEqual(info._size("x"), 0)


class UninstallTests(SandboxCase):
    def test_removes_only_ours_and_keeps_data(self):
        self.run_cli(["init", "--apply"])
        data = json.loads(self.settings.read_text())
        own = {"type": "command", "command": "notify-send done"}
        data["hooks"]["Stop"][0]["hooks"].append(own)  # shared group with ours
        data["hooks"]["PreToolUse"] = [{"matcher": "Bash", "hooks": [own]}]
        data["statusLine"] = STATUSLINE
        data["model"] = "opus"
        self.settings.write_text(json.dumps(data))
        rc, out, _ = self.run_cli(["uninstall"])
        self.assertEqual(rc, 0)
        after = json.loads(self.settings.read_text())
        self.assertEqual(after, {"model": "opus", "hooks": {"Stop": [{"hooks": [own]}],
                                                              "PreToolUse": [{"matcher": "Bash", "hooks": [own]}]}})
        self.assertFalse(self.copilot.exists())
        self.assertTrue(Path(db.db_path()).exists())
        self.assertIn("Data kept", out)
        self.assertIn(" pip uninstall promptsuite-telemetry", out)
        baks = list(self.settings.parent.glob("settings.json.bak-*"))
        self.assertEqual(len(baks), 1)
        if os.name != "nt":
            import stat

            self.assertEqual(stat.S_IMODE(baks[0].stat().st_mode), 0o600)
        # second run: nothing left to remove, nothing rewritten
        rc, out, _ = self.run_cli(["uninstall"])
        self.assertEqual(rc, 0)
        self.assertEqual(out.count("no promptsuite-telemetry hooks found"), 2)

    def test_only_installed_tool_and_scope_flags(self):
        self.run_cli(["init", "--apply"])
        self.run_cli(["uninstall", "--copilot"])
        self.assertFalse(self.copilot.exists())
        self.assertIn("hooks", json.loads(self.settings.read_text()))
        self.run_cli(["uninstall", "--claude"])
        self.assertNotIn("hooks", json.loads(self.settings.read_text()))

    def test_missing_files_are_fine(self):
        rc, out, _ = self.run_cli(["uninstall"])
        self.assertEqual(rc, 0)
        self.assertEqual(out.count("no promptsuite-telemetry hooks found"), 2)

    def test_foreign_copilot_entries_and_wrapper_statusline_survive(self):
        self.run_cli(["init", "--apply"])
        cfg = json.loads(self.copilot.read_text())
        own = {"type": "command", "exec": "audit", "args": []}
        cfg["hooks"]["agentStop"].append(own)
        cfg["hooks"]["other"] = [own]
        self.copilot.write_text(json.dumps(cfg))
        data = json.loads(self.settings.read_text())
        data["statusLine"] = {"type": "command", "command": "sh -c 'python3 -m promptsuite_telemetry statusline; date'"}
        self.settings.write_text(json.dumps(data))
        rc, out, _ = self.run_cli(["uninstall"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(self.copilot.read_text()),
                         {"version": 1, "hooks": {"agentStop": [own], "other": [own]}})
        self.assertIn("through a script", out)
        self.assertIn("statusLine", json.loads(self.settings.read_text()))

    def test_unreadable_file_fails_and_keeps_everything(self):
        self.settings.parent.mkdir(parents=True)
        self.settings.write_text("{bad")
        self.run_cli(["init"])
        rc, out, err = self.run_cli(["uninstall", "--purge", "--yes"])
        self.assertEqual(rc, 1)
        self.assertIn("not changed", err)
        self.assertTrue(Path(db.db_path()).exists())  # data untouched when hooks could not be removed
        self.assertEqual(self.settings.read_text(), "{bad")
        self.copilot.parent.mkdir(parents=True)
        self.copilot.write_text("[]")
        self.settings.write_text("{}")
        self.assertEqual(self.run_cli(["uninstall"])[0], 1)

    def test_purge_needs_confirmation(self):
        self.run_cli(["init"])
        with mock.patch("sys.stdin.isatty", return_value=False):
            rc, out, _ = self.run_cli(["uninstall", "--purge"])
        self.assertEqual(rc, 0)
        self.assertIn("audit evidence", out)
        self.assertIn("Data kept (no confirmation", out)
        self.assertTrue(Path(db.db_path()).exists())
        with mock.patch("sys.stdin.isatty", return_value=True), mock.patch("builtins.input", return_value="no"):
            self.run_cli(["uninstall", "--purge"])
        self.assertTrue(Path(db.db_path()).exists())
        with mock.patch("sys.stdin.isatty", return_value=True), mock.patch("builtins.input", side_effect=EOFError):
            self.run_cli(["uninstall", "--purge"])
        self.assertTrue(Path(db.db_path()).exists())
        with mock.patch("sys.stdin.isatty", return_value=True), mock.patch("builtins.input", return_value="DELETE"):
            rc, out, _ = self.run_cli(["uninstall", "--purge"])
        self.assertIn("Data deleted", out)
        self.assertFalse(Path(db.home()).exists())

    def test_purge_refuses_unsafe_home_and_keeps_data(self):
        self.run_cli(["init"])
        with mock.patch.object(cli, "_unsafe_purge_home", return_value="refusing to purge home: x"):
            rc, _, err = self.run_cli(["uninstall", "--purge", "--yes"])
        self.assertEqual(rc, 1)
        self.assertIn("refusing to purge home", err)
        self.assertTrue(Path(db.db_path()).exists())

    def test_purge_deletes_only_known_files(self):
        self.run_cli(["init"])
        home = Path(db.home())
        (home / "prompts.jsonl.imported").write_text("x")
        (home / "otel" / "copilot-cli.jsonl").write_text("x")
        (home / "mine.txt").write_text("keep")
        rc, out, _ = self.run_cli(["uninstall", "--purge", "--yes"])
        self.assertEqual(rc, 0)
        self.assertEqual([p.name for p in home.iterdir()], ["mine.txt"])
        rc, out, _ = self.run_cli(["uninstall", "--purge", "--yes"])
        self.assertIn("nothing to delete", out)

    def test_purge_unlink_error_is_reported(self):
        self.run_cli(["init"])
        with mock.patch.object(cli.os, "unlink", side_effect=OSError("busy")):
            rc, _, err = self.run_cli(["uninstall", "--purge", "--yes"])
        self.assertEqual(rc, 0)
        self.assertIn("could not delete", err)


class AliasRemovedTests(SandboxCase):
    def test_no_console_script(self):
        text = (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text()
        # No console scripts at all: hooks run `python -m promptsuite_telemetry`, never an .exe launcher.
        self.assertNotIn("[project.scripts]", text)


class EnvBypassTests(SandboxCase):
    def test_promptsuite_telemetry_env_bypass_skips_hook_and_db(self):
        import io
        import sys

        self.run_cli(["on"])
        from promptsuite_telemetry import hook, settings
        self.assertFalse(settings.env_bypass())
        for val in ("0", "false", "OFF", "no"):
            with mock.patch.dict(os.environ, {"PROMPTSUITE_TELEMETRY": val}):
                self.assertTrue(settings.env_bypass())
                with mock.patch.object(sys, "stdin", io.StringIO('{"hook_event_name":"UserPromptSubmit","prompt":"hi"}')):
                    self.assertEqual(hook.run(["claude"]), 0)
        self.assertFalse(Path(db.db_path()).exists())
