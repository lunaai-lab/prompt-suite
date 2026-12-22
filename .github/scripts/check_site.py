"""Check the website in docs/ (stdlib only, no network).

Fails (exit 1) when an HTML page links to an in-page anchor that does not exist, loads a script,
style, image or frame from another site, or loads a local file that is missing. With --publish it
also fails on unfinished text: FILL-IN or a {{PLACEHOLDER}}. No HTML pages means nothing to check.
Managed by lunacloud-repo-template. Run: python3 -I .github/scripts/check_site.py [--publish] [dir]
"""

from __future__ import annotations

import re
import sys
from html.parser import HTMLParser
from pathlib import Path

UNFINISHED = re.compile(r"FILL-IN|\{\{[^{}]*\}\}")
COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
# Attributes that make the browser fetch a file; <a href> is only navigation.
LOADING = {
    ("script", "src"),
    ("link", "href"),
    ("img", "src"),
    ("iframe", "src"),
    ("source", "src"),
    ("video", "src"),
    ("use", "href"),
}


class Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ids = {"top"}
        self.anchors: list[tuple[int, str]] = []
        self.loads: list[tuple[int, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        line = self.getpos()[0]
        values = {name: value for name, value in attrs if value}
        if "id" in values:
            self.ids.add(values["id"])
        if tag == "a" and values.get("href", "").startswith("#") and len(values["href"]) > 1:
            self.anchors.append((line, values["href"][1:]))
        if tag == "link" and values.get("rel") == "canonical":
            return
        for name, value in values.items():
            if (tag, name) in LOADING and not value.startswith(("#", "data:image/")):
                self.loads.append((line, value))


def check_page(path: Path, publish: bool) -> list[str]:
    text = path.read_text(encoding="utf-8")
    page = Page()
    page.feed(text)
    found = [f"{path}:{n}: no element with id {a}" for n, a in page.anchors if a not in page.ids]
    for line, target in page.loads:
        if re.match(r"(?:[a-z][a-z0-9+.-]*:|//)", target, re.IGNORECASE):
            found.append(f"{path}:{line}: loads a remote resource: {target}")
        elif not (path.parent / re.split(r"[?#]", target)[0]).is_file():
            found.append(f"{path}:{line}: missing file: {target}")
    if publish:
        left = len(UNFINISHED.findall(COMMENT.sub("", text)))
        if left:
            found.append(f"{path}: {left} unfinished place(s): FILL-IN or {{{{...}}}}")
    return found


def main(argv: list[str]) -> int:
    args = [a for a in argv[1:] if a != "--publish"]
    root = Path(args[0]) if args else Path("docs")
    pages = sorted(root.rglob("*.html"))
    problems = [p for page in pages for p in check_page(page, "--publish" in argv)]
    for problem in problems:
        print(problem)
    print(f"site check: {len(pages)} page(s), {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
