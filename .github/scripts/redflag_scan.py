"""Stdlib red-flag scanner for shipped Python (no network, no third-party packages).

Reports (exit 1 on any finding that is not in ALLOWLIST):
  - eval / exec calls
  - pickle / marshal / shelve loading
  - os.system / os.popen
  - any call with shell=True
  - subprocess called with a string instead of a list
  - ctypes imports
  - long base64-looking string literals that decode as base64
  - http(s) URLs whose host is not in HOST_ALLOWLIST
  - literal references to credential files (~/.ssh, ~/.aws, .netrc, .git-credentials, .env)

Scope: tools/**/*.py, scripts/**/*.py, templates/**/*.py, excluding test directories.
Every ALLOWLIST entry needs a reason. An entry covers one file and one rule.
Run: python3 -I .github/scripts/redflag_scan.py [repo_root]
"""

from __future__ import annotations

import ast
import base64
import binascii
import re
import sys
from dataclasses import dataclass
from pathlib import Path

SCAN_DIRS = ("tools", "scripts", "templates")
EXCLUDED_PARTS = {"tests", "test", "__pycache__", ".venv", "build", "dist"}

# Hosts that shipped code may contact or name in URLs. Local and namespace-only hosts included.
HOST_ALLOWLIST = {
    "github.com",
    "api.github.com",
    "pypi.org",
    "files.pythonhosted.org",
    "www.python.org",
    "pip.pypa.io",
    "docs.astral.sh",
    "json.schemastore.org",
    "www.w3.org",
    "lunacloud-ai-dev.github.io",
    "localhost",
    "127.0.0.1",
}

# (relative path, rule) -> reason. Reviewed by hand; keep this list short.
ALLOWLIST: dict[tuple[str, str], str] = {
    ("tools/shield/promptsuite_shield/rules.py", "credential-path"):
        "detection rules: the shield's job is to name these paths",
    ("tools/estimate/promptsuite_estimate/discover.py", "credential-path"):
        "skips .env files when discovering prompts; reads no secrets",
    **{
        (f"tools/{tool}/promptsuite_{tool}/secrets.py", "host"):
            "Slack webhook detection regex; the host is a pattern, not a connection"
        for tool in ("telemetry", "compact", "flightlog", "shield")
    },
    ("tools/_shared/secrets.py", "host"):
        "Slack webhook detection regex (shared copy); the host is a pattern, not a connection",
}

SUBPROCESS_CALLS = {"run", "Popen", "call", "check_call", "check_output"}
BASE64_RE = re.compile(r"^[A-Za-z0-9+/]{120,}={0,2}$")
URL_RE = re.compile(r"https?://([^/\s'\"\\:]+)")
CREDENTIAL_RE = re.compile(
    r"(\.ssh[/\\]|\.aws[/\\]credentials|\.netrc\b|\.git-credentials"
    r"|(?:^|[/\\])\.env(?!\.(?:example|sample|template|dist)\b)(?:\.[a-z0-9_-]+)?(?:$|[\s'\"/]))",
    re.IGNORECASE,
)
BANNED_MODULE_CALLS = {
    ("pickle", "load"), ("pickle", "loads"), ("marshal", "load"), ("marshal", "loads"),
    ("shelve", "open"), ("os", "system"), ("os", "popen"),
}


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    rule: str
    detail: str

    def render(self) -> str:
        return f"{self.path}:{self.line}: [{self.rule}] {self.detail}"


def _call_name(node: ast.Call) -> tuple[str | None, str | None]:
    func = node.func
    if isinstance(func, ast.Name):
        return None, func.id
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        return func.value.id, func.attr
    return None, None


def _looks_like_base64_blob(value: str) -> bool:
    if not BASE64_RE.match(value):
        return False
    try:
        base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        return False
    return True


def scan_source(rel: str, source: str) -> list[Finding]:
    findings: list[Finding] = []
    try:
        tree = ast.parse(source, filename=rel)
    except SyntaxError as exc:
        return [Finding(rel, exc.lineno or 0, "parse", f"cannot parse: {exc.msg}")]

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            owner, name = _call_name(node)
            if owner is None and name in ("eval", "exec"):
                findings.append(Finding(rel, node.lineno, "eval-exec", f"call to {name}()"))
            if owner == "subprocess" and name in SUBPROCESS_CALLS and node.args:
                first = node.args[0]
                if isinstance(first, ast.Constant) and isinstance(first.value, str):
                    findings.append(Finding(rel, node.lineno, "subprocess-string", "subprocess given a string; use a list"))
            if (owner, name) in BANNED_MODULE_CALLS:
                findings.append(Finding(rel, node.lineno, "unsafe-call", f"{owner}.{name}()"))
            for keyword in node.keywords:
                if keyword.arg == "shell" and isinstance(keyword.value, ast.Constant) and keyword.value.value is True:
                    findings.append(Finding(rel, node.lineno, "shell-true", "shell=True"))
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [alias.name for alias in node.names] if isinstance(node, ast.Import) else [node.module or ""]
            if any(name.split(".")[0] == "ctypes" for name in names):
                findings.append(Finding(rel, node.lineno, "ctypes", "imports ctypes"))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            value = node.value
            if _looks_like_base64_blob(value):
                findings.append(Finding(rel, node.lineno, "base64-blob", f"base64-looking literal ({len(value)} chars)"))
            for match in URL_RE.finditer(value):
                host = match.group(1).lower().rstrip(".")
                if host not in HOST_ALLOWLIST:
                    findings.append(Finding(rel, node.lineno, "host", f"URL host not on allowlist: {host}"))
            if CREDENTIAL_RE.search(value):
                findings.append(Finding(rel, node.lineno, "credential-path", f"literal credential path: {value[:60]!r}"))
    return findings


def _is_scanned(path: Path, root: Path) -> bool:
    parts = set(path.relative_to(root).parts)
    return path.suffix == ".py" and not (parts & EXCLUDED_PARTS)


def scan_tree(root: Path) -> list[Finding]:
    findings: list[Finding] = []
    for folder in SCAN_DIRS:
        base = root / folder
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
            if not _is_scanned(path, root):
                continue
            rel = path.relative_to(root).as_posix()
            for finding in scan_source(rel, path.read_text(encoding="utf-8")):
                if (rel, finding.rule) in ALLOWLIST:
                    continue
                findings.append(finding)
    return findings


def main(argv: list[str]) -> int:
    root = Path(argv[1]) if len(argv) > 1 else Path(".")
    findings = scan_tree(root)
    for finding in findings:
        print(finding.render())
    print(f"red-flag scan: {len(findings)} finding(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
