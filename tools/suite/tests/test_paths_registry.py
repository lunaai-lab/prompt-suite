"""Tests for promptsuite.paths and promptsuite.registry."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from promptsuite import launcher, paths, registry


class EnvSandboxMixin:
    def _clean_env(self, root: Path) -> dict[str, str]:
        return {
            "HOME": str(root / "home"),
            "XDG_DATA_HOME": str(root / "xdg"),
            "CLAUDE_CONFIG_DIR": str(root / "claude"),
            "COPILOT_HOME": str(root / "copilot"),
            "PROMPTSUITE_HOME": "",
            "PROMPTSUITE_TELEMETRY_HOME": "",
            "PROMPTSUITE_COMPACT_HOME": "",
            "PROMPTSUITE_LIBRARY_HOME": "",
            "PROMPTSUITE_SHIELD_HOME": "",
            "PROMPTSUITE_ESTIMATE_HOME": "",
        }


class TestPaths(unittest.TestCase, EnvSandboxMixin):
    def test_platform_and_override_paths(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env = self._clean_env(root)
            with (
                mock.patch.dict(os.environ, env, clear=False),
                mock.patch.object(sys, "platform", "linux"),
            ):
                self.assertEqual(paths.suite_home(), root / "xdg" / "promptsuite")
                self.assertEqual(paths.legacy_router_stage_dir(), root / "xdg" / "promptsuite" / "router")
                self.assertEqual(paths.cache_dir(), root / "xdg" / "promptsuite" / "cache")
                self.assertEqual(paths.telemetry_home(), root / "xdg" / "promptsuite-telemetry")
                self.assertEqual(paths.compact_home(), root / "xdg" / "promptsuite-compact")
                self.assertEqual(paths.library_home(), root / "xdg" / "promptsuite-library")
                self.assertEqual(paths.shield_home(), root / "xdg" / "promptsuite-shield")
                self.assertEqual(paths.estimate_home(), root / "xdg" / "promptsuite-estimate")
                self.assertEqual(paths.flightlog_home(), root / "xdg" / "promptsuite-flightlog")
                self.assertEqual(paths.claude_config_dir(), root / "claude")
                self.assertEqual(paths.copilot_home_dir(), root / "copilot")

            env["PROMPTSUITE_HOME"] = str(root / "custom-suite")
            with mock.patch.dict(os.environ, env, clear=False):
                self.assertEqual(paths.suite_home(), root / "custom-suite")

            with (
                mock.patch.dict(os.environ, {"PROMPTSUITE_HOME": "", "LOCALAPPDATA": str(root / "localapp")}),
                mock.patch.object(sys, "platform", "win32"),
            ):
                self.assertEqual(paths.suite_home(), root / "localapp" / "promptsuite")

            with (
                mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": "", "COPILOT_HOME": ""}),
                mock.patch.object(Path, "home", return_value=root / "h"),
            ):
                self.assertEqual(paths.claude_config_dir(), root / "h" / ".claude")
                self.assertEqual(paths.copilot_home_dir(), root / "h" / ".copilot")

    def test_atomic_write_and_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "sub" / "out.txt"
            paths.atomic_write_text(target, "hello", mode=0o600)
            self.assertEqual(target.read_text(encoding="utf-8"), "hello")

            with mock.patch("os.replace", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    paths.atomic_write_text(target, "fail", mode=None)
            leftovers = [p for p in target.parent.iterdir() if p.name.startswith(".promptsuite-")]
            self.assertEqual(leftovers, [])

            with (
                mock.patch("os.replace", side_effect=OSError("disk full")),
                mock.patch("os.unlink", side_effect=OSError("unlink failed")),
            ):
                with self.assertRaises(OSError):
                    paths.atomic_write_text(target, "fail2")

    def test_detect_local_source(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.assertFalse(paths.is_bundle_dir(root / "missing"))
            self.assertIsNone(paths.detect_local_source(root))

            bundle = root / "bundle"
            bundle.mkdir(parents=True)
            (bundle / "promptsuite_telemetry-1.8.0-py3-none-any.whl").write_bytes(b"")
            sub = bundle / "sub"
            sub.mkdir()
            self.assertEqual(paths.detect_local_source(bundle), ("bundle", bundle.resolve()))
            self.assertEqual(paths.detect_local_source(sub), ("bundle", bundle.resolve()))

            repo = root / "repo"
            repo.mkdir()
            (repo / "VERSION").write_text("1.3.0\n", encoding="utf-8")
            for mod in ("telemetry", "compact", "library"):
                (repo / "tools" / mod).mkdir(parents=True)
            nested = repo / "tools" / "telemetry"
            self.assertEqual(paths.detect_local_source(nested), ("repo", repo.resolve()))


class TestRegistry(unittest.TestCase, EnvSandboxMixin):
    def test_resolve_tools(self) -> None:
        self.assertEqual(
            registry.resolve_tools(),
            ["telemetry", "compact", "library", "shield", "estimate", "flightlog"],
        )
        self.assertEqual(
            registry.resolve_tools(only=["library, compact"], skip=["compact"]),
            ["library"],
        )
        self.assertEqual(registry.resolve_tools(only=["", "compact"]), ["compact"])
        with self.assertRaises(ValueError):
            registry.resolve_tools(only=["bogus"])
        with self.assertRaisesRegex(ValueError, "router tool was removed"):
            registry.resolve_tools(only=["router"])

    def test_hook_tool_order_is_canonical_whatever_the_flag_order(self) -> None:
        # Claude Code runs matching hooks in parallel, so install order cannot let a later hook
        # undo shield's block; it must still be deterministic so settings files do not churn.
        shuffled = ["flightlog", "estimate", "shield", "telemetry", "compact"]
        self.assertEqual(
            registry.resolve_tools(only=shuffled),
            ["telemetry", "compact", "shield", "estimate", "flightlog"],
        )
        self.assertEqual(
            registry.resolve_tools(only=[",".join(reversed(shuffled))]),
            registry.resolve_tools(only=shuffled),
        )

    def test_probe_cli(self) -> None:
        self.assertEqual(registry.probe_cli("nope"), {"installed": False, "path": None, "version": None})

        fake_proc = mock.Mock(stdout="promptsuite-telemetry 1.7.0\ndatabase schema: 4\n", stderr="")
        fake_spec = mock.Mock(origin="/site/promptsuite_telemetry/__init__.py")
        with mock.patch("importlib.util.find_spec", return_value=fake_spec), mock.patch("subprocess.run", return_value=fake_proc) as run:
            res = registry.probe_cli("promptsuite-telemetry")
            self.assertEqual(res, {"installed": True, "path": "/site/promptsuite_telemetry/__init__.py", "version": "1.7.0"})
            self.assertEqual(run.call_args.args[0], launcher.module_argv("promptsuite_telemetry", "--version"))  # no console script

        with mock.patch("importlib.util.find_spec", return_value=fake_spec), mock.patch("subprocess.run", side_effect=OSError("fail")):
            res2 = registry.probe_cli("telemetry")
            self.assertEqual(res2["version"], None)
            self.assertTrue(res2["installed"])

        blank_proc = mock.Mock(stdout="", stderr="")
        with mock.patch("importlib.util.find_spec", return_value=fake_spec), mock.patch("subprocess.run", return_value=blank_proc):
            self.assertIsNone(registry.probe_cli("promptsuite-telemetry")["version"])

        with mock.patch("importlib.util.find_spec", side_effect=ImportError):
            self.assertFalse(registry.tool_installed("telemetry"))

    def test_inspect_all_populated_and_errors(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env = {
                "HOME": str(root / "home"),
                "XDG_DATA_HOME": str(root / "xdg"),
                "CLAUDE_CONFIG_DIR": str(root / "claude"),
                "COPILOT_HOME": str(root / "copilot"),
                "PROMPTSUITE_HOME": str(root / "suite"),
                "PROMPTSUITE_TELEMETRY_HOME": str(root / "tel"),
                "PROMPTSUITE_COMPACT_HOME": str(root / "cmp"),
                "PROMPTSUITE_LIBRARY_HOME": str(root / "lib"),
            }
            # Telemetry setup
            (root / "tel").mkdir(parents=True)
            (root / "tel" / "config.json").write_text(json.dumps({"enabled": True, "capture": "off"}), encoding="utf-8")
            db = root / "tel" / "promptsuite-telemetry.db"
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE prompts (prompt_id TEXT)")
            conn.execute("INSERT INTO prompts VALUES ('p1'), ('p2')")
            conn.commit()
            conn.close()

            # Compact setup
            (root / "cmp" / "raw").mkdir(parents=True)
            (root / "cmp" / "raw" / "fail1.txt").write_text("err", encoding="utf-8")
            (root / "cmp" / "config.json").write_text(
                json.dumps({"enabled": True, "preset": "safe", "guard": {"enabled": True, "max_tokens": 1500}}),
                encoding="utf-8",
            )
            (root / "cmp" / "promptsuite-compact.db").write_bytes(b"sqlite")

            # Library setup
            (root / "lib" / "templates").mkdir(parents=True)
            (root / "lib" / "templates" / "one.md").write_text("# one", encoding="utf-8")
            (root / "lib" / "config.json").write_text(json.dumps({"prefix": "x-", "include_builtins": False}), encoding="utf-8")
            existing_skill = root / "claude" / "skills" / "x-one" / "SKILL.md"
            existing_skill.parent.mkdir(parents=True)
            existing_skill.write_text("hi", encoding="utf-8")
            missing_prompt = root / "copilot" / "prompts" / "x-one.prompt.md"
            (root / "lib" / "sync-manifest.json").write_text(
                json.dumps({"entries": {str(existing_skill): "h1", str(missing_prompt): "h2"}}),
                encoding="utf-8",
            )
            proj = root / "work" / "repo"
            (proj / ".promptsuite-library").mkdir(parents=True)
            (proj / ".promptsuite-library" / "p.md").write_text("# proj", encoding="utf-8")

            # Claude & Copilot hooks + leftovers of the removed router plugin
            (root / "claude" / "plugins" / "prompt-router" / ".claude-plugin").mkdir(parents=True)
            (root / "claude" / "plugins" / "prompt-router" / ".claude-plugin" / "plugin.json").write_text(
                json.dumps({"name": "prompt-router", "version": "1.7.0"}), encoding="utf-8"
            )
            (root / "claude" / "plugins" / "installed_plugins.json").write_text(
                json.dumps({"prompt-router@prompt-suite": {}}), encoding="utf-8"
            )
            (root / "claude" / "settings.json").write_text(
                json.dumps({
                    "enabledPlugins": {"prompt-router@prompt-suite": True},
                    "hooks": {
                        "UserPromptSubmit": [
                            "bad",
                            {"hooks": [{"command": "python3", "args": launcher.module_args("promptsuite_telemetry", "hook", "claude")}]},
                            {"hooks": [{"command": launcher.shell_join(launcher.module_argv("promptsuite_compact", "hook", "claude"))}]},
                        ],
                        "PreToolUse": [{"hooks": [{"command": "python3", "args": launcher.module_args("promptsuite_compact", "hook", "claude")}]}],
                    },
                }),
                encoding="utf-8",
            )
            (root / "copilot" / "hooks").mkdir(parents=True)
            (root / "copilot" / "hooks" / "promptsuite_telemetry.json").write_text(
                json.dumps({
                    "hooks": {
                        "userPromptSubmitted": [{"exec": "python3", "args": launcher.module_args("promptsuite_telemetry", "hook", "copilot", "userPromptSubmitted")}],
                        "agentStop": [{"exec": "python3", "args": launcher.module_args("promptsuite_telemetry", "hook", "copilot", "agentStop")}],
                        "sessionEnd": [{"exec": "python3", "args": launcher.module_args("promptsuite_telemetry", "hook", "copilot", "sessionEnd")}],
                    }
                }),
                encoding="utf-8",
            )
            (root / "copilot" / "hooks" / "promptsuite_compact.json").write_text("{bad json", encoding="utf-8")
            (root / "copilot" / "plugins" / "prompt-router").mkdir(parents=True)
            (root / "copilot" / "plugins" / "prompt-router" / "plugin.json").write_text(
                json.dumps({"name": "prompt-router", "version": "1.7.0"}), encoding="utf-8"
            )

            # Legacy staged router
            (root / "suite" / "router" / "claude" / ".claude-plugin").mkdir(parents=True)
            (root / "suite" / "router" / "claude" / ".claude-plugin" / "plugin.json").write_text(
                json.dumps({"name": "prompt-router", "version": "1.8.0"}), encoding="utf-8"
            )

            with (
                mock.patch.dict(os.environ, env, clear=False),
                mock.patch.object(registry, "probe_cli", return_value={"installed": True, "path": "/bin/x", "version": "1.7.0"}),
                mock.patch("shutil.which", return_value="/bin/copilot"),
            ):
                all_info = registry.inspect_all(cwd=proj)
                legacy = registry.legacy_router_leftovers()

            self.assertEqual(all_info["telemetry"]["hooks"]["claude_code"]["status"], "partial (1/5)")
            self.assertEqual(all_info["telemetry"]["hooks"]["copilot_cli"]["status"], "installed")
            self.assertTrue(all_info["telemetry"]["enabled"])
            self.assertEqual(all_info["compact"]["hooks"]["claude_code"]["status"], "installed")
            self.assertTrue(all_info["compact"]["hooks"]["copilot_cli"]["status"].startswith("error"))
            self.assertEqual(all_info["compact"]["raw_failures"], 1)
            self.assertEqual(all_info["library"]["user_templates"], 1)
            self.assertEqual(all_info["library"]["project_templates"], 1)
            self.assertEqual(all_info["library"]["synced_total"], 2)
            self.assertEqual(all_info["library"]["missing_synced"], 1)
            self.assertNotIn("router", all_info)
            self.assertTrue(legacy["found"])
            self.assertTrue(legacy["staged"])
            self.assertTrue(legacy["claude_plugin"])
            self.assertTrue(legacy["copilot_plugin"])

    def test_inspect_edge_cases_and_json_errors(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env = {
                "CLAUDE_CONFIG_DIR": str(root / "claude"),
                "COPILOT_HOME": str(root / "copilot"),
                "PROMPTSUITE_HOME": str(root / "suite"),
                "PROMPTSUITE_TELEMETRY_HOME": str(root / "tel"),
                "PROMPTSUITE_COMPACT_HOME": str(root / "cmp"),
                "PROMPTSUITE_LIBRARY_HOME": str(root / "lib"),
            }
            (root / "claude").mkdir()
            (root / "claude" / "settings.json").write_text("[1, 2]", encoding="utf-8")
            (root / "copilot" / "hooks").mkdir(parents=True)
            (root / "copilot" / "hooks" / "promptsuite_telemetry.json").write_text("   ", encoding="utf-8")
            (root / "copilot" / "installed_plugins.json").write_text(
                json.dumps({"plugins": ["prompt-router"]}), encoding="utf-8"
            )
            (root / "tel").mkdir()
            bad_db = root / "tel" / "promptsuite-telemetry.db"
            bad_db.write_text("not sqlite", encoding="utf-8")

            git_proj = root / "gproj"
            (git_proj / ".git").mkdir(parents=True)
            nested = git_proj / "a" / "b"
            nested.mkdir(parents=True)

            unreadable = root / "tel" / "config.json"
            unreadable.write_text("{}", encoding="utf-8")

            with (
                mock.patch.dict(os.environ, env, clear=False),
                mock.patch.object(registry, "probe_cli", return_value={"installed": False, "path": None, "version": None}),
                mock.patch("shutil.which", return_value=None),
            ):
                self.assertEqual(registry.inspect_telemetry()["hooks"]["claude_code"]["status"], "error (expected JSON object)")
                self.assertEqual(registry.inspect_telemetry()["hooks"]["copilot_cli"]["status"], "not installed")
                self.assertIsNone(registry._find_project_library_dir(nested))
                self.assertIsNone(registry._find_project_library_dir("/"))
                self.assertTrue(registry._find_copilot_router()["detected"])
                self.assertIsNone(registry._entry_state(["str"], "claude", ("x",)))
                self.assertIsNone(registry._entry_state([{"command": "other"}], "claude", ("x",)))

            with mock.patch.object(Path, "read_text", side_effect=OSError("perm")):
                data, err = registry._read_json_obj(unreadable)
                self.assertIsNone(data)
                self.assertEqual(err, "perm")

