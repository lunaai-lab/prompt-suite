"""CLI entrypoint for `promptsuite-compact`."""

from __future__ import annotations

import argparse
import difflib
import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any

from . import __version__, clipboard, config, hook, install, runner, store
from . import text as text_mod
from .launcher import dead_interpreters, localize
from .safe_print import one_line
from .safe_print import safe_print as print
from .tokens import format_tokens


def _print_info(as_json: bool = False) -> int:
    cfg = config.load_config()
    ddir = config.data_dir()
    db_file = config.db_path()
    stats = store.fetch_stats()
    raw_list = store.list_raw_failures()

    def _hook_status(missing_fn: Any, total: int, path: str) -> str:
        try:
            missing = missing_fn(path)
        except install.ApplyError as e:
            return f"error ({e})"
        if len(missing) == 0:
            return "installed"
        if len(missing) == total:
            return "not installed"
        return f"partial (missing: {', '.join(missing)})"

    claude_status = _hook_status(
        install.claude_missing_events,
        len(install.CLAUDE_HOOKS["hooks"]),
        install.claude_settings_path(),
    )
    copilot_status = _hook_status(
        install.copilot_missing_events,
        len(install.COPILOT_HOOKS["hooks"]),
        install.copilot_hooks_path(),
    )
    info = {
        "version": __version__,
        "schema_version": store.schema_version(),
        "enabled": bool(cfg["enabled"]),
        "preset": cfg["preset"],
        "guard": cfg["guard"],
        "ste": cfg["ste"],
        "data_dir": str(ddir),
        "db_path": str(db_file),
        "db_bytes": db_file.stat().st_size if db_file.exists() else 0,
        "runs": stats["runs"],
        "tokens_saved": stats["tokens_saved"],
        "raw_failures_cached": len(raw_list),
        "hooks": {
            "claude_code": {"path": install.claude_settings_path(), "status": claude_status},
            "copilot_cli": {"path": install.copilot_hooks_path(), "status": copilot_status},
        },
    }
    if as_json:
        print(json.dumps(info, indent=2))
        return 0
    print(f"promptsuite-compact {__version__}")
    print(f"enabled:     {'on' if cfg['enabled'] else 'off'}")
    print(f"preset:      {cfg['preset']}")
    guard = cfg["guard"]
    print(f"guardrail:   {'on' if guard['enabled'] else 'off'} (max_tokens={guard['max_tokens']}, copy={guard['copy']})")
    ste_cfg = cfg["ste"]
    print(f"STE:         {'on' if ste_cfg['enabled'] else 'off'} (model={ste_cfg['model']}, effort={ste_cfg['effort']})")
    print(f"data dir:    {ddir}")
    print(f"database:    {db_file} ({info['db_bytes']} bytes, schema={info['schema_version']})")
    print(f"runs:        {stats['runs']} (saved ~{format_tokens(stats['tokens_saved'])} tokens, {stats['pct_saved']:.1f}%)")
    print(f"raw cache:   {len(raw_list)}/{store.RAW_RING_LIMIT} failures")
    print(f"Claude Code: {claude_status} ({install.claude_settings_path()})")
    print(f"Copilot CLI: {copilot_status} ({install.copilot_hooks_path()})")
    return 0


def _cmd_init(args: argparse.Namespace) -> int:
    do_claude = args.claude or not args.copilot
    do_copilot = args.copilot or not args.claude
    if not args.apply:
        print("# Dry run (pass --apply to write files and initialize database)")
        print(f"# Data folder: {config.data_dir()}")
        if do_claude:
            print(f"\n# Claude Code hooks -> {install.claude_settings_path()}")
            print(json.dumps(install.CLAUDE_HOOKS, indent=2))
        if do_copilot:
            print(f"\n# Copilot CLI hooks -> {install.copilot_hooks_path()}")
            print(json.dumps(install.COPILOT_HOOKS, indent=2))
        return 0

    store.init_db()
    if not config.config_path().exists():
        config.save_config(config.default_config())
    rc = 0
    if do_claude:
        try:
            changed, added, backup = install.apply_claude()
            if changed:
                msg = f"Claude Code: added {', '.join(added)} -> {install.claude_settings_path()}"
                if backup:
                    msg += f" (backup: {backup})"
                print(msg)
            else:
                print(f"Claude Code: already set up ({install.claude_settings_path()})")
        except install.ApplyError as e:
            print(f"Claude Code: {e}", file=sys.stderr)
            rc = 1
    if do_copilot:
        try:
            changed, added, backup = install.apply_copilot()
            if changed:
                msg = f"Copilot CLI: added {', '.join(added)} -> {install.copilot_hooks_path()}"
                if backup:
                    msg += f" (backup: {backup})"
                print(msg)
            else:
                print(f"Copilot CLI: already set up ({install.copilot_hooks_path()})")
        except install.ApplyError as e:
            print(f"Copilot CLI: {e}", file=sys.stderr)
            rc = 1
    print(localize("Next: run `python -m promptsuite_compact on` to enable PreToolUse compaction, then `python -m promptsuite_compact doctor`."))
    return rc


def _cmd_toggle(enabled: bool) -> int:
    cfg = config.load_config()
    cfg["enabled"] = enabled
    config.save_config(cfg)
    print(f"PromptSuite Compact: {'on' if enabled else 'off'}")
    return 0


def _cmd_doctor(as_json: bool = False) -> int:
    cfg = config.load_config()
    ok = True
    lines = [
        f"promptsuite-compact {__version__}",
        f"  data dir:    {config.data_dir()}",
        f"  compaction:  {'on' if cfg['enabled'] else 'off'} (preset={cfg['preset']}, max_lines={cfg['max_lines']})",
    ]
    bypass = config.env_bypass()
    if bypass:
        lines.append("  notice:      PROMPTSUITE_COMPACT env var currently disables compaction")
    db_ok = config.db_path().exists()
    schema = store.schema_version() if db_ok else None
    if db_ok:
        lines.append(f"  database:    ok (schema {schema})")
    else:
        lines.append(localize("  database:    not initialized (run `python -m promptsuite_compact init --apply`)"))
        ok = False
    hooks: dict[str, dict[str, object]] = {}
    for key, label, fn, path in (
        ("claude", "Claude Code", install.claude_missing_events, install.claude_settings_path()),
        ("copilot", "Copilot CLI", install.copilot_missing_events, install.copilot_hooks_path()),
    ):
        try:
            missing = fn(path)
        except install.ApplyError as e:
            lines.append(f"  {label}: error ({e})")
            hooks[key] = {"path": str(path), "error": str(e), "missing": []}
            ok = False
            continue
        hooks[key] = {"path": str(path), "error": None, "missing": list(missing)}
        if not missing:
            lines.append(f"  {label}: ok ({path})")
        else:
            lines.append(f"  {label}: missing {', '.join(missing)} ({path})")
    dead = dead_interpreters(install.claude_settings_path(), install.copilot_hooks_path())
    if dead:
        lines.append(localize(f"  hooks:       interpreter not found: {', '.join(dead)} (run `python -m promptsuite_compact init --apply`)"))
        ok = False
    recent = store.read_recent_errors(3)
    if recent:
        lines.append(f"  errors:      {len(recent)} recent hook error(s) in {config.errors_log_path()}")
    if as_json:
        report = {
            "ok": ok,
            "version": __version__,
            "data_dir": str(config.data_dir()),
            "enabled": bool(cfg["enabled"]),
            "bypassed_by_env": bool(bypass),
            "database": {"initialized": db_ok, "schema": schema},
            "hooks": hooks,
            "recent_errors": len(recent),
        }
        print(json.dumps(report, indent=2))
    else:
        print("\n".join(lines))
    return 0 if ok else 1


def _cmd_text(args: argparse.Namespace) -> int:
    cfg = config.effective_config(config.load_config(), repo=config.detect_repo())
    preset = args.preset or str(cfg["preset"])
    if args.file:
        try:
            raw = Path(args.file).read_text(encoding="utf-8")
        except OSError as e:
            print(f"promptsuite-compact text: cannot read {args.file}: {e}", file=sys.stderr)
            return 1
    elif args.prompt:
        raw = " ".join(args.prompt)
    else:
        raw = sys.stdin.read()

    result = text_mod.compact_text(raw, preset=preset)
    if args.diff:
        diff = difflib.unified_diff(
            raw.splitlines(keepends=True),
            result.text.splitlines(keepends=True),
            fromfile="original",
            tofile=f"compacted ({preset})",
        )
        sys.stdout.write("".join(diff))
    else:
        sys.stdout.write(result.text)
        if result.text and not result.text.endswith("\n"):
            sys.stdout.write("\n")
    if args.stats:
        print(
            f"[promptsuite-compact/{preset}] {result.tokens_in} -> {result.tokens_out} est. tokens "
            f"(saved {result.tokens_saved}, {result.pct_saved:.1f}%)",
            file=sys.stderr,
        )
    if not args.no_record:
        store.record_result(
            result,
            surface="text",
            command=f"text:{preset}",
            preset=preset,
            repo=config.detect_repo(),
        )
    return 0


def _cmd_clip(args: argparse.Namespace) -> int:
    cfg = config.effective_config(config.load_config(), repo=config.detect_repo())
    preset = args.preset or str(cfg["preset"])
    try:
        raw = clipboard.read_clipboard()
    except clipboard.ClipboardError as e:
        print(f"promptsuite-compact clip: {e}", file=sys.stderr)
        return 1
    result = text_mod.compact_text(raw, preset=preset)
    if not args.dry_run:
        try:
            clipboard.write_clipboard(result.text)
        except clipboard.ClipboardError as e:
            print(f"promptsuite-compact clip: {e}", file=sys.stderr)
            return 1
    if args.diff:
        diff = difflib.unified_diff(
            raw.splitlines(keepends=True),
            result.text.splitlines(keepends=True),
            fromfile="clipboard-before",
            tofile=f"clipboard-after ({preset})",
        )
        sys.stdout.write("".join(diff))
    elif args.dry_run:
        sys.stdout.write(result.text)
        if result.text and not result.text.endswith("\n"):
            sys.stdout.write("\n")
    if args.stats or not args.dry_run:
        action = "preview" if args.dry_run else "updated clipboard"
        print(
            f"[promptsuite-compact/{preset}] {action}: {result.tokens_in} -> {result.tokens_out} est. tokens "
            f"(saved {result.tokens_saved}, {result.pct_saved:.1f}%)",
            file=sys.stderr,
        )
    if not args.dry_run:
        store.record_result(
            result,
            surface="clip",
            command=f"clip:{preset}",
            preset=preset,
            repo=config.detect_repo(),
        )
    return 0


def _cmd_raw(args: argparse.Namespace) -> int:
    if args.list:
        items = store.list_raw_failures()
        if not items:
            print("No saved failure outputs.")
            return 0
        for item in items:
            print(one_line(f"{item['id']}  exit={item['exit_code']}  {item['bytes']}B  {item['command']}"))
        return 0
    found = store.read_raw_failure(args.raw_id)
    if found is None:
        print("No matching saved failure output.", file=sys.stderr)
        return 1
    _, content = found
    sys.stdout.write(content)
    if content and not content.endswith("\n"):
        sys.stdout.write("\n")
    return 0


def _cmd_ste(args: argparse.Namespace) -> int:
    if args.action == "status" and any(v is not None for v in (args.model, args.effort, args.timeout)):
        print("promptsuite-compact ste: 'status' does not accept configuration flags", file=sys.stderr)
        return 2
    cfg = config.load_config()
    ste_cfg = cfg["ste"]
    changed = False
    if args.action in ("on", "off"):
        ste_cfg["enabled"] = args.action == "on"
        changed = True
    for key in ("model", "effort"):
        val = getattr(args, key)
        if val is not None:
            ste_cfg[key] = val
            changed = True
    if args.timeout is not None:
        if args.timeout <= 0:
            print("promptsuite-compact ste: --timeout must be positive", file=sys.stderr)
            return 2
        ste_cfg["timeout"] = args.timeout
        changed = True
    if changed:
        config.save_config(cfg)
    print(
        f"STE: {'on' if ste_cfg['enabled'] else 'off'} "
        f"(model={ste_cfg['model']}, effort={ste_cfg['effort']}, timeout={ste_cfg['timeout']}s)"
    )
    return 0


def _cmd_guard(args: argparse.Namespace) -> int:
    if args.action == "status" and any(
        (args.max_tokens is not None, args.copy is True, args.no_copy is True, args.preset is not None)
    ):
        print("promptsuite-compact guard: 'status' does not accept configuration flags", file=sys.stderr)
        return 2
    cfg = config.load_config()
    guard = cfg["guard"]
    action = args.action
    changed = False
    if action == "on":
        guard["enabled"] = True
        changed = True
    elif action == "off":
        guard["enabled"] = False
        changed = True
    if args.max_tokens is not None:
        if args.max_tokens <= 0:
            print("promptsuite-compact guard: --max-tokens must be positive", file=sys.stderr)
            return 2
        guard["max_tokens"] = args.max_tokens
        changed = True
    if args.copy is True:
        guard["copy"] = True
        changed = True
    elif args.no_copy is True:
        guard["copy"] = False
        changed = True
    if args.preset is not None:
        guard["preset"] = args.preset
        changed = True
    if changed:
        config.save_config(cfg)
    print(
        f"Guardrail: {'on' if guard['enabled'] else 'off'} "
        f"(max_tokens={guard['max_tokens']}, preset={guard['preset']}, copy={guard['copy']})"
    )
    return 0


def _cmd_config(args: argparse.Namespace) -> int:
    cfg = config.load_config()
    sub = args.config_cmd
    if sub in (None, "show"):
        print(json.dumps(cfg, indent=2))
        return 0
    if sub == "preset":
        cfg["preset"] = args.value
        config.save_config(cfg)
        print(f"Default preset: {args.value}")
        return 0
    if sub == "max-lines":
        if args.lines <= 0:
            print("promptsuite-compact config max-lines: must be positive", file=sys.stderr)
            return 2
        cfg["max_lines"] = args.lines
        config.save_config(cfg)
        print(f"Default max_lines: {args.lines}")
        return 0
    if sub == "disable":
        key = args.command.strip().lower()
        if key and key not in cfg["disabled_commands"]:
            cfg["disabled_commands"].append(key)
            config.save_config(cfg)
        print(f"Disabled commands: {', '.join(cfg['disabled_commands']) or '(none)'}")
        return 0
    if sub == "enable":
        key = args.command.strip().lower()
        cfg["disabled_commands"] = [c for c in cfg["disabled_commands"] if c != key]
        config.save_config(cfg)
        print(f"Disabled commands: {', '.join(cfg['disabled_commands']) or '(none)'}")
        return 0
    if sub == "repo":
        name = args.name
        if args.clear:
            cfg["repos"].pop(name, None)
            config.save_config(cfg)
            print(f"Cleared overrides for repo '{name}'.")
            return 0
        entry = cfg["repos"].setdefault(name, {})
        if args.on:
            entry["enabled"] = True
        elif args.off:
            entry["enabled"] = False
        if args.preset:
            entry["preset"] = args.preset
        if args.max_lines is not None:
            if args.max_lines <= 0:
                print("promptsuite-compact config repo: --max-lines must be positive", file=sys.stderr)
                return 2
            entry["max_lines"] = args.max_lines
        if args.disable:
            cur = list(entry.get("disabled_commands", []))
            for item in args.disable:
                norm = item.strip().lower()
                if norm and norm not in cur:
                    cur.append(norm)
            entry["disabled_commands"] = cur
        if not entry:
            cfg["repos"].pop(name, None)
        config.save_config(cfg)
        print(json.dumps({name: cfg["repos"].get(name, {})}, indent=2))
        return 0
    return 0


def _cmd_stats(args: argparse.Namespace) -> int:
    data = store.fetch_stats(days=args.days, group_by=args.by)
    if args.json:
        print(json.dumps(data, indent=2))
        return 0
    window = f"last {args.days}d" if args.days else "all time"
    print(
        f"PromptSuite Compact stats ({window}): {data['runs']} runs, "
        f"~{format_tokens(data['tokens_in'])} -> ~{format_tokens(data['tokens_out'])} tokens "
        f"(saved ~{format_tokens(data['tokens_saved'])}, {data['pct_saved']:.1f}%)"
    )
    if data["groups"]:
        print()
        print(f"{'Group':<22} {'Runs':>6} {'In':>8} {'Out':>8} {'Saved':>8} {'Pct':>6}")
        for g in data["groups"]:
            print(one_line(
                f"{g['key']:<22} {g['runs']:>6} {format_tokens(g['tokens_in']):>8} "
                f"{format_tokens(g['tokens_out']):>8} {format_tokens(g['tokens_saved']):>8} "
                f"{g['pct_saved']:>5.1f}%"
            ))
    return 0


def _cmd_tail(args: argparse.Namespace) -> int:
    rows = store.fetch_tail(limit=args.limit)
    if args.json:
        print(json.dumps(rows, indent=2))
        return 0
    if not rows:
        print("No compaction events recorded yet.")
        return 0
    for r in rows:
        ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(r["ts"])))
        tin = int(r["tokens_in"])
        tout = int(r["tokens_out"])
        saved = max(0, tin - tout)
        pct = round(100.0 * saved / tin, 1) if tin > 0 else 0.0
        extra = f" exit={r['exit_code']}" if r["exit_code"] is not None else ""
        if r["raw_id"]:
            extra += f" raw={r['raw_id']}"
        print(one_line(
            f"{ts}  {r['surface']:<5} {r['command']:<14} "
            f"~{format_tokens(tin)}->{format_tokens(tout)} (-{pct:.0f}%) [{r['repo']}]{extra}"
        ))
    return 0


def _cmd_uninstall(args: argparse.Namespace) -> int:
    do_claude = args.claude or not args.copilot
    do_copilot = args.copilot or not args.claude
    rc = 0
    if do_claude:
        try:
            changed, removed, backup = install.remove_claude()
            if changed:
                msg = f"Claude Code: removed {', '.join(removed)} from {install.claude_settings_path()}"
                if backup:
                    msg += f" (backup: {backup})"
                print(msg)
            else:
                print(f"Claude Code: no promptsuite-compact hooks found ({install.claude_settings_path()})")
        except install.ApplyError as e:
            print(f"Claude Code: {e}", file=sys.stderr)
            rc = 1
    if do_copilot:
        try:
            changed, removed, backup = install.remove_copilot()
            if changed:
                msg = f"Copilot CLI: removed {', '.join(removed)} ({install.copilot_hooks_path()})"
                if backup:
                    msg += f" (backup: {backup})"
                print(msg)
            else:
                print(f"Copilot CLI: no promptsuite-compact hooks found ({install.copilot_hooks_path()})")
        except install.ApplyError as e:
            print(f"Copilot CLI: {e}", file=sys.stderr)
            rc = 1
    if args.purge:
        ddir = config.data_dir()
        reason = config.unsafe_purge_reason(ddir)
        if reason:
            print(f"promptsuite-compact uninstall: {reason}", file=sys.stderr)
            return 1
        if not args.yes:
            reply = input(f"Permanently delete {ddir}? Type DELETE to confirm: ")
            if reply.strip() != "DELETE":
                print("Purge aborted; data kept.")
                return rc
        if ddir.exists():
            shutil.rmtree(ddir)
            print(f"Removed data folder: {ddir}")
        else:
            print(f"Data folder already absent: {ddir}")
    print(localize("Next: remove the package with `python -m pip uninstall promptsuite-compact` (or `uv pip uninstall promptsuite-compact`)."))
    return rc


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="promptsuite-compact",
        description="Deterministic local compaction for tool outputs, pasted logs, and prompts.",
    )
    parser.add_argument("-V", "--version", action="store_true", help="print program and schema version")
    parser.add_argument("--info", action="store_true", help="print install, data, hooks, and usage info")
    parser.add_argument("--json", action="store_true", help="JSON output for --info")

    sub = parser.add_subparsers(dest="cmd")

    p_init = sub.add_parser("init", help="show or install Claude Code and Copilot CLI hooks")
    p_init.add_argument("--apply", action="store_true", help="write hook configs and create DB")
    p_init.add_argument("--claude", action="store_true", help="only Claude Code")
    p_init.add_argument("--copilot", action="store_true", help="only Copilot CLI")

    sub.add_parser("on", help="enable PreToolUse command compaction")
    sub.add_parser("off", help="disable PreToolUse command compaction")
    p_status = sub.add_parser("status", help="show enabled state, preset, hooks, and savings summary")
    p_status.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="JSON output")
    p_doc = sub.add_parser("doctor", help="check database, config, and hook health")
    p_doc.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="JSON output")

    p_run = sub.add_parser("run", help="run a command and compact its output")
    p_run.add_argument("--raw", action="store_true", help="bypass compaction and pass through raw output")
    p_run.add_argument("--max-lines", type=int, default=None, help="override line limit")
    p_run.add_argument("command", nargs=argparse.REMAINDER, help="command after --")

    p_text = sub.add_parser("text", help="compact a prompt or pasted log from args, file, or stdin")
    p_text.add_argument("prompt", nargs="*", help="prompt text (reads stdin if omitted)")
    p_text.add_argument("-f", "--file", help="read input from file")
    p_text.add_argument("--preset", choices=config.PRESETS, help="compaction preset")
    p_text.add_argument("--stats", action="store_true", help="print token savings to stderr")
    p_text.add_argument("--diff", action="store_true", help="print unified diff instead of compacted text")
    p_text.add_argument("--no-record", action="store_true", help="do not record event in local stats DB")

    p_clip = sub.add_parser("clip", help="compact clipboard contents in-place")
    p_clip.add_argument("--preset", choices=config.PRESETS, help="compaction preset")
    p_clip.add_argument("--stats", action="store_true", help="print token savings to stderr")
    p_clip.add_argument("--diff", action="store_true", help="show unified diff")
    p_clip.add_argument("--dry-run", action="store_true", help="preview without modifying clipboard")

    p_raw = sub.add_parser("raw", help="inspect raw output saved from a failed command")
    p_raw.add_argument("raw_id", nargs="?", help="failure ID (defaults to latest)")
    p_raw.add_argument("--list", action="store_true", help="list cached failure outputs")

    p_ste = sub.add_parser("ste", help="configure opt-in STE prompt rewrite (calls the claude CLI with a small model)")
    p_ste.add_argument("action", nargs="?", choices=("status", "on", "off"), default=None)
    p_ste.add_argument("--model", default=None, help="model alias for the rewrite (default: haiku)")
    p_ste.add_argument("--effort", default=None, help="effort level for the rewrite (default: low)")
    p_ste.add_argument("--timeout", type=int, default=None, help="seconds before the rewrite is skipped")
    p_guard = sub.add_parser("guard", help="configure opt-in UserPromptSubmit oversized-paste guardrail")
    p_guard.add_argument("action", nargs="?", choices=("status", "on", "off"), default=None)
    p_guard.add_argument("--max-tokens", type=int, default=None, help="token threshold to trigger guardrail")
    p_guard.add_argument("--preset", choices=config.PRESETS, default=None, help="preset used for compacted paste")
    p_guard.add_argument("--copy", action="store_true", default=None, help="also copy compacted prompt to clipboard")
    p_guard.add_argument("--no-copy", action="store_true", default=None, help="do not copy compacted prompt to clipboard")

    p_cfg = sub.add_parser("config", help="inspect or update user configuration")
    cfg_sub = p_cfg.add_subparsers(dest="config_cmd")
    cfg_sub.add_parser("show", help="print config.json")
    p_cp = cfg_sub.add_parser("preset", help="set default preset")
    p_cp.add_argument("value", choices=config.PRESETS)
    p_cml = cfg_sub.add_parser("max-lines", help="set default max_lines")
    p_cml.add_argument("lines", type=int)
    p_cd = cfg_sub.add_parser("disable", help="disable rewriting for a command or family")
    p_cd.add_argument("command")
    p_ce = cfg_sub.add_parser("enable", help="re-enable rewriting for a command or family")
    p_ce.add_argument("command")
    p_cr = cfg_sub.add_parser("repo", help="configure user-owned per-repo overrides")
    p_cr.add_argument("name", help="repository name")
    p_cr.add_argument("--on", action="store_true")
    p_cr.add_argument("--off", action="store_true")
    p_cr.add_argument("--preset", choices=config.PRESETS)
    p_cr.add_argument("--max-lines", type=int, default=None)
    p_cr.add_argument("--disable", action="append", default=[])
    p_cr.add_argument("--clear", action="store_true")

    p_stats = sub.add_parser("stats", help="show local token-savings totals")
    p_stats.add_argument("--days", type=int, default=None, help="limit to last N days")
    p_stats.add_argument("--by", choices=("surface", "command", "repo", "day"), default=None)
    p_stats.add_argument("--json", action="store_true")

    p_tail = sub.add_parser("tail", help="show recent compaction events")
    p_tail.add_argument("-n", "--limit", type=int, default=20)
    p_tail.add_argument("--json", action="store_true")

    p_hook = sub.add_parser("hook", help="internal hook entrypoint for Claude Code and Copilot CLI")
    p_hook.add_argument("hook_args", nargs="*")

    p_un = sub.add_parser("uninstall", help="remove Claude Code and Copilot CLI hooks")
    p_un.add_argument("--claude", action="store_true")
    p_un.add_argument("--copilot", action="store_true")
    p_un.add_argument("--purge", action="store_true", help="permanently delete local data folder")
    p_un.add_argument("--yes", action="store_true", help="skip confirmation prompt for --purge")

    return parser


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    # Fast path for `hook` and `run` so `--` args and flags pass through cleanly without argparse interference.
    if raw_argv and raw_argv[0] == "hook":
        return hook.run_hook(raw_argv[1:])

    parser = build_parser()
    args = parser.parse_args(raw_argv)

    if args.version:
        sv = store.schema_version()
        s_label = f"{sv} (current)" if sv == store.SCHEMA_VERSION else ("not initialized" if sv is None else str(sv))
        print(f"promptsuite-compact {__version__}")
        print(f"database schema: {s_label}")
        return 0
    if args.info or args.cmd == "status":
        return _print_info(as_json=bool(args.json))
    if args.cmd == "init":
        return _cmd_init(args)
    if args.cmd == "on":
        return _cmd_toggle(True)
    if args.cmd == "off":
        return _cmd_toggle(False)
    if args.cmd == "doctor":
        return _cmd_doctor(as_json=bool(getattr(args, "json", False)))
    if args.cmd == "run":
        cmd = list(args.command)
        if cmd and cmd[0] == "--":
            cmd = cmd[1:]
        return runner.run_command(cmd, raw=args.raw, max_lines=args.max_lines, cwd=os.getcwd())
    if args.cmd == "text":
        return _cmd_text(args)
    if args.cmd == "clip":
        return _cmd_clip(args)
    if args.cmd == "raw":
        return _cmd_raw(args)
    if args.cmd == "ste":
        return _cmd_ste(args)
    if args.cmd == "guard":
        return _cmd_guard(args)
    if args.cmd == "config":
        return _cmd_config(args)
    if args.cmd == "stats":
        return _cmd_stats(args)
    if args.cmd == "tail":
        return _cmd_tail(args)
    if args.cmd == "uninstall":
        return _cmd_uninstall(args)

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
