"""Tests for secret_scan.py. Sample values are assembled so this file holds no token shapes."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import secret_scan


class SecretScanTests(unittest.TestCase):
    def test_known_formats_are_found(self) -> None:
        samples = {
            "GitHub token": "ghp_" + "a1" * 18,
            "AWS access key": "AKIA" + "ABCD" * 4,
            "Anthropic key": "sk-" + "ant-" + "a1" * 20,
            "private key": "-----BEGIN RSA " + "PRIVATE KEY-----",
        }
        for kind, value in samples.items():
            self.assertEqual(secret_scan.scan_text(f"ok\nkey = '{value}'\n"), [(2, kind)])

    def test_ordinary_text_is_clean(self) -> None:
        text = "sk-learn, ghp_short, task-force, AKIA, https://github.com/a/b\n"
        self.assertEqual(secret_scan.scan_text(text), [])


if __name__ == "__main__":
    unittest.main()
