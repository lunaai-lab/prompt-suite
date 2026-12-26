"""Per-prompt detail (`show`), data export (`export`) and age-based retention (`prune`)."""
from __future__ import annotations

import io
import json
import os
import sys

from . import db
from .safe_print import one_line, visible

# ---- show ---------------------------------------------------------------

_PROMPT_COLS = ("prompt_id", "session_id", "client", "status", "kind", "started_at", "ended_at", "latency_ms",
                "model", "llm_call_count", "tool_call_count", "input_tokens", "output_tokens",
                "cache_read_tokens", "cache_write_tokens", "ai_units",
                "feedback_score", "feedback_note", "error_type", "prompt_preview")
_CALL_COLS = ("call_key", "ts", "model", "is_subagent", "duration_ms", "input_tokens", "output_tokens",
              "cache_read_tokens", "cache_write_tokens", "cache_write_1h_tokens", "tool_uses", "nano_aiu", "status")


def resolve_prompt(conn, ref: str) -> str:
    """Exact prompt id, or a unique prefix of one. ValueError otherwise."""
    if conn.execute("SELECT 1 FROM prompts WHERE prompt_id=?", (ref,)).fetchone():
        return ref
    escaped = ref.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    rows = conn.execute("SELECT prompt_id FROM prompts WHERE prompt_id LIKE ? ESCAPE '\\' LIMIT 2",
                        (escaped + "%",)).fetchall()
    if not rows:
        raise ValueError(f"no prompt matches {ref!r}")
    if len(rows) > 1:
        raise ValueError(f"{ref!r} matches more than one prompt; give more of the id")
    return rows[0][0]


def prompt_detail(conn, ref: str) -> dict:
    pid = resolve_prompt(conn, ref)
    row = conn.execute(f"SELECT {', '.join('p.' + c for c in _PROMPT_COLS)}, s.repo, s.git_branch, s.username "
                       "FROM prompts p LEFT JOIN sessions s ON s.session_id = p.session_id "
                       "WHERE p.prompt_id=?", (pid,)).fetchone()
    detail = dict(zip(_PROMPT_COLS + ("repo", "git_branch", "username"), row))
    calls = conn.execute(f"SELECT {', '.join(_CALL_COLS)} FROM llm_calls WHERE prompt_id=? "
                         "ORDER BY ts, call_key", (pid,)).fetchall()
    detail["calls"] = [dict(zip(_CALL_COLS, c)) for c in calls]
    detail["tools"] = dict(conn.execute("SELECT status, COUNT(*) FROM tool_calls WHERE prompt_id=? "
                                        "GROUP BY status ORDER BY status", (pid,)).fetchall())
    return detail


def format_detail(d: dict) -> str:
    from .report import _table

    lines = [f"prompt   {d['prompt_id']}",
             f"session  {d['session_id']}  ({d['client']}, repo {d['repo'] or '-'}, branch {d['git_branch'] or '-'})",
             f"user     {d.get('username') or '-'}",
             f"started  {d['started_at']}  status {d['status']}  latency "
             + ("-" if d["latency_ms"] is None else f"{d['latency_ms'] / 1000:.1f}s"),
             f"model    {d['model'] or '-'}  calls {d['llm_call_count']}  tools {d['tool_call_count']} "
             + (f"({', '.join(f'{k} {v}' for k, v in d['tools'].items())})" if d["tools"] else ""),
             f"tokens   in {d['input_tokens']:,}  out {d['output_tokens']:,}  cache read "
             f"{d['cache_read_tokens']:,}  cache write {d['cache_write_tokens']:,}"
             + ("" if d["ai_units"] is None else f"  AI units {d['ai_units']:.2f}")]
    if d.get("error_type"):
        lines.append(f"error    {d['error_type']} (the turn ended on an API error)")
    if d["feedback_score"] is not None:
        lines.append(f"rating   {d['feedback_score']}/5 {d['feedback_note'] or ''}".rstrip())
    if d["prompt_preview"]:
        lines.append(one_line(f"preview  {d['prompt_preview']}"))
    rows = [[c["ts"] and c["ts"][11:23], c["model"], "sub" if c["is_subagent"] else "main",
             c["input_tokens"], c["output_tokens"], c["cache_read_tokens"], c["cache_write_tokens"],
             c["tool_uses"], c["status"]] for c in d["calls"]]
    lines += ["", _table(["time_utc", "model", "thread", "in", "out", "cache_rd", "cache_wr", "tools", "status"],
                         rows)]
    return "\n".join(lines)


# ---- feedback -----------------------------------------------------------

def set_feedback(conn, ref: str, score: int | None, note: str | None = None) -> str:
    """Rate a prompt 1-5 (score None clears the rating). Returns the full prompt id."""
    if score is not None and not 1 <= score <= 5:
        raise ValueError("score must be from 1 to 5")
    if note is not None and len(note) > 1000:
        raise ValueError("note must be at most 1000 characters")
    pid = resolve_prompt(conn, ref)
    from . import redact
    clean_note = None if (score is None or note is None) else redact.redact(note)
    conn.execute("UPDATE prompts SET feedback_score=?, feedback_note=? WHERE prompt_id=?",
                 (score, clean_note, pid))
    return pid


def last_prompt(conn, client: str | None = None) -> str:
    sql = "SELECT prompt_id FROM prompts WHERE NOT (prompt_id LIKE 'cph:%' AND status = 'open')"
    params = []
    if client:
        sql += " AND client=?"
        params.append(client)
    row = conn.execute(sql + " ORDER BY started_at DESC, rowid DESC LIMIT 1", params).fetchone()
    if not row:
        raise ValueError("no prompts recorded yet")
    return row[0]


# ---- export -------------------------------------------------------------

EXPORT_PROMPT_COLS = tuple(c for c in _PROMPT_COLS if c != "prompt_preview")
EXPORT_CALL_COLS = ("prompt_id", "client") + _CALL_COLS


def export_rows(conn, table="prompts", days=None, include_preview=False, since=None, until=None):
    """(columns, rows) for the export; Copilot hook placeholders are left out."""
    where, params = "NOT (p.prompt_id LIKE 'cph:%' AND p.status = 'open')", []
    start, end = db.window(days, since, until)
    if start:
        where += " AND p.started_at >= ?"
        params.append(start)
    if end:
        where += " AND p.started_at < ?"
        params.append(end)
    if table == "prompts":
        cols = EXPORT_PROMPT_COLS + (("prompt_preview",) if include_preview else ())
        select = ", ".join("p." + c for c in cols) + ", s.repo, s.git_branch, s.username, i.record_hash, i.chain_hash"
        sql = (f"SELECT {select} FROM prompts p LEFT JOIN sessions s ON s.session_id = p.session_id "
               "LEFT JOIN integrity_log i ON i.prompt_id = p.prompt_id "
               f"WHERE {where} ORDER BY p.started_at, p.prompt_id")
        cols = cols + ("repo", "git_branch", "username", "record_hash", "chain_hash")
    elif table == "calls":
        cols = EXPORT_CALL_COLS
        sql = (f"SELECT {', '.join('l.' + c for c in cols)} FROM llm_calls l "
               f"JOIN prompts p ON p.prompt_id = l.prompt_id WHERE {where} ORDER BY l.ts, l.call_key")
    else:
        raise ValueError(f"unknown table {table!r}")
    return list(cols), conn.execute(sql, params).fetchall()


def export(conn, table="prompts", fmt="csv", days=None, include_preview=False, output=None,
           since=None, until=None) -> int:
    cols, rows = export_rows(conn, table, days, include_preview, since, until)
    return write_export(cols, rows, fmt, output)


_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _csv_safe(val: object) -> object:
    if isinstance(val, str) and val.startswith(_CSV_FORMULA_PREFIXES):
        return "'" + val
    return val


def _csv_quote(val: object) -> str:
    s = "" if val is None else str(val)
    if any(c in s for c in (",", '"', "\r", "\n")):
        return '"' + s.replace('"', '""') + '"'
    return s


def write_export(cols, rows, fmt="csv", output=None) -> int:
    buf = io.StringIO()
    if fmt == "csv":
        buf.write(",".join(_csv_quote(c) for c in cols) + "\n")
        for r in rows:
            buf.write(",".join(_csv_quote(_csv_safe(v)) for v in r) + "\n")
    elif fmt == "json":
        json.dump([dict(zip(cols, r)) for r in rows], buf, indent=2)
        buf.write("\n")
    elif fmt == "md":
        from .summary import md_table
        buf.write(md_table(cols, rows) + "\n")
    else:
        raise ValueError(f"unknown format {fmt!r}")
    if output:
        path = os.path.expanduser(output)
        fd = db.private_open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)  # owner-only: may hold previews
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(buf.getvalue())
    else:
        text = buf.getvalue()  # piped data stays exact; only a terminal needs protecting
        sys.stdout.write(visible(text) if sys.stdout.isatty() else text)
    return len(rows)


# ---- prune --------------------------------------------------------------

def prune(conn, older_than_days: int, apply=False) -> dict:
    """Delete prompts that started more than `older_than_days` ago, with their calls and tool calls.

    Dry run unless apply=True. Sessions left without prompts are removed too. Source files are not
    touched: `rescan --all` can import pruned data again from transcripts and exports still on disk.
    """
    if older_than_days < 1:
        raise ValueError("older_than_days must be at least 1")
    cutoff = db.add_seconds(db.now_iso(), -older_than_days * 86400)
    old = "SELECT prompt_id FROM prompts WHERE started_at < :cutoff"
    counts = {
        "prompts": conn.execute(f"SELECT COUNT(*) FROM ({old})", {"cutoff": cutoff}).fetchone()[0],
        "llm_calls": conn.execute(f"SELECT COUNT(*) FROM llm_calls WHERE prompt_id IN ({old})",
                                  {"cutoff": cutoff}).fetchone()[0],
        "tool_calls": conn.execute(f"SELECT COUNT(*) FROM tool_calls WHERE prompt_id IN ({old})",
                                   {"cutoff": cutoff}).fetchone()[0],
    }
    orphan_sessions = ("SELECT session_id FROM sessions WHERE session_id NOT IN "
                       "(SELECT session_id FROM prompts WHERE started_at >= :cutoff)")
    counts["sessions"] = conn.execute(f"SELECT COUNT(*) FROM ({orphan_sessions})", {"cutoff": cutoff}).fetchone()[0]
    result = {"cutoff": cutoff, "applied": bool(apply), "deleted" if apply else "would_delete": counts}
    if not apply:
        return result
    with db.tx(conn):
        p = {"cutoff": cutoff}
        conn.execute(f"DELETE FROM tool_calls WHERE prompt_id IN ({old})", p)
        conn.execute(f"DELETE FROM llm_calls WHERE prompt_id IN ({old})", p)
        conn.execute("DELETE FROM otel_roots WHERE trace_id IN "
                     "(SELECT trace_id FROM prompts WHERE started_at < :cutoff AND trace_id IS NOT NULL)", p)
        conn.execute("DELETE FROM prompts WHERE started_at < :cutoff", p)
        conn.execute(f"DELETE FROM sessions WHERE session_id IN ({orphan_sessions})", p)
    return result
