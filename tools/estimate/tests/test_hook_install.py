"""Tests for hook handlers and the safe settings installer."""

from __future__ import annotations

import io
import json
import os
import stat
import sys
import tempfile
from pathlib import Path
from unittest import mock

from helpers import IsolatedCase

from promptsuite_estimate import config, hook, install, store


def enable(**over: object) -> None:
    cfg = config.default_config()
    cfg["enabled"] = True
    cfg.update(over)
    config.save_config(cfg)


class HookTests(IsolatedCase):
    def payload(self, **over: object) -> dict[str, object]:
        base: dict[str, object] = {
            "hook_event_name": "UserPromptSubmit",
            "prompt": "implement a new parser for the config file",
            "cwd": str(self.repo),
            "session_id": "sess-1",
        }
        base.update(over)
        return base

    def run_hook(self, client: str, payload: object, *extra: str) -> tuple[int, str]:
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            rc = hook.run_hook([client, *extra], json.dumps(payload))
        return rc, out.getvalue()

    def test_off_by_default_never_writes(self) -> None:
        rc, out = self.run_hook("claude", self.payload())
        self.assertEqual((rc, out), (0, ""))
        self.assertFalse(config.db_path().exists())
        self.assertEqual(hook.handle_claude_payload({"hook_event_name": "Stop", "cwd": str(self.repo)}), None)

    def test_claude_warn_banner_and_privacy(self) -> None:
        enable(advisory="warn", warn_input=1)
        secret = "TOPSECRETPROMPTTEXT"
        rc, out = self.run_hook("claude", self.payload(prompt=f"implement {secret} feature"))
        self.assertEqual(rc, 0)
        resp = json.loads(out)
        self.assertEqual(set(resp), {"systemMessage"})
        self.assertIn("promptsuite-estimate: turn", resp["systemMessage"])
        self.assertIn("fresh input", resp["systemMessage"])
        raw = config.db_path().read_bytes()
        self.assertNotIn(secret.encode(), raw)
        self.assertNotIn(b"sess-1", raw)
        if sys.platform != "win32":
            for p in self.data.iterdir():
                if p.is_file():
                    self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600, p.name)

    def test_advisory_modes(self) -> None:
        enable(advisory="warn")
        self.assertEqual(self.run_hook("claude", self.payload())[1], "")
        enable(advisory="always")
        self.assertIn("systemMessage", self.run_hook("claude", self.payload())[1])
        enable(advisory="off", warn_input=1)
        self.assertEqual(self.run_hook("claude", self.payload())[1], "")
        conn = store.connect()
        self.assertEqual(store.stats(conn)["total"], 3)
        conn.close()

    def test_empty_and_invalid_payloads_fail_open(self) -> None:
        enable(advisory="always")
        for raw in ("", "   ", "[]", "{bad"):
            self.assertEqual(hook.run_hook(["claude"], raw), 0)
        self.assertEqual(self.run_hook("claude", self.payload(prompt=""))[1], "")
        self.assertEqual(self.run_hook("claude", self.payload(hook_event_name="Other"))[1], "")
        self.assertEqual(self.run_hook("other", self.payload())[1], "")
        self.assertEqual(self.run_hook("claude", self.payload(cwd=5, session_id=5))[0], 0)
        with mock.patch("sys.stdin", io.StringIO(json.dumps(self.payload()))), mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(hook.run_hook(["claude"]), 0)
        with mock.patch.dict(os.environ, {"PROMPTSUITE_ESTIMATE": "0"}):
            self.assertEqual(self.run_hook("claude", self.payload()), (0, ""))

    def test_internal_error_is_logged_not_raised(self) -> None:
        enable(advisory="always")
        with mock.patch.object(hook.forecast, "build", side_effect=RuntimeError("boom")):
            rc, out = self.run_hook("claude", self.payload())
        self.assertEqual((rc, out), (0, ""))
        self.assertIn("RuntimeError: boom", store.read_recent_errors()[-1])

    def test_claude_stop_calibrates_from_transcript(self) -> None:
        enable(advisory="off")
        transcript = self.root / "t.jsonl"
        transcript.write_text(
            json.dumps({"type": "assistant", "message": {"id": "o", "usage": {"input_tokens": 100, "cache_read_input_tokens": 9000}}}) + "\n",
            encoding="utf-8",
        )
        self.run_hook("claude", self.payload(transcript_path=str(transcript)))
        conn = store.connect()
        self.assertEqual(store.tail(conn, 1)[0]["pred_cached"], 9100)
        conn.close()
        transcript.write_text(
            json.dumps({"type": "user", "message": {"content": "go"}}) + "\n"
            + json.dumps({"type": "assistant", "message": {"id": "a", "usage": {"input_tokens": 50, "cache_read_input_tokens": 9000, "output_tokens": 700}}}) + "\n",
            encoding="utf-8",
        )
        stop = {"hook_event_name": "Stop", "cwd": str(self.repo), "session_id": "sess-1", "transcript_path": str(transcript)}
        self.assertEqual(self.run_hook("claude", stop), (0, ""))
        conn = store.connect()
        row = store.tail(conn, 1)[0]
        self.assertEqual((row["status"], row["act_out"], row["act_fresh"]), ("done", 700, 50))
        self.assertEqual(store.calibration_rows(conn)[0]["scope"], "global")
        conn.close()
        # no pending row left: Stop is a no-op
        self.assertEqual(self.run_hook("claude", stop), (0, ""))

    def test_claude_stop_failure_and_missing_transcript(self) -> None:
        enable(advisory="off")
        self.run_hook("claude", self.payload())
        stop = {"hook_event_name": "Stop", "cwd": str(self.repo), "session_id": "sess-1", "transcript_path": 5}
        self.run_hook("claude", stop)
        conn = store.connect()
        self.assertEqual(store.tail(conn, 1)[0]["status"], "uncalibrated")
        conn.close()
        self.run_hook("claude", self.payload())
        transcript = self.root / "t.jsonl"
        transcript.write_text(json.dumps({"type": "assistant", "message": {"id": "a", "usage": {"output_tokens": 3}}}) + "\n", encoding="utf-8")
        fail = {"hook_event_name": "StopFailure", "cwd": str(self.repo), "session_id": "sess-1", "transcript_path": str(transcript)}
        self.run_hook("claude", fail)
        conn = store.connect()
        self.assertEqual(store.tail(conn, 1)[0]["status"], "failed")
        conn.close()

    def test_copilot_predict_and_otel_calibration(self) -> None:
        enable(advisory="always")
        base = {"prompt": "refactor the module", "cwd": str(self.repo), "sessionId": "cop-1"}
        rc, out = self.run_hook("copilot", base, "userPromptSubmitted")
        self.assertEqual((rc, out), (0, ""))
        otel = self.root / "otel.jsonl"
        otel.write_text(json.dumps({"attributes": {"gen_ai.usage.input_tokens": 400, "gen_ai.usage.output_tokens": 300}}) + "\n", encoding="utf-8")
        size = otel.stat().st_size
        stop = {"cwd": str(self.repo), "sessionId": "cop-1", "hookEventName": "agentStop"}
        with mock.patch.dict(os.environ, {"COPILOT_OTEL_FILE_EXPORTER_PATH": str(otel)}):
            self.run_hook("copilot", stop)
        self.assertEqual(otel.stat().st_size, size)
        conn = store.connect()
        row = store.tail(conn, 1)[0]
        self.assertEqual((row["host"], row["status"], row["act_out"]), ("copilot", "done", 300))
        conn.close()
        # without OTel, falls back to shared multipliers (row marked uncalibrated)
        self.run_hook("copilot", base, "userPromptSubmitted")
        self.run_hook("copilot", {**stop, "hookEventName": "sessionEnd"})
        conn = store.connect()
        self.assertEqual(store.tail(conn, 1)[0]["status"], "uncalibrated")
        conn.close()
        self.assertEqual(self.run_hook("copilot", {**base, "hookEventName": "preToolUse"})[1], "")
        self.assertEqual(self.run_hook("copilot", {**base, "hookEventName": "userPromptSubmitted"})[0], 0)

    def test_session_id_fallback(self) -> None:
        self.assertEqual(hook._session_id({}, "/x"), "cwd:/x")
        self.assertEqual(hook._session_id({}, None), "cwd:")
        self.assertEqual(hook._session_id({"sessionId": "a"}, None), "a")


class InstallTests(IsolatedCase):
    def settings(self) -> str:
        return install.claude_settings_path()

    def test_claude_apply_is_idempotent_and_preserves_user_hooks(self) -> None:
        path = self.settings()
        os.makedirs(os.path.dirname(path))
        mine = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo mine"}]}]}, "model": "x"}
        with open(path, "w", encoding="utf-8") as f:
            json.dump(mine, f)
        os.chmod(path, 0o640)
        self.assertEqual(install.claude_missing_events(path), list(install.CLAUDE_EVENTS))
        changed, added, backup = install.apply_claude(path)
        self.assertTrue(changed)
        self.assertEqual(added, list(install.CLAUDE_EVENTS))
        self.assertTrue(backup and os.path.exists(backup))
        data = json.load(open(path))
        self.assertEqual(data["model"], "x")
        self.assertEqual(data["hooks"]["Stop"][0], mine["hooks"]["Stop"][0])
        self.assertEqual(install.claude_missing_events(path), [])
        self.assertEqual(install.apply_claude(path), (False, [], None))
        if sys.platform != "win32":
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o640)
            assert backup is not None
            self.assertEqual(stat.S_IMODE(os.stat(backup).st_mode), 0o600)
        changed, removed, _ = install.uninstall_claude(path)
        self.assertTrue(changed)
        self.assertEqual(json.load(open(path)), mine)
        self.assertEqual(install.uninstall_claude(path), (False, [], None))

    def test_statusline_never_overwritten(self) -> None:
        path = self.settings()
        changed, added, backup = install.apply_claude(path, statusline=True)
        self.assertIn("statusLine", added)
        self.assertIsNone(backup)
        self.assertTrue(install.statusline_owner(path).endswith(" promptsuite_estimate statusline"))
        changed, removed, _ = install.uninstall_claude(path)
        self.assertIn("statusLine", removed)
        self.assertFalse(os.path.exists(path) and "hooks" in json.load(open(path)))
        theirs = {"statusLine": {"type": "command", "command": "other-tool"}}
        with open(path, "w", encoding="utf-8") as f:
            json.dump(theirs, f)
        self.assertEqual(install.statusline_owner(path), "other-tool")
        install.apply_claude(path, statusline=True)
        self.assertEqual(json.load(open(path))["statusLine"], theirs["statusLine"])
        install.uninstall_claude(path)
        self.assertEqual(json.load(open(path)), theirs)
        self.assertIsNone(install.statusline_owner(str(self.root / "none.json")))

    def test_claude_refuses_unsafe_files(self) -> None:
        path = self.settings()
        os.makedirs(os.path.dirname(path))
        cases = {
            "{bad": "not valid JSON",
            "[1]": "does not hold a JSON object",
            json.dumps({"hooks": []}): "'hooks' is not a JSON object",
            json.dumps({"hooks": {"Stop": {}}}): "hooks.Stop is not a list",
        }
        for text, msg in cases.items():
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            with self.assertRaises(install.ApplyError) as cm:
                install.apply_claude(path)
            self.assertIn(msg, str(cm.exception))
            self.assertEqual(open(path).read(), text)
        with open(path, "w", encoding="utf-8") as f:
            f.write("  ")
        self.assertEqual(install.claude_missing_events(path), list(install.CLAUDE_EVENTS))
        os.unlink(path)
        os.mkdir(path)
        with self.assertRaises(install.ApplyError):
            install.claude_missing_events(path)

    def test_claude_uninstall_tolerates_odd_shapes(self) -> None:
        path = self.settings()
        os.makedirs(os.path.dirname(path))
        ours = {"type": "command", "command": "python3", "args": ["-m", "promptsuite_estimate", "hook", "claude"]}
        shell = {"type": "command", "command": "python3 -m promptsuite_estimate hook claude"}
        data = {
            "hooks": {
                "Stop": "weird",
                "StopFailure": [{"hooks": [ours, {"type": "command", "command": "keep"}]}, "str-group", {"matcher": "x"}],
                "UserPromptSubmit": [{"hooks": [shell]}],
                "Other": [{"hooks": [{"command": "keep2"}]}],
            }
        }
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        # A malformed "Stop" is not ours; the others are, but in the old form that `init --apply` rewrites.
        self.assertEqual(install.claude_missing_events(path), ["UserPromptSubmit", "Stop", "StopFailure"])
        changed, removed, _ = install.uninstall_claude(path)
        self.assertTrue(changed)
        result = json.load(open(path))["hooks"]
        self.assertEqual(sorted(removed), ["StopFailure", "UserPromptSubmit"])
        self.assertNotIn("UserPromptSubmit", result)
        self.assertEqual(result["StopFailure"][0]["hooks"], [{"type": "command", "command": "keep"}])
        self.assertEqual(result["Stop"], "weird")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"hooks": {"x": 1}}, f)
        self.assertEqual(install.uninstall_claude(path), (False, [], None))

    def test_copilot_roundtrip(self) -> None:
        path = install.copilot_hooks_path()
        self.assertEqual(install.copilot_missing_events(path), list(install.COPILOT_EVENTS))
        self.assertEqual(install.uninstall_copilot(path), (False, [], None))
        changed, added, backup = install.apply_copilot(path)
        self.assertTrue(changed and backup is None)
        self.assertEqual(install.copilot_missing_events(path), [])
        self.assertEqual(install.apply_copilot(path), (False, [], None))
        data = json.load(open(path))
        stop = data["hooks"]["agentStop"][0]
        if "powershell" in stop:  # Windows: documented `powershell` field, absolute quoted interpreter
            self.assertTrue(stop["powershell"].startswith("& '"))
            self.assertTrue(stop["powershell"].endswith(" promptsuite_estimate hook copilot agentStop"))
        else:
            self.assertEqual(stop["args"][-4:], ["promptsuite_estimate", "hook", "copilot", "agentStop"])
            self.assertTrue(os.path.isabs(stop["exec"]))  # no PATH lookup in a sandbox
        data["hooks"]["agentStop"].append({"type": "command", "bash": "echo mine"})
        data["hooks"]["extra"] = "weird"
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        changed, removed, backup = install.uninstall_copilot(path)
        self.assertTrue(changed and backup)
        left = json.load(open(path))["hooks"]
        self.assertEqual(list(left), ["agentStop", "extra"])
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"hooks": {"extra": 1}}, f)
        self.assertEqual(install.uninstall_copilot(path), (False, [], None))
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"hooks": []}, f)
        self.assertEqual(install.copilot_missing_events(path), list(install.COPILOT_EVENTS))
        self.assertEqual(install.uninstall_copilot(path), (False, [], None))
        with self.assertRaises(install.ApplyError):
            install.apply_copilot(path)

    def test_copilot_removes_file_when_only_ours(self) -> None:
        path = install.copilot_hooks_path()
        install.apply_copilot(path)
        changed, removed, backup = install.uninstall_copilot(path)
        self.assertTrue(changed)
        self.assertFalse(os.path.exists(path))

    def test_is_ours_and_missing_file_edges(self) -> None:
        self.assertFalse(install._is_ours("nope", "claude"))
        self.assertEqual(install.uninstall_claude(str(self.root / "absent.json")), (False, [], None))
        empty = self.root / "empty.json"
        empty.write_text("", encoding="utf-8")
        self.assertEqual(install.uninstall_claude(str(empty)), (False, [], None))

    def test_purge(self) -> None:
        self.assertFalse(install.purge_data())
        config.ensure_data_dir()
        self.assertTrue(install.purge_data())
        self.assertFalse(self.data.exists())
        self.assertIsNotNone(config.unsafe_purge_reason(Path("/")))
        self.assertIsNotNone(config.unsafe_purge_reason(Path(tempfile.gettempdir())))
        link = self.root / "symest"
        link.symlink_to(self.root)
        self.assertIsNotNone(config.unsafe_purge_reason(link))
        home_dir = self.root / "fakehome"
        home_dir.mkdir()
        with mock.patch.dict(os.environ, {"PROMPTSUITE_ESTIMATE_HOME": str(home_dir)}), mock.patch.object(
            Path, "home", return_value=home_dir
        ):
            with self.assertRaises(install.ApplyError):
                install.purge_data()
