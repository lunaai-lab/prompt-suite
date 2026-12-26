"""Tests for `init --apply` and the removed route columns."""
import contextlib
import io
import json
import os
import sqlite3
import unittest
from pathlib import Path
from unittest import mock

import recording_on  # noqa: F401  (recording on for hook tests)
from support import HomeCase

from promptsuite_telemetry import cli, db, install, launcher

POSIX = os.name != "nt"


class SandboxCase(HomeCase):
    """Data home, Claude config dir and Copilot home all inside a temp dir."""

    HOME_DIR = "data"

    def extra_env(self):
        return {"CLAUDE_CONFIG_DIR": str(self.tmp / "claude"), "COPILOT_HOME": str(self.tmp / "copilot")}

    def setUp(self):
        super().setUp()
        self.settings = self.tmp / "claude" / "settings.json"
        self.copilot = self.tmp / "copilot" / "hooks" / "promptsuite_telemetry.json"

    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(argv)
        return rc, out.getvalue(), err.getvalue()


class ApplyClaudeTests(SandboxCase):
    def test_creates_settings_and_is_idempotent(self):
        path, added, backup = install.apply_claude()
        self.assertEqual(path, str(self.settings))
        self.assertEqual(added, list(cli.CLAUDE_HOOKS["hooks"]))
        self.assertIsNone(backup)
        self.assertEqual(json.loads(self.settings.read_text()), cli.CLAUDE_HOOKS)
        self.assertEqual(install.apply_claude()[1:], ([], None))

    def test_merges_without_touching_other_settings(self):
        own_stop = {"hooks": [{"type": "command", "command": "notify-send done"}]}
        original = {"model": "opus", "hooks": {"Stop": [own_stop], "PreToolUse": [{"matcher": "Bash", "hooks": []}]}}
        self.settings.parent.mkdir(parents=True)
        self.settings.write_text(json.dumps(original))
        os.chmod(self.settings, 0o640)
        _, added, backup = install.apply_claude()
        merged = json.loads(self.settings.read_text())
        self.assertEqual(merged["model"], "opus")
        self.assertEqual(merged["hooks"]["PreToolUse"], original["hooks"]["PreToolUse"])
        self.assertEqual(merged["hooks"]["Stop"][0], own_stop)  # user's hook kept, first
        self.assertEqual(merged["hooks"]["Stop"][1:], cli.CLAUDE_HOOKS["hooks"]["Stop"])
        self.assertEqual(json.loads(Path(backup).read_text()), original)
        if POSIX:  # Windows has no POSIX modes; ACLs on the profile folder keep files private
            self.assertEqual(os.stat(self.settings).st_mode & 0o777, 0o640)
        self.assertEqual(len(added), 5)

    def test_hand_written_shell_entry_is_not_duplicated(self):
        self.settings.parent.mkdir(parents=True)
        self.settings.write_text(json.dumps({"hooks": {"Stop": [
            {"hooks": [{"type": "command", "command": "python3 -m promptsuite_telemetry hook claude"}]}]}}))
        _, changed, _ = install.apply_claude()
        self.assertIn("Stop", changed)  # rewritten to the safe form
        groups = json.loads(self.settings.read_text())["hooks"]["Stop"]
        self.assertEqual(len(groups), 1)  # not duplicated
        self.assertEqual(launcher.classify_hook(groups[0]["hooks"][0], "claude", install.MODULE), "current")
        self.assertEqual(install.apply_claude()[1], [])

    def test_unsafe_files_are_left_alone(self):
        self.settings.parent.mkdir(parents=True)
        for text in ("{not json", "[]", '{"hooks": []}', '{"hooks": {"Stop": {}}}'):
            with self.subTest(text=text):
                self.settings.write_text(text)
                with self.assertRaises(install.ApplyError):
                    install.apply_claude()
                self.assertEqual(self.settings.read_text(), text)
        self.assertEqual(list(self.settings.parent.glob("*.bak-*")), [])


class ApplyCopilotTests(SandboxCase):
    def test_writes_owned_file_and_replaces_stale_one_with_backup(self):
        path, added, backup = install.apply_copilot()
        self.assertEqual((path, backup), (str(self.copilot), None))
        self.assertEqual(json.loads(self.copilot.read_text()), cli.COPILOT_HOOKS)
        self.assertEqual(install.apply_copilot()[1:], ([], None))
        self.copilot.write_text(json.dumps({"version": 1, "hooks": {}}))
        _, added, backup = install.apply_copilot()
        self.assertEqual(added, list(cli.COPILOT_HOOKS["hooks"]))
        self.assertEqual(json.loads(Path(backup).read_text()), {"version": 1, "hooks": {}})


class ApplyCliTests(SandboxCase):
    def test_init_apply_reports_and_fails_softly(self):
        self.settings.parent.mkdir(parents=True)
        self.settings.write_text("{broken")
        rc, out, err = self.run_cli(["init", "--apply"])
        self.assertEqual(rc, 1)
        self.assertIn("Claude Code hooks: not changed", err)
        self.assertIn("Copilot CLI hooks: added", out)  # one failure does not block the other
        self.assertIn("COPILOT_OTEL_FILE_EXPORTER_PATH", out)
        self.settings.write_text("{}")
        rc, out, _ = self.run_cli(["init", "--apply", "--claude"])
        self.assertEqual(rc, 0)
        self.assertIn("Claude Code hooks: added UserPromptSubmit, Stop, StopFailure, SubagentStop, SessionEnd", out)
        self.assertNotIn("Copilot", out)

    def test_doctor_validates_structure_not_substrings(self):
        self.run_cli(["init"])
        self.settings.parent.mkdir(parents=True)
        self.settings.write_text('{"note": "promptsuite_telemetry"}')
        out = self.run_cli(["doctor"])[1]
        self.assertIn("WARN Claude hooks", out)
        self.assertIn("missing UserPromptSubmit, Stop, StopFailure, SubagentStop, SessionEnd", out)
        install.apply_claude()
        install.apply_copilot()
        out = self.run_cli(["doctor"])[1]
        self.assertIn("ok   Claude hooks", out)
        self.assertIn("ok   Copilot CLI hooks (optional)", out)


class SchemaUpgradeTests(unittest.TestCase):
    def test_old_database_loses_the_route_columns(self):
        for drop_column in (True, False):  # False: SQLite older than 3.35 rebuilds the table instead
            with self.subTest(drop_column=drop_column), mock.patch.object(db, "_HAS_DROP_COLUMN", drop_column):
                conn = sqlite3.connect(":memory:", isolation_level=None)
                self.addCleanup(conn.close)
                db.init_db(conn)
                for v in reversed(db.VIEWS):  # views name the columns, so they go first
                    conn.execute(f"DROP VIEW {v}")
                for col in ("route_strategy", "route_tier", "route_effort", "route_escalated"):
                    conn.execute(f"ALTER TABLE prompts ADD COLUMN {col} TEXT")
                conn.execute("INSERT INTO sessions (session_id, client, started_at) "
                             "VALUES ('s', 'claude-code', '2026-01-01T00:00:00.000Z')")
                conn.execute("INSERT INTO prompts (prompt_id, session_id, client, status, started_at, route_tier) "
                             "VALUES ('p', 's', 'claude-code', 'done', '2026-01-01T00:00:00.000Z', 'eco')")
                conn.execute("PRAGMA user_version=13")
                self.assertTrue(db._needs_init(conn))
                db.init_db(conn)
                cols = {r[1] for r in conn.execute("PRAGMA table_info(prompts)")}
                self.assertFalse({c for c in cols if c.startswith("route_")})
                view_cols = {r[1] for r in conn.execute("PRAGMA table_info(v_prompts)")}
                self.assertFalse({c for c in view_cols if c.startswith("route_")})
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM prompts").fetchone()[0], 1)  # the row is kept


if __name__ == "__main__":
    unittest.main()
