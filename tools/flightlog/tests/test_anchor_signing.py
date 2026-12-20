"""Tests for external anchors (--file, --git), anchor_push, and ssh-keygen -Y signing."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from promptsuite_flightlog import anchor, anchor_push, config, ledger


class AnchorSigningTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / "fl-home"
        patcher = mock.patch.dict(os.environ, {"PROMPTSUITE_FLIGHTLOG_HOME": str(self.home)}, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_file_and_git_anchors_and_anchor_push(self) -> None:
        self.assertEqual(anchor.write_anchor(), (None, []))
        ledger.append_event(flight_id="f1", client="claude-code", kind="user_prompt", actor="user", payload={"prompt": "hi"})
        self.assertEqual(anchor.write_anchor(), (None, []))

        afile = self.root / "anchors.jsonl"
        bare = self.root / "remote.git"
        work = self.root / "anchor-repo"
        subprocess.run(["git", "init", "--bare", "-q", str(bare)], check=True)
        subprocess.run(["git", "clone", "-q", str(bare), str(work)], check=True)
        subprocess.run(["git", "-C", str(work), "config", "user.email", "t@e.com"], check=True)
        subprocess.run(["git", "-C", str(work), "config", "user.name", "Tester"], check=True)
        (work / "README.md").write_text("anchors\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(work), "add", "README.md"], check=True)
        subprocess.run(["git", "-C", str(work), "commit", "-q", "-m", "init"], check=True)
        subprocess.run(["git", "-C", str(work), "push", "-q"], check=True)

        cfg_a = anchor.set_anchor(file=str(afile), git=str(work))
        self.assertEqual(len(anchor.anchor_paths(cfg_a)), 2)

        with mock.patch("subprocess.Popen") as popen:
            entry, written = anchor.write_anchor(push=True)
            self.assertIsNotNone(entry)
            self.assertEqual(len(written), 2)
            popen.assert_called_once()

        # Idempotent when head has not moved
        entry2, written2 = anchor.write_anchor(push=False)
        self.assertEqual(written2, [])
        self.assertIsNotNone(entry2)

        # Direct anchor_push execution against real git remote
        self.assertEqual(anchor_push.main(["only-1"]), 2)
        rc = anchor_push.main([str(work), anchor.ANCHOR_NAME, "anchor #1", str(config.errors_log_path())])
        self.assertEqual(rc, 0)
        # Pushing to a broken repo logs failure and returns non-zero
        rc_bad = anchor_push.run(str(self.root / "missing-repo"), anchor.ANCHOR_NAME, "msg", str(config.errors_log_path()))
        self.assertNotEqual(rc_bad, 0)
        self.assertTrue(config.read_recent_errors(1))

        # Corrupt/missing anchor checking + verify against tampered ledger
        entries, errs = anchor.all_configured_anchors()
        self.assertEqual(errs, [])
        self.assertEqual(len(entries), 1)
        self.assertTrue(ledger.verify_ledger(anchors=entries)["ok"])

        afile.write_text("{bad\n{\"seq\":\"x\"}\n", encoding="utf-8")
        _, errs2 = anchor.read_anchors_checked(afile)
        self.assertEqual(len(errs2), 2)
        afile.write_text("\n", encoding="utf-8")
        self.assertIn("empty", anchor.read_anchors_checked(afile)[1][0])
        self.assertIn("unreadable", anchor.read_anchors_checked(self.root / "nope.jsonl")[1][0])

        # Verify catches future anchor (truncated log) or mismatched head
        self.assertIn("truncated", ledger.verify_ledger(anchors=[{"seq": 99, "head": "a", "at": "now"}])["problems"][0])
        self.assertIn("rewritten", ledger.verify_ledger(anchors=[{"seq": 1, "head": "b", "at": "now"}])["problems"][0])

        anchor.clear_anchor()
        self.assertEqual(anchor.anchor_config(), {})

    @unittest.skipUnless(shutil.which("ssh-keygen"), "ssh-keygen not installed")
    def test_ssh_sign_and_verify_round_trip(self) -> None:
        key = self.root / "id_ed25519"
        subprocess.run(["ssh-keygen", "-t", "ed25519", "-N", "", "-f", str(key), "-q"], check=True)
        pub = (self.root / "id_ed25519.pub").read_text(encoding="utf-8").strip()
        allowed = self.root / "allowed_signers"
        allowed.write_text(f"pilot@example.com {pub}\n", encoding="utf-8")

        target = self.root / "payload.json"
        target.write_text(json.dumps({"seq": 1}) + "\n", encoding="utf-8")
        sig = anchor.sign_file(target, key)
        self.assertTrue(sig.is_file())
        ok, detail = anchor.verify_signature(target, sig, allowed)
        self.assertTrue(ok, detail)

        # Tampered content fails verification
        target.write_text(json.dumps({"seq": 2}) + "\n", encoding="utf-8")
        ok_bad, _ = anchor.verify_signature(target, sig, allowed)
        self.assertFalse(ok_bad)

        # Error branches
        with self.assertRaises(RuntimeError):
            anchor.sign_file(target, self.root / "missing_key")
        with self.assertRaises(RuntimeError):
            anchor.sign_file(target, key, runner=mock.Mock(side_effect=OSError("no ssh-keygen")))
        self.assertFalse(anchor.verify_signature(target, sig, self.root / "missing_allowed")[0])
        self.assertFalse(anchor.verify_signature(target, self.root / "missing.sig", allowed)[0])
        self.assertFalse(anchor.verify_signature(target, sig, allowed, runner=mock.Mock(side_effect=OSError("x")))[0])

        # write_anchor with signing.ssh_key signs anchor file
        afile = self.root / "signed-anchors.jsonl"
        ledger.append_event(flight_id="f1", client="claude-code", kind="user_prompt", actor="user", payload={"prompt": "go"})
        cfg = config.load_config()
        cfg["anchor"] = {"file": str(afile)}
        cfg["signing"] = {"ssh_key": str(key), "namespace": anchor.DEFAULT_NAMESPACE}
        config.save_config(cfg)
        _, written = anchor.write_anchor(push=False, cfg=cfg)
        self.assertEqual(written, [str(afile)])
        self.assertTrue((self.root / "signed-anchors.jsonl.sig").is_file())
