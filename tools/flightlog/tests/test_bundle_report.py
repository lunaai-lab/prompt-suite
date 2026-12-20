"""Tests for evidence bundle export, offline verification, proof-only disclosure, reports, and Shield correlation."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from promptsuite_flightlog import anchor, bundle, config, ledger, report


class BundleReportTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / "fl-home"
        self.shield_home = self.root / "shield-home"
        patcher = mock.patch.dict(
            os.environ,
            {
                "PROMPTSUITE_FLIGHTLOG_HOME": str(self.home),
                "PROMPTSUITE_SHIELD_HOME": str(self.shield_home),
            },
            clear=False,
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _seed_flights(self) -> tuple[str, str]:
        afile = self.root / "anchors.jsonl"
        anchor.set_anchor(file=str(afile))
        e1 = ledger.append_event(
            flight_id="f1",
            client="claude-code",
            kind="user_prompt",
            actor="user",
            meta={"repo": "app", "branch": "main", "tags": ["inc-1"], "redactions": 1},
            payload={"prompt": "deploy fix"},
        )
        ledger.append_event(
            flight_id="f1",
            client="claude-code",
            kind="git_checkpoint",
            actor="system",
            meta={"repo": "app", "branch": "main"},
            payload={"repo": "app", "branch": "main", "head": "abc123def456", "dirty": True, "diff_stat": "1 file changed"},
        )
        ledger.append_event(
            flight_id="f1",
            client="claude-code",
            kind="tool_post",
            actor="tool",
            meta={"repo": "app", "branch": "main"},
            payload={"tool_name": "Edit", "file_path": "x.py", "before_sha256": "111", "after_sha256": "222", "status": "ok"},
        )
        ledger.append_event(
            flight_id="f1",
            client="claude-code",
            kind="mark",
            actor="user",
            meta={"repo": "app", "tags": ["inc-1"]},
            payload={"message": "Root cause found", "severity": "incident", "tag": "inc-1"},
        )
        ledger.append_event(
            flight_id="f2",
            client="copilot-cli",
            kind="user_prompt",
            actor="user",
            meta={"repo": "other"},
            payload={"prompt": "unrelated flight"},
        )
        anchor.write_anchor(push=False)
        return str(e1["event_id"]), str(afile)

    @unittest.skipUnless(shutil.which("ssh-keygen"), "ssh-keygen not installed")
    def test_full_signed_bundle_with_shield_correlation_and_verify(self) -> None:
        _, _ = self._seed_flights()
        self.shield_home.mkdir(parents=True, exist_ok=True)
        (self.shield_home / "events.jsonl").write_text(
            json.dumps(
                {
                    "ts": "2099-01-01T00:00:00Z",  # out of range filtered out
                    "client": "claude",
                    "surface": "prompt",
                    "action": "block",
                    "category": "secret",
                    "rule_id": "aws_access_key",
                    "repo": "app",
                }
            )
            + "\n"
            + json.dumps(
                {
                    "ts": "2020-01-01T00:00:00Z",
                    "client": "claude",
                    "surface": "prompt",
                    "action": "block",
                    "category": "secret",
                    "rule_id": "aws_access_key",
                    "repo": "app",
                }
            )
            + "\n",
            encoding="utf-8",
        )

        key = self.root / "id_ed25519"
        subprocess.run(["ssh-keygen", "-t", "ed25519", "-N", "", "-f", str(key), "-q"], check=True)
        pub = (self.root / "id_ed25519.pub").read_text(encoding="utf-8").strip()
        allowed = self.root / "allowed_signers"
        allowed.write_text(f"auditor@example.com {pub}\n", encoding="utf-8")

        cfg = config.load_config()
        cfg["signing"] = {"ssh_key": str(key), "allowed_signers": str(allowed), "namespace": anchor.DEFAULT_NAMESPACE}
        config.save_config(cfg)

        bpath = self.root / "full.zip"
        res = bundle.create_bundle(
            bpath,
            flight="f1",
            since="2020-01-01T00:00:00Z",
            mode="full",
            include_shield=True,
            sign=True,
            cfg=cfg,
        )
        self.assertTrue(res["signed"])
        self.assertEqual(res["events"], 4)
        self.assertEqual(res["anchors"], 1)
        self.assertEqual(res["shield_correlated"], 1)

        ver = bundle.verify_bundle(bpath, allowed_signers=allowed, require_signature=True, cfg=cfg)
        self.assertTrue(ver["ok"], ver)
        self.assertTrue(ver["signature_status"].startswith("verified"))
        self.assertEqual(ver["anchors_checked"], 1)

        with zipfile.ZipFile(bpath, "r") as zf:
            md = zf.read("report.md").decode("utf-8")
            ht = zf.read("report.html").decode("utf-8")
        self.assertIn("Correlated Shield Guardrail Events", md)
        self.assertIn("aws_access_key", ht)
        self.assertIn("Root cause found", md)

    def test_proof_only_selective_disclosure_and_tamper_checks(self) -> None:
        self._seed_flights()
        ppath = self.root / "proof.zip"
        res = bundle.create_bundle(ppath, tag="inc-1", mode="proof-only")
        self.assertEqual(res["mode"], "proof-only")
        self.assertEqual(res["events"], 2)  # seq 1 & seq 4 carry tag inc-1; anchor is seq 5

        # Even though f1 only exported 2 events and seq 5 belongs to f2, chain_proof bridges to anchor #5!
        ver = bundle.verify_bundle(ppath)
        self.assertTrue(ver["ok"], ver)
        self.assertEqual(ver["anchors_checked"], 1)

        # Disclose event #1 and verify against proof-only bundle
        disc_path = self.root / "ev1.json"
        bundle.disclose_event("1", out_path=disc_path)
        dver = bundle.verify_disclosure(ppath, disc_path)
        self.assertTrue(dver["ok"], dver)
        self.assertEqual(dver["seq"], 1)

        # Tampered disclosure fails
        tampered = json.loads(disc_path.read_text(encoding="utf-8"))
        tampered["payload"]["prompt"] = "altered"
        disc_bad = self.root / "ev1-bad.json"
        disc_bad.write_text(json.dumps(tampered), encoding="utf-8")
        self.assertFalse(bundle.verify_disclosure(ppath, disc_bad)["ok"])

        # Report HTML escaping & empty rendering
        empty_md = report.render_markdown([], meta={"mode": "report"})
        self.assertIn("No flights in scope", empty_md)
        empty_html = report.render_html([], meta={"mode": "report"}, verify_result=None)
        self.assertIn("Unverified", empty_html)

    def test_bundle_security_zip_slip_and_corruption_checks(self) -> None:
        self._seed_flights()
        with self.assertRaises(bundle.BundleError):
            bundle.create_bundle(self.root / "x.zip", mode="bogus")
        with self.assertRaises(bundle.BundleError):
            bundle.create_bundle(self.root / "x.zip", flight="nonexistent")

        # Zip slip rejection
        evil = self.root / "evil.zip"
        with zipfile.ZipFile(evil, "w") as zf:
            zf.writestr("../escape.txt", b"x")
        self.assertFalse(bundle.verify_bundle(evil)["ok"])

        # Symlink rejection
        sym_zip = self.root / "sym.zip"
        with zipfile.ZipFile(sym_zip, "w") as zf:
            zi = zipfile.ZipInfo("link")
            zi.external_attr = 0o120777 << 16
            zf.writestr(zi, b"/etc/passwd")
        self.assertFalse(bundle.verify_bundle(sym_zip)["ok"])

        # Checksum mismatch in manifest
        good = self.root / "good.zip"
        bundle.create_bundle(good, last=True, mode="full")
        tampered_zip = self.root / "tampered.zip"
        with zipfile.ZipFile(good, "r") as zin, zipfile.ZipFile(tampered_zip, "w") as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename == "report.md":
                    data = b"changed report"
                zout.writestr(item.filename, data)
        res = bundle.verify_bundle(tampered_zip, require_signature=True)
        self.assertFalse(res["ok"])
        self.assertTrue(any("checksum mismatch" in p for p in res["problems"]))
        self.assertTrue(any("not signed" in p for p in res["problems"]))
