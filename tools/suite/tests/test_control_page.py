"""Tests for promptsuite.control.page."""

from __future__ import annotations

import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _helpers import which_patch

from promptsuite.control import data as dashboard_data
from promptsuite.control import page as dashboard_html


class TestDashboardHTML(unittest.TestCase):
    def _sample_payload(self) -> dict:
        return {
            "generated_at": "2026-12-10T12:00:00Z",
            "suite_version": "1.9.0",
            "default_days": 7,
            "tools": {
                "telemetry": {
                    "installed": True,
                    "version": "1.9.0",
                    "enabled": False,
                    "hooks": {"claude_code": {"status": "installed"}},
                },
                "compact": {
                    "installed": False,
                    "version": None,
                    "enabled": False,
                    "preset": "balanced",
                    "guard_enabled": False,
                    "guard_max_tokens": 2000,
                    "raw_failures": 0,
                },
                "library": {
                    "installed": True,
                    "version": "1.9.0",
                    "user_templates": 1,
                    "project_templates": 0,
                    "synced_total": 0,
                    "missing_synced": 1,
                },
            },
            "library": {
                "installed": True,
                "prefix": "pl-",
                "include_builtins": True,
                "total_templates": 9,
                "scopes": {"project": 0, "user": 1, "builtin": 8},
                "synced_total": 0,
                "claude_synced": 0,
                "copilot_synced": 0,
                "missing_synced": 1,
                "top_tags": [{"tag": "review<script>", "count": 2}],
                "templates": [],
            },
            "windows": {
                "7": {
                    "days": 7,
                    "kpis": {
                        "tokens_used": 1_250_000,
                        "tokens_saved": 250_000,
                        "effective_reduction_pct": 16.7,
                        "cache_hit_pct": 72.5,
                        "prompts": 42,
                        "compact_runs": 18,
                        "active_tools": 3,
                        "total_tools": 4,
                    },
                    "daily": [
                        {"day": "2026-12-09", "tokens_used": 600_000, "tokens_saved": 100_000, "prompts": 20, "compact_runs": 8},
                        {"day": "2026-12-10", "tokens_used": 650_000, "tokens_saved": 150_000, "prompts": 22, "compact_runs": 10},
                    ],
                    "repos": [
                        {
                            "repo": "evil</script><img src=x onerror=alert(1)>",
                            "prompts": 42,
                            "tokens_used": 1_250_000,
                            "compact_runs": 18,
                            "tokens_saved": 250_000,
                            "reduction_pct": 16.7,
                        }
                    ],
                    "telemetry": {
                        "prompts": 42,
                        "output_tokens": 50_000,
                        "latency_p50_ms": 950,
                        "latency_p95_ms": 3400,
                        "tool_failure_pct": 4.2,
                        "failed_turns": 1,
                        "budgets": [{"scope": "(all)", "period": "daily", "limit": 2_000_000, "used": 650_000, "pct": 32.5}],
                        "models": [{"model": "claude-sonnet", "prompts": 42, "tokens_used": 1_250_000, "output_tokens": 50_000}],
                    },
                    "compact": {
                        "runs": 18,
                        "tokens_saved": 250_000,
                        "reduction_pct": 45.0,
                        "raw_failures": 2,
                        "surfaces": {"run": {"runs": 18, "tokens_in": 550_000, "tokens_saved": 250_000, "pct_saved": 45.5}},
                        "commands": [{"command": "pytest -q", "runs": 18, "tokens_in": 550_000, "tokens_saved": 250_000, "pct_saved": 45.5}],
                    },
                }
            },
        }

    def test_single_page_layout_xss_safety_and_modern_web_guidance(self) -> None:
        payload = self._sample_payload()
        doc = dashboard_html.render_html(payload, serve_mode=False)

        # Single scrollable page (no tabs), zero external links, zero dangerous DOM sinks
        self.assertNotIn('role="tablist"', doc)
        self.assertNotIn('role="tab"', doc)
        self.assertNotIn("https://", doc)
        self.assertNotIn("http://", doc.replace("http://www.w3.org/2000/svg", ""))
        self.assertNotIn("innerHTML", doc)
        self.assertNotIn("outerHTML", doc)
        self.assertNotIn("eval(", doc)

        # XSS payload escaped in both HTML tables and embedded JSON
        self.assertNotIn("</script><img", doc)
        self.assertIn("\\u003c/script\\u003e", doc)
        self.assertIn("&lt;/script&gt;", doc)

        # Modern Web Guidance patterns: dark-mode-toggle, copy-button, sortable-table
        self.assertIn('<meta name="color-scheme" content="light dark">', doc)
        self.assertIn("color-scheme: light dark", doc)
        self.assertIn("light-dark(", doc)
        self.assertIn('command="--copy"', doc)
        self.assertIn('command="--sort"', doc)
        self.assertIn('aria-description="Sortable"', doc)
        self.assertIn('id="daily-chart"', doc)
        self.assertIn("1.25M", doc)
        self.assertIn("250.0k", doc)
        self.assertNotIn('id="refresh-btn"', doc)

        # Serve mode + CSP nonce
        live = dashboard_html.render_html(payload, serve_mode=True, nonce="n-123")
        self.assertIn('<script nonce="n-123">', live)
        self.assertIn('id="refresh-btn"', live)
        for rendered in (doc, live):
            self.assertIn(" promptsuite install --only compact", rendered)
            for stale in (
                "promptsuite-telemetry ",
                "promptsuite-compact ",
                "promptsuite-library ",
                "promptsuite-shield ",
                "promptsuite-estimate ",
                ">promptsuite ",
            ):
                self.assertNotIn(stale, rendered)

    def test_empty_payload_and_write_snapshot_atomic(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env = {
                "PROMPTSUITE_HOME": str(root / "suite"),
                "PROMPTSUITE_TELEMETRY_HOME": str(root / "tel"),
                "PROMPTSUITE_COMPACT_HOME": str(root / "cmp"),
                "PROMPTSUITE_LIBRARY_HOME": str(root / "lib"),
                "CLAUDE_CONFIG_DIR": str(root / "claude"),
                "COPILOT_HOME": str(root / "copilot"),
            }
            with mock.patch.dict(os.environ, env, clear=False), which_patch(return_value=None):
                out = dashboard_html.write_snapshot(root / "suite" / "snap.html", days=7, cwd=root)
                self.assertTrue(out.is_file())
                txt = out.read_text(encoding="utf-8")
                self.assertIn("No token activity recorded in this window.", txt)
                self.assertIn("No records in this window.", txt)
                if sys.platform != "win32":
                    self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o600)

                custom = root / "custom.html"
                out2 = dashboard_html.write_snapshot(custom, days=7, cwd=root)
                self.assertEqual(out2, custom.resolve())
                self.assertTrue(custom.is_file())

            # Helpers & extra branches (compact Installed Off, one-sided chart bars, non-sortable column)
            self.assertEqual(dashboard_html._fmt_num(None), "-")
            self.assertEqual(dashboard_html._fmt_num(12.34), "12.3")
            self.assertEqual(dashboard_html._fmt_compact_tokens(42), "42")
            self.assertEqual(dashboard_data.collect_window_data(7, cwd=root)["days"], 7)

            card_cmp_off = dashboard_html._tool_card(
                "compact",
                {"installed": True, "version": "1.9.0", "enabled": False, "preset": "balanced", "guard_enabled": False},
            )
            self.assertIn("Installed (Off)", card_cmp_off)
            card_cmp_on = dashboard_html._tool_card(
                "compact",
                {"installed": True, "version": "1.9.0", "enabled": True, "preset": "balanced", "guard_enabled": True},
            )
            self.assertIn("Active", card_cmp_on)
            card_tel_on = dashboard_html._tool_card(
                "telemetry",
                {"installed": True, "version": "1.9.0", "enabled": True, "hooks": {"claude_code": {"status": "installed"}}},
            )
            self.assertIn("Active", card_tel_on)
            card_lib_ok = dashboard_html._tool_card(
                "library",
                {"installed": True, "version": "1.9.0", "user_templates": 1, "project_templates": 0, "synced_total": 4, "missing_synced": 0},
            )
            self.assertIn("Active", card_lib_ok)
            card_sh_miss = dashboard_html._tool_card(
                "shield",
                {"installed": False, "version": None, "enabled": False, "preset": "balanced", "tool_action": "ask", "events_count": 0},
            )
            self.assertIn("Not Installed", card_sh_miss)
            card_sh_off = dashboard_html._tool_card(
                "shield",
                {"installed": True, "version": "1.10.0", "enabled": False, "preset": "balanced", "tool_action": "ask", "events_count": 0},
            )
            self.assertIn("Installed (Off)", card_sh_off)
            card_sh_on = dashboard_html._tool_card(
                "shield",
                {"installed": True, "version": "1.10.0", "enabled": True, "preset": "strict", "tool_action": "deny", "events_count": 3},
            )
            self.assertIn("Active", card_sh_on)
            sh_bars = dashboard_html._render_shield_rules(
                {"top_rules": [{"rule_id": "aws_access_key", "category": "secret", "count": 4}]}
            )
            self.assertIn("aws_access_key", sh_bars)
            self.assertIn("No PromptSuite Shield events", dashboard_html._render_shield_rules({"top_rules": []}))
            sparse_svg = dashboard_html._initial_chart_svg([
                {"day": "2026-12-09", "tokens_used": 100, "tokens_saved": 0},
                {"day": "2026-12-10", "tokens_used": 0, "tokens_saved": 50},
            ])
            self.assertIn("col-used", sparse_svg)
            self.assertIn("col-saved", sparse_svg)
            plain_tbl = dashboard_html._sortable_table("t1", "Cap", [("Col", "text", False)], [[("a", "a")]])
            self.assertIn('<th scope="col">Col</th>', plain_tbl)
