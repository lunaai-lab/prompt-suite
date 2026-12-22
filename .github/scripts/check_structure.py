"""Structure guard: every lunacloud repo has the same skeleton (stdlib only, no network).

Fails (exit 1) when:
  - a required file is missing;
  - a tracked top-level folder is neither standard nor listed, with a reason, under
    "extra_top_level" in .github/repo-standard.json;
  - docs/ (the website) holds working documents, which belong in private_docs/;
  - a generated repo still holds template placeholders or was never initialised.
Warns, without failing, about unfinished README sections and about private_docs/ in a public repo.
Managed by lunacloud-repo-template. Run: python3 -I .github/scripts/check_structure.py [root]
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

TEMPLATE_REPO = "lunacloud-repo-template"
CONFIG = ".github/repo-standard.json"
REQUIRED = (
    "README.md",
    "LICENSE",
    "CHANGELOG.md",
    "CLAUDE.md",
    ".gitignore",
    ".gitattributes",
    ".github/CODEOWNERS",
    ".github/dependabot.yml",
    CONFIG,
    ".github/rulesets/main.json",
    ".github/workflows/ci.yml",
    ".github/workflows/release.yml",
    "scripts/check.sh",
)
STANDARD_FOLDERS = {
    ".agents", ".claude", ".devcontainer", ".github",
    "assets", "docs", "examples", "platforms", "private_docs", "scripts",
    "skills", "src", "templates", "tests", "tools",
}  # fmt: skip
PLACEHOLDERS = {
    "README.md": "{{PROJECT_",
    "CLAUDE.md": "{{PROJECT_",
    "scripts/check.sh": "TEMPLATE-MARKER",
    "docs/index.html": "{{PROJECT_",
    "docs/logo.svg": "{{PROJECT_",
}
DOCS_MARKDOWN = {"docs/whats-new.md"}  # read by the website build


def tracked_files(root: Path) -> list[str]:
    out = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z"], capture_output=True, text=True, check=True
    ).stdout
    return [name for name in out.split("\0") if name]


def check(root: Path, files: list[str], repository: str) -> list[str]:
    problems = [f"missing required file: {f}" for f in REQUIRED if not (root / f).is_file()]
    if not (root / CONFIG).is_file():
        return problems
    config = json.loads((root / CONFIG).read_text(encoding="utf-8"))
    extra: dict[str, str] = config.get("extra_top_level", {})
    folders = {name.split("/", 1)[0] for name in files if "/" in name}
    for name in sorted(folders - STANDARD_FOLDERS):
        if not extra.get(name):
            problems.append(f"non-standard top-level folder without a reason in {CONFIG}: {name}/")
    for name in files:
        is_note = name.startswith("docs/adr/") or name.endswith(".md")
        if name.startswith("docs/") and is_note and name not in DOCS_MARKDOWN:
            problems.append(f"docs/ is the website; move to private_docs/ or README.md: {name}")
    if config.get("is_template"):
        # Only the template itself may stay uninitialised.
        if repository and repository.split("/")[-1] != TEMPLATE_REPO:
            problems.append("not initialised: run python3 .github/scripts/init_repo.py --help")
        return problems
    for name, marker in PLACEHOLDERS.items():
        path = root / name
        if path.is_file() and marker in path.read_text(encoding="utf-8"):
            problems.append(f"{name}: template placeholder left ({marker})")
    return problems


def warnings(root: Path, files: list[str], is_private: str) -> list[str]:
    found: list[str] = []
    readme = root / "README.md"
    if readme.is_file() and "FILL-IN" in readme.read_text(encoding="utf-8"):
        found.append("README.md still has FILL-IN sections")
    notes = [f for f in files if f.startswith("private_docs/") and not f.endswith(".gitkeep")]
    if is_private == "false" and set(notes) - {"private_docs/README.md"}:
        found.append("this repo is public, so anyone can read private_docs/")
    return found


def main(argv: list[str]) -> int:
    root = Path(argv[1]) if len(argv) > 1 else Path(".")
    files = tracked_files(root)
    problems = check(root, files, os.environ.get("GITHUB_REPOSITORY", ""))
    for warning in warnings(root, files, os.environ.get("REPO_IS_PRIVATE", "")):
        print(f"::warning::{warning}")
    for problem in problems:
        print(problem)
    print(f"structure check: {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
