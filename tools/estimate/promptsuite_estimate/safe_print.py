# Vendored from tools/_shared/safe_print.py. Edit that file, then run `python tools/_shared/sync.py`.
"""Print text that may hold recorded or repository content without letting it control the terminal."""

from __future__ import annotations

import builtins
import re
from typing import Any

# C0 and C1 control characters except tab and line ends, plus the marks that reorder text on screen.
_CONTROL_RE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]|\r(?!\n)")


def visible(text: str) -> str:
    """`text` with control characters written out, e.g. an escape character as `\\x1b`."""
    return _CONTROL_RE.sub(lambda m: m.group(0).encode("unicode_escape").decode("ascii"), text)


def one_line(text: str) -> str:
    """`visible`, with line breaks written out too, so a value cannot look like another row."""
    return visible(text.replace("\n", "\\n"))


def safe_print(*values: Any, **kwargs: Any) -> None:
    """`print` that writes control characters out as text."""
    builtins.print(*(visible(str(v)) for v in values), **kwargs)
