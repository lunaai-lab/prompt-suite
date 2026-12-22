"""Tests for check_site.py."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import check_site


class SiteTests(unittest.TestCase):
    def check(self, text: str, publish: bool = False) -> list[str]:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "a.css").write_text("", encoding="utf-8")
            page = Path(tmp) / "index.html"
            page.write_text(text, encoding="utf-8")
            return check_site.check_page(page, publish)

    def test_good_page(self) -> None:
        good = '<link rel="stylesheet" href="a.css"><a href="#x">x</a><p id="x"></p>'
        self.assertEqual(self.check(good + '<a href="https://github.com">g</a>', True), [])

    def test_problems(self) -> None:
        for bad in (
            '<a href="#nope">x</a>',
            '<script src="https://cdn.example.com/x.js"></script>',
            '<img src="//example.com/x.png">',
            '<img src="gone.png">',
        ):
            self.assertEqual(len(self.check(bad)), 1, bad)

    def test_unfinished_pages_fail_only_when_publishing(self) -> None:
        self.assertEqual(self.check("<p>FILL-IN</p>"), [])
        self.assertEqual(len(self.check("<p>FILL-IN {{NAME}}</p>", True)), 1)
        self.assertEqual(self.check("<!-- FILL-IN --><p>done</p>", True), [])


if __name__ == "__main__":
    unittest.main()
