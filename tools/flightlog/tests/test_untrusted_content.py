"""Secrets and hostile text from a repository or a bundle: what is stored, printed and accepted."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from promptsuite_flightlog import bundle, cli, config, hook, ledger, redact, report

SECRET = "password=hunter2secret"


class _Home(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        patcher = mock.patch.dict(os.environ, {"PROMPTSUITE_FLIGHTLOG_HOME": str(self.root / "home")})
        patcher.start()
        self.addCleanup(patcher.stop)

    def stored(self) -> str:
        """Everything on disk in the data folder, as text."""
        files = [p for p in (self.root / "home").rglob("*") if p.is_file() and p.name != "salt"]
        return "\n".join(p.read_bytes().decode("utf-8", "replace") for p in files)

    def run_cli(self, *args: str) -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            cli.main(list(args))
        return out.getvalue()


class StoredTextTests(_Home):
    def _checkpoint(self, preset: str) -> dict:
        repo = self.root / f"repo-{preset}"
        repo.mkdir()
        for args in (["init", "-q"], ["checkout", "-qb", SECRET]):
            subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
        (repo / SECRET).write_text("x", encoding="utf-8")
        cfg = config.load_config()
        cfg["preset"] = preset
        hook._record_git_checkpoint(flight_id="f1", client="claude-code", cwd=str(repo), stage="Stop", cfg=cfg)
        return [rec for _, rec in ledger.iter_all_records()][-1]

    def test_checkpoint_is_redacted_like_other_events(self) -> None:
        rec = self._checkpoint("standard")
        self.assertEqual(rec["payload"]["changed_files"], ["[REDACTED]"])
        self.assertEqual(rec["payload"]["branch"], "[REDACTED]")
        self.assertEqual(rec["meta"]["branch"], "[REDACTED]")
        self.assertEqual(rec["meta"]["redactions"], 2)
        self.assertEqual(len(rec["payload"]["raw_hmac"]), 64)
        self.assertNotIn("hunter2secret", self.stored())

    def test_minimal_preset_keeps_no_file_names(self) -> None:
        payload = self._checkpoint("minimal")["payload"]
        self.assertNotIn("changed_files", payload)
        self.assertIs(payload["dirty"], True)
        self.assertEqual(payload["event"], "Stop")

    def test_dict_keys_are_redacted_and_all_values_kept(self) -> None:
        raw = {"env": {"password=first1234": 1, "password=second1234": 2, "plain": 3}}
        cleaned, count, _ = redact.prepare_payload(raw, max_bytes=16384, salt=b"s")
        self.assertEqual(cleaned["env"], {"[REDACTED]": 1, "[REDACTED] (2)": 2, "plain": 3})
        self.assertEqual(count, 2)

    def test_value_under_a_secret_name_is_redacted(self) -> None:
        raw = {"tool_input": {"password": "hunter2secret", "file_path": "src/app.py", "count": "12"}}
        cleaned, count, _ = redact.prepare_payload(raw, max_bytes=16384, salt=b"s")
        self.assertEqual(cleaned["tool_input"], {"password": "[REDACTED]", "file_path": "src/app.py", "count": "12"})
        self.assertEqual(count, 1)

    def test_marks_pins_and_gaps_are_redacted(self) -> None:
        cfg = config.load_config()
        cfg["preset"] = "minimal"
        config.save_config(cfg)
        self.run_cli("mark", f"rotated {SECRET}")
        ledger.pin_flight("f1", reason=f"leak of {SECRET}")
        hook._record_gap_marker("Stop", f"error {SECRET}")
        hook._flush_pending_gap(cfg)
        self.assertNotIn("hunter2secret", self.stored())
        payloads = {rec["kind"]: rec["payload"] for _, rec in ledger.iter_all_records()}
        self.assertEqual(payloads["mark"]["message"], "rotated [REDACTED]")
        self.assertEqual(payloads["pin_added"]["reason"], "leak of [REDACTED]")
        self.assertIn("raw_hmac", payloads["mark"])
        self.assertIn("raw_hmac", payloads["pin_added"])


class PrintedTextTests(_Home):
    def test_commands_and_reports_do_not_print_control_characters(self) -> None:
        hostile = "\x1b[2J\x1b]0;x\x07\u202efake\n#99    2026 [mark] all fine"
        ledger.append_event(
            flight_id="f1",
            client="claude-code",
            kind="tool_post",
            actor="tool",
            meta={"repo": hostile, "tool_name": hostile},
            payload={"tool_name": hostile, "file_path": hostile, "after_sha256": "1" * 64, "message": hostile},
        )
        events = [rec for _, rec in ledger.iter_all_records()]
        outputs = [
            self.run_cli("search", "fake"),
            self.run_cli("files"),
            self.run_cli("flights"),
            self.run_cli("timeline", "last"),
            self.run_cli("show", "1"),
            self.run_cli("report", "--last"),
            report.render_markdown(events, meta={}),
            report.render_html(events, meta={}),
        ]
        for text in outputs:
            self.assertNotRegex(text, "[\x00-\x08\x0b-\x1f\x7f-\x9f\u202e]")
        self.assertIn("\\x1b[2J", outputs[0])
        self.assertEqual(len(outputs[0].splitlines()), 1)


class BundleMemberTests(_Home):
    def setUp(self) -> None:
        super().setUp()
        ledger.append_event(flight_id="f1", client="c", kind="user_prompt", payload={"prompt": "hi"})
        self.zip = self.root / "b.zip"
        bundle.create_bundle(self.zip, flight="f1")

    def _add(self, name: str) -> list[str]:
        with zipfile.ZipFile(self.zip, "a") as zf, mock.patch("warnings.warn"):
            zf.writestr(name, "planted")
        res = bundle.verify_bundle(self.zip)
        self.assertIs(res["ok"], False)
        return res["problems"]

    def test_untouched_bundle_verifies(self) -> None:
        self.assertEqual(bundle.verify_bundle(self.zip)["problems"], [])

    def test_member_missing_from_the_manifest_is_a_problem(self) -> None:
        self.assertEqual(self._add("notes/extra.txt"), ["file not listed in manifest: notes/extra.txt"])

    def test_duplicate_member_is_a_problem(self) -> None:
        self.assertEqual(self._add("report.md"), ["duplicate bundle member: 'report.md'"])

    def test_problem_text_cannot_control_the_terminal(self) -> None:
        self._add("x\x1b[2J.txt")
        out = self.run_cli("verify-bundle", str(self.zip))
        self.assertNotIn("\x1b", out)
        self.assertIn("\\x1b[2J.txt", out)


class CompatibilityTests(_Home):
    def test_records_written_before_keys_were_redacted_still_verify(self) -> None:
        payload = {"changed_files": [SECRET], "env": {SECRET: 1}}
        with mock.patch.object(redact, "scrub_meta", side_effect=dict):
            ledger.append_event(flight_id="f1", client="c", kind="git_checkpoint", meta={"branch": SECRET}, payload=payload)
        res = ledger.verify_ledger(anchors=[])
        self.assertTrue(res["ok"], json.dumps(res))


if __name__ == "__main__":
    unittest.main()
