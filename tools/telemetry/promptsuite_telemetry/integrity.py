"""Tamper evidence: a hash chain over recorded prompts, plus optional external anchors.

Each prompt is sealed once into `integrity_log` (seq, prompt_id, record_hash, chain_hash).
  record_hash = SHA-256 of the canonical JSON of the immutable fields (below)
  chain_hash  = SHA-256(previous chain_hash + "\\n" + record_hash)
Editing a sealed prompt, or deleting/reordering log rows, breaks the chain at that point.

Only fields that do not change after the prompt is recorded are hashed (token counts, latency and
status are filled in later, so they are not). `prompt_sha256` is the hash of the full prompt text,
so the text is covered even when the stored preview is truncated or off.

This is evidence, not proof: whoever can rewrite the whole database can recompute the chain. An
anchor (head hash, count, time) copied outside the data folder makes rewriting history before it
detectable, unless the anchor destination is rewritten too.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess

from . import db, settings
from .launcher import module_argv

FIELDS = ("prompt_id", "session_id", "client", "kind", "username", "started_at", "prompt_sha256", "prompt_preview")
GENESIS = "0" * 64
ANCHOR_NAME = "promptsuite-telemetry-anchors.jsonl"

SCHEMA = """
CREATE TABLE IF NOT EXISTS integrity_log (
  seq         INTEGER PRIMARY KEY AUTOINCREMENT,
  prompt_id   TEXT NOT NULL UNIQUE,
  record_hash TEXT NOT NULL,
  chain_hash  TEXT NOT NULL,
  sealed_at   TEXT NOT NULL
);
"""


def canonical(values) -> str:
    """Unambiguous serialization: JSON list in a fixed order, so ("ab","c") != ("a","bc")."""
    return json.dumps(list(values), ensure_ascii=True, separators=(",", ":"))


def record_hash(values) -> str:
    return hashlib.sha256(canonical(values).encode("utf-8")).hexdigest()


def chain_next(prev: str, rec: str) -> str:
    return hashlib.sha256(f"{prev}\n{rec}".encode("ascii")).hexdigest()


_SELECT = ("SELECT p.prompt_id, p.session_id, p.client, p.kind, s.username, p.started_at, "
           "p.prompt_sha256, p.prompt_preview FROM prompts p LEFT JOIN sessions s ON s.session_id = p.session_id")
# Copilot rows built from OTel traces are corrected until they finish, so they wait for that. `cph:` rows
# come from the Copilot hook (the prompt text); they are sealed at once and may later be merged into the
# trace row, after which `verify` counts them as "missing" (not a failure unless --strict).
_SEALABLE = "(p.prompt_id LIKE 'cph:%' OR p.client <> 'copilot-cli' OR p.status <> 'open')"


def head(conn):
    """(seq, chain_hash) of the last sealed record, or (0, GENESIS)."""
    row = conn.execute("SELECT seq, chain_hash FROM integrity_log ORDER BY seq DESC LIMIT 1").fetchone()
    return (row[0], row[1]) if row else (0, GENESIS)


def seal(conn) -> int:
    """Seal prompts not yet in the log, oldest first. Existing rows are never certified retroactively
    by an upgrade: the first call after upgrading seals only what is in the database at that moment,
    so run `python -m promptsuite_telemetry verify` for what is covered. Returns the number sealed."""
    with db.tx(conn):
        rows = conn.execute(
            f"{_SELECT} WHERE {_SEALABLE} AND p.prompt_id NOT IN (SELECT prompt_id FROM integrity_log) "
            "ORDER BY p.started_at, p.prompt_id"
        ).fetchall()
        if not rows:
            return 0
        _, prev = head(conn)
        for r in rows:
            rec = record_hash(r)
            prev = chain_next(prev, rec)
            conn.execute(
                "INSERT INTO integrity_log (prompt_id, record_hash, chain_hash, sealed_at) VALUES (?,?,?,?)",
                (r[0], rec, prev, db.now_iso()),
            )
    return len(rows)


def verify(conn, anchors=None):
    """Recompute the chain. Returns a dict: ok, sealed, unsealed, missing, problems (list of str)."""
    problems, missing = [], 0
    prev, count = GENESIS, 0
    for seq, pid, rec, chain in conn.execute(
            "SELECT seq, prompt_id, record_hash, chain_hash FROM integrity_log ORDER BY seq").fetchall():
        count += 1
        prev = chain_next(prev, rec)
        if prev != chain:
            problems.append(f"seq {seq} ({pid}): chain broken; the log was edited or a row removed before it")
            break
        row = conn.execute(f"{_SELECT} WHERE p.prompt_id = ?", (pid,)).fetchone()
        if row is None:
            missing += 1
        elif record_hash(row) != rec:
            problems.append(f"seq {seq} ({pid}): record changed after it was sealed")
            break
    unsealed = conn.execute(f"SELECT COUNT(*) FROM prompts p WHERE {_SEALABLE} AND p.prompt_id NOT IN "
                            "(SELECT prompt_id FROM integrity_log)").fetchone()[0]
    for a in anchors or []:
        row = conn.execute("SELECT chain_hash FROM integrity_log WHERE seq = ?", (a.get("seq"),)).fetchone()
        if row is None:
            problems.append(f"anchor {a.get('at')}: log has no record #{a.get('seq')} (history truncated)")
            break
        if row[0] != a.get("head"):
            problems.append(f"anchor {a.get('at')}: record #{a.get('seq')} differs from the anchored hash "
                            "(history rewritten before this anchor)")
            break
    return {"ok": not problems, "sealed": count, "unsealed": unsealed, "missing": missing, "problems": problems}


# ---- anchors -------------------------------------------------------------

def anchor_config(cfg=None) -> dict:
    cfg = settings.load() if cfg is None else cfg
    a = cfg.get("anchor")
    return a if isinstance(a, dict) else {}


def set_anchor(file=None, git=None):
    cfg = settings.load()
    a = anchor_config(cfg)
    if file:
        a["file"] = os.path.abspath(os.path.expanduser(file))
    if git:
        a["git"] = os.path.abspath(os.path.expanduser(git))
    cfg["anchor"] = a
    settings.save(cfg)
    return a


def clear_anchor():
    cfg = settings.load()
    cfg.pop("anchor", None)
    settings.save(cfg)


def read_anchors_checked(path: str) -> tuple[list[dict], list[str]]:
    """Read external anchor JSONL, returning (valid_entries, problems)."""
    out: list[dict] = []
    problems: list[str] = []
    try:
        with open(path, encoding="utf-8") as f:
            for lineno, line in enumerate(f, 1):
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line)
                except ValueError as e:
                    problems.append(f"anchor {path} line {lineno}: invalid JSON ({e})")
                    continue
                if isinstance(obj, dict) and "seq" in obj and "head" in obj:
                    out.append(obj)
                else:
                    problems.append(f"anchor {path} line {lineno}: missing seq or head")
    except OSError as e:
        problems.append(f"anchor {path} unreadable: {e}")
        return out, problems
    if not out and not problems:
        problems.append(f"anchor {path} is empty")
    return out, problems


def read_anchors(path):
    return read_anchors_checked(path)[0]


def anchor_paths(a: dict):
    """Anchor files to check: the configured file and the git repo's file."""
    paths = []
    if a.get("file"):
        paths.append(a["file"])
    if a.get("git"):
        paths.append(os.path.join(a["git"], ANCHOR_NAME))
    return paths


def write_anchor(conn, a=None, push=True):
    """Seal, then append {seq, head, count, at} to each configured destination (skipped when the head
    has not moved). Returns (entry, destinations written) or (None, []) when nothing is configured."""
    a = anchor_config() if a is None else a
    paths = anchor_paths(a)
    if not paths:
        return None, []
    seal(conn)
    seq, h = head(conn)
    if seq == 0:
        return None, []
    entry = {"seq": seq, "head": h, "count": seq, "at": db.now_iso()}
    written = []
    for p in paths:
        existing = read_anchors(p)
        if existing and existing[-1].get("head") == h:
            continue
        os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
        fd = db.private_open(p, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, sort_keys=True) + "\n")
        os.chmod(p, 0o600)
        written.append(p)
    if a.get("git") and os.path.join(a["git"], ANCHOR_NAME) in written and push:
        _git_publish(a["git"], entry)
    return entry, written


def _git_publish(repo, entry):
    """Commit and push in the background: a hook must stay fast. Failures go to errors.log."""
    msg = f"anchor #{entry['seq']}"
    cmd = module_argv("promptsuite_telemetry.anchor_push", str(repo), ANCHOR_NAME, msg, db.error_log_path())
    try:
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,  # noqa: S603
                         start_new_session=not db.WINDOWS)
    except OSError as e:
        db.log_error(f"anchor git: {e!r}")
