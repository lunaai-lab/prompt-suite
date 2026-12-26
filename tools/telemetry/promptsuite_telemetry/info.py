"""`python -m promptsuite_telemetry --version` and `--info`: read-only facts about this install.

Nothing here creates, migrates or writes the database, and the hash chain is not verified
(that is `python -m promptsuite_telemetry verify`), so both commands stay fast and safe to run anywhere.
"""
from __future__ import annotations

import json
import os
import platform
import shutil
import sqlite3
import sys

from . import __version__, db, install, integrity, settings
from .launcher import localize
from .safe_print import safe_print as print


def schema_version() -> int | None:
    """PRAGMA user_version of the existing database, or None if it is missing or unreadable."""
    path = db.db_path()
    if not os.path.exists(path):
        return None
    try:
        conn = sqlite3.connect(db.sqlite_uri(path), uri=True, timeout=2)
        try:
            return conn.execute("PRAGMA user_version").fetchone()[0]
        finally:
            conn.close()
    except sqlite3.Error:
        return None


def _schema_text(v: int | None) -> str:
    if v is None:
        return "no database yet" if not os.path.exists(db.db_path()) else "unreadable"
    if v == db.SCHEMA_VERSION:
        return f"{v} (current)"
    if v < db.SCHEMA_VERSION:
        return f"{v} (upgrades to {db.SCHEMA_VERSION} on first use)"
    return f"{v} (newer than this app's {db.SCHEMA_VERSION}; upgrade promptsuite-telemetry)"


def version_text() -> str:
    return f"promptsuite-telemetry {__version__}\ndatabase schema: {_schema_text(schema_version())}"


def _size(path: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def human(n: int) -> str:
    size = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{int(size)} B" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{n} B"  # pragma: no cover


def _hooks(label: str, path: str, missing_fn, total: int) -> dict:
    out = {"tool": label, "file": path}
    try:
        data = install._read_json(path)
    except install.ApplyError as e:
        return {**out, "state": "unreadable", "detail": str(e)}
    if data is None:
        return {**out, "state": "not installed"}
    missing = missing_fn(data)
    if len(missing) == total:
        return {**out, "state": "not installed"}
    return {**out, "state": "installed" if not missing else "partial",
            "detail": "" if not missing else "missing " + ", ".join(missing) + localize("; run `python -m promptsuite_telemetry init --apply`")}


def _stats(path: str) -> dict:
    try:
        conn = sqlite3.connect(db.sqlite_uri(path), uri=True, timeout=2)
    except sqlite3.Error as e:
        return {"error": str(e)}
    try:
        def one(sql):
            try:
                return conn.execute(sql).fetchone()[0]
            except sqlite3.Error:
                return None
        first_last = conn.execute("SELECT MIN(started_at), MAX(started_at) FROM prompts").fetchone()
        return {
            "prompts": one("SELECT COUNT(*) FROM prompts"),
            "sessions": one("SELECT COUNT(*) FROM sessions"),
            "model_calls": one("SELECT COUNT(*) FROM llm_calls"),
            "tool_calls": one("SELECT COUNT(*) FROM tool_calls"),
            "first_prompt": first_last[0], "last_prompt": first_last[1],
            "users": one("SELECT COUNT(DISTINCT username) FROM sessions"),
            "clients": [r[0] for r in conn.execute("SELECT DISTINCT client FROM prompts ORDER BY 1")],
            "sealed": one("SELECT COUNT(*) FROM integrity_log"),
        }
    except sqlite3.Error as e:
        return {"error": str(e)}
    finally:
        conn.close()


def _anchor() -> dict:
    a = integrity.anchor_config()
    paths = integrity.anchor_paths(a)
    if not paths:
        return {"configured": False}
    last = None
    for p in paths:
        entries = integrity.read_anchors(p)
        if entries and (last is None or entries[-1].get("at", "") > last.get("at", "")):
            last = entries[-1]
    return {"configured": True, "file": a.get("file"), "git": a.get("git"),
            "last": {"seq": last.get("seq"), "at": last.get("at")} if last else None}


def collect() -> dict:
    path = db.db_path()
    exists = os.path.exists(path)
    home = db.home()
    cfg = settings.load()
    info = {
        "app_version": __version__,
        "schema_version": schema_version(),
        "schema_expected": db.SCHEMA_VERSION,
        "install": {
            "package": os.path.dirname(os.path.abspath(__file__)),
            "executable": shutil.which("promptsuite-telemetry"),
            "python": f"{sys.executable} ({platform.python_version()})",
            "platform": platform.platform(),
        },
        "data_folder": home,
        "database": path,
        "database_exists": exists,
        "database_bytes": _size(path),
        "wal_bytes": _size(path + "-wal"),
        "recording": settings.enabled(cfg),
        "storage": settings.store(),
        "hooks": [
            _hooks("Claude Code", install.claude_settings_path(), install.claude_missing_events,
                   len(install.CLAUDE_HOOKS["hooks"])),
            _hooks("Copilot CLI", install.copilot_hooks_path(), install.copilot_missing_events,
                   len(install.COPILOT_HOOKS["hooks"])),
        ],
        "anchor": _anchor(),
        "stats": _stats(path) if exists and settings.store() == "sqlite" else None,
    }
    return info


def _fmt(info: dict) -> str:
    v = info["schema_version"]
    i = info["install"]
    lines = [
        f"promptsuite-telemetry {info['app_version']}",
        f"  database schema: {_schema_text(v)}",
        "",
        "Install",
        f"  package:     {i['package']}",
        f"  executable:  {i['executable'] or '(not on PATH)'}",
        f"  python:      {i['python']}",
        f"  platform:    {i['platform']}",
        "",
        "Data",
        f"  folder:      {info['data_folder']}",
        f"  database:    {info['database']}" + ("" if info["database_exists"] else " (not created yet)"),
        f"  size:        {human(info['database_bytes'])}"
        + (f" (+ {human(info['wal_bytes'])} write-ahead log)" if info["wal_bytes"] else ""),
        f"  recording:   {'on' if info['recording'] else 'off'} ({info['storage']} storage)",
    ]
    st = info["stats"]
    if st and "error" in st:
        lines.append(f"  records:     unreadable ({st['error']})")
    elif st:
        lines += [
            f"  prompts:     {st['prompts']}  (sessions {st['sessions']}, model calls {st['model_calls']}, "
            f"tool calls {st['tool_calls']})",
            f"  first/last:  {st['first_prompt'] or '-'}  /  {st['last_prompt'] or '-'}",
            f"  users:       {st['users']}   clients: {', '.join(st['clients']) or '-'}",
            localize(f"  sealed:      {st['sealed']} prompts in the hash chain (run `python -m promptsuite_telemetry verify` to check it)")
            if st["sealed"] is not None else "  sealed:      n/a (older schema)",
        ]
    lines += ["", "AI tool hooks"]
    for h in info["hooks"]:
        lines.append(f"  {h['tool']}: {h['state']}" + (f" ({h['detail']})" if h.get("detail") else "")
                     + f"  [{h['file']}]")
    a = info["anchor"]
    lines += ["", "Anchor"]
    if not a["configured"]:
        lines.append(localize("  not set (see `python -m promptsuite_telemetry anchor set --file PATH`)"))
    else:
        lines.append(f"  file: {a['file'] or '-'}   git: {a['git'] or '-'}")
        last = a["last"]
        lines.append(f"  last anchor: #{last['seq']} at {last['at']}" if last else "  last anchor: none written yet")
    return "\n".join(lines)


def run_info(as_json: bool = False) -> int:
    info = collect()
    print(json.dumps(info, indent=2) if as_json else _fmt(info))
    return 0
