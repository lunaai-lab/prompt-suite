import json
import os
import time

from . import copilot, db, insights
from .budget import tokens
from .launcher import localize
from .safe_print import one_line
from .safe_print import safe_print as print

NOTE = "Tokens are input + output + cache reads + cache writes. Copilot also reports its own AI units."


def _table(headers, rows):
    rows = [["" if v is None else one_line(str(v)) for v in r] for r in rows]
    widths = [max(len(h), *(len(r[i]) for r in rows)) if rows else len(h) for i, h in enumerate(headers)]
    lines = ["  ".join(h.ljust(w) for h, w in zip(headers, widths))]
    lines += ["  ".join(v.ljust(w) for v, w in zip(r, widths)) for r in rows]
    return "\n".join(lines)


def sync(conn):
    try:
        copilot.import_all(conn, retention=True)
    except Exception as e:
        db.log_error(f"import before report: {e!r}")


GROUPS = {
    "day": ("date(p.started_at,'localtime')", ""),
    "repo": ("COALESCE(s.repo,'(unknown)')", "LEFT JOIN sessions s ON s.session_id=p.session_id"),
    "user": ("COALESCE(s.username,'(unknown)')", "LEFT JOIN sessions s ON s.session_id=p.session_id"),
    "model": ("COALESCE(p.model,'(none)')", ""),
    "client": ("p.client", ""),
    "session": ("p.session_id || ' (' || COALESCE(s.repo,'-') || ')'",
                "LEFT JOIN sessions s ON s.session_id=p.session_id"),
}
# Sessions sort by when they started, newest first; the other groupings sort by key.
_ORDER = {"session": "MIN(p.started_at) DESC"}


def _where(start, end, col="p.started_at"):
    sql, params = "NOT (p.prompt_id LIKE 'cph:%' AND p.status = 'open')", []
    if start:
        sql += f" AND {col}>=?"
        params.append(start)
    if end:
        sql += f" AND {col}<?"
        params.append(end)
    return sql, params


def stats(conn, days=7, by="day", since=None, until=None):
    sync(conn)
    expr, join = GROUPS[by]
    where, params = _where(*db.window(days, since, until))
    rows = conn.execute(
        f"""SELECT {expr} AS g, COUNT(*), SUM(p.input_tokens), SUM(p.output_tokens), SUM(p.cache_read_tokens),
                   SUM(p.cache_write_tokens),
                   SUM(p.input_tokens+p.output_tokens+p.cache_read_tokens+p.cache_write_tokens),
                   ROUND(SUM(p.ai_units),2), ROUND(AVG(p.latency_ms)/1000.0,1)
            FROM prompts p {join} WHERE {where}
            GROUP BY g ORDER BY {_ORDER.get(by, "g DESC")}""", params).fetchall()
    print(_table([by, "prompts", "input", "output", "cache_read", "cache_write", "tokens", "ai_units", "avg_s"],
                 rows))
    print(f"\n{NOTE}")


def tool_rows(conn, days=7, since=None, until=None, limit=30):
    """Per tool name: calls, failures, failure rate, prompts. Names are recorded from 1.4.0 on."""
    where, params = _where(*db.window(days, since, until))
    return conn.execute(
        f"""SELECT COALESCE(t.name, '(unnamed)') AS tool, p.client, COUNT(*) AS calls,
                   SUM(t.status='error') AS failed, SUM(t.status='unknown') AS unknown,
                   ROUND(100.0*SUM(t.status='error')/NULLIF(SUM(t.status!='unknown'),0),1) AS fail_pct,
                   COUNT(DISTINCT t.prompt_id) AS prompts
            FROM tool_calls t JOIN prompts p ON p.prompt_id=t.prompt_id WHERE {where}
            GROUP BY tool, p.client ORDER BY calls DESC, tool LIMIT ?""", params + [limit]).fetchall()


def tools(conn, days=7, since=None, until=None, limit=30, as_json=False):
    sync(conn)
    cols = ["tool", "client", "calls", "failed", "unknown", "fail_pct", "prompts"]
    rows = tool_rows(conn, days, since, until, limit)
    if as_json:
        print(json.dumps([dict(zip(cols, r)) for r in rows], indent=2))
        return
    print(_table(cols, rows))
    print("\nfail_pct leaves out calls whose outcome was not recorded. Tools recorded before 1.4.0 "
          "show as (unnamed); `rescan --all` names them where the transcripts still exist.")


def tail(conn, n=20, as_json=False):
    sync(conn)
    rows = conn.execute(
        """SELECT p.prompt_id, p.started_at, p.client, p.status, p.model, p.latency_ms,
                  p.llm_call_count, p.tool_call_count,
                  p.input_tokens + p.output_tokens + p.cache_read_tokens + p.cache_write_tokens,
                  p.ai_units, p.prompt_preview, s.username
           FROM prompts p LEFT JOIN sessions s ON s.session_id = p.session_id WHERE NOT (p.prompt_id LIKE 'cph:%' AND p.status = 'open')
           ORDER BY p.started_at DESC LIMIT ?""", (n,)).fetchall()
    print_tail([dict(zip(TAIL_KEYS, r)) for r in rows], as_json)


TAIL_KEYS = ("prompt_id", "started_at", "client", "status", "model", "latency_ms", "llm_call_count",
             "tool_call_count", "total_tokens", "ai_units", "prompt_preview", "username")


def tail_records(prompts):
    """Prompts as plain dicts with exactly TAIL_KEYS, the same shape for SQLite and JSONL storage."""
    out = []
    for p in prompts:
        rec = {k: p.get(k) for k in TAIL_KEYS}
        if rec["total_tokens"] is None:
            parts = [p.get(k) for k in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")]
            rec["total_tokens"] = sum(v for v in parts if isinstance(v, (int, float))) if any(
                isinstance(v, (int, float)) for v in parts) else None
        out.append(rec)
    return out


def print_tail(prompts, as_json=False):
    """Newest first. The id column is a prefix that `show` and `feedback` accept."""
    if as_json:
        print(json.dumps(tail_records(prompts), indent=2, default=str))
        return
    rows = [[(p["prompt_id"] or "")[:20], (p["started_at"] or "")[:19], p.get("username"), p["client"], p["status"], p["model"],
             None if p["latency_ms"] is None else f"{p['latency_ms'] / 1000:.1f}", p["llm_call_count"],
             p["tool_call_count"], None if p.get("total_tokens") is None else tokens(p["total_tokens"]),
             None if p["ai_units"] is None else f"{p['ai_units']:.2f}", (p["prompt_preview"] or "")[:50] or None]
            for p in prompts]
    print(_table(["id", "started_utc", "user", "client", "status", "model", "secs", "llm", "tools", "tokens", "aiu",
                  "preview"], rows))
    print(f"\n{NOTE}")


def _resolve_session(conn, ref):
    if conn.execute("SELECT 1 FROM sessions WHERE session_id=?", (ref,)).fetchone():
        return ref
    escaped = ref.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    rows = conn.execute("SELECT session_id FROM sessions WHERE session_id LIKE ? ESCAPE '\\' LIMIT 2",
                        (escaped + "%",)).fetchall()
    if not rows:
        raise ValueError(f"no session matches {ref!r}")
    if len(rows) > 1:
        raise ValueError(f"{ref!r} matches more than one session; give more of the id")
    return rows[0][0]


def session_timeline(conn, ref):
    """Chronological prompt, model-call and tool-call events for one session."""
    sid = _resolve_session(conn, ref)
    session = conn.execute(
        """SELECT session_id, client, repo, git_branch, started_at, ended_at, end_reason, username
           FROM sessions WHERE session_id=?""", (sid,)).fetchone()
    session_keys = ("session_id", "client", "repo", "git_branch", "started_at", "ended_at", "end_reason", "username")
    prompts = conn.execute(
        """SELECT prompt_id, started_at, status, latency_ms, prompt_preview, error_type
           FROM prompts WHERE session_id=? AND NOT (prompt_id LIKE 'cph:%' AND status = 'open')""", (sid,)).fetchall()
    calls = conn.execute(
        """SELECT c.call_key, c.prompt_id, c.ts, c.duration_ms, c.model, c.is_subagent,
                  c.input_tokens, c.output_tokens, c.cache_read_tokens, c.cache_write_tokens,
                  c.nano_aiu, c.status, p.started_at
           FROM llm_calls c JOIN prompts p ON p.prompt_id=c.prompt_id
           WHERE p.session_id=?""", (sid,)).fetchall()
    tools = conn.execute(
        """SELECT t.call_key, t.prompt_id, t.ts, t.duration_ms, t.name, t.status, p.started_at
           FROM tool_calls t JOIN prompts p ON p.prompt_id=t.prompt_id
           WHERE p.session_id=?""", (sid,)).fetchall()
    events = []
    for p in prompts:
        events.append({
            "timestamp": p[1], "type": "prompt", "prompt_id": p[0], "name": p[4],
            "status": p[2], "duration_ms": p[3], "error": p[5],
        })
    for c in calls:
        at = c[2]
        events.append({
            "timestamp": at or c[12], "timestamp_known": at is not None,
            "type": "model_call", "prompt_id": c[1], "call_key": c[0], "name": c[4],
            "status": c[11], "duration_ms": c[3], "is_subagent": bool(c[5]),
            "input_tokens": c[6], "output_tokens": c[7],
            "cache_read_tokens": c[8], "cache_write_tokens": c[9],
            "ai_units": None if c[10] is None else c[10] / 1e9,
            "error": "model call failed" if c[11] == "error" else None,
        })
    for t in tools:
        at = t[2]
        events.append({
            "timestamp": at or t[6], "timestamp_known": at is not None,
            "type": "tool_call", "prompt_id": t[1], "call_key": t[0], "name": t[4],
            "status": t[5], "duration_ms": t[3],
            "error": "tool failed" if t[5] == "error" else None,
        })
    order = {"prompt": 0, "model_call": 1, "tool_call": 2}
    events.sort(key=lambda e: (e["timestamp"] or "", order[e["type"]], e["prompt_id"],
                               e.get("call_key") or ""))
    return {"session": dict(zip(session_keys, session)), "events": events}


def timeline(conn, ref, as_json=False):
    sync(conn)
    data = session_timeline(conn, ref)
    if as_json:
        print(json.dumps(data, indent=2))
        return data
    s = data["session"]
    print(f"session  {s['session_id']}  ({s['client']}, repo {s['repo'] or '-'}, "
          f"branch {s['git_branch'] or '-'}, user {s['username'] or '-'})")
    rows = []
    for e in data["events"]:
        at = (e["timestamp"] or "")
        if not e.get("timestamp_known", True):
            at += "*"  # migrated tool/call rows without their own timestamp use the prompt start
        duration = None if e["duration_ms"] is None else f"{e['duration_ms'] / 1000:.1f}"
        if e["type"] == "model_call":
            detail = f"in {tokens(e['input_tokens'] + e['cache_read_tokens'] + e['cache_write_tokens'])} / " \
                     f"out {tokens(e['output_tokens'])}"
            if e["is_subagent"]:
                detail += " (subagent)"
            if e["ai_units"] is not None:
                detail += f" · {e['ai_units']:.2f} AIU"
            if e["name"]:
                detail = f"{e['name']}: {detail}"
        else:
            detail = e["name"] or e["prompt_id"]
        rows.append([at[:23], e["type"], e["status"], duration, detail, e["error"], e["prompt_id"]])
    print(_table(["time_utc", "event", "status", "secs", "detail", "error", "prompt_id"], rows))
    print("\n* timestamp unavailable; placed at the prompt start. Prompt previews are redacted.")
    return data




def waste(conn, days=7, limit=20, as_json=False):
    sync(conn)
    data = insights.find_waste(conn, days, limit)
    if as_json:
        print(json.dumps(data, indent=2))
        return data
    share = f" ({100 * data['rebuilt_tokens'] / data['total_tokens']:.1f}% of all tokens)" \
        if data["total_tokens"] else ""
    print(f"Last {days} days: {data['flagged_prompts']} flagged prompts, {tokens(data['rebuilt_tokens'])} "
          f"rebuilt cache tokens{share}, {tokens(data['rebuilt_while_cache_live_tokens'])} of them while the cache "
          f"was live; {data['sessions_with_repeated_rebuilds']} sessions rebuilt the cache more than once.\n")
    rows = [[f["started_at"][:19], f["client"], f["repo"], f["model"], ",".join(f["signals"]),
             f["rebuilds"], f["rebuilds_while_cache_live"], f["rebuilt_tokens"],
             f["rebuilt_while_cache_live_tokens"], f"{f['longest_gap_s']:.0f}", f["total_tokens"], f["prompt_id"]]
            for f in data["findings"]]
    print(_table(["started_utc", "client", "repo", "model", "signals", "rebuilds", "while_live",
                  "rebuilt_tok", "live_rebuilt_tok", "max_gap_s", "tokens", "prompt_id"], rows))
    print("\nRebuilt tokens were written to the cache again where a warm cache would have read them. "
          f"Rebuilds after an idle gap over {insights.CACHE_TTL_S}s ({insights.CACHE_TTL_1H_S}s for sessions "
          "using the 1-hour cache) are often unavoidable; "
          "'while_live' rebuilds happened inside the cache lifetime and are worth investigating.")
    return data


def alerts(conn, days=1, baseline_days=30, factor=3.0, as_json=False):
    sync(conn)
    data = insights.find_anomalies(conn, days, baseline_days, factor)
    if as_json:
        print(json.dumps(data, indent=2))
        return data
    if data["alerts"]:
        rows = [[a["started_at"][:19], a["client"], a["repo"], a["model"], a["metric"],
                 a["value"], a["baseline_p95"], "inf" if a["ratio"] is None else f"{a['ratio']}x",
                 a["prompt_id"]] for a in data["alerts"]]
        print(_table(["started_utc", "client", "repo", "model", "metric", "value", "p95", "ratio",
                      "prompt_id"], rows))
    else:
        print(f"No anomalies in the last {days} days (threshold {factor}x the {baseline_days}-day p95).")
    if data["insufficient_baseline"]:
        print(f"\nSkipped (fewer than {data['min_baseline_samples']} baseline prompts): "
              + ", ".join(data["insufficient_baseline"]))
    return data


def pr_summary(conn, repo, branch, days=None, fmt="md"):
    sync(conn)
    data = insights.pr_usage(conn, repo, branch, days)
    if fmt == "json":
        print(json.dumps(data, indent=2))
    elif fmt == "trailer":
        print(insights.pr_trailer(data))
    else:
        print(insights.pr_markdown(data), end="")
    return data


def dashboard(conn, days=7, output=None):
    from .dashboard import write
    sync(conn)
    return write(conn, days, output)


def rescan(conn):
    from . import claude
    with db.tx(conn):
        conn.execute("UPDATE file_offsets SET byte_offset=0, inode=NULL, size=NULL")
    paths = conn.execute("SELECT path, kind FROM file_offsets").fetchall()
    for path, kind in paths:
        if not os.path.exists(path):
            continue
        if kind == "claude_transcript":
            claude.ingest_transcript(conn, path)
        elif kind == "copilot_otel":
            copilot.import_file(conn, path)
    with db.tx(conn):
        copilot.join_pending(conn)
        for (pid,) in conn.execute("SELECT prompt_id FROM prompts").fetchall():
            db.recompute_prompt(conn, pid)
    for (pid,) in conn.execute("SELECT prompt_id FROM prompts WHERE client='claude-code'").fetchall():
        claude.finalize(conn, pid, close=False)


def _recent_errors(path, limit=3, max_bytes=32 * 1024, line_length=240):
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - max_bytes))
            raw = f.read()
    except FileNotFoundError:
        return []
    lines = raw.splitlines()
    partial_first = size > max_bytes and bool(lines)  # the window may start mid-line
    texts = [line.decode("utf-8", errors="replace").strip() for line in lines]
    if partial_first:
        texts[0] = "..." + texts[0] if texts[0] else ""  # kept, marked as cut; only shown if few newer
    texts = [t for t in texts if t]  # drop blank lines before taking the newest `limit`
    result = []
    for text in reversed(texts[-limit:]):
        if len(text) > line_length:
            text = text[:line_length - 3] + "..."
        result.append(text)
    return result


def _print_recent_errors():
    try:
        errors = _recent_errors(db.error_log_path())
    except OSError as e:
        print(f"WARN cannot read recent telemetry errors: {e}")
        print(f"     next: check access to {db.error_log_path()}")
        return
    if not errors:
        print("ok   no errors logged")
        return
    print(f"WARN recent telemetry errors ({len(errors)} shown, latest first):")
    for error in errors:
        print(f"     {error}")
    print(f"     full log: {db.error_log_path()}")
    print("     next: fix the reported source/config, then run the relevant import or hook again")


def doctor(conn_factory):
    ok = lambda b: "ok  " if b else "WARN"  # noqa: E731
    from . import settings
    print(f"promptsuite-telemetry home: {db.home()}")
    print(f"{ok(settings.enabled())} recording "
          + ("on" if settings.enabled() else localize("off (turn on: python -m promptsuite_telemetry on)")))
    path = db.db_path()
    if settings.store() == "jsonl":
        from .jsonl_store import records_path
        hint = "" if settings.sqlite_available() else (
            ": this Python has no sqlite3 module; install a Python built with SQLite, "
            + localize("then run `python -m promptsuite_telemetry import jsonl`"))
        print(f"WARN storage: JSONL fallback {records_path()} (Claude Code only){hint}")
        _print_recent_errors()
        return
    import sqlite3
    new_enough = sqlite3.sqlite_version_info >= db.MIN_SQLITE
    hint = "" if new_enough else (
        f": needs {'.'.join(map(str, db.MIN_SQLITE))}+ (upserts, window functions); "
        "use a newer Python, e.g. `uv python install 3.13`, then reinstall promptsuite-telemetry with it")
    print(f"{ok(new_enough)} storage: SQLite {sqlite3.sqlite_version}{hint}")
    from .jsonl_store import records_path
    if os.path.exists(records_path()):
        print(localize(f"WARN {records_path()} exists: move it into SQLite with `python -m promptsuite_telemetry import jsonl`"))
    if not os.path.exists(path):
        print(localize("WARN db missing: run `python -m promptsuite_telemetry init`"))
        _print_recent_errors()
        return
    if db.WINDOWS:  # no POSIX modes: privacy comes from the per-user data folder's ACLs
        print(f"ok   files are in your user profile ({db.home()}); Windows ACLs keep them private")
    else:
        for p in (path, path + "-wal", path + "-shm"):
            if os.path.exists(p):
                mode = os.stat(p).st_mode & 0o777
                print(f"{ok(mode & 0o077 == 0)} {os.path.basename(p)} mode {mode:o}")
    from . import install
    for label, path, missing_fn, optional in (
            ("Claude hooks", install.claude_settings_path(), install.claude_missing_events, ""),
            ("Copilot CLI hooks", install.copilot_hooks_path(), install.copilot_missing_events, " (optional)")):
        try:
            missing = missing_fn(install._read_json(path))
        except install.ApplyError as e:
            print(f"WARN {label}{optional}: {e}")
            continue
        detail = "all events" if not missing else "missing " + ", ".join(missing)
        hint = "" if not missing else localize(" (fix: python -m promptsuite_telemetry init --apply)")
        print(f"{ok(not missing)} {label}{optional} in {path}: {detail}{hint}")
    env = os.environ.get("COPILOT_OTEL_FILE_EXPORTER_PATH")
    print(f"{ok(bool(env))} COPILOT_OTEL_FILE_EXPORTER_PATH = {env or '(unset)'}")
    files = copilot.default_files()
    if not files:
        print("WARN no Copilot OTel files found (exporter off?)")
    for f in files:
        age = time.time() - os.stat(f).st_mtime
        print(f"ok   {f}: {os.stat(f).st_size} bytes, last write {int(age)}s ago")
    conn = conn_factory()
    try:
        aborted = conn.execute("SELECT COUNT(*) FROM prompts WHERE prompt_id LIKE 'cph:%' "
                               "AND status='aborted'").fetchone()[0]
        if aborted:
            print(f"WARN {aborted} Copilot hook prompts never matched an OTel trace (exporter off?): shown without token data. Set COPILOT_OTEL_FILE_EXPORTER_PATH for full usage")
        from . import budget
        rows, problems = budget.status(conn, os.getcwd())
        for msg in problems:
            print(f"WARN budget: {msg}")
        for r in rows:
            if r["state"] != "ok":
                print(f"WARN budget {r['scope']} {budget.PERIOD_LABELS[r['period']]}: {tokens(r['used'])} of "
                      f"{tokens(r['limit'])} tokens ({r['pct']}%)")
        if rows and not any(r["state"] != "ok" for r in rows):
            print(f"ok   {len(rows)} budgets within limits")
    finally:
        conn.close()
    _print_recent_errors()
