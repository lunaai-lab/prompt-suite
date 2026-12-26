"""Deterministic secret, PII, high-entropy, shell-command, and sensitive-path rules.

All detection runs 100% locally using Python's standard library with bounded
regular expressions (no catastrophic backtracking) and placeholder awareness.
"""

from __future__ import annotations

import fnmatch
import math
import os
import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from . import secrets, store


@dataclass(frozen=True)
class Rule:
    """A single detection rule."""

    id: str
    category: str  # secret | pii_strict | pii_extended | entropy | command | path
    severity: str  # high | medium
    label: str
    description: str
    pattern: re.Pattern[str] | None = None
    presets: tuple[str, ...] = ("safe", "balanced", "strict")
    custom: bool = False


@dataclass(frozen=True)
class Finding:
    """A single matched finding; never persists raw secret value in serialized form."""

    rule_id: str
    category: str
    severity: str
    label: str
    description: str
    start: int
    end: int
    line: int
    column: int
    fingerprint: str
    path: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "rule_id": self.rule_id,
            "category": self.category,
            "severity": self.severity,
            "label": self.label,
            "description": self.description,
            "line": self.line,
            "column": self.column,
            "fingerprint": self.fingerprint,
        }
        if self.path is not None:
            out["path"] = self.path
        return out


@dataclass(frozen=True)
class RedactResult:
    """Result of redacting text with typed deterministic per-run IDs."""

    text: str
    findings: list[Finding]
    replacements: int


_EXACT_PLACEHOLDERS = {
    "example",
    "changeme",
    "placeholder",
    "dummy",
    "sample",
    "fake",
    "replace_me",
    "replace-me",
    "todo",
    "redacted",
    "not_a_secret",
    "not-a-secret",
}
_PLACEHOLDER_PREFIXES = (
    "example_",
    "example-",
    "changeme_",
    "changeme-",
    "placeholder_",
    "placeholder-",
    "your_",
    "your-",
    "dummy_",
    "dummy-",
    "sample_",
    "sample-",
    "fake_",
    "fake-",
    "test_",
    "test-",
    "replace_me",
    "replace-me",
    "todo_",
    "todo-",
    "not_a_secret",
    "not-a-secret",
)
_ENV_REF_RE = re.compile(r"\$(?:\{[A-Za-z_][A-Za-z0-9_.:-]*\}|[A-Z_][A-Z0-9_]{1,63})|%[A-Z_][A-Z0-9_]{1,63}%")
_TEMPLATE_PLACEHOLDER_RE = re.compile(r"<[^<>\s]{1,64}>|\{\{[^}]{1,64}\}\}")
_PATH_ROOTS = {
    "src",
    "lib",
    "bin",
    "usr",
    "etc",
    "var",
    "opt",
    "home",
    "tmp",
    "app",
    "pkg",
    "cmd",
    "docs",
    "test",
    "tests",
    "tools",
    "modules",
    "node_modules",
    "dist",
    "build",
    "public",
    "assets",
    "config",
    "scripts",
}
_BOOL_NULL_WORDS = {"true", "false", "none", "null", "undefined", "empty", "default", "optional", "required"}

_TEXT_RULES: tuple[Rule, ...] = (
    Rule(
        id="private_key",
        category="secret",
        severity="high",
        label="PRIVATE_KEY",
        description="PEM private key block",
        pattern=secrets.PEM_PRIVATE_KEY,
    ),
    Rule(
        id="anthropic_key",
        category="secret",
        severity="high",
        label="ANTHROPIC_KEY",
        description="Anthropic API key",
        pattern=secrets.ANTHROPIC_KEY,
    ),
    Rule(
        id="openai_key",
        category="secret",
        severity="high",
        label="OPENAI_KEY",
        description="OpenAI API key",
        pattern=secrets.OPENAI_KEY,
    ),
    Rule(
        id="github_token",
        category="secret",
        severity="high",
        label="GITHUB_TOKEN",
        description="GitHub personal or OAuth token",
        pattern=secrets.GITHUB_TOKEN,
    ),
    Rule(
        id="aws_access_key",
        category="secret",
        severity="high",
        label="AWS_KEY",
        description="AWS access key ID",
        pattern=secrets.AWS_ACCESS_KEY,
    ),
    Rule(
        id="google_api_key",
        category="secret",
        severity="high",
        label="GOOGLE_API_KEY",
        description="Google API key",
        pattern=secrets.GOOGLE_API_KEY,
    ),
    Rule(
        id="google_oauth_token",
        category="secret",
        severity="high",
        label="GOOGLE_OAUTH",
        description="Google OAuth access token",
        pattern=secrets.GOOGLE_OAUTH_TOKEN,
    ),
    Rule(
        id="slack_token",
        category="secret",
        severity="high",
        label="SLACK_TOKEN",
        description="Slack API or app token",
        pattern=secrets.SLACK_TOKEN,
    ),
    Rule(
        id="slack_webhook",
        category="secret",
        severity="high",
        label="SLACK_WEBHOOK",
        description="Slack incoming webhook URL",
        pattern=secrets.SLACK_WEBHOOK,
    ),
    Rule(
        id="stripe_key",
        category="secret",
        severity="high",
        label="STRIPE_KEY",
        description="Stripe API key",
        pattern=secrets.STRIPE_KEY,
    ),
    Rule(
        id="gitlab_token",
        category="secret",
        severity="high",
        label="GITLAB_TOKEN",
        description="GitLab personal access token",
        pattern=secrets.GITLAB_TOKEN,
    ),
    Rule(
        id="npm_token",
        category="secret",
        severity="high",
        label="NPM_TOKEN",
        description="npm access token",
        pattern=secrets.NPM_TOKEN,
    ),
    Rule(
        id="hf_token",
        category="secret",
        severity="high",
        label="HF_TOKEN",
        description="Hugging Face access token",
        pattern=secrets.HF_TOKEN,
    ),
    Rule(
        id="jwt_token",
        category="secret",
        severity="high",
        label="JWT",
        description="JSON Web Token",
        pattern=secrets.JWT_TOKEN,
    ),
    Rule(
        id="auth_header",
        category="secret",
        severity="high",
        label="AUTH_HEADER",
        description="HTTP Authorization credential",
        pattern=secrets.AUTH_HEADER,
    ),
    Rule(
        id="url_credentials",
        category="secret",
        severity="high",
        label="URL_CREDS",
        description="Credentials embedded in URL",
        pattern=secrets.URL_CREDENTIALS,
    ),
    Rule(
        id="generic_secret_assign",
        category="secret",
        severity="high",
        label="SECRET_ASSIGN",
        description="Hardcoded secret/password/token assignment",
        pattern=secrets.GENERIC_SECRET_ASSIGN,
        presets=("balanced", "strict"),
    ),
    Rule(
        id="credit_card",
        category="pii_strict",
        severity="medium",
        label="CREDIT_CARD",
        description="Luhn-validated payment card number",
        pattern=secrets.CREDIT_CARD,
        presets=("balanced", "strict"),
    ),
    Rule(
        id="us_ssn",
        category="pii_strict",
        severity="medium",
        label="US_SSN",
        description="US Social Security Number",
        pattern=secrets.US_SSN,
        presets=("balanced", "strict"),
    ),
    Rule(
        id="email_address",
        category="pii_extended",
        severity="medium",
        label="EMAIL",
        description="Email address",
        pattern=re.compile(r"\b[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9.\-]{1,190}\.[A-Za-z]{2,24}\b"),
        presets=("strict",),
    ),
    Rule(
        id="phone_number",
        category="pii_extended",
        severity="medium",
        label="PHONE",
        description="Phone number",
        pattern=re.compile(r"(?<!\w)(?:\+\d{1,3}[\s.\-]?)?(?:\(\d{3}\)|\d{3})[\s.\-]\d{3}[\s.\-]\d{4}\b"),
        presets=("strict",),
    ),
    Rule(
        id="ipv4_address",
        category="pii_extended",
        severity="medium",
        label="IPV4",
        description="Non-loopback IPv4 address",
        pattern=re.compile(r"(?<![\w.])(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?![\w.])"),
        presets=("strict",),
    ),
    Rule(
        id="high_entropy_token",
        category="entropy",
        severity="medium",
        label="HIGH_ENTROPY",
        description="High-entropy secret-like token",
        pattern=None,
        presets=("strict",),
    ),
)

_COMMAND_RULES: tuple[Rule, ...] = (
    Rule(
        id="cmd_rm_rf_root",
        category="command",
        severity="high",
        label="CMD_RM_RF",
        description="Destructive recursive rm targeting root, home, or wildcard",
        pattern=re.compile(
            r"""(?i)(?:^|[;&|]\s*)(?:(?:sudo|env|command)\s+)?(?:[A-Za-z0-9_./-]{1,120}/)?rm\s+"""
            r"""(?:-[a-z]*r[a-z]*f[a-z]*|-[a-z]*f[a-z]*r[a-z]*"""
            r"""|-[a-z]*r[a-z]*\s+-[a-z]*f[a-z]*|-[a-z]*f[a-z]*\s+-[a-z]*r[a-z]*"""
            r"""|--recursive\s+--force|--force\s+--recursive"""
            r"""|-r\s+--force|--force\s+-r|--recursive\s+-f|-f\s+--recursive)\s+"""
            r"""["']?(?:/+(?:\*|\s|$|["'])|~(?:/\*|/|\s|$|["'])|\$(?:HOME|\{HOME\})(?:/\*|/|\s|$|["'])|\.\.?(?:/|\s|$|["'])|\*(?:\s|$|["']))"""
        ),
    ),
    Rule(
        id="cmd_skip_permissions",
        category="command",
        severity="high",
        label="CMD_SKIP_PERMS",
        description="Starts an agent with permission prompts skipped (skip_permissions setting decides block or warn)",
        pattern=re.compile(
            r"(?i)(?:--(?:allow-)?dangerously-skip-permissions\b|--permission-mode[= ]bypassPermissions\b|--yolo\b|--allow-all(?:-tools|-paths|-urls)?(?=\s|$))"
        ),
    ),
    Rule(
        id="cmd_pipe_to_shell",
        category="command",
        severity="high",
        label="CMD_PIPE_SHELL",
        description="Remote script piped directly into a shell interpreter",
        pattern=re.compile(r"(?i)\b(?:curl|wget)\b[^|;\n]{1,400}\|\s*(?:sudo\s+)?(?:ba|z|da|k|a)?sh\b"),
    ),
    Rule(
        id="cmd_disk_wipe",
        category="command",
        severity="high",
        label="CMD_DISK_WIPE",
        description="Raw block device write or format command",
        pattern=re.compile(
            r"(?i)(?:^|[;&|]\s*)(?:(?:sudo|env|command)\s+)?(?:[A-Za-z0-9_./-]{1,120}/)?"
            r"(?:mkfs(?:\.[a-z0-9]+)?\b|wipefs\b|dd\b[^\n]{0,200}\bof=/dev/)"
        ),
    ),
    Rule(
        id="cmd_chmod_777_root",
        category="command",
        severity="high",
        label="CMD_CHMOD_777",
        description="Recursive world-writable chmod on root or home",
        pattern=re.compile(
            r"(?i)(?:^|[;&|]\s*)(?:(?:sudo|env|command)\s+)?(?:[A-Za-z0-9_./-]{1,120}/)?"
            r"chmod\s+(?:-R|--recursive)\s+777\s+[\"']?(?:/|~|\$HOME|\$\{HOME\})"
        ),
    ),
    Rule(
        id="cmd_remote_exec_subshell",
        category="command",
        severity="high",
        label="CMD_REMOTE_EXEC",
        description="Shell runs remote content via command/process substitution, or downloads then executes a file",
        pattern=re.compile(
            r"(?i)(?<![\w./-])(?:(?:ba|z|da|k|a)?sh|source|\.)\s+(?:-c\s+)?[\"']?(?:\$\(|<\()\s*(?:curl|wget)\b"
            r"|\beval\s+[\"']?\$\(\s*(?:curl|wget)\b"
            r"|\b(?:curl|wget)\b[^\n;&|]{1,300}(?:-o|-O|--output)\s+\S+[^\n]{0,80}(?:&&|;)\s*"
            r"(?:chmod\s+[^\n;&|]{1,40}(?:&&|;)\s*)?(?:(?:ba|z|da|k|a)?sh\s+|source\s+|\./)"
        ),
    ),
    Rule(
        id="cmd_destructive_delete",
        category="command",
        severity="high",
        label="CMD_DELETE",
        description="find -delete on root, home, or cwd, or inline Python recursive delete",
        pattern=re.compile(
            r"(?i)(?:^|[;&|]\s*)(?:(?:sudo|env|command)\s+)?find\s+[\"']?(?:/|~|\$HOME|\$\{HOME\}|\.)[\"']?(?:\s|$)[^\n;&|]{0,200}-delete\b"
            r"|\bpython3?\s+-c\b[^\n]{0,200}\bshutil\.rmtree\b"
        ),
    ),
    Rule(
        id="cmd_git_force_push",
        category="command",
        severity="medium",
        label="CMD_GIT_FORCE_PUSH",
        description="Force git push (without --force-with-lease)",
        pattern=re.compile(r"(?i)\bgit\s+push\b[^\n]{0,200}(?:\s-f\b|\s--force\b)(?!-with-lease)"),
    ),
    Rule(
        id="cmd_git_reset_hard",
        category="command",
        severity="medium",
        label="CMD_GIT_RESET_HARD",
        description="Destructive git reset --hard",
        pattern=re.compile(r"(?i)\bgit\s+reset\s+--hard\b"),
    ),
    Rule(
        id="cmd_git_clean_fdx",
        category="command",
        severity="medium",
        label="CMD_GIT_CLEAN",
        description="Destructive git clean removing untracked files/directories",
        pattern=re.compile(
            r"(?i)\bgit\s+clean\s+(?:-[a-z]*f[a-z]*[dx]|-[a-z]*[dx][a-z]*f|-[a-z]*f[a-z]*\s+-[a-z]*[dx]|-[a-z]*[dx][a-z]*\s+-[a-z]*f)"
        ),
    ),
    Rule(
        id="cmd_secret_exfil",
        category="command",
        severity="high",
        label="CMD_EXFIL",
        description="Potential secret exfiltration over network or encoding",
        pattern=re.compile(
            r"(?i)(?:\b(?:env|printenv)\b|(?:^|[\s'\"])(?:~|\$HOME)?/?(?:\.ssh/|\.aws/credentials|\.env(?:\.[a-z0-9_-]+)?))[^\n|]{0,160}\|\s*(?:curl|wget|nc|ncat|netcat|scp|base64)\b"
        ),
    ),
    Rule(
        id="cmd_sensitive_read",
        category="command",
        severity="high",
        label="CMD_SENSITIVE_READ",
        description="Shell command reading sensitive credential or .env file",
        pattern=re.compile(
            r"(?i)(?:^|[;&|\s])(?:[A-Za-z0-9_./-]{1,120}/)?(?:cat|head|tail|less|more|sed|awk|bat|grep|rg|cp|strings|base64|xxd|od|nl|tac|python3?|perl|ruby|node)\b[^\n]{0,160}(?:~|\$HOME)?/?(?:\.ssh/id_(?:rsa|ed25519|ecdsa|dsa)(?!\.pub)|\.aws/credentials|\.netrc|\.git-credentials|(?:^|[\s/\"'])\.env(?:\.(?!example|sample|template|dist)[a-z0-9_-]+)?(?=$|[\s\"';|&]))"
        ),
    ),
)

_PATH_RULES: tuple[Rule, ...] = (
    Rule(
        id="path_persistence_config",
        category="path",
        severity="high",
        label="PATH_PERSISTENCE",
        description="Shell startup profile, Git hook, or AI agent hook/settings file (write only)",
    ),
    Rule(
        id="path_env_file",
        category="path",
        severity="high",
        label="PATH_ENV",
        description="Environment secret file (.env)",
    ),
    Rule(
        id="path_ssh_keys",
        category="path",
        severity="high",
        label="PATH_SSH_KEY",
        description="SSH private key or SSH config directory",
    ),
    Rule(
        id="path_cloud_creds",
        category="path",
        severity="high",
        label="PATH_CLOUD_CREDS",
        description="Cloud or Kubernetes credentials file",
    ),
    Rule(
        id="path_private_key_file",
        category="path",
        severity="high",
        label="PATH_PRIVATE_KEY",
        description="Private key or keystore file",
    ),
    Rule(
        id="path_package_tokens",
        category="path",
        severity="high",
        label="PATH_TOKEN_FILE",
        description="Package manager, Docker, or Git credentials file",
    ),
)

_ENV_SAFE_SUFFIXES = {".env.example", ".env.sample", ".env.template", ".env.dist"}
_SSH_KEY_NAMES = {"id_rsa", "id_ed25519", "id_ecdsa", "id_dsa"}
_PRIVATE_KEY_EXTS = {".pem", ".key", ".p12", ".pfx", ".jks"}
_TOKEN_FILENAMES = {".netrc", ".npmrc", ".pypirc", ".git-credentials"}
_SHELL_PROFILE_NAMES = {".bashrc", ".bash_profile", ".profile", ".zshrc", ".zprofile", ".zshenv", ".kshrc"}
_COMPACT_WRAPPER_RE = re.compile(
    r"^\s*"
    r"(?:cd\s+(?:'[^']*'|\"[^\"]*\"|\S+)\s*&&\s*)?"
    r"(?:[A-Za-z_][A-Za-z0-9_]*=(?:'[^']*'|\"[^\"]*\"|\S+)\s+)*"
    r"(?:promptsuite-compact|(?:'[^']*'|\"[^\"]*\"|\S+)\s+"
    r"(?:(?:-E\s+-P\s+|-I\s+)?-m|-E\s+(?:'[^']*safe_run\.py'|\"[^\"]*safe_run\.py\"|\S*safe_run\.py))\s+promptsuite_compact)\s+"
    r"run\s+(?:--raw\s+)?--\s+"
)
_ENTROPY_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_/\-.])[A-Za-z0-9+/_=\-]{20,128}(?![A-Za-z0-9_/\-.])")
_HEX_RE = re.compile(r"^[0-9a-fA-F]+$")
_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def builtin_rules() -> list[Rule]:
    """Return all built-in rules across text, command, and path surfaces."""
    return [*_TEXT_RULES, *_COMMAND_RULES, *_PATH_RULES]


def compile_custom_rules(cfg: dict[str, Any]) -> list[Rule]:
    """Compile user-defined custom rules from config, skipping invalid regexes safely."""
    out: list[Rule] = []
    for entry in cfg.get("custom_rules", []):
        if not isinstance(entry, dict):
            continue
        try:
            compiled = re.compile(str(entry["pattern"]))
        except (KeyError, re.error):
            continue
        out.append(
            Rule(
                id=str(entry["id"]),
                category=str(entry["category"]),
                severity=str(entry["severity"]),
                label=str(entry["label"]),
                description=str(entry["description"]),
                pattern=compiled,
                presets=("safe", "balanced", "strict"),
                custom=True,
            )
        )
    return out


def all_rules(cfg: dict[str, Any]) -> list[Rule]:
    """Return built-in plus compiled custom rules."""
    return [*builtin_rules(), *compile_custom_rules(cfg)]


def is_rule_active(rule: Rule, cfg: dict[str, Any]) -> bool:
    """Return True if `rule` is active under the effective preset, category toggles, and disabled list."""
    disabled = set(cfg.get("disabled_rules", []))
    allow_rules = set(cfg.get("allowlist", {}).get("rules", []))
    if rule.id in disabled or rule.id in allow_rules:
        return False
    cat_overrides = cfg.get("categories", {})
    if rule.category in cat_overrides:
        return bool(cat_overrides[rule.category])
    preset = str(cfg.get("preset", "balanced"))
    return preset in rule.presets


def _is_path_allowlisted(path: str | None, cfg: dict[str, Any]) -> bool:
    if not path:
        return False
    norm = path.replace("\\", "/")
    for glob in cfg.get("allowlist", {}).get("paths", []):
        g = glob.replace("\\", "/")
        if fnmatch.fnmatch(norm, g) or fnmatch.fnmatch(PurePosixPath(norm).name, g):
            return True
    return False


def _matches_allowlist_pattern(raw_text: str, cfg: dict[str, Any]) -> bool:
    for pat in cfg.get("allowlist", {}).get("patterns", []):
        try:
            if re.search(pat, raw_text):
                return True
        except re.error:
            continue
    return False


def _is_placeholder_value(val: str) -> bool:
    stripped = val.strip().strip("\"'")
    low = stripped.lower()
    if not low or low in _BOOL_NULL_WORDS or len(set(low)) <= 2:
        return True
    if stripped.startswith(("[REDACTED", "os.environ", "process.env")):
        return True
    if _ENV_REF_RE.fullmatch(stripped) or _TEMPLATE_PLACEHOLDER_RE.fullmatch(stripped):
        return True
    if low in _EXACT_PLACEHOLDERS or low.startswith(_PLACEHOLDER_PREFIXES):
        return True
    return low.endswith(("_here", "-here"))


_luhn_valid = secrets.luhn_valid


def _is_ignored_email(raw: str) -> bool:
    low = raw.lower()
    return low.startswith("noreply@") or low.endswith(
        ("@example.com", "@example.org", "@example.net", "@localhost", "@test.local", "@users.noreply.github.com")
    )


def _is_ignored_ipv4(raw: str) -> bool:
    return (
        raw == "0.0.0.0"
        or raw.startswith("127.")
        or raw.startswith("192.0.2.")
        or raw.startswith("198.51.100.")
        or raw.startswith("203.0.113.")
    )


def _shannon_entropy(s: str) -> float:
    length = len(s)
    if length == 0:
        return 0.0
    counts: dict[str, int] = {}
    for ch in s:
        counts[ch] = counts.get(ch, 0) + 1
    return -sum((c / length) * math.log2(c / length) for c in counts.values())


def _is_high_entropy_candidate(token: str) -> bool:
    if len(token) < 20 or len(token) > 128:
        return False
    if "/" in token and (
        token.startswith("/")
        or token.endswith("/")
        or "//" in token
        or token.split("/", 1)[0].lower() in _PATH_ROOTS
    ):
        return False
    if _UUID_RE.match(token):
        return False
    if _HEX_RE.match(token) and len(token) in {32, 40, 64}:
        return False
    if token.lower().startswith(("sha256-", "sha384-", "sha512-", "http", "redacted")):
        return False
    classes = sum(
        [
            any(c.islower() for c in token),
            any(c.isupper() for c in token),
            any(c.isdigit() for c in token),
        ]
    )
    if classes < 3:
        return False
    return _shannon_entropy(token) >= 4.5


def _line_col(text: str, pos: int) -> tuple[int, int]:
    line = text.count("\n", 0, pos) + 1
    last_nl = text.rfind("\n", 0, pos)
    col = pos - last_nl
    return line, col


def _dedupe_overlapping(matches: list[tuple[int, int, Rule, str]]) -> list[tuple[int, int, Rule, str]]:
    """Resolve overlapping spans: higher severity first, then longer span, then earlier start."""
    ordered = sorted(
        matches,
        key=lambda item: (
            0 if item[2].severity == "high" else 1,
            -(item[1] - item[0]),
            item[0],
        ),
    )
    kept: list[tuple[int, int, Rule, str]] = []
    for cand in ordered:
        cs, ce = cand[0], cand[1]
        if any(not (ce <= ks or cs >= ke) for ks, ke, _, _ in kept):
            continue
        kept.append(cand)
    kept.sort(key=lambda item: item[0])
    return kept


def _collect_text_matches(text: str, cfg: dict[str, Any], *, path: str | None = None) -> list[tuple[int, int, Rule, str]]:
    if not text or _is_path_allowlisted(path, cfg):
        return []
    allow_fps = set(cfg.get("allowlist", {}).get("fingerprints", []))
    raw_matches: list[tuple[int, int, Rule, str]] = []

    text_rules = [r for r in all_rules(cfg) if r.category in {"secret", "pii_strict", "pii_extended", "entropy"}]
    for rule in text_rules:
        if not is_rule_active(rule, cfg):
            continue
        if rule.id == "high_entropy_token":
            for m in _ENTROPY_TOKEN_RE.finditer(text):
                tok = m.group(0)
                if not _is_high_entropy_candidate(tok):
                    continue
                if _matches_allowlist_pattern(tok, cfg):
                    continue
                if store.fingerprint(rule.id, tok) in allow_fps:
                    continue
                raw_matches.append((m.start(), m.end(), rule, tok))
            continue
        if rule.pattern is None:
            continue
        for m in rule.pattern.finditer(text):
            matched = m.group(0)
            span_start, span_end = m.start(), m.end()
            if rule.id == "generic_secret_assign":
                val = m.group(1) or m.group(2) or m.group(3) or ""
                if _is_placeholder_value(val):
                    continue
            elif rule.id == "credit_card":
                if not _luhn_valid(matched):
                    continue
            elif rule.id == "email_address":
                if _is_ignored_email(matched):
                    continue
            elif rule.id == "ipv4_address":
                if _is_ignored_ipv4(matched):
                    continue
            if "[REDACTED:" in matched:
                continue
            if _matches_allowlist_pattern(matched, cfg):
                continue
            if store.fingerprint(rule.id, matched) in allow_fps:
                continue
            raw_matches.append((span_start, span_end, rule, matched))

    return _dedupe_overlapping(raw_matches)


def scan_text(text: str, cfg: dict[str, Any], *, path: str | None = None) -> list[Finding]:
    """Scan text for active secret, PII, and high-entropy rules."""
    matches = _collect_text_matches(text, cfg, path=path)
    out: list[Finding] = []
    for start, end, rule, matched in matches:
        line, col = _line_col(text, start)
        out.append(
            Finding(
                rule_id=rule.id,
                category=rule.category,
                severity=rule.severity,
                label=rule.label,
                description=rule.description,
                start=start,
                end=end,
                line=line,
                column=col,
                fingerprint=store.fingerprint(rule.id, matched),
                path=path,
            )
        )
    return out


def redact_text(text: str, cfg: dict[str, Any], *, path: str | None = None) -> RedactResult:
    """Replace matched secrets/PII with deterministic typed per-run IDs: [REDACTED:LABEL:N]."""
    matches = _collect_text_matches(text, cfg, path=path)
    if not matches:
        return RedactResult(text=text, findings=[], replacements=0)

    id_counters: dict[str, int] = {}
    value_tokens: dict[tuple[str, str], str] = {}
    findings: list[Finding] = []
    parts: list[str] = []
    cursor = 0

    for start, end, rule, matched in matches:
        parts.append(text[cursor:start])
        key = (rule.label, matched)
        placeholder = value_tokens.get(key)
        if placeholder is None:
            idx = id_counters.get(rule.label, 0) + 1
            id_counters[rule.label] = idx
            placeholder = f"[REDACTED:{rule.label}:{idx}]"
            value_tokens[key] = placeholder
        parts.append(placeholder)
        cursor = end
        line, col = _line_col(text, start)
        findings.append(
            Finding(
                rule_id=rule.id,
                category=rule.category,
                severity=rule.severity,
                label=rule.label,
                description=rule.description,
                start=start,
                end=end,
                line=line,
                column=col,
                fingerprint=store.fingerprint(rule.id, matched),
                path=path,
            )
        )
    parts.append(text[cursor:])
    return RedactResult(text="".join(parts), findings=findings, replacements=len(findings))


def unwrap_compact_command(cmd: str) -> str:
    """Strip a leading `python -m promptsuite_compact run [--raw] -- ` wrapper so command rules still apply."""
    return _COMPACT_WRAPPER_RE.sub("", cmd, count=1)


def check_shell_command(cmd: str, cfg: dict[str, Any]) -> list[Finding]:
    """Check a shell command string against dangerous-command rules and inline secret rules."""
    if not cmd or not cmd.strip():
        return []
    inner = unwrap_compact_command(cmd)
    allow_fps = set(cfg.get("allowlist", {}).get("fingerprints", []))
    findings: list[Finding] = []
    cmd_rules = [r for r in all_rules(cfg) if r.category == "command"]
    for rule in cmd_rules:
        if not is_rule_active(rule, cfg) or rule.pattern is None:
            continue
        m = rule.pattern.search(inner)
        if not m:
            continue
        matched = m.group(0)
        if _matches_allowlist_pattern(matched, cfg):
            continue
        fp = store.fingerprint(rule.id, matched)
        if fp in allow_fps:
            continue
        findings.append(
            Finding(
                rule_id=rule.id,
                category=rule.category,
                severity=rule.severity,
                label=rule.label,
                description=rule.description,
                start=m.start(),
                end=m.end(),
                line=1,
                column=m.start() + 1,
                fingerprint=fp,
            )
        )
    findings.extend(scan_text(inner, cfg))
    return findings


def _is_persistence_path(low_name: str, lower_parts: tuple[str, ...]) -> bool:
    if low_name in _SHELL_PROFILE_NAMES:
        return True
    if any(lower_parts[i] == ".git" and lower_parts[i + 1] == "hooks" for i in range(len(lower_parts) - 1)):
        return True
    if ".claude" in lower_parts and low_name in {"settings.json", "settings.local.json"}:
        return True
    return ".copilot" in lower_parts and "hooks" in lower_parts


def _match_builtin_path_rule(
    norm: str, name: str, lower_parts: tuple[str, ...], *, write: bool = False
) -> str | None:
    low_name = name.lower()
    if (low_name == ".env" or low_name.startswith(".env.")) and low_name not in _ENV_SAFE_SUFFIXES:
        return "path_env_file"
    if not low_name.endswith(".pub") and (".ssh" in lower_parts or low_name in _SSH_KEY_NAMES):
        return "path_ssh_keys"
    if (
        (".aws" in lower_parts and low_name in {"credentials", "config"})
        or (".kube" in lower_parts and low_name == "config")
        or low_name in {"kubeconfig", "application_default_credentials.json"}
        or ("gcloud" in lower_parts and "credentials" in low_name)
    ):
        return "path_cloud_creds"
    if any(low_name.endswith(ext) for ext in _PRIVATE_KEY_EXTS):
        return "path_private_key_file"
    if low_name in _TOKEN_FILENAMES or (".docker" in lower_parts and low_name == "config.json"):
        return "path_package_tokens"
    if write and _is_persistence_path(low_name, lower_parts):
        return "path_persistence_config"
    return None


def check_file_path(raw_path: str, cfg: dict[str, Any], *, write: bool = False) -> list[Finding]:
    """Check whether a file path targets sensitive credentials, keys, or .env files."""
    if not raw_path or not raw_path.strip():
        return []
    stripped = raw_path.strip()
    norm = stripped.replace("\\", "/")
    candidates = [norm]
    expanded = os.path.expanduser(stripped)
    real_norm: str | None = None
    if os.path.lexists(expanded):
        resolved = os.path.realpath(expanded).replace("\\", "/")
        if resolved != os.path.abspath(expanded).replace("\\", "/"):
            real_norm = resolved
            candidates.append(real_norm)
    if _is_path_allowlisted(norm, cfg) and (real_norm is None or _is_path_allowlisted(real_norm, cfg)):
        return []

    allow_fps = set(cfg.get("allowlist", {}).get("fingerprints", []))
    custom_path_rules = [
        r for r in compile_custom_rules(cfg)
        if r.category == "path" and is_rule_active(r, cfg) and r.pattern is not None
    ]
    findings: list[Finding] = []
    seen_rules: set[str] = set()

    for cand in candidates:
        p = PurePosixPath(cand)
        matched_builtin = _match_builtin_path_rule(
            cand, p.name, tuple(part.lower() for part in p.parts), write=write
        )
        if matched_builtin and matched_builtin not in seen_rules:
            rule = next(r for r in _PATH_RULES if r.id == matched_builtin)
            if is_rule_active(rule, cfg) and not _matches_allowlist_pattern(cand, cfg):
                fp = store.fingerprint(rule.id, cand)
                if fp not in allow_fps:
                    seen_rules.add(rule.id)
                    findings.append(
                        Finding(
                            rule_id=rule.id,
                            category=rule.category,
                            severity=rule.severity,
                            label=rule.label,
                            description=rule.description,
                            start=0,
                            end=len(cand),
                            line=1,
                            column=1,
                            fingerprint=fp,
                            path=cand,
                        )
                    )

        for rule in custom_path_rules:
            assert rule.pattern is not None
            if rule.id not in seen_rules and rule.pattern.search(cand) and not _matches_allowlist_pattern(cand, cfg):
                fp = store.fingerprint(rule.id, cand)
                if fp not in allow_fps:
                    seen_rules.add(rule.id)
                    findings.append(
                        Finding(
                            rule_id=rule.id,
                            category=rule.category,
                            severity=rule.severity,
                            label=rule.label,
                            description=rule.description,
                            start=0,
                            end=len(cand),
                            line=1,
                            column=1,
                            fingerprint=fp,
                            path=cand,
                        )
                    )
    return findings
