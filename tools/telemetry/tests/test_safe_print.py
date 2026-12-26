"""Tests for safe_print (vendored from tools/_shared/safe_print.py)."""

import contextlib
import io
import unittest

from promptsuite_telemetry.safe_print import one_line, safe_print, visible


class SafePrintTests(unittest.TestCase):
    def test_control_and_bidi_characters_become_text(self) -> None:
        self.assertEqual(visible("a\x1b[2Jb\x07\x9b\u202e"), "a\\x1b[2Jb\\x07\\x9b\\u202e")
        self.assertEqual(visible("over\rwrite"), "over\\rwrite")

    def test_ordinary_text_is_unchanged(self) -> None:
        text = "tab\there\r\nnew line, \u00e9 \u4e2d \U0001f600"
        self.assertEqual(visible(text), text)

    def test_one_line_cannot_fake_another_row(self) -> None:
        self.assertEqual(one_line("a\r\n#2 fake\n"), "a\\r\\n#2 fake\\n")

    def test_safe_print_keeps_print_options(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            safe_print("a\x1b", 1, sep="-", end="!")
        self.assertEqual(out.getvalue(), "a\\x1b-1!")


if __name__ == "__main__":
    unittest.main()
