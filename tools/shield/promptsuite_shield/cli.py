"""Command-line interface for PromptSuite Shield."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

from . import __version__, clipboard, config, hook, install, rules, scan, store
from .launcher import dead_interpreters, localize
from .safe_print import one_line
from .safe_print import safe_print as print


def _bool_arg(val: str) -> bool:
    return val.lower() in {"on", "true", "1", "yes"}


def _info_data() -> dict[str, Any]:
    cfg = config.load_config()
    claude_path = install.claude_settings_path()
    copilot_path = install.copilot_hooks_path()
    try:
        claude_missing = install.claude_missing_events(claude_path)
        claude_err = None
    except install.ApplyError as e:
        claude_missing = list(install.CLAUDE_HOOKS["hooks"])
        claude_err = str(e)
    try:
        copilot_missing = install.copilot_missing_events(copilot_path)
        copilot_err = None
    except install.ApplyError as e:
        copilot_missing = list(install.COPILOT_HOOKS["hooks"])
        copilot_err = str(e)
    events = store.read_events()
    return {
        "version": __version__,
        "data_dir": str(config.data_dir()),
        "config_exists": config.config_path().exists(),
        "enabled": bool(cfg["enabled"]),
        "preset": cfg["preset"],
        "surfaces": dict(cfg["surfaces"]),
        "tool_action": cfg["tool_action"],
        "fail_closed": bool(cfg["fail_closed"]),
        "copy_redacted": bool(cfg["copy_redacted"]),
        "events_count": len(events),
        "claude": {
            "path": claude_path,
            "installed": len(claude_missing) == 0 and claude_err is None,
            "missing": claude_missing,
            "error": claude_err,
        },
        "copilot": {
            "path": copilot_path,
            "installed": len(copilot_missing) == 0 and copilot_err is None,
            "missing": copilot_missing,
            "error": copilot_err,
        },
        "recent_errors": store.read_recent_errors(3),
    }


def _cmd_info(as_json: bool) -> int:
    info = _info_data()
    if as_json:
        print(json.dumps(info, indent=2))
        return 0
    print(f"promptsuite-shield {info['version']}")
    print(f"Data dir: {info['data_dir']}")
    print(
        f"State: {'on' if info['enabled'] else 'off'} "
        f"(preset={info['preset']}, tool_action={info['tool_action']}, "
        f"fail_closed={'on' if info['fail_closed'] else 'off'})"
    )
    s = info["surfaces"]
    print(f"Surfaces: prompts={'on' if s['prompts'] else 'off'}, tools={'on' if s['tools'] else 'off'}")
    print(f"Events logged: {info['events_count']}")
    c_state = "installed" if info["claude"]["installed"] else f"missing {', '.join(info['claude']['missing'])}"
    g_state = "installed" if info["copilot"]["installed"] else f"missing {', '.join(info['copilot']['missing'])}"
    print(f"Claude Code: {c_state} ({info['claude']['path']})")
    print(f"Copilot CLI: {g_state} ({info['copilot']['path']})")
    return 0


def _cmd_init(args: argparse.Namespace) -> int:
    do_claude = args.claude or not args.copilot
    do_copilot = args.copilot or not args.claude
    if not args.apply:
        print("Dry run (pass --apply to write config and install hooks):")
        print(f"  Data dir: {config.data_dir()} (0700)")
        if do_claude:
            miss = install.claude_missing_events()
            print(f"  Claude Code: {'already set up' if not miss else 'would add ' + ', '.join(miss)}")
        if do_copilot:
            miss = install.copilot_missing_events()
            print(f"  Copilot CLI: {'already set up' if not miss else 'would add ' + ', '.join(miss)}")
        return 0

    config.ensure_data_dir()
    if not config.config_path().exists():
        config.save_config(config.default_config())
    if do_claude:
        changed, added, backup = install.apply_claude()
        if changed:
            print(f"Claude Code: added {', '.join(added)}" + (f" (backup: {backup})" if backup else ""))
        else:
            print("Claude Code: already set up")
    if do_copilot:
        changed, added, backup = install.apply_copilot()
        if changed:
            print(f"Copilot CLI: added {', '.join(added)}" + (f" (backup: {backup})" if backup else ""))
        else:
            print("Copilot CLI: already set up")
    print(localize("PromptSuite Shield is installed (off by default). Run `python -m promptsuite_shield on` to enable."))
    return 0


def _cmd_toggle(enable: bool) -> int:
    cfg = config.load_config()
    cfg["enabled"] = enable
    config.save_config(cfg)
    state = "on" if enable else "off"
    print(f"PromptSuite Shield: {state} (prompts and tool calls)")
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    info = _info_data()
    issues: list[str] = []
    if info["claude"]["error"]:
        issues.append(f"Claude settings error: {info['claude']['error']}")
    elif not info["claude"]["installed"]:
        issues.append(f"Claude hooks missing: {', '.join(info['claude']['missing'])}")
    if info["copilot"]["error"]:
        issues.append(f"Copilot hooks error: {info['copilot']['error']}")
    elif not info["copilot"]["installed"]:
        issues.append(f"Copilot hooks missing: {', '.join(info['copilot']['missing'])}")
    dead = dead_interpreters(install.claude_settings_path(), install.copilot_hooks_path())
    if dead:
        issues.append(localize(f"hook interpreter not found: {', '.join(dead)}; run `python -m promptsuite_shield init --apply`"))
    if info["recent_errors"]:
        issues.append(f"{len(info['recent_errors'])} recent hook error(s) in {config.errors_log_path()}")

    report = {
        "ok": len(issues) == 0,
        "issues": issues,
        "info": info,
    }
    if args.json:
        print(json.dumps(report, indent=2))
        return 0 if report["ok"] else 1
    _cmd_info(as_json=False)
    if not issues:
        print("Doctor: OK")
        return 0
    print("Doctor found issues:")
    for item in issues:
        print(f"  - {item}")
    return 1


def _effective_cli_config(preset: str | None) -> dict[str, Any]:
    cfg = config.effective_config(config.load_config(), repo=config.detect_repo())
    if preset:
        cfg["preset"] = preset
    return cfg


def _cmd_scan(args: argparse.Namespace) -> int:
    cfg = _effective_cli_config(args.preset)
    if args.staged:
        findings, scanned = scan.scan_staged(cfg)
    elif args.paths:
        findings, scanned = scan.scan_paths(args.paths, cfg)
    else:
        text = sys.stdin.read()
        findings = rules.scan_text(text, cfg)
        scanned = 1

    if args.sarif:
        print(scan.format_sarif(findings))
    elif args.json:
        print(scan.format_json(findings, files_scanned=scanned))
    else:
        print(scan.format_text(findings))
    return 1 if findings else 0


def _cmd_redact(args: argparse.Namespace) -> int:
    cfg = _effective_cli_config(args.preset)
    if args.path:
        raw = Path(args.path).read_text(encoding="utf-8")
        res = rules.redact_text(raw, cfg, path=args.path)
    else:
        raw = sys.stdin.read()
        res = rules.redact_text(raw, cfg)
    if args.output:
        config.atomic_write_text(Path(args.output), res.text, mode=0o600)
    else:
        sys.stdout.write(res.text)
    if args.stats:
        print(
            f"Redacted {res.replacements} finding(s).",
            file=sys.stderr,
        )
    return 0


def _cmd_clip(args: argparse.Namespace) -> int:
    cfg = _effective_cli_config(args.preset)
    raw = clipboard.read_clipboard()
    res = rules.redact_text(raw, cfg)
    if args.dry_run:
        sys.stdout.write(res.text)
        print(f"\n[dry-run] {res.replacements} finding(s) would be redacted.", file=sys.stderr)
        return 0
    if res.replacements > 0:
        clipboard.write_clipboard(res.text)
    print(f"Clipboard redacted: {res.replacements} finding(s) replaced.")
    return 0


def _cmd_config(args: argparse.Namespace) -> int:
    cfg = config.load_config()
    sub = args.config_cmd
    if sub == "show":
        print(json.dumps(cfg, indent=2))
        return 0
    if sub == "preset":
        cfg["preset"] = args.value
    elif sub == "tool-action":
        cfg["tool_action"] = args.value
    elif sub == "skip-permissions":
        cfg["skip_permissions"] = args.value
    elif sub == "fail-closed":
        cfg["fail_closed"] = _bool_arg(args.value)
    elif sub == "copy":
        cfg["copy_redacted"] = _bool_arg(args.value)
    elif sub == "surface":
        cfg["surfaces"][args.name] = _bool_arg(args.value)
    elif sub == "category":
        if args.value == "default":
            cfg["categories"].pop(args.name, None)
        else:
            cfg["categories"][args.name] = _bool_arg(args.value)
    elif sub == "disable":
        rid = args.rule_id.strip().lower()
        if rid not in cfg["disabled_rules"]:
            cfg["disabled_rules"].append(rid)
    elif sub == "enable":
        rid = args.rule_id.strip().lower()
        cfg["disabled_rules"] = [r for r in cfg["disabled_rules"] if r != rid]
    elif sub == "rule-action":
        rid = args.rule_id.strip().lower()
        if args.value == "default":
            cfg["rule_actions"].pop(rid, None)
        else:
            cfg["rule_actions"][rid] = args.value
    elif sub == "repo":
        name = args.name.strip()
        if args.clear:
            cfg["repos"].pop(name, None)
        else:
            entry = dict(cfg["repos"].get(name, {}))
            if args.on:
                entry["enabled"] = True
            elif args.off:
                entry["enabled"] = False
            if args.preset:
                entry["preset"] = args.preset
            if args.tool_action:
                entry["tool_action"] = args.tool_action
            cfg["repos"][name] = entry
    config.save_config(cfg)
    print("Configuration updated.")
    return 0


def _cmd_rules(args: argparse.Namespace) -> int:
    cfg = config.load_config()
    sub = args.rules_cmd
    if sub == "list":
        rows = []
        for r in rules.all_rules(cfg):
            active = rules.is_rule_active(r, cfg)
            if not args.all and not active:
                continue
            rows.append(
                {
                    "id": r.id,
                    "category": r.category,
                    "severity": r.severity,
                    "label": r.label,
                    "active": active,
                    "custom": r.custom,
                    "description": r.description,
                }
            )
        if args.json:
            print(json.dumps(rows, indent=2))
            return 0
        for row in rows:
            tag = "custom" if row["custom"] else "builtin"
            state = "on" if row["active"] else "off"
            print(f"{row['id']:24s} {row['category']:12s} {row['severity']:6s} {state:3s} [{tag}] {row['description']}")
        return 0
    if sub == "add":
        rid = args.id.strip().lower()
        try:
            re.compile(args.pattern)
        except re.error as exc:
            print(f"error: invalid regex pattern: {exc}", file=sys.stderr)
            return 2
        cfg["custom_rules"] = [c for c in cfg["custom_rules"] if c["id"] != rid]
        cfg["custom_rules"].append(
            {
                "id": rid,
                "category": args.category,
                "severity": args.severity,
                "pattern": args.pattern,
                "label": (args.label or rid).upper(),
                "description": args.description or f"Custom rule {rid}",
            }
        )
        config.save_config(cfg)
        print(f"Added custom rule: {rid}")
        return 0
    rid = args.id.strip().lower()
    before = len(cfg["custom_rules"])
    cfg["custom_rules"] = [c for c in cfg["custom_rules"] if c["id"] != rid]
    if len(cfg["custom_rules"]) == before:
        print(f"Custom rule not found: {rid}", file=sys.stderr)
        return 1
    config.save_config(cfg)
    print(f"Removed custom rule: {rid}")
    return 0


def _allowlist_target(cfg: dict[str, Any], repo: str | None) -> dict[str, list[str]]:
    if not repo:
        return cfg["allowlist"]
    entry = cfg["repos"].setdefault(repo, {})
    return entry.setdefault("allowlist", {k: [] for k in config.ALLOWLIST_KINDS})


def _allow_pairs(args: argparse.Namespace) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    if args.fingerprint:
        pairs.append(("fingerprints", args.fingerprint.strip().lower()))
    if args.rule:
        pairs.append(("rules", args.rule.strip().lower()))
    if args.path:
        pairs.append(("paths", args.path.strip()))
    if args.pattern:
        pairs.append(("patterns", args.pattern))
    return pairs


def _cmd_allow(args: argparse.Namespace) -> int:
    cfg = config.load_config()
    sub = args.allow_cmd
    if sub == "list":
        target = cfg["repos"].get(args.repo, {}).get("allowlist", {k: [] for k in config.ALLOWLIST_KINDS}) if args.repo else cfg["allowlist"]
        if args.json:
            print(json.dumps(target, indent=2))
            return 0
        for kind in config.ALLOWLIST_KINDS:
            items = target.get(kind, [])
            print(f"{kind}: {', '.join(items) if items else '(none)'}")
        return 0

    pairs = _allow_pairs(args)
    if not pairs:
        print("error: specify at least one of --fingerprint, --rule, --path, or --pattern", file=sys.stderr)
        return 2

    if sub == "add":
        for kind, val in pairs:
            if kind == "patterns":
                try:
                    re.compile(val)
                except re.error as exc:
                    print(f"error: invalid allowlist regex: {exc}", file=sys.stderr)
                    return 2
        target = _allowlist_target(cfg, args.repo)
        for kind, val in pairs:
            if val not in target[kind]:
                target[kind].append(val)
        config.save_config(cfg)
        print("Allowlist updated.")
        return 0

    target = _allowlist_target(cfg, args.repo)
    for kind, val in pairs:
        target[kind] = [x for x in target[kind] if x != val]
    config.save_config(cfg)
    print("Allowlist updated.")
    return 0


def _cmd_stats(args: argparse.Namespace) -> int:
    if args.days < 1:
        print("error: --days must be >= 1", file=sys.stderr)
        return 2
    summary = store.summarize_events(days=args.days, group_by=args.by)
    if args.json:
        print(json.dumps(summary, indent=2))
        return 0
    print(f"PromptSuite Shield events (last {args.days}d): {summary['total']} total")
    if not summary["rows"]:
        print("  (no events)")
        return 0
    print(f"{args.by.upper():24s} {'TOTAL':>6s} {'BLOCK':>6s} {'ASK':>6s} {'DENY':>6s} {'OVERRIDE':>8s}")
    for row in summary["rows"]:
        print(one_line(
            f"{row['key']:24s} {row['total']:6d} {row['block']:6d} "
            f"{row['ask']:6d} {row['deny']:6d} {row['override']:8d}"
        ))
    return 0


def _cmd_tail(args: argparse.Namespace) -> int:
    events = store.tail_events(limit=args.limit)
    if args.json:
        print(json.dumps(events, indent=2))
        return 0
    if not events:
        print("No events recorded.")
        return 0
    for ev in events:
        print(one_line(
            f"{ev.get('ts', '')} [{ev.get('client', '')}/{ev.get('surface', '')}] "
            f"{ev.get('action', '').upper():8s} {ev.get('rule_id', '')} "
            f"fp={ev.get('fingerprint', '')} repo={ev.get('repo', '')}"
        ))
    return 0


def _cmd_prune(args: argparse.Namespace) -> int:
    if args.days < 0:
        print("error: --older-than must be >= 0", file=sys.stderr)
        return 2
    removed = store.prune_events(days=args.days, dry_run=args.dry_run)
    verb = "Would prune" if args.dry_run else "Pruned"
    print(f"{verb} {removed} event(s) older than {args.days} day(s).")
    return 0


def _cmd_uninstall(args: argparse.Namespace) -> int:
    do_claude = args.claude or not args.copilot
    do_copilot = args.copilot or not args.claude
    if do_claude:
        changed, removed, backup = install.uninstall_claude()
        if changed:
            print(f"Claude Code: removed {', '.join(removed)}" + (f" (backup: {backup})" if backup else ""))
        else:
            print("Claude Code: no PromptSuite Shield hooks found")
    if do_copilot:
        changed, removed, backup = install.uninstall_copilot()
        if changed:
            print(f"Copilot CLI: removed {', '.join(removed)}" + (f" (backup: {backup})" if backup else ""))
        else:
            print("Copilot CLI: no PromptSuite Shield hooks found")

    if args.purge:
        reason = config.unsafe_purge_reason(config.data_dir())
        if reason:
            print(f"promptsuite-shield uninstall: {reason}", file=sys.stderr)
            return 1
        if not args.yes:
            reply = input(f"Type DELETE to permanently delete {config.data_dir()}: ").strip()
            if reply != "DELETE":
                print("Purge aborted; local data kept.")
                return 0
        try:
            if install.purge_data():
                print(f"Deleted {config.data_dir()}")
            else:
                print("Data directory not present.")
        except install.ApplyError as exc:
            print(f"promptsuite-shield uninstall: {exc}", file=sys.stderr)
            return 1
    print(localize("Next step: python -m pip uninstall promptsuite-shield  (or: uv pip uninstall promptsuite-shield)"))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="promptsuite-shield", description="Local secret/PII and tool-call guardrail.")
    p.add_argument("-V", "--version", action="store_true", help="print version and exit")
    p.add_argument("--info", action="store_true", help="print install, hook, and data info")
    p.add_argument("--json", action="store_true", help="JSON output (with --info)")
    sub = p.add_subparsers(dest="cmd")

    p_init = sub.add_parser("init", help="install Claude Code and Copilot CLI hooks (dry-run by default)")
    p_init.add_argument("--apply", action="store_true", help="write config and modify host hook files")
    p_init.add_argument("--claude", action="store_true", help="target Claude Code only")
    p_init.add_argument("--copilot", action="store_true", help="target Copilot CLI only")

    sub.add_parser("on", help="enable PromptSuite Shield for prompts and tool calls")
    sub.add_parser("off", help="disable PromptSuite Shield")

    p_status = sub.add_parser("status", help="show PromptSuite Shield status")
    p_status.add_argument("--json", action="store_true")

    p_doc = sub.add_parser("doctor", help="verify config, hooks, and PATH health")
    p_doc.add_argument("--json", action="store_true")

    p_scan = sub.add_parser("scan", help="scan files, directories, stdin, or staged git diff")
    p_scan.add_argument("paths", nargs="*", help="files or directories to scan (omit to read stdin)")
    p_scan.add_argument("--staged", action="store_true", help="scan added lines in `git diff --cached`")
    p_scan.add_argument("--preset", choices=config.PRESETS, default=None)
    fmt = p_scan.add_mutually_exclusive_group()
    fmt.add_argument("--json", action="store_true", help="output JSON")
    fmt.add_argument("--sarif", action="store_true", help="output SARIF 2.1.0")

    p_red = sub.add_parser("redact", help="redact secrets/PII from a file or stdin")
    p_red.add_argument("path", nargs="?", help="input file (omit to read stdin)")
    p_red.add_argument("-o", "--output", default=None, help="write redacted output to file (0600)")
    p_red.add_argument("--preset", choices=config.PRESETS, default=None)
    p_red.add_argument("--stats", action="store_true", help="print redaction count to stderr")

    p_clip = sub.add_parser("clip", help="redact clipboard contents in-place")
    p_clip.add_argument("--dry-run", action="store_true", help="print redacted text without updating clipboard")
    p_clip.add_argument("--preset", choices=config.PRESETS, default=None)

    p_cfg = sub.add_parser("config", help="view or modify PromptSuite Shield configuration")
    cfg_sub = p_cfg.add_subparsers(dest="config_cmd", required=True)
    cfg_sub.add_parser("show")
    c_pre = cfg_sub.add_parser("preset")
    c_pre.add_argument("value", choices=config.PRESETS)
    c_ta = cfg_sub.add_parser("tool-action")
    c_ta.add_argument("value", choices=config.TOOL_ACTIONS)
    c_sp = cfg_sub.add_parser("skip-permissions")
    c_sp.add_argument("value", choices=config.SKIP_PERMISSIONS_MODES)
    c_fc = cfg_sub.add_parser("fail-closed")
    c_fc.add_argument("value", choices=("on", "off"))
    c_cp = cfg_sub.add_parser("copy")
    c_cp.add_argument("value", choices=("on", "off"))
    c_sf = cfg_sub.add_parser("surface")
    c_sf.add_argument("name", choices=config.SURFACES)
    c_sf.add_argument("value", choices=("on", "off"))
    c_cat = cfg_sub.add_parser("category")
    c_cat.add_argument("name", choices=config.CATEGORIES)
    c_cat.add_argument("value", choices=("on", "off", "default"))
    c_dis = cfg_sub.add_parser("disable")
    c_dis.add_argument("rule_id")
    c_en = cfg_sub.add_parser("enable")
    c_en.add_argument("rule_id")
    c_ra = cfg_sub.add_parser("rule-action")
    c_ra.add_argument("rule_id")
    c_ra.add_argument("value", choices=("ask", "deny", "default"))
    c_repo = cfg_sub.add_parser("repo")
    c_repo.add_argument("name")
    c_repo_en = c_repo.add_mutually_exclusive_group()
    c_repo_en.add_argument("--on", action="store_true")
    c_repo_en.add_argument("--off", action="store_true")
    c_repo.add_argument("--preset", choices=config.PRESETS, default=None)
    c_repo.add_argument("--tool-action", choices=config.TOOL_ACTIONS, default=None)
    c_repo.add_argument("--clear", action="store_true")

    p_rules = sub.add_parser("rules", help="list or manage detection rules")
    r_sub = p_rules.add_subparsers(dest="rules_cmd", required=True)
    r_list = r_sub.add_parser("list")
    r_list.add_argument("--all", action="store_true", help="include inactive rules")
    r_list.add_argument("--json", action="store_true")
    r_add = r_sub.add_parser("add")
    r_add.add_argument("id")
    r_add.add_argument("--pattern", required=True)
    r_add.add_argument("--category", choices=config.CATEGORIES, default="secret")
    r_add.add_argument("--severity", choices=config.SEVERITIES, default="high")
    r_add.add_argument("--label", default=None)
    r_add.add_argument("--description", default=None)
    r_rm = r_sub.add_parser("remove")
    r_rm.add_argument("id")

    p_allow = sub.add_parser("allow", help="manage false-positive allowlists")
    a_sub = p_allow.add_subparsers(dest="allow_cmd", required=True)
    a_list = a_sub.add_parser("list")
    a_list.add_argument("--repo", default=None)
    a_list.add_argument("--json", action="store_true")
    for act in ("add", "remove"):
        a_op = a_sub.add_parser(act)
        a_op.add_argument("--fingerprint", default=None)
        a_op.add_argument("--rule", default=None)
        a_op.add_argument("--path", default=None)
        a_op.add_argument("--pattern", default=None)
        a_op.add_argument("--repo", default=None)

    p_stats = sub.add_parser("stats", help="summarize logged PromptSuite Shield events")
    p_stats.add_argument("--days", type=int, default=7)
    p_stats.add_argument("--by", choices=store.EVENT_GROUP_FIELDS, default="rule")
    p_stats.add_argument("--json", action="store_true")

    p_tail = sub.add_parser("tail", help="show recent PromptSuite Shield events")
    p_tail.add_argument("-n", "--limit", type=int, default=20)
    p_tail.add_argument("--json", action="store_true")

    p_prune = sub.add_parser("prune", help="remove logged events older than N days")
    p_prune.add_argument("--older-than", dest="days", type=int, default=30, metavar="DAYS")
    p_prune.add_argument("--dry-run", action="store_true", help="show how many events would be removed; change nothing")

    p_hook = sub.add_parser("hook", help="internal hook entrypoint for Claude Code and Copilot CLI")
    p_hook.add_argument("hook_args", nargs="*")

    p_un = sub.add_parser("uninstall", help="remove PromptSuite Shield hooks (and optionally purge local data)")
    p_un.add_argument("--claude", action="store_true")
    p_un.add_argument("--copilot", action="store_true")
    p_un.add_argument("--purge", action="store_true")
    p_un.add_argument("--yes", action="store_true")
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.version:
        print(f"promptsuite-shield {__version__}")
        return 0
    if args.info:
        return _cmd_info(as_json=args.json)
    if not args.cmd:
        parser.print_help()
        return 0

    try:
        if args.cmd == "init":
            return _cmd_init(args)
        if args.cmd == "on":
            return _cmd_toggle(True)
        if args.cmd == "off":
            return _cmd_toggle(False)
        if args.cmd == "status":
            return _cmd_info(as_json=args.json)
        if args.cmd == "doctor":
            return _cmd_doctor(args)
        if args.cmd == "scan":
            return _cmd_scan(args)
        if args.cmd == "redact":
            return _cmd_redact(args)
        if args.cmd == "clip":
            return _cmd_clip(args)
        if args.cmd == "config":
            return _cmd_config(args)
        if args.cmd == "rules":
            return _cmd_rules(args)
        if args.cmd == "allow":
            return _cmd_allow(args)
        if args.cmd == "stats":
            return _cmd_stats(args)
        if args.cmd == "tail":
            return _cmd_tail(args)
        if args.cmd == "prune":
            return _cmd_prune(args)
        if args.cmd == "hook":
            return hook.run_hook(args.hook_args)
        if args.cmd == "uninstall":
            return _cmd_uninstall(args)
    except (install.ApplyError, clipboard.ClipboardError, FileNotFoundError, RuntimeError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
