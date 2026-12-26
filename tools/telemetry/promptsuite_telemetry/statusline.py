"""`python -m promptsuite_telemetry statusline`: one short line for the Claude Code status bar.

Claude Code runs it after each assistant message with session JSON on stdin. It must be fast and
never fail: it opens the database read-only with a short lock wait, imports nothing, and prints
an empty line on any problem. It shows "PT off" while recording is off, and reads prompts.jsonl
when there is no SQLite.
"""
import json
import os
import sys

_TOTAL = "COALESCE(SUM(input_tokens + output_tokens + cache_read_tokens + cache_write_tokens), 0)"


def line(conn, session_id):
    from .budget import tokens
    from .db import local_day_start
    today_tok, today_aiu = conn.execute(
        f"SELECT {_TOTAL}, SUM(ai_units) FROM prompts "
        "WHERE started_at >= ? AND NOT (prompt_id LIKE 'cph:%' AND status = 'open')", (local_day_start(1),)).fetchone()
    parts = [f"today {tokens(today_tok)} tok" + (f" + {today_aiu:.1f} AIU" if today_aiu else "")]
    alerts = _alerts_today(conn)
    if alerts:
        parts.append(f"⚠ {alerts} alert{'s' if alerts > 1 else ''}")
    if session_id:
        (session_tok,) = conn.execute(f"SELECT {_TOTAL} FROM prompts WHERE session_id=?", (session_id,)).fetchone()
        parts.append(f"session {tokens(session_tok)} tok")
        last = conn.execute("SELECT status, error_type FROM prompts WHERE session_id=? "
                            "ORDER BY started_at DESC, rowid DESC LIMIT 1", (session_id,)).fetchone()
        if last and last[0] == "error":
            parts.append(f"last turn failed: {last[1] or 'error'}")
    return "PT " + " · ".join(parts)


def _alerts_today(conn) -> int:
    """Prompts since local midnight that the anomaly detector flags (same rules as `alerts --days 1`)."""
    from .db import local_day_start
    from .insights import find_anomalies
    start = local_day_start(1)
    return len({a["prompt_id"] for a in find_anomalies(conn, days=1)["alerts"] if a["started_at"] >= start})


def jsonl_line(session_id):
    from .budget import record_tokens, tokens
    from .db import local_day_start
    from .jsonl_store import read_records
    recs = read_records()
    start = local_day_start(1)
    parts = [f"today {tokens(sum(record_tokens(r) for r in recs if r['started_at'] >= start))} tok"]
    if session_id:
        mine = [r for r in recs if r.get("session_id") == session_id]
        parts.append(f"session {tokens(sum(record_tokens(r) for r in mine))} tok")
        if mine and mine[-1].get("status") == "error":
            parts.append(f"last turn failed: {mine[-1].get('error_type') or 'error'}")
    return "PT " + " · ".join(parts)


def _budget_part(conn, cwd):
    try:
        from . import budget
        rows, _ = budget.status(conn, cwd)
        w = budget.worst(rows)
        return f" · {budget.short(w)}" if w else ""
    except Exception:  # noqa: BLE001 - a broken budget file must not blank the whole line
        return ""


def run(stdin=None, stdout=None):
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    out = ""
    sid = cwd = None
    try:  # a bad payload only loses the session and budget parts
        raw = stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        if isinstance(payload, dict):
            sid = payload.get("session_id")
            ws = payload.get("workspace") if isinstance(payload.get("workspace"), dict) else {}
            cwd = ws.get("current_dir") or payload.get("cwd")
    except Exception:  # noqa: BLE001
        sid = None
    cwd = cwd if isinstance(cwd, str) else None
    try:
        from . import settings
        from .db import db_path, sqlite_uri
        path = db_path()
        if not settings.enabled():
            out = "PT off"
        elif settings.store() == "jsonl":
            out = jsonl_line(sid if isinstance(sid, str) else None) + _budget_part(None, cwd)
        elif os.path.exists(path):
            import sqlite3
            conn = sqlite3.connect(sqlite_uri(path), uri=True, timeout=0.5)
            try:
                out = line(conn, sid if isinstance(sid, str) else None) + _budget_part(conn, cwd)
            finally:
                conn.close()
    except Exception:  # noqa: BLE001 - a status line must never show a traceback
        out = ""
    from .safe_print import one_line
    print(one_line(out), file=stdout)
    return 0
