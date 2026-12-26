"""Tests for the PromptSuite Estimate registry, data, and dashboard integration."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from _helpers import which_patch

from promptsuite import launcher, paths, registry
from promptsuite.control import data as dashboard_data
from promptsuite.control import page as dashboard_html

SCHEMA = (
    "CREATE TABLE estimates (id INTEGER PRIMARY KEY, ts TEXT, task TEXT, status TEXT,"
    " pred_turn INTEGER, err_pct REAL, warned INTEGER)"
)


def _iso(delta: timedelta) -> str:
    return (datetime.now(timezone.utc) - delta).strftime("%Y-%m-%dT%H:%M:%SZ")


class TestEstimateIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        env = {
            "HOME": str(self.root / "home"),
            "XDG_DATA_HOME": str(self.root / "xdg"),
            "CLAUDE_CONFIG_DIR": str(self.root / "claude"),
            "COPILOT_HOME": str(self.root / "copilot"),
            "PROMPTSUITE_ESTIMATE_HOME": str(self.root / "est"),
        }
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.home = self.root / "est"

    def make_db(self, rows: list[tuple]) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.home / "promptsuite-estimate.db")
        conn.execute(SCHEMA)
        conn.executemany("INSERT INTO estimates (ts, task, status, pred_turn, err_pct, warned) VALUES (?,?,?,?,?,?)", rows)
        conn.commit()
        conn.close()

    def test_registry_metadata_and_paths(self) -> None:
        self.assertIn("estimate", registry.ALL_TOOLS)
        self.assertIn("estimate", registry.PYTHON_TOOLS)
        self.assertEqual(registry.TOOL_META["estimate"]["wheel"], "promptsuite_estimate")
        self.assertEqual(registry.tool_argv("estimate"), launcher.module_argv("promptsuite_estimate"))
        self.assertEqual(paths.estimate_home(), self.home)
        bundle = self.root / "bundle"
        bundle.mkdir()
        (bundle / "promptsuite_estimate-1.0.0-py3-none-any.whl").write_bytes(b"w")
        self.assertTrue(paths.is_bundle_dir(bundle))

    def test_inspect_estimate_states(self) -> None:
        with which_patch(return_value=None):
            empty = registry.inspect_estimate()
        self.assertEqual(
            (empty["installed"], empty["enabled"], empty["preset"], empty["advisory"], empty["estimates_count"]),
            (False, False, "balanced", "warn", 0),
        )
        self.home.mkdir(parents=True)
        (self.home / "config.json").write_text(
            json.dumps({"enabled": True, "preset": "strict", "advisory": "always"}), encoding="utf-8"
        )
        self.make_db([(_iso(timedelta(hours=1)), "qa", "done", 100, 5.0, 0)] * 2)
        with which_patch(return_value=None):
            info = registry.inspect_estimate()
        self.assertEqual((info["enabled"], info["preset"], info["advisory"]), (True, "strict", "always"))
        self.assertEqual((info["db_exists"], info["estimates_count"]), (True, 2))
        (self.home / "config.json").write_text("{bad", encoding="utf-8")
        with which_patch(return_value=None):
            self.assertTrue(registry.inspect_estimate()["issues"])
        self.assertIn("estimate", registry.inspect_all(["estimate"]))

    def test_row_count_failures(self) -> None:
        self.assertIsNone(registry._estimate_row_count(self.home / "none.db"))
        self.home.mkdir(parents=True)
        bad = self.home / "bad.db"
        bad.write_bytes(b"not sqlite at all")
        self.assertIsNone(registry._estimate_row_count(bad))
        with mock.patch("sqlite3.connect", side_effect=sqlite3.Error("x")):
            self.assertIsNone(registry._estimate_row_count(bad))
        empty = self.home / "empty.db"
        sqlite3.connect(empty).close()
        self.assertIsNone(registry._estimate_row_count(empty))

    def test_collect_estimate(self) -> None:
        info = {"installed": True, "enabled": True, "preset": "relaxed", "advisory": "always"}
        none = dashboard_data._collect_estimate(7, info)
        self.assertFalse(none["available"])
        self.assertEqual((none["preset"], none["advisory"]), ("relaxed", "always"))
        self.make_db(
            [
                (_iso(timedelta(hours=2)), "edit", "done", 1000, -10.0, 1),
                (_iso(timedelta(hours=1)), "edit", "done", 3000, 30.0, 0),
                (_iso(timedelta(hours=1)), "qa", "pending", 500, None, 0),
                (_iso(timedelta(days=60)), "qa", "done", 9999, 99.0, 1),
            ]
        )
        data = dashboard_data._collect_estimate(7, info)
        self.assertTrue(data["available"])
        self.assertEqual((data["estimates"], data["completed"], data["warned"]), (3, 2, 1))
        self.assertEqual((data["avg_turn_tokens"], data["mean_abs_err_pct"]), (1500, 20.0))
        self.assertEqual(data["by_task"], {"edit": 2, "qa": 1})
        wide = dashboard_data._collect_estimate(90, info)
        self.assertEqual(wide["estimates"], 4)
        self.assertEqual(dashboard_data._collect_estimate(7, {})["advisory"], "warn")

    def test_collect_estimate_empty_window_and_errors(self) -> None:
        self.make_db([])
        data = dashboard_data._collect_estimate(7, {})
        self.assertEqual((data["available"], data["estimates"], data["avg_turn_tokens"], data["mean_abs_err_pct"]), (True, 0, None, None))
        with mock.patch("sqlite3.connect", side_effect=sqlite3.Error("x")):
            self.assertFalse(dashboard_data._collect_estimate(7, {})["available"])
        (self.home / "promptsuite-estimate.db").write_bytes(b"garbage")
        self.assertFalse(dashboard_data._collect_estimate(7, {})["available"])

    def test_window_kpi_and_html(self) -> None:
        self.make_db([(_iso(timedelta(hours=1)), "debug", "done", 2000, 4.0, 0)])
        win = dashboard_data.collect_window_data(7)
        self.assertEqual(win["kpis"]["estimates"], 1)
        self.assertEqual(win["estimate"]["by_task"], {"debug": 1})
        payload = dashboard_data.collect_dashboard_payload(days=7)
        page = dashboard_html.render_html(payload)
        self.assertIn("Estimate accuracy", page)
        self.assertIn("PromptSuite Estimate", page)
        self.assertIn("est-n", page)

    def test_cards_and_task_bars(self) -> None:
        base = {"version": "1.0.0", "preset": "balanced", "advisory": "warn", "estimates_count": 0}
        miss = dashboard_html._tool_card("estimate", {**base, "installed": False, "enabled": False})
        self.assertIn("Not Installed", miss)
        off = dashboard_html._tool_card("estimate", {**base, "installed": True, "enabled": False})
        self.assertIn("Installed (Off)", off)
        self.assertIn(" promptsuite_estimate on", off)
        on = dashboard_html._tool_card("estimate", {**base, "installed": True, "enabled": True})
        self.assertIn("Active", on)
        self.assertIn("No PromptSuite Estimate predictions", dashboard_html._render_estimate_tasks({"by_task": {}}))
        bars = dashboard_html._render_estimate_tasks({"by_task": {"edit": 4, "qa": 1}})
        self.assertIn("edit", bars)
        self.assertIn("4 turns", bars)

    def test_render_without_estimate_window_data(self) -> None:
        payload = dashboard_data.collect_dashboard_payload(days=7)
        del payload["windows"]["7"]["estimate"]
        self.assertIn("Estimate accuracy", dashboard_html.render_html(payload))
