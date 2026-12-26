from __future__ import annotations

import json
import math
import os
import sys
from typing import Any

from .launcher import copilot_hook_entry, exec_hook, localize
from .safe_print import safe_print as print

_PY, _CL = exec_hook("promptsuite_telemetry", "claude")
_, _CP = exec_hook("promptsuite_telemetry", "copilot")


def _claude(**extra: Any) -> dict[str, Any]:
    return {"type": "command", "command": _PY, "args": list(_CL), **extra}


CLAUDE_HOOKS: dict[str, Any] = {
    "hooks": {
        "UserPromptSubmit": [{"hooks": [_claude(timeout=5)]}],
        "Stop": [{"hooks": [_claude(**{"async": True})]}],
        "StopFailure": [{"hooks": [_claude(**{"async": True})]}],
        "SubagentStop": [{"matcher": "*", "hooks": [_claude(**{"async": True})]}],
        "SessionEnd": [{"matcher": "*", "hooks": [_claude(timeout=2)]}],
    }
}

COPILOT_HOOKS: dict[str, Any] = {
    "version": 1,
    "hooks": {
        # Pass the event name: camelCase payloads carry none, so it would otherwise be inferred.
        ev: [copilot_hook_entry("promptsuite_telemetry", ev)]
        for ev in ("userPromptSubmitted", "agentStop", "sessionEnd")
    },
}


_NO_SQLITE = ("this Python has no sqlite3 module, so prompts are recorded to {path} "
              "(Claude Code only). Fix: install a Python built with SQLite, e.g. `brew install python`, "
              "or for pyenv install libsqlite3-dev (Debian/Ubuntu) or sqlite-devel (Fedora) and reinstall; "
              + localize("then run `python -m promptsuite_telemetry import jsonl`."))


def _free_name(path: str) -> str:
    """`path`, or `path.1`, `path.2`, ... so an earlier archive is never overwritten."""
    n, candidate = 0, path
    while os.path.exists(candidate):
        n += 1
        candidate = f"{path}.{n}"
    return candidate


def _init(args):
    from . import db, settings
    recording = settings.mark_new_install()
    if settings.store() == "jsonl":
        from .jsonl_store import records_path
        db.ensure_dirs()
        if settings.sqlite_available():
            print(f"Storage: JSONL ({records_path()}), as set by PROMPTSUITE_TELEMETRY_STORE (Claude Code only)")
        else:
            print("Storage: " + _NO_SQLITE.format(path=records_path()))
    else:
        conn = db.connect()
        db.init_db(conn)
        db.ensure_dirs()
        db.secure_files()
        conn.close()
        print(f"Database ready: {db.db_path()} (WAL, mode 0600)")
    if not recording:
        print(localize("Recording is off (the default). Turn it on: python -m promptsuite_telemetry on"))
    both = not (args.claude or args.copilot)
    if args.apply:
        return _apply(args.claude or both, args.copilot or both)
    if args.claude or both:
        print("\n# Claude Code: merge into ~/.claude/settings.json (user level, not the repo's)")
        print(json.dumps(CLAUDE_HOOKS, indent=2))
    if args.copilot or both:
        otel = db.otel_dir()
        print("\n# Copilot CLI: add to your shell profile (promptsuite-telemetry never edits it)")
        print(f"export COPILOT_OTEL_FILE_EXPORTER_PATH={otel}/copilot-cli.jsonl")
        print("# Leave COPILOT_OTEL_CAPTURE_CONTENT unset/off.")
        print("\n# VS Code Copilot Chat: settings.json")
        print(json.dumps({
            "github.copilot.chat.otel.enabled": True,
            "github.copilot.chat.otel.exporterType": "file",
            "github.copilot.chat.otel.outfile": f"{otel}/vscode.jsonl"}, indent=2))
        print("\n# Optional Copilot CLI hooks (prompt preview + import trigger): ~/.copilot/hooks/promptsuite_telemetry.json")
        print(json.dumps(COPILOT_HOOKS, indent=2))


def _apply(claude, copilot):
    """Write the hook config; print what cannot be applied safely (shell profile, VS Code)."""
    from . import db, install
    status = 0
    steps = []
    if claude:
        steps.append(("Claude Code hooks", install.apply_claude))
    if copilot:
        steps.append(("Copilot CLI hooks", install.apply_copilot))
    for label, fn in steps:
        try:
            path, added, backup = fn()
        except (install.ApplyError, OSError) as e:
            print(f"{label}: not changed: {e}", file=sys.stderr)
            status = 1
            continue
        if not added:
            print(f"{label}: already set up in {path}")
        else:
            note = f" (backup: {backup})" if backup else ""
            print(f"{label}: added {', '.join(added)} to {path}{note}")
    if copilot:
        otel = db.otel_dir()
        print("\n# Not applied (edit these yourself):")
        print(f"export COPILOT_OTEL_FILE_EXPORTER_PATH={otel}/copilot-cli.jsonl   # shell profile")
        print(localize("# VS Code settings.json: see `python -m promptsuite_telemetry init --copilot` for the otel keys"))
    return status


def _uninstall(args):
    """Remove our hooks (either command name), keep other hooks; data is kept unless --purge."""
    from . import db, install
    both = not (args.claude or args.copilot)
    status = 0
    if args.claude or both:
        try:
            path, events, statusline, backup = install.remove_claude()
        except (install.ApplyError, OSError) as e:
            print(f"Claude Code: not changed: {e}", file=sys.stderr)
            status = 1
        else:
            if events or statusline:
                what = events + (["statusLine"] if statusline else [])
                print(f"Claude Code: removed {', '.join(what)} from {path}" + (f" (backup: {backup})" if backup else ""))
            else:
                print(f"Claude Code: no promptsuite-telemetry hooks found in {path}")
            if install.claude_statusline_note():
                print("Claude Code: your statusLine runs promptsuite-telemetry through a script; left as is, "
                      "remove that call yourself")
    if args.copilot or both:
        try:
            path, events, backup = install.remove_copilot()
        except (install.ApplyError, OSError) as e:
            print(f"Copilot CLI: not changed: {e}", file=sys.stderr)
            status = 1
        else:
            print(f"Copilot CLI: removed {', '.join(events)} from {path}" + (f" (backup: {backup})" if backup else "")
                  if events else f"Copilot CLI: no promptsuite-telemetry hooks found in {path}")
    if status:
        print("Some hooks were not removed (see above); the data was left alone.", file=sys.stderr)
        return status
    if args.purge:
        files = _purge_targets()
        if not files:
            print(f"Data: nothing to delete in {db.home()}")
        else:
            print(f"\n--purge deletes the promptsuite-telemetry data in {db.home()}.")
            print("This is permanent: every recorded prompt and the audit evidence (the hash chain that proves who ran "
                  "what) are lost, and any anchor you stored elsewhere will no longer match anything.")
            if not args.yes:
                try:
                    answer = input("Type DELETE to continue: ") if sys.stdin.isatty() else ""
                except EOFError:
                    answer = ""
                if answer.strip() != "DELETE":
                    print("Data kept (no confirmation; use --yes in scripts).")
                    files = []
            if files:
                reason = _unsafe_purge_home(db.home())
                if reason:
                    print(reason, file=sys.stderr)
                    return 1
                _purge(files)
                print(f"Data deleted: {db.home()}")
    else:
        print(f"\nData kept in {db.home()} (prompts and audit evidence). Delete it later with "
              + localize("`python -m promptsuite_telemetry uninstall --purge` while the command is still installed."))
    print(localize("\nLast step: run `python -m pip uninstall promptsuite-telemetry` (or `uv pip uninstall promptsuite-telemetry`)."))
    return 0


def _unsafe_purge_home(home: str) -> str | None:
    """Reason to refuse purging `home` (a symlink, filesystem root, home dir or temp root), else None."""
    import tempfile
    from pathlib import Path
    target = Path(home)
    if target.is_symlink():
        return f"refusing to purge symlink path: {target}"
    resolved = target.resolve()
    if resolved == resolved.parent:
        return f"refusing to purge filesystem root: {resolved}"
    user_home = Path.home().resolve()
    if resolved == user_home or user_home.is_relative_to(resolved):
        return f"refusing to purge home directory or ancestor: {resolved}"
    if resolved == Path(tempfile.gettempdir()).resolve():
        return f"refusing to purge system temp directory: {resolved}"
    return None


def _purge_targets() -> list[str]:
    """Only files and folders promptsuite-telemetry creates, so a custom $PROMPTSUITE_TELEMETRY_HOME that
    holds other things is never emptied."""
    from . import db
    home = db.home()
    names = {"promptsuite-telemetry.db", "promptsuite_telemetry.db", "config.json", "errors.log", "hash_salt",
             "prompts.jsonl", "jsonl_state.json", "jsonl.lock", "summary.md", "summary.json", "otel"}
    found = []
    for name in os.listdir(home) if os.path.isdir(home) else []:
        base = name.split(".imported")[0]
        if base in names or any(name.startswith(db_name + sfx) for db_name in
                                ("promptsuite-telemetry.db", "promptsuite_telemetry.db") for sfx in ("-wal", "-shm", "-journal")):
            found.append(os.path.join(home, name))
    return found


def _purge(files):
    import shutil

    from . import db
    for f in files:
        if os.path.isdir(f):
            shutil.rmtree(f, ignore_errors=True)
        else:
            try:
                os.unlink(f)
            except OSError as e:
                print(f"could not delete {f}: {e}", file=sys.stderr)
    try:
        os.rmdir(db.home())  # only if nothing else is in it
    except OSError:
        pass


def _positive_int(value):
    value = int(value)
    if value < 1:
        raise ValueError("must be at least 1")
    return value


def _local_date(value):
    from datetime import date
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError("must be a date like 2026-12-01") from None


def _score(value):
    value = int(value)
    if not 1 <= value <= 5:
        raise ValueError("must be from 1 to 5")
    return value


def _add_window(p, default_days):
    p.add_argument("--days", type=_positive_int, default=default_days,
                   help="last N local days, today included" + (f" (default {default_days})" if default_days else ""))
    p.add_argument("--since", type=_local_date, metavar="YYYY-MM-DD", help="from this local date (overrides --days)")
    p.add_argument("--until", type=_local_date, metavar="YYYY-MM-DD", help="up to and including this local date")


def _factor(value):
    value = float(value)
    if not math.isfinite(value) or value <= 1:
        raise ValueError("must be a finite number greater than 1")
    return value


def utf8_stdio():
    """Windows pipes default to the ANSI code page: hook payloads, the status line and MCP use UTF-8."""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure and (getattr(stream, "encoding", "") or "").lower().replace("-", "") != "utf8":
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):  # pragma: no cover - stream already in use
                pass


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if os.name == "nt":  # pragma: no cover - exercised on the Windows CI runner
        utf8_stdio()
    if argv and argv[0] == "mcp":
        from . import settings
        if settings.store() == "jsonl":
            print(localize("promptsuite-telemetry mcp: needs SQLite; run `python -m promptsuite_telemetry doctor` for the fix"), file=sys.stderr)
            return 2
        from .mcp_server import serve
        serve()
        return 0
    if argv and argv[0] in ("--version", "-V"):
        from .info import version_text
        print(version_text())
        return 0
    if argv and argv[0] == "--info":
        from .info import run_info
        return run_info("--json" in argv[1:])
    if argv and argv[0] == "hook":
        from .hook import run
        return run(argv[1:])
    if argv and argv[0] == "statusline":  # fast path: no argparse, never fails
        from .statusline import run as statusline
        return statusline()

    import argparse
    ap = argparse.ArgumentParser(prog="promptsuite-telemetry", description="Per-prompt telemetry for Claude Code and Copilot")
    ap.add_argument("--version", "-V", action="store_true", help="show the app and database schema versions")
    ap.add_argument("--info", action="store_true",
                    help="show versions, install and data locations, size, record counts, hooks and anchor (add --json)")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("init", help="create the DB and print config snippets")
    p.add_argument("--claude", action="store_true")
    p.add_argument("--copilot", action="store_true")
    p.add_argument("--apply", action="store_true",
                   help="merge the hooks into your Claude Code / Copilot CLI settings (with a backup)")
    p = sub.add_parser("uninstall", help="remove the hooks and status line from Claude Code and Copilot CLI")
    p.add_argument("--claude", action="store_true", help="only Claude Code")
    p.add_argument("--copilot", action="store_true", help="only Copilot CLI")
    p.add_argument("--purge", action="store_true",
                   help="also delete the data folder (prompts, hash chain, config): audit evidence is lost")
    p.add_argument("--yes", action="store_true", help="with --purge: do not ask for confirmation")
    p = sub.add_parser("hook", help="hook entry point (reads stdin JSON)")
    p.add_argument("client", choices=["claude", "copilot"])
    p = sub.add_parser("import", help="import Copilot telemetry, or move prompts.jsonl into SQLite")
    p.add_argument("source", choices=["copilot", "jsonl"])
    p.add_argument("file", nargs="?")
    p = sub.add_parser("stats", help="totals")
    _add_window(p, 7)
    p.add_argument("--by", choices=["day", "repo", "model", "client", "session", "user"], default="day")
    p = sub.add_parser("tools", help="tool calls per tool: count, failures, prompts")
    _add_window(p, 7)
    p.add_argument("--limit", type=_positive_int, default=30)
    p.add_argument("--json", action="store_true", help="print JSON instead of a table")
    p = sub.add_parser("feedback", help="rate a prompt 1-5 (shown by show, export and the MCP tools)")
    p.add_argument("prompt_id", help="prompt id, a unique prefix of one, or 'last' for the latest prompt")
    p.add_argument("score", type=_score, nargs="?", help="1 (bad) to 5 (good); leave out with --clear")
    p.add_argument("--note", help="short note, at most 1000 characters")
    p.add_argument("--client", choices=["claude-code", "copilot-cli", "copilot-vscode"],
                   help="with 'last': the latest prompt of this client")
    p.add_argument("--clear", action="store_true", help="remove the rating")
    p = sub.add_parser("tail", help="last N prompts")
    p.add_argument("-n", "--limit", dest="n", type=_positive_int, default=20)
    p.add_argument("--json", action="store_true", help="print JSON instead of a table")
    p = sub.add_parser("timeline", help="chronological prompts, model calls and tools for one session")
    p.add_argument("session_id", help="session id or a unique prefix of one")
    p.add_argument("--json", action="store_true", help="print JSON instead of a table")
    p = sub.add_parser("dashboard", help="generate a local HTML usage dashboard")
    p.add_argument("--days", type=_positive_int, default=7)
    p.add_argument("-o", "--output", help="output HTML path (default: dashboard.html in the data directory)")
    p = sub.add_parser("waste", help="find avoidable cache rebuilds and write-heavy prompts")
    p.add_argument("--days", type=_positive_int, default=7)
    p.add_argument("--limit", type=_positive_int, default=20)
    p.add_argument("--json", action="store_true", help="print JSON instead of a table")
    p = sub.add_parser("alerts", help="flag prompts far above your own token / tool-call baseline")
    p.add_argument("--days", type=_positive_int, default=1)
    p.add_argument("--baseline-days", type=_positive_int, default=30)
    p.add_argument("--factor", type=_factor, default=3.0, help="alert above FACTOR x baseline p95 (default 3)")
    p.add_argument("--json", action="store_true", help="print JSON instead of a table")
    p.add_argument("--exit-code", action="store_true", help="exit 1 when any alert fires (for scripts)")
    p = sub.add_parser("pr-summary", help="AI usage on the current branch, for a PR description or git trailer")
    p.add_argument("--repo", help="repository name (default: from the current directory)")
    p.add_argument("--branch", help="branch (default: the current branch)")
    p.add_argument("--days", type=_positive_int, help="only the last N days (default: all)")
    p.add_argument("--format", choices=("md", "trailer", "json"), default="md")
    p = sub.add_parser("show", help="one prompt in detail, with its model calls")
    p.add_argument("prompt_id", help="prompt id or a unique prefix of one")
    p.add_argument("--json", action="store_true", help="print JSON instead of text")
    p = sub.add_parser("export", help="export prompts or model calls as CSV or JSON")
    p.add_argument("--table", choices=["prompts", "calls"], default="prompts")
    p.add_argument("--format", choices=["csv", "json", "md"], default="csv")
    _add_window(p, None)
    p.add_argument("--include-preview", action="store_true", help="include redacted prompt previews")
    p.add_argument("-o", "--output", help="write to this file (mode 0600) instead of stdout")
    p = sub.add_parser("prune", help="delete prompts older than N days (dry run unless --yes)")
    p.add_argument("--older-than", type=_positive_int, required=True, metavar="DAYS")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--yes", action="store_true", help="really delete")
    mode.add_argument("--dry-run", action="store_true", help="show what would be deleted (the default)")
    p.add_argument("--vacuum", action="store_true", help="compact the database file after deleting")
    sub.add_parser("statusline", help="one-line token summary for the Claude Code status bar (stdin JSON)")
    p = sub.add_parser("rescan", help="reset offsets and re-parse")
    p.add_argument("--all", action="store_true", required=True)
    p = sub.add_parser("doctor", help="check the setup")
    p.add_argument("--json", action="store_true", help="print JSON instead of text")
    p = sub.add_parser("budget", help="token caps: show status, set or clear limits")
    p.add_argument("action", nargs="?", choices=["show", "set", "clear"], default="show")
    for period in ("daily", "weekly", "monthly"):
        p.add_argument(f"--{period}", type=_token_count, metavar="TOKENS",
                       help=f"{period} limit in tokens, e.g. 2000000 or 2M (0 removes it)")
    p.add_argument("--repo", help="limit for one repository (its folder name) instead of all usage")
    p.add_argument("--json", action="store_true")
    p.add_argument("--exit-code", action="store_true", help="exit 1 if any budget is exceeded")
    p = sub.add_parser("verify", help="check the prompt hash chain and external anchors for tampering")
    p.add_argument("--strict", action="store_true", help="also fail when sealed prompts are missing (deleted or pruned)")
    p = sub.add_parser("anchor", help="copy the latest chain hash outside the data folder (set/show/clear/now)")
    p.add_argument("action", nargs="?", choices=["now", "set", "show", "clear"], default="now")
    p.add_argument("--file", help="with set: JSONL file to append anchors to (e.g. on a synced or shared drive)")
    p.add_argument("--git", help="with set: a local clone of a separate repo; anchors are committed and pushed there")
    p = sub.add_parser("sql", help="run a read-only SQL query (use the v_prompts, v_llm_calls, v_tool_calls "
                       "and v_daily views)")
    p.add_argument("query")
    p.add_argument("--format", choices=["table", "csv", "json", "md"], default="table")
    sub.add_parser("on", help="turn recording on")
    sub.add_parser("off", help="turn recording off: hooks do nothing and data written meanwhile is skipped")
    p = sub.add_parser("status", help="show whether recording is on and which storage is used")
    p.add_argument("--json", action="store_true", help="print JSON instead of text")
    p = sub.add_parser("summary", help="readable summary in Markdown or JSON (no SQLite tools needed)")
    _add_window(p, 7)
    p.add_argument("--format", choices=["md", "json"], default="md")
    p.add_argument("-o", "--output", help="write to this file (mode 0600) instead of stdout")
    p.add_argument("--auto", metavar="FORMATS", help="keep summary.md / summary.json in the data directory "
                   "up to date after each turn: md, json, md,json or off")
    args = ap.parse_args(argv)
    if args.cmd is None:
        ap.print_help()
        return 0
    if getattr(args, "since", None) and getattr(args, "until", None) and args.since > args.until:
        ap.error("--since is after --until")

    from . import db, report, settings
    if args.cmd in ("on", "off", "status", "summary"):
        return _settings_cmd(args)
    if args.cmd == "budget":
        return _budget_cmd(args)
    if args.cmd == "init":
        return _init(args) or 0
    if args.cmd == "uninstall":
        return _uninstall(args)
    if args.cmd == "doctor":
        if args.json:
            return _doctor_json(report, db)
        report.doctor(db.connect)
        return 0
    if args.cmd in ("verify", "anchor"):
        return _integrity_cmd(args)
    if settings.store() == "jsonl":
        return _jsonl_cmd(args)
    if args.cmd == "sql":
        return _sql_cmd(args)
    conn = db.connect()
    status = 0
    try:
        if args.cmd == "import" and args.source == "jsonl":
            from . import jsonl_store
            src = args.file or jsonl_store.records_path()
            if args.file:
                n = jsonl_store.import_into(conn, src)
                print(f"imported {n} prompts from {src}")
            else:  # hold the hooks' lock so no record lands between the read and the move
                with jsonl_store._locked():
                    n = jsonl_store.import_into(conn, src)
                    print(f"imported {n} prompts from {src}")
                    if os.path.exists(src):  # keep a copy, but stop doctor asking again
                        dest = _free_name(src + ".imported")
                        os.replace(src, dest)
                        print(f"moved it to {dest}")
                    still_open = len(jsonl_store._load_state()["open"])
                if still_open:
                    print(f"{still_open} prompt(s) were still open, so not imported; they reach "
                          f"{src} when they finish: run this import again then")
        elif args.cmd == "import":
            from . import copilot
            n = copilot.import_all(conn, [args.file] if args.file else None, retention=True)
            print(f"imported {n} new lines")
        elif args.cmd == "stats":
            report.stats(conn, args.days, args.by, args.since, args.until)
        elif args.cmd == "tools":
            report.tools(conn, args.days, args.since, args.until, args.limit, args.json)
        elif args.cmd == "feedback":
            from . import manage
            try:
                if args.clear == (args.score is not None):
                    raise ValueError("give a score from 1 to 5, or --clear")
                ref = manage.last_prompt(conn, args.client) if args.prompt_id == "last" else args.prompt_id
                pid = manage.set_feedback(conn, ref, args.score, args.note)
            except ValueError as e:
                print(f"promptsuite-telemetry feedback: {e}", file=sys.stderr)
                return 2
            print(f"cleared rating on {pid}" if args.clear else f"rated {pid}: {args.score}/5")
        elif args.cmd == "tail":
            report.tail(conn, args.n, args.json)
        elif args.cmd == "timeline":
            try:
                report.timeline(conn, args.session_id, args.json)
            except ValueError as e:
                print(str(e), file=sys.stderr)
                return 2
        elif args.cmd == "dashboard":
            print(f"Dashboard written: {report.dashboard(conn, args.days, args.output)}")
        elif args.cmd == "waste":
            report.waste(conn, args.days, args.limit, args.json)
        elif args.cmd == "alerts":
            found = report.alerts(conn, args.days, args.baseline_days, args.factor, args.json)
            status = 1 if (args.exit_code and found["alerts"]) else 0
        elif args.cmd == "pr-summary":
            from .claude import git_info
            repo, branch = git_info(os.getcwd())
            repo, branch = args.repo or repo, args.branch or branch
            if not repo or not branch:
                print("promptsuite-telemetry pr-summary: not on a git branch; pass --repo and --branch", file=sys.stderr)
                status = 2
            else:
                report.pr_summary(conn, repo, branch, args.days, args.format)
        elif args.cmd == "show":
            from . import manage
            try:
                d = manage.prompt_detail(conn, args.prompt_id)
            except ValueError as e:
                print(f"promptsuite-telemetry show: {e}", file=sys.stderr)
                return 2
            print(json.dumps(d, indent=2) if args.json else manage.format_detail(d))
        elif args.cmd == "export":
            from . import manage
            n = manage.export(conn, args.table, args.format, args.days, args.include_preview, args.output,
                              args.since, args.until)
            if args.output:
                print(f"exported {n} rows to {args.output}", file=sys.stderr)
        elif args.cmd == "prune":
            from . import manage
            r = manage.prune(conn, args.older_than, apply=args.yes)
            counts = r["deleted" if args.yes else "would_delete"]
            summary = ", ".join(f"{v} {k}" for k, v in counts.items())
            if args.yes:
                print(f"deleted {summary} (started before {r['cutoff']})")
                if args.vacuum:
                    conn.execute("VACUUM")
                    print("database compacted")
            else:
                print(f"would delete {summary} (started before {r['cutoff']}); re-run with --yes to delete")
        elif args.cmd == "rescan":
            report.rescan(conn)
            print("rescan complete")
    finally:
        conn.close()
    return status


_TOKEN_UNITS = {"": 1, "K": 1_000, "M": 1_000_000, "B": 1_000_000_000}


def _token_count(value):
    """A token count: 2000000, 2_000_000, 2M, 500K, 1.5B (0 removes a limit)."""
    text = value.strip().upper().replace("_", "")
    unit = text[-1] if text[-1:] in ("K", "M", "B") else ""
    number = float(text[:-1] if unit else text)  # argparse turns the ValueError into a usage error
    if not math.isfinite(number) or number < 0:
        raise ValueError("must be a token count of 0 or more")
    return int(number * _TOKEN_UNITS[unit])


def _budget_cmd(args):
    from . import budget, db, report, settings
    if args.action in ("set", "clear"):
        values = (args.daily, args.weekly, args.monthly)
        if args.action == "set" and all(v is None for v in values):
            print("promptsuite-telemetry budget set: give --daily, --weekly and/or --monthly", file=sys.stderr)
            return 2
        budget.set_limits(*values, repo=args.repo, clear=args.action == "clear")
        if args.action == "clear":
            print(f"budget cleared for {args.repo or 'all usage'}")
            return 0
    conn = db.connect() if settings.store() == "sqlite" else None
    try:
        rows, problems = budget.status(conn, os.getcwd())
    finally:
        if conn is not None:
            conn.close()
    for msg in problems:
        print(f"WARN {msg}", file=sys.stderr)
    if args.json:
        print(json.dumps(rows, indent=2))
    elif not rows:
        print(localize("no budgets set; e.g. `python -m promptsuite_telemetry budget set --daily 2M --monthly 40M`, "
                       f"or a [budget] table in {budget.REPO_FILE} at a repository root"))
    else:
        print(report._table(["scope", "period", "used_tokens", "limit_tokens", "used", "state"],
                            [[r["scope"], budget.PERIOD_LABELS[r["period"]], budget.tokens(r["used"]),
                              budget.tokens(r["limit"]), f"{r['pct']}%",
                              r["state"].upper() if r["state"] != "ok" else "ok"] for r in rows]))
        print("\nTokens are input + output + cache reads + cache writes; budgets warn, they never block prompts.")
    return 1 if args.exit_code and any(r["state"] == "over" for r in rows) else 0


def _sql_cmd(args):
    from . import db, manage, report
    try:
        conn = db.connect_readonly()
    except FileNotFoundError:
        print(localize("promptsuite-telemetry sql: no database yet; run `python -m promptsuite_telemetry init`"), file=sys.stderr)
        return 2
    try:
        cur = conn.execute(args.query)
        cols = [d[0] for d in cur.description or []]
        rows = cur.fetchall()
    except (db.sqlite3.Error, db.sqlite3.Warning) as e:
        print(f"promptsuite-telemetry sql: {e}", file=sys.stderr)
        return 2
    finally:
        conn.close()
    if args.format == "table":
        print(report._table(cols, rows))
    else:
        manage.write_export(cols, rows, args.format)
    return 0


def _integrity_cmd(args):
    from . import db, integrity
    if args.cmd == "anchor" and args.action in ("set", "show", "clear"):
        if args.action == "set":
            if not (args.file or args.git):
                print("promptsuite-telemetry anchor set: give --file PATH and/or --git REPO_DIR", file=sys.stderr)
                return 2
            integrity.set_anchor(args.file, args.git)
        elif args.action == "clear":
            integrity.clear_anchor()
        a = integrity.anchor_config()
        print(f"anchor file: {a.get('file') or '(not set)'}")
        print(f"anchor git:  {a.get('git') or '(not set)'}")
        return 0
    if not os.path.exists(db.db_path()):
        print(localize(f"promptsuite-telemetry {args.cmd}: no database yet; run `python -m promptsuite_telemetry init`"), file=sys.stderr)
        return 2
    conn = db.connect()
    try:
        if args.cmd == "anchor":
            if not integrity.anchor_paths(integrity.anchor_config()):
                print(localize("promptsuite-telemetry anchor: no destination; run `python -m promptsuite_telemetry anchor set --file PATH`"),
                      file=sys.stderr)
                return 2
            entry, written = integrity.write_anchor(conn)
            if entry is None:
                print("nothing to anchor yet" if not written else "no change")
            else:
                print(f"anchored #{entry['seq']} {entry['head']}" + (f" -> {', '.join(written)}" if written
                      else " (unchanged since the last anchor)"))
            return 0
        a = integrity.anchor_config()
        paths = integrity.anchor_paths(a)
        anchors: list[dict] = []
        anchor_problems: list[str] = []
        for p in paths:
            entries, probs = integrity.read_anchors_checked(p)
            anchors.extend(entries)
            anchor_problems.extend(probs)
        r = integrity.verify(conn, anchors)
        effective = [m for m in anchor_problems if r["sealed"] > 0 or "line " in m]
        if effective:
            r["problems"].extend(effective)
            r["ok"] = False
    finally:
        conn.close()
    print(f"sealed records: {r['sealed']}, not yet sealed: {r['unsealed']}, sealed but missing now: {r['missing']}")
    print(f"anchors checked: {len(anchors)}" + ("" if paths else localize(" (none configured: `python -m promptsuite_telemetry anchor set --file PATH`)")))
    for line in r["problems"]:
        print("MISMATCH " + line)
    bad = not r["ok"] or (args.strict and r["missing"])
    print("FAILED" if bad else "OK: chain intact" + ("" if paths else " (not anchored outside this database)"))
    return 1 if bad else 0


def _doctor_json(report, db):
    """Run the text doctor and return its checks as JSON (`ok` is false when any check warns)."""
    import contextlib
    import io
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        report.doctor(db.connect)
    checks = []
    for line in buf.getvalue().splitlines():
        level = "warn" if line.startswith("WARN") else "ok" if line.startswith("ok") else "info"
        checks.append({"level": level, "message": line[4:].strip() if level != "info" else line.strip()})
    print(json.dumps({"ok": all(c["level"] != "warn" for c in checks), "checks": checks}, indent=2))
    return 0


def _settings_cmd(args):
    from . import settings, summary
    if args.cmd in ("on", "off"):
        changed = settings.set_enabled(args.cmd == "on")
        print(f"recording is {args.cmd}" + ("" if changed else " (no change)"))
        if args.cmd == "off":
            print("hooks now do nothing; Claude transcripts and Copilot OTel data from this period are "
                  + localize("skipped when read later. Turn back on with `python -m promptsuite_telemetry on`."))
        return 0
    if args.cmd == "status":
        cfg = settings.load()
        if args.json:
            print(json.dumps({
                "recording": settings.enabled(cfg),
                "storage": settings.store(),
                "sqlite_available": settings.sqlite_available(),
                "summary_formats": settings.summary_formats(cfg),
            }, indent=2))
            return 0
        print(f"recording: {'on' if settings.enabled(cfg) else 'off'}")
        print(f"storage:   {settings.store()}" + ("" if settings.sqlite_available() else " (no sqlite3 module)"))
        print(f"summary:   {', '.join(settings.summary_formats(cfg)) or 'off'}")
        return 0
    if args.auto is not None:  # summary --auto
        formats = [] if args.auto.strip() == "off" else [f.strip() for f in args.auto.split(",") if f.strip()]
        bad = [f for f in formats if f not in settings.SUMMARY_FORMATS]
        if bad:
            print(f"promptsuite-telemetry summary: unknown format {bad[0]!r} (use md, json or off)", file=sys.stderr)
            return 2
        settings.set_summary_formats(formats)
        for path in summary.refresh_auto(force=True):
            print(f"written {path}")
        print(f"automatic summary: {', '.join(formats) or 'off'}")
        return 0
    text = summary.render(summary.build(args.days, args.since, args.until), args.format)
    if args.output:
        summary.write(text, args.output)
        print(f"summary written to {args.output}", file=sys.stderr)
    else:
        print(text, end="")
    return 0


def _jsonl_cmd(args):
    """Commands that work from prompts.jsonl when there is no SQLite."""
    from . import db, jsonl_store, manage, report, summary
    start, end = (db.window(args.days, args.since, args.until) if hasattr(args, "since") else (None, None))
    if args.cmd == "stats":
        prompts = jsonl_store.read_records(start, end)
        print(report._table([args.by] + summary.STATS_HEADERS, summary.group(prompts, args.by)))
        print(f"\n{report.NOTE}")
    elif args.cmd == "tail":
        report.print_tail(list(reversed(jsonl_store.read_records()))[:args.n], args.json)
    elif args.cmd == "show":
        try:
            d = dict(jsonl_store.find(args.prompt_id))
        except ValueError as e:
            print(f"promptsuite-telemetry show: {e}", file=sys.stderr)
            return 2
        counts: dict = {}
        for t in d.get("tools") or []:
            counts[t.get("status") or "unknown"] = counts.get(t.get("status") or "unknown", 0) + 1
        d["tools"] = counts
        d["calls"] = [{**c, "tool_uses": None, "status": c.get("status") or "unknown"}
                      for c in d.get("calls") or []]
        print(json.dumps(d, indent=2) if args.json else manage.format_detail(d))
    elif args.cmd == "export":
        cols, rows = jsonl_store.export_rows(args.table, start, end, args.include_preview)
        n = manage.write_export(cols, rows, args.format, args.output)
        if args.output:
            print(f"exported {n} rows to {args.output}", file=sys.stderr)
    else:
        print(f"promptsuite-telemetry {args.cmd}: needs SQLite; "
              + _NO_SQLITE.format(path=jsonl_store.records_path()), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
