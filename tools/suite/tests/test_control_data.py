"""Tests for promptsuite.control.data read-only cross-tool collector."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from _helpers import which_patch

from promptsuite import launcher
from promptsuite.control import data as dashboard_data


class TestDashboardData(unittest.TestCase):
    def _env(self, root: Path) -> dict[str, str]:
        return {
            "HOME": str(root / "home"),
            "XDG_DATA_HOME": str(root / "xdg"),
            "PROMPTSUITE_HOME": str(root / "suite"),
            "PROMPTSUITE_TELEMETRY_HOME": str(root / "tel"),
            "PROMPTSUITE_COMPACT_HOME": str(root / "cmp"),
            "PROMPTSUITE_LIBRARY_HOME": str(root / "lib"),
            "PROMPTSUITE_SHIELD_HOME": str(root / "shd"),
            "PROMPTSUITE_ESTIMATE_HOME": str(root / "est"),
            "PROMPTSUITE_FLIGHTLOG_HOME": str(root / "fl"),
            "CLAUDE_CONFIG_DIR": str(root / "claude"),
            "COPILOT_HOME": str(root / "copilot"),
        }

    def test_full_payload_all_four_tools(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env = self._env(root)
            now_utc = datetime.now(timezone.utc)
            t1 = (now_utc - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
            t2 = (now_utc - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")

            # Telemetry DB + budgets
            (root / "tel").mkdir(parents=True)
            (root / "tel" / "config.json").write_text(
                json.dumps({
                    "enabled": True,
                    "budget": {"daily_tokens": 50000, "weekly_tokens": 100000, "bad": True},
                    "repo_budgets": {"alpha": {"monthly_tokens": 200000}, "bad_entry": "skip"},
                }),
                encoding="utf-8",
            )
            tdb = root / "tel" / "promptsuite-telemetry.db"
            conn = sqlite3.connect(tdb)
            conn.executescript(
                """
                CREATE TABLE sessions (session_id TEXT PRIMARY KEY, client TEXT, repo TEXT, started_at TEXT);
                CREATE TABLE prompts (
                    prompt_id TEXT PRIMARY KEY, session_id TEXT, client TEXT, started_at TEXT,
                    latency_ms INTEGER, status TEXT, model TEXT, tool_call_count INTEGER,
                    input_tokens INTEGER, output_tokens INTEGER, cache_read_tokens INTEGER,
                    cache_write_tokens INTEGER, ai_units REAL,
                    route_strategy TEXT, route_tier TEXT, route_escalated INTEGER
                );
                CREATE TABLE tool_calls (
                    call_key TEXT PRIMARY KEY, prompt_id TEXT, status TEXT, name TEXT
                );
                """
            )
            conn.execute("INSERT INTO sessions VALUES ('s1', 'claude-code', 'alpha', ?)", (t2,))
            conn.execute(
                "INSERT INTO prompts VALUES "
                "('p1', 's1', 'claude-code', ?, 1200, 'ok', 'claude-sonnet', 2, 100, 50, 800, 50, 0.5, 'balanced', 'eco', 0),"
                "('p2', 's1', 'claude-code', ?, 3400, 'error', 'claude-opus', 1, 200, 100, 200, 100, 1.5, 'balanced', 'smart', 1),"
                "('p3', 's1', 'claude-code', ?, NULL, 'ok', 'claude-haiku', 0, 50, 20, 0, 0, 0.0, NULL, NULL, 0),"
                "('cph:open', 's1', 'claude-code', ?, 100, 'open', 'claude-sonnet', 0, 9999, 0, 0, 0, 0.0, NULL, NULL, 0)",
                (t1, t1, t2, t1),
            )
            conn.execute(
                "INSERT INTO tool_calls VALUES ('tc1', 'p1', 'ok', 'Bash'), ('tc2', 'p2', 'error', 'Edit')"
            )
            conn.commit()
            conn.close()

            # Compact DB
            (root / "cmp").mkdir(parents=True)
            (root / "cmp" / "config.json").write_text(
                json.dumps({"enabled": True, "preset": "balanced", "guard": {"enabled": True, "max_tokens": 2000}}),
                encoding="utf-8",
            )
            cdb = root / "cmp" / "promptsuite-compact.db"
            cconn = sqlite3.connect(cdb)
            cconn.execute(
                "CREATE TABLE events (id INTEGER PRIMARY KEY, ts REAL, surface TEXT, command TEXT, preset TEXT, tokens_in INTEGER, tokens_out INTEGER, repo TEXT)"
            )
            now_ts = time.time()
            cconn.execute(
                "INSERT INTO events (ts, surface, command, preset, tokens_in, tokens_out, repo) VALUES "
                "(?, 'run', 'pytest -q', 'balanced', 1000, 200, 'alpha'),"
                "(?, 'clip', 'clip:safe', 'safe', 0, 0, 'alpha'),"
                "(?, 'text', 'text:balanced', 'balanced', 500, 300, 'beta')",
                (now_ts - 60, now_ts - 90, now_ts - 120),
            )
            cconn.commit()
            cconn.close()

            # Library templates (CLI fallback path AND CLI JSON path)
            (root / "lib" / "templates").mkdir(parents=True)
            (root / "lib" / "templates" / "custom.md").write_text(
                "---\n# comment\nid: custom-check\ntitle: Custom Check\ntags: [review, security]\nvars:\n  focus: desc\n---\n\nCheck code\n",
                encoding="utf-8",
            )
            (root / "lib" / "templates" / "broken.md").write_text("no frontmatter", encoding="utf-8")
            (root / "lib" / "templates" / "unclosed.md").write_text("---\nid: x\n", encoding="utf-8")
            proj = root / "proj"
            (proj / ".promptsuite-library").mkdir(parents=True)
            (proj / ".promptsuite-library" / "proj.md").write_text(
                "---\nid: proj-tpl\ntitle: Project Tpl\ntags: [ci]\n---\n\nRun ci\n",
                encoding="utf-8",
            )

            # Shield config + JSONL events (including old/invalid lines for resilience)
            (root / "shd").mkdir(parents=True)
            (root / "shd" / "config.json").write_text(
                json.dumps({"enabled": True, "preset": "balanced", "tool_action": "ask"}),
                encoding="utf-8",
            )
            old_iso = (now_utc - timedelta(days=40)).strftime("%Y-%m-%dT%H:%M:%SZ")
            now_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
            (root / "shd" / "events.jsonl").write_text(
                "\n"
                + "{bad\n"
                + "[1]\n"
                + json.dumps({"ts": 123}) + "\n"
                + json.dumps({"ts": "not-iso"}) + "\n"
                + json.dumps({"ts": old_iso, "action": "block", "rule_id": "old_rule", "category": "secret"}) + "\n"
                + json.dumps({"ts": now_iso, "action": "block", "rule_id": "aws_access_key", "category": "secret", "severity": "high"}) + "\n"
                + json.dumps({"ts": now_iso, "action": "ask", "rule_id": "cmd_rm_rf_root", "category": "command", "severity": "high"}) + "\n",
                encoding="utf-8",
            )

            cli_json = json.dumps([
                {"id": "code-review", "title": "Code Review", "scope": "builtin", "tags": ["review"], "tokens": 90},
                {"id": "custom-check", "title": "Custom Check", "scope": "user", "tags": ["review"], "tokens": 20},
            ])
            with (
                mock.patch.dict(os.environ, env, clear=False),
                which_patch(side_effect=lambda c: "/bin/pl" if c == "promptsuite-library" else None),
                mock.patch("subprocess.run", return_value=mock.Mock(returncode=0, stdout=cli_json, stderr="")) as m_run,
            ):
                payload = dashboard_data.collect_dashboard_payload(days=7, cwd=proj)

                self.assertEqual(m_run.call_args.args[0], launcher.module_argv("promptsuite_library", "list", "--json"))

            self.assertEqual(payload["default_days"], 7)
            self.assertEqual(payload["library"]["scopes"]["builtin"], 1)
            self.assertEqual(payload["library"]["scopes"]["user"], 1)
            win7 = payload["windows"]["7"]
            self.assertEqual(win7["kpis"]["prompts"], 3)
            self.assertEqual(win7["kpis"]["compact_runs"], 3)
            self.assertEqual(win7["kpis"]["tokens_saved"], 1000)
            self.assertEqual(win7["kpis"]["shield_events"], 2)
            self.assertEqual(win7["shield"]["by_action"]["block"], 1)
            self.assertEqual(win7["shield"]["by_action"]["ask"], 1)
            self.assertEqual(len(win7["shield"]["top_rules"]), 2)
            self.assertEqual(win7["telemetry"]["tool_failures"], 1)
            self.assertEqual(win7["telemetry"]["tool_failure_pct"], 50.0)
            self.assertEqual(win7["telemetry"]["failed_turns"], 1)
            self.assertEqual(len(win7["telemetry"]["budgets"]), 3)
            self.assertEqual(dashboard_data._read_telemetry_budgets(mock.Mock()), [])
            self.assertNotIn("router", win7)
            self.assertEqual(len(win7["repos"]), 2)
            self.assertEqual(win7["repos"][0]["repo"], "alpha")

            # Fallback markdown parser when promptsuite-library CLI is absent
            with (
                mock.patch.dict(os.environ, env, clear=False),
                which_patch(return_value=None),
            ):
                payload_md = dashboard_data.collect_dashboard_payload(days=10, cwd=proj)
            self.assertIn("10", payload_md["windows"])
            self.assertEqual(payload_md["library"]["scopes"]["user"], 1)
            self.assertEqual(payload_md["library"]["scopes"]["project"], 1)

    def test_jsonl_fallback_corrupt_dbs_and_validation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env = self._env(root)
            now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            (root / "tel").mkdir(parents=True)
            (root / "tel" / "promptsuite-telemetry.db").write_text("not a sqlite file", encoding="utf-8")
            (root / "tel" / "prompts.jsonl").write_text(
                "\n"
                + "{bad json\n"
                + "[]\n"
                + json.dumps({"prompt_id": "cph:1", "status": "open", "started_at": now_iso}) + "\n"
                + json.dumps({
                    "prompt_id": "p1", "status": "ok", "started_at": now_iso, "repo": "r1",
                    "model": "sonnet", "latency_ms": 500, "input_tokens": 100, "output_tokens": 50,
                    "cache_read_tokens": 300, "cache_write_tokens": 0, "route_tier": "eco",
                    "route_strategy": "balanced", "route_escalated": 0,
                }) + "\n"
                + json.dumps({
                    "prompt_id": "p2", "status": "error", "started_at": f"{date_today()} bad_tz",
                    "repo": "r1", "model": "opus", "input_tokens": 50, "output_tokens": 10,
                }) + "\n",
                encoding="utf-8",
            )
            (root / "cmp").mkdir(parents=True)
            (root / "cmp" / "promptsuite-compact.db").write_text("corrupt", encoding="utf-8")

            with mock.patch.dict(os.environ, env, clear=False), which_patch(return_value=None):
                payload = dashboard_data.collect_dashboard_payload(days=7, cwd=root)
            tel = payload["windows"]["7"]["telemetry"]
            self.assertEqual(tel["source"], "jsonl")
            self.assertEqual(tel["prompts"], 2)
            self.assertEqual(tel["failed_turns"], 1)
            self.assertNotIn("router", tel)
            self.assertFalse(payload["windows"]["7"]["compact"]["available"])

            with self.assertRaises(ValueError):
                dashboard_data.collect_window_data(0)
            with self.assertRaises(ValueError):
                dashboard_data.collect_dashboard_payload(366)

            # Missing DBs + OSError on jsonl / markdown
            (root / "tel" / "promptsuite-telemetry.db").unlink()
            with (
                mock.patch.dict(os.environ, env, clear=False),
                which_patch(return_value=None),
                mock.patch.object(Path, "read_text", side_effect=OSError("perm")),
            ):
                empty_win = dashboard_data.collect_window_data(7, cwd=root)
                self.assertFalse(empty_win["telemetry"]["available"])
                self.assertIsNone(dashboard_data._parse_markdown_template(root / "missing.md", "user"))
                self.assertEqual(dashboard_data._local_day_from_iso(None), "")
                self.assertEqual(dashboard_data._local_day_from_iso("2026-12-10T12:00:00"), "2026-12-10")
                self.assertIsNone(dashboard_data._percentile([], 0.5))
                self.assertEqual(
                    dashboard_data._collect_telemetry_jsonl(7, {"installed": False, "enabled": False})["source"],
                    "none",
                )

    def test_empty_environment_and_sqlite_schema_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env = self._env(root)
            (root / "tel").mkdir(parents=True)
            # Valid sqlite DB missing tables -> triggers sqlite3.Error fallback
            sqlite3.connect(root / "tel" / "promptsuite-telemetry.db").close()
            (root / "cmp").mkdir(parents=True)
            sqlite3.connect(root / "cmp" / "promptsuite-compact.db").close()
            with (
                mock.patch.dict(os.environ, env, clear=False),
                which_patch(return_value="/bin/pl"),
                mock.patch("subprocess.run", side_effect=OSError("fail")),
            ):
                payload = dashboard_data.collect_dashboard_payload(days=7, cwd=root)
            self.assertFalse(payload["windows"]["7"]["telemetry"]["available"])
            self.assertFalse(payload["windows"]["7"]["compact"]["available"])
            self.assertEqual(payload["library"]["total_templates"], 0)
            # _ro_connect error path
            with mock.patch("sqlite3.connect", side_effect=sqlite3.Error("cant open")):
                self.assertIsNone(dashboard_data._ro_connect(root / "tel" / "promptsuite-telemetry.db"))


def date_today() -> str:
    return datetime.now().date().isoformat()
