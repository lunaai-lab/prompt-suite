"""Tests for the promptsuite-estimate command-line interface."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

from helpers import IsolatedCase

from promptsuite_estimate import __version__, cli, config, install, store


class CliCase(IsolatedCase):
    def run_cli(self, *argv: str, stdin: str = "") -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch(
            "sys.stdin", io.StringIO(stdin)
        ):
            try:
                rc = cli.main(list(argv))
            except SystemExit as e:  # argparse errors
                rc = int(e.code or 0)
        return rc, out.getvalue(), err.getvalue()


class CalculateTests(CliCase):
    def test_calculate_text_json_and_gates(self) -> None:
        self.write("CLAUDE.md", "rules " * 30)
        self.write("src/a.py", "x = 1\n" * 100)
        self.write("src/b.py", "y = 2\n" * 10)
        rc, out, _ = self.run_cli("calculate", "explain @src/a.py", "--cwd", str(self.repo))
        self.assertEqual(rc, 0)
        self.assertIn("Projected turn", out)
        rc, out, _ = self.run_cli(
            "calculate", "fix it", "--cwd", str(self.repo), "--json", "-f", "src/b.py",
            "--glob", "src/*.py", "--profile", "debug", "--effort", "high", "--host", "copilot",
        )
        data = json.loads(out)
        self.assertEqual((rc, data["task"], data["host"], data["breaches"]), (0, "debug", "copilot", []))
        self.assertGreater(data["input"]["files"], 0)
        rc, out, err = self.run_cli("calculate", "fix it", "--cwd", str(self.repo), "--max-tokens", "1", "--max-context-pct", "0.01")
        self.assertEqual(rc, 1)
        self.assertEqual(err.count("BREACH"), 2)
        rc, out, _ = self.run_cli("calculate", "fix it", "--cwd", str(self.repo), "--json", "--max-tokens", "1")
        self.assertEqual((rc, len(json.loads(out)["breaches"])), (1, 1))
        rc, _, _ = self.run_cli("calculate", "fix it", "--cwd", str(self.repo), "--max-tokens", "10000000", "--max-context-pct", "99")
        self.assertEqual(rc, 0)

    def test_calculate_stdin_diff_and_config(self) -> None:
        cfg = self.root / "ci.json"
        cfg.write_text(json.dumps({"context_window": 1000}), encoding="utf-8")
        with mock.patch.object(cli.discover, "git_diff", return_value="diff " * 50) as gd:
            rc, out, _ = self.run_cli(
                "calculate", "-", "--cwd", str(self.repo), "--json", "--diff", "--staged",
                "--config", str(cfg), stdin="please review this",
            )
        data = json.loads(out)
        self.assertEqual(gd.call_count, 2)
        self.assertEqual((data["window"], data["task"]), (1000, "review"))
        self.assertGreater(data["input"]["diff"], 0)
        rc, out, _ = self.run_cli("calculate", "--cwd", str(self.repo), "--json")
        self.assertEqual(json.loads(out)["input"]["prompt"], 0)

    def test_calculate_uses_stored_calibration_when_db_exists(self) -> None:
        conn = store.connect()
        for i in range(4):
            store.record_pending(
                conn, session_hash=f"s{i}", prompt_hash="p", host="claude", repo="myrepo", task="qa", effort="medium",
                pred_fresh=100, pred_cached=0, pred_out_low=1, pred_out_mid=500, pred_out_high=9, pred_turn=600, warned=0,
            )
            row = store.pending_for(conn, f"s{i}")
            store.complete(conn, row, fresh=100, cached=0, out=250)
        store.recalibrate(conn)
        conn.close()
        rc, out, _ = self.run_cli("calculate", "what is this", "--cwd", str(self.repo), "--json")
        self.assertEqual(json.loads(out)["calibration"]["scope"], "repo:myrepo")


class ContextTests(CliCase):
    def test_context_text_json_and_gate(self) -> None:
        self.write("CLAUDE.md", "rules " * 40)
        self.write("AGENTS.md", "agents " * 10)
        rc, out, _ = self.run_cli("context", "--cwd", str(self.repo))
        self.assertEqual(rc, 0)
        self.assertIn("claude:", out)
        self.assertIn("copilot:", out)
        rc, out, _ = self.run_cli("context", "--cwd", str(self.repo), "--host", "claude", "--json")
        data = json.loads(out)
        self.assertEqual(list(data["hosts"]), ["claude"])
        self.assertFalse(data["over"])
        rc, _, err = self.run_cli("context", "--cwd", str(self.repo), "--max-tokens", "5")
        self.assertEqual(rc, 1)
        self.assertIn("BREACH", err)


class StoreCommandTests(CliCase):
    def seed(self) -> None:
        conn = store.connect()
        row_args = dict(
            host="claude", repo="r", task="edit", effort="medium", pred_fresh=100, pred_cached=0,
            pred_out_low=100, pred_out_mid=1000, pred_out_high=2000, pred_turn=1100, warned=0, prompt_hash="p",
        )
        for sid, done in (("a", True), ("b", False)):
            store.record_pending(conn, session_hash=sid, **row_args)
            if done:
                store.complete(conn, store.pending_for(conn, sid), fresh=120, cached=0, out=900)
        store.recalibrate(conn)
        conn.close()

    def test_empty_store_outputs(self) -> None:
        self.assertIn("No finished", self.run_cli("accuracy")[1])
        self.assertIn("No calibration yet", self.run_cli("calibration", "show")[1])
        self.assertIn("total=0", self.run_cli("stats")[1])
        self.assertEqual(self.run_cli("tail")[1], "")
        self.assertIn("Pruned 0", self.run_cli("prune")[1])

    def test_seeded_outputs(self) -> None:
        self.seed()
        self.assertIn("n=1", self.run_cli("accuracy", "--by", "repo")[1])
        self.assertEqual(json.loads(self.run_cli("accuracy", "--json")[1])[0]["n"], 1)
        self.assertIn("token_factor", self.run_cli("calibration", "show")[1])
        self.assertEqual(json.loads(self.run_cli("calibration", "show", "--json")[1])[0]["scope"], "global")
        self.assertEqual(json.loads(self.run_cli("stats", "--json")[1])["total"], 2)
        tail = self.run_cli("tail", "-n", "5")[1]
        self.assertIn("[done]", tail)
        self.assertIn("act_out=-", tail)
        self.assertIn("Calibration reset", self.run_cli("calibration", "reset")[1])


class SetupCommandTests(CliCase):
    def test_init_dry_run_apply_and_idempotent(self) -> None:
        rc, out, _ = self.run_cli("init")
        self.assertEqual(rc, 0)
        self.assertIn("Dry run", out)
        self.assertFalse(os.path.exists(install.claude_settings_path()))
        rc, out, _ = self.run_cli("init", "--apply", "--statusline")
        self.assertIn("OFF", out)
        self.assertFalse(config.load_config()["enabled"])
        self.assertIn("statusLine", out)
        rc, out, _ = self.run_cli("init", "--apply", "--claude")
        self.assertIn("already installed", out)
        rc, out, _ = self.run_cli("init", "--copilot")
        self.assertIn("would add nothing", out)
        os.chmod(install.claude_settings_path(), 0o600)

    def test_init_prints_backup_of_existing_settings(self) -> None:
        os.makedirs(os.path.dirname(install.claude_settings_path()))
        with open(install.claude_settings_path(), "w", encoding="utf-8") as f:
            f.write('{"model": "x"}')
        self.assertIn("backup:", self.run_cli("init", "--apply", "--claude")[1])

    def test_init_reports_unsafe_settings(self) -> None:
        os.makedirs(os.path.dirname(install.claude_settings_path()))
        with open(install.claude_settings_path(), "w", encoding="utf-8") as f:
            f.write("{bad")
        rc, _, err = self.run_cli("init", "--apply", "--claude")
        self.assertEqual(rc, 1)
        self.assertIn("not valid JSON", err)

    def test_on_off_status(self) -> None:
        self.assertIn("is on", self.run_cli("on")[1])
        self.assertTrue(config.load_config()["enabled"])
        self.assertIn("on (preset=balanced", self.run_cli("status")[1])
        self.assertEqual(json.loads(self.run_cli("status", "--json")[1])["enabled"], True)
        self.assertIn("is off", self.run_cli("off")[1])
        self.assertIn("off (preset", self.run_cli("status")[1])

    def test_config_commands(self) -> None:
        self.assertEqual(self.run_cli("config", "preset", "strict")[0], 0)
        self.assertEqual(self.run_cli("config", "advisory", "always")[0], 0)
        self.assertEqual(self.run_cli("config", "context-window", "1000000")[0], 0)
        self.assertEqual(self.run_cli("config", "warn-pct", "50")[0], 0)
        self.assertEqual(self.run_cli("config", "warn-turn", "9000")[0], 0)
        self.assertEqual(self.run_cli("config", "warn-input", "100")[0], 0)
        self.assertEqual(self.run_cli("config", "repo", "r1", "preset", "relaxed")[0], 0)
        self.assertEqual(self.run_cli("config", "repo", "r1", "warn-turn", "7")[0], 0)
        self.assertEqual(self.run_cli("config", "repo", "r1", "enabled", "off")[0], 0)
        cfg = json.loads(self.run_cli("config", "show")[1])
        self.assertEqual((cfg["preset"], cfg["advisory"], cfg["context_window"]), ("strict", "always", 1_000_000))
        self.assertEqual(cfg["repos"]["r1"], {"preset": "relaxed", "warn_turn": 7, "enabled": False})
        self.assertEqual(self.run_cli("config", "warn-pct", "default")[0], 0)
        self.assertIsNone(config.load_config()["warn_pct"])
        for args in (("preset", "nope"), ("advisory", "nope"), ("warn-pct", "-3"), ("warn-pct", "x"), ("repo", "r", "preset", "nope")):
            rc, _, err = self.run_cli("config", *args)
            self.assertEqual(rc, 1, args)
            self.assertIn("error:", err)

    def test_statusline(self) -> None:
        self.assertEqual(self.run_cli("statusline", stdin="{}")[1], "")  # no database yet
        conn = store.connect()
        store.record_pending(
            conn, session_hash=store.keyed_hash("session", "sid"), prompt_hash="p", host="claude", repo="r", task="qa",
            effort="medium", pred_fresh=1, pred_cached=1, pred_out_low=1, pred_out_mid=1, pred_out_high=1, pred_turn=20000, warned=0,
        )
        conn.close()
        rc, out, _ = self.run_cli("statusline", stdin=json.dumps({"session_id": "sid"}))
        self.assertEqual((rc, out.strip()), (0, "est. turn ~20.0K (10%)"))
        self.assertIn("est. turn", self.run_cli("statusline", stdin="")[1])
        self.assertIn("est. turn", self.run_cli("statusline", stdin="[]")[1])
        rc, out, _ = self.run_cli("statusline", stdin="{bad")
        self.assertEqual((rc, out), (0, ""))
        self.assertTrue(store.read_recent_errors())

    def test_statusline_empty_database(self) -> None:
        store.connect().close()
        self.assertEqual(self.run_cli("statusline", stdin="{}")[1], "")

    def test_doctor(self) -> None:
        rc, out, _ = self.run_cli("doctor")
        self.assertEqual(rc, 0)
        self.assertIn("missing", out)
        self.run_cli("init", "--apply", "--statusline")
        rc, out, _ = self.run_cli("doctor")
        self.assertIn("hooks installed", out)
        self.assertIn("statusLine owned by", out)
        store.log_error("x", ValueError("old"))
        self.assertIn("recent error", self.run_cli("doctor")[1])
        with open(install.claude_settings_path(), "w", encoding="utf-8") as f:
            f.write("{bad")
        rc, out, _ = self.run_cli("doctor")
        self.assertEqual(rc, 1)
        self.assertIn("PROBLEM", out)
        with mock.patch.object(cli.sys, "version_info", (3, 9, 0)), mock.patch.object(
            cli.store, "stats", side_effect=RuntimeError("db down")
        ):
            rc, out, _ = self.run_cli("doctor")
        self.assertIn("Python 3.10+ required", out)
        self.assertIn("database: db down", out)

    def test_version_info_and_help(self) -> None:
        self.assertEqual(self.run_cli("--version")[1].strip(), f"promptsuite-estimate {__version__}")
        rc, out, _ = self.run_cli("--info")
        self.assertIn("Claude Code: not fully installed", out)
        self.run_cli("init", "--apply")
        out = self.run_cli("--info")[1]
        self.assertIn("Claude Code: installed", out)
        self.assertIn("Copilot CLI: installed", out)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli._cmd_info(True), 0)
        with open(install.claude_settings_path(), "w", encoding="utf-8") as f:
            f.write("{bad")
        self.assertIn("not fully installed", self.run_cli("--info")[1])
        rc, out, _ = self.run_cli()
        self.assertEqual(rc, 0)
        self.assertIn("usage:", out)
        self.assertEqual(self.run_cli("hook", "claude", stdin="")[0], 0)

    def test_uninstall(self) -> None:
        self.run_cli("init", "--apply", "--statusline")
        self.run_cli("on")
        rc, out, _ = self.run_cli("uninstall", "--claude")
        self.assertIn("Claude Code: removed", out)
        self.assertNotIn("Copilot CLI", out)
        self.assertIn(" pip uninstall promptsuite-estimate", out)
        rc, out, _ = self.run_cli("uninstall", "--copilot")
        self.assertIn("Copilot CLI: removed", out)
        rc, out, _ = self.run_cli("uninstall")
        self.assertIn("nothing to remove", out)
        with mock.patch("builtins.input", return_value="no"):
            self.assertIn("Purge aborted", self.run_cli("uninstall", "--purge")[1])
        self.assertTrue(self.data.exists())
        with mock.patch("builtins.input", return_value="DELETE"):
            self.assertIn("Data purged", self.run_cli("uninstall", "--purge")[1])
        self.assertFalse(self.data.exists())
        self.assertIn("No data directory", self.run_cli("uninstall", "--purge", "--yes")[1])
        with open(install.claude_settings_path(), "w", encoding="utf-8") as f:
            f.write("{bad")
        rc, _, err = self.run_cli("uninstall", "--claude")
        self.assertEqual(rc, 1)
        self.assertIn("error:", err)

    def test_module_entry_point(self) -> None:
        import runpy

        with mock.patch.object(sys, "argv", ["promptsuite-estimate", "--version"]), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as cm:
                runpy.run_module("promptsuite_estimate", run_name="__main__")
        self.assertEqual(cm.exception.code, 0)


class AlignmentTests(CliCase):
    def test_short_version_and_info_json(self) -> None:
        rc, out, _ = self.run_cli("-V")
        self.assertEqual((rc, out.strip()), (0, f"promptsuite-estimate {__version__}"))
        rc, out, _ = self.run_cli("--info", "--json")
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["version"], __version__)

    def test_doctor_flags_a_hook_whose_interpreter_is_gone(self) -> None:
        self.run_cli("init", "--apply")
        path = install.claude_settings_path()
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        for groups in data["hooks"].values():
            for g in groups:
                for h in g["hooks"]:
                    h["command"] = os.path.join(tempfile.gettempdir(), "gone", "python")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        rc, out, _ = self.run_cli("doctor")
        self.assertEqual(rc, 1)
        self.assertIn("interpreter not found", out)

    def test_doctor_json(self) -> None:
        rc, out, _ = self.run_cli("doctor", "--json")
        data = json.loads(out)
        self.assertEqual(rc, 0 if data["ok"] else 1)
        self.assertIn("problems", data)

    def test_tail_limit_json_and_prune_older_than(self) -> None:
        rc, out, _ = self.run_cli("tail", "--limit", "3", "--json")
        self.assertEqual((rc, json.loads(out)), (0, []))
        rc, out, _ = self.run_cli("prune", "--older-than", "30")
        self.assertEqual(rc, 0)
        self.assertIn("older than 30 days", out)
        rc, _, _ = self.run_cli("prune", "--days", "30")
        self.assertEqual(rc, 2)

    def test_prune_dry_run_and_stats_days(self) -> None:
        conn = store.connect()
        try:
            base = dict(session_hash="s", prompt_hash="p", host="claude", repo="r", task="edit", effort="low",
                        pred_fresh=1, pred_cached=1, pred_out_low=1, pred_out_mid=2, pred_out_high=3, pred_turn=5)
            for i, ts in enumerate(("2020-01-01T00:00:00Z", "2099-01-01T00:00:00Z")):
                rid = store.record_pending(conn, ts=ts, warned=i, **base)
                conn.execute("UPDATE estimates SET status='done' WHERE id=?", (rid,))
            conn.commit()
        finally:
            conn.close()
        rc, out, _ = self.run_cli("prune", "--older-than", "30", "--dry-run")
        self.assertEqual(rc, 0)
        self.assertIn("Would prune 1 estimate(s)", out)
        rc, out, _ = self.run_cli("stats", "--json")
        self.assertEqual(json.loads(out)["total"], 2)
        rc, out, _ = self.run_cli("stats", "--days", "30", "--json")
        data = json.loads(out)
        self.assertEqual((data["total"], data["done"], data["warned"]), (1, 1, 1))
        self.assertEqual(self.run_cli("stats", "--days", "0")[0], 2)
        self.assertIn("Pruned 1 estimate(s)", self.run_cli("prune", "--older-than", "30")[1])

    def test_purge_refuses_unsafe_targets(self) -> None:
        home_dir = self.root / "fakehome"
        home_dir.mkdir()
        (home_dir / "keep.txt").write_text("ok", encoding="utf-8")
        with mock.patch.dict(os.environ, {"PROMPTSUITE_ESTIMATE_HOME": str(home_dir)}), mock.patch.object(
            Path, "home", return_value=home_dir
        ):
            rc, _, err = self.run_cli("uninstall", "--purge", "--yes")
        self.assertEqual(rc, 1)
        self.assertIn("refusing", err)
        self.assertTrue((home_dir / "keep.txt").is_file())
        with mock.patch.object(install, "purge_data", side_effect=install.ApplyError("blocked")):
            rc, _, err = self.run_cli("uninstall", "--purge", "--yes")
        self.assertEqual(rc, 1)
        self.assertIn("blocked", err)
