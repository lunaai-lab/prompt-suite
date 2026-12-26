"""Command-line interface for PromptSuite Estimate."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import __version__, config, discover, forecast, hook, install, store
from .launcher import dead_interpreters, localize
from .safe_print import one_line
from .safe_print import safe_print as print

MIN_PYTHON = (3, 10)


def _emit(data: Any) -> None:
    print(json.dumps(data, indent=2, default=str))


def _with_db(fn: Any) -> Any:
    conn = store.connect()
    try:
        return fn(conn)
    finally:
        conn.close()


def _calibration(host: str, repo: str) -> dict[str, Any]:
    """Use stored calibration only when a database already exists."""
    if not config.db_path().exists():
        return dict(store.DEFAULT_CAL)
    return _with_db(lambda c: store.calibration_for(c, host, repo))


def _effective(args: argparse.Namespace) -> tuple[dict[str, Any], str]:
    repo = config.detect_repo(args.cwd)
    return config.effective_config(config.load_config(args.config), repo=repo), repo


def _print_report(rep: dict[str, Any]) -> None:
    inp, out, turn = rep["input"], rep["output"], rep["turn"]
    print(f"Host: {rep['host']}  Task: {rep['task']}  Effort: {rep['effort']}  (calibration: {rep['calibration']['scope']})")
    print(f"Input: {forecast.fmt(inp['cached'] + inp['fresh'])}  (cached {forecast.fmt(inp['cached'])} [{inp['cached_source']}], fresh {forecast.fmt(inp['fresh'])})")
    print(f"  prompt {inp['prompt']}, files {inp['files']}, diff {inp['diff']}")
    print(f"Output + tools (est.): {forecast.fmt(out['low'])} - {forecast.fmt(out['mid'])} - {forecast.fmt(out['high'])}")
    print(f"Projected turn: {forecast.fmt(turn['mid'])} tokens (range {forecast.fmt(turn['low'])}-{forecast.fmt(turn['high'])})")
    print(f"Context window: {forecast.fmt(rep['window'])}  projected fill: {rep['pct']['mid']}% (range {rep['pct']['low']}-{rep['pct']['high']}%)")


def _cmd_calculate(args: argparse.Namespace) -> int:
    cfg, repo = _effective(args)
    text = args.text or ""
    if text == "-":
        text = sys.stdin.read()
    root = discover.repo_root(args.cwd)
    files = list(args.file or [])
    for pattern in args.glob or []:
        files.extend(discover.glob_paths(root, pattern))
    extra = ""
    if args.diff:
        extra += discover.git_diff(root, staged=False)
    if args.staged:
        extra += discover.git_diff(root, staged=True)
    rep = forecast.build(
        text,
        host=args.host,
        root=root,
        cwd=Path(args.cwd or ".").resolve(),
        window=cfg["context_window"],
        cal=_calibration(args.host, repo),
        files=files,
        extra_text=extra,
        task=args.profile,
        effort=args.effort,
    )
    breaches = []
    if args.max_tokens is not None and rep["turn"]["mid"] > args.max_tokens:
        breaches.append(f"turn {rep['turn']['mid']} > --max-tokens {args.max_tokens}")
    if args.max_context_pct is not None and rep["pct"]["mid"] > args.max_context_pct:
        breaches.append(f"context {rep['pct']['mid']}% > --max-context-pct {args.max_context_pct}")
    if args.json:
        _emit({**rep, "breaches": breaches})
    else:
        _print_report(rep)
        for b in breaches:
            print(f"BREACH: {b}", file=sys.stderr)
    return 1 if breaches else 0


def _cmd_context(args: argparse.Namespace) -> int:
    cfg, _ = _effective(args)
    root = discover.repo_root(args.cwd)
    cwd = Path(args.cwd or ".").resolve()
    hosts = ["claude", "copilot"] if args.host == "both" else [args.host]
    result = {h: discover.host_context(h, root, cwd) for h in hosts}
    totals = {h: sum(i["tokens"] for i in items) for h, items in result.items()}
    worst = max(totals.values())
    over = args.max_tokens is not None and worst > args.max_tokens
    if args.json:
        _emit({"hosts": result, "totals": totals, "window": cfg["context_window"], "over": over})
    else:
        for h, items in result.items():
            print(f"{h}: {forecast.fmt(totals[h])} always-on tokens ({100 * totals[h] / cfg['context_window']:.1f}% of window)")
            for item in sorted(items, key=lambda i: -i["tokens"]):
                print(one_line(f"  {item['tokens']:>7}  {item['kind']:<12} {item['name']}"))
    if over:
        print(f"BREACH: always-on context {worst} > --max-tokens {args.max_tokens}", file=sys.stderr)
    return 1 if over else 0


def _cmd_accuracy(args: argparse.Namespace) -> int:
    rows = _with_db(lambda c: store.accuracy(c, args.days, args.by))
    if args.json:
        _emit(rows)
    elif not rows:
        print("No finished estimates in this window.")
    else:
        for r in rows:
            print(one_line(f"{r['group']:<20} n={r['n']:<4} mean|err|={r['mean_abs_err_pct']}% median={r['median_err_pct']}% output-in-range={r['output_in_range_pct']}%"))
    return 0


def _cmd_calibration(args: argparse.Namespace) -> int:
    if args.action == "reset":
        n = _with_db(store.reset_calibration)
        print(f"Calibration reset ({n} scope(s) removed).")
        return 0
    rows = _with_db(store.calibration_rows)
    if args.json:
        _emit(rows)
    elif not rows:
        print("No calibration yet (defaults in use: token factor 1.0).")
    else:
        for r in rows:
            print(one_line(f"{r['scope']:<24} n={r['n']:<4} token_factor={r['token_factor']:.3f} output p20/p50/p80={r['out_p20']:.2f}/{r['out_p50']:.2f}/{r['out_p80']:.2f}"))
    return 0


def _cmd_stats(args: argparse.Namespace) -> int:
    if args.days is not None and args.days < 1:
        print("error: --days must be >= 1", file=sys.stderr)
        return 2
    data = _with_db(lambda c: store.stats(c, args.days))
    if args.json:
        _emit(data)
    else:
        print(", ".join(f"{k}={v}" for k, v in data.items()))
    return 0


def _cmd_tail(args: argparse.Namespace) -> int:
    rows = _with_db(lambda c: store.tail(c, args.limit))
    if args.json:
        _emit(rows)
        return 0
    for r in rows:
        act = r["act_out"] if r["act_out"] is not None else "-"
        print(one_line(f"{r['ts']} {r['host']:<7} {r['repo']} {r['task']}/{r['effort']} pred_turn={r['pred_turn']} act_out={act} err={r['err_pct']} [{r['status']}]"))
    return 0


def _cmd_prune(args: argparse.Namespace) -> int:
    n = _with_db(lambda c: store.prune(c, args.older_than, dry_run=args.dry_run))
    verb = "Would prune" if args.dry_run else "Pruned"
    print(f"{verb} {n} estimate(s) older than {args.older_than} days.")
    return 0


def _hosts(args: argparse.Namespace) -> tuple[bool, bool]:
    both = not args.claude and not args.copilot
    return args.claude or both, args.copilot or both


def _cmd_init(args: argparse.Namespace) -> int:
    claude, copilot = _hosts(args)
    rc = 0
    try:
        if claude:
            path = install.claude_settings_path()
            missing = install.claude_missing_events(path)
            if args.apply:
                changed, added, backup = install.apply_claude(path, statusline=args.statusline)
                print(f"Claude Code: {'added ' + ', '.join(added) if changed else 'already installed'} ({path})")
                if backup:
                    print(f"  backup: {backup}")
            else:
                print(f"Claude Code: would add {', '.join(missing) or 'nothing'} to {path}")
        if copilot:
            path = install.copilot_hooks_path()
            missing = install.copilot_missing_events(path)
            if args.apply:
                changed, added, backup = install.apply_copilot(path)
                print(f"Copilot CLI: {'added ' + ', '.join(added) if changed else 'already installed'} ({path})")
            else:
                print(f"Copilot CLI: would add {', '.join(missing) or 'nothing'} to {path}")
    except install.ApplyError as e:
        print(f"error: {e}", file=sys.stderr)
        rc = 1
    if rc == 0 and args.apply:
        config.save_config(config.load_config())
        print(localize("Hooks installed but OFF. Enable with: python -m promptsuite_estimate on"))
    elif rc == 0:
        print("Dry run. Re-run with --apply to write.")
    return rc


def _cmd_toggle(enable: bool) -> int:
    cfg = config.load_config()
    cfg["enabled"] = enable
    config.save_config(cfg)
    print(f"PromptSuite Estimate is {'on' if enable else 'off'}.")
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    cfg = config.load_config()
    eff = config.effective_config(cfg, repo=config.detect_repo())
    info = {
        "version": __version__,
        "enabled": eff["enabled"],
        "preset": eff["preset"],
        "advisory": eff["advisory"],
        "context_window": eff["context_window"],
        "thresholds": eff["thresholds"],
        "data_dir": str(config.data_dir()),
    }
    if args.json:
        _emit(info)
    else:
        t = info["thresholds"]
        print(f"promptsuite-estimate {info['version']}: {'on' if info['enabled'] else 'off'} (preset={info['preset']}, advisory={info['advisory']})")
        print(f"Window {forecast.fmt(info['context_window'])}; warn at fill>={t['fill']}%, turn>={forecast.fmt(t['turn'])}, fresh>={forecast.fmt(t['fresh'])}")
    return 0


def _parse_value(key: str, raw: str) -> Any:
    if key == "preset":
        if raw not in config.PRESETS:
            raise ValueError(f"preset must be one of: {', '.join(config.PRESETS)}")
        return raw
    if key == "advisory":
        if raw not in config.ADVISORIES:
            raise ValueError(f"advisory must be one of: {', '.join(config.ADVISORIES)}")
        return raw
    if key == "enabled":
        return raw.lower() in {"on", "true", "1", "yes"}
    if raw == "default":
        return None
    if not raw.isdigit() or int(raw) <= 0:
        raise ValueError(f"{key} must be a positive integer or 'default'")
    return int(raw)


def _set_key(target: dict[str, Any], key: str, raw: str) -> None:
    target[key] = _parse_value(key, raw)


_CONFIG_KEYS = {
    "preset": "preset",
    "advisory": "advisory",
    "context-window": "context_window",
    "warn-pct": "warn_pct",
    "warn-turn": "warn_turn",
    "warn-input": "warn_input",
}


def _cmd_config(args: argparse.Namespace) -> int:
    cfg = config.load_config()
    if args.action == "show":
        _emit(cfg)
        return 0
    try:
        if args.action == "repo":
            key = _CONFIG_KEYS.get(args.key, args.key)
            entry = cfg["repos"].setdefault(args.name, {})
            _set_key(entry, key, args.value)
        else:
            _set_key(cfg, _CONFIG_KEYS[args.action], args.value)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    config.save_config(cfg)
    print("Config saved.")
    return 0


def _cmd_statusline() -> int:
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        sid = payload.get("session_id") if isinstance(payload, dict) else None
        if not config.db_path().exists():
            return 0
        sess = store.keyed_hash("session", sid) if isinstance(sid, str) else None
        row = _with_db(lambda c: store.latest(c, sess))
        if row is not None:
            window = config.load_config()["context_window"]
            print(f"est. turn ~{forecast.fmt(row['pred_turn'])} ({100 * row['pred_turn'] / window:.0f}%)")
    except Exception as exc:  # noqa: BLE001
        store.log_error("statusline", exc)
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    problems: list[str] = []
    notes: list[str] = []
    if sys.version_info < MIN_PYTHON:
        problems.append(f"Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]}+ required")
    dead = dead_interpreters(install.claude_settings_path(), install.copilot_hooks_path())
    if dead:
        problems.append(localize(f"hook interpreter not found: {', '.join(dead)}; run `python -m promptsuite_estimate init --apply`"))
    for label, fn, path in (
        ("Claude Code", install.claude_missing_events, install.claude_settings_path()),
        ("Copilot CLI", install.copilot_missing_events, install.copilot_hooks_path()),
    ):
        try:
            missing = fn(path)
            notes.append(f"{label}: " + ("hooks installed" if not missing else f"missing {', '.join(missing)}"))
        except install.ApplyError as e:
            problems.append(str(e))
    owner = install.statusline_owner() if not problems else None
    if owner:
        notes.append(f"statusLine owned by: {owner}")
    try:
        _with_db(store.stats)
    except Exception as exc:  # noqa: BLE001
        problems.append(f"database: {exc}")
    errors = store.read_recent_errors(3)
    if getattr(args, "json", False):
        _emit({"ok": not problems, "problems": problems, "notes": notes, "recent_errors": list(errors)})
        return 1 if problems else 0
    for line in notes:
        print(line)
    for line in problems:
        print(f"PROBLEM: {line}")
    for line in errors:
        print(f"recent error: {line}")
    print("OK" if not problems else "Problems found.")
    return 1 if problems else 0


def _cmd_info(as_json: bool) -> int:
    cfg = config.load_config()
    info = {
        "version": __version__,
        "data_dir": str(config.data_dir()),
        "enabled": cfg["enabled"],
        "claude_missing": _safe(install.claude_missing_events),
        "copilot_missing": _safe(install.copilot_missing_events),
    }
    if as_json:
        _emit(info)
        return 0
    print(f"promptsuite-estimate {__version__}")
    print(f"Data dir: {info['data_dir']}")
    print(f"Claude Code: {'installed' if info['claude_missing'] == [] else 'not fully installed'}")
    print(f"Copilot CLI: {'installed' if info['copilot_missing'] == [] else 'not fully installed'}")
    return 0


def _safe(fn: Any) -> list[str] | None:
    try:
        return fn()
    except install.ApplyError:
        return None


def _cmd_uninstall(args: argparse.Namespace) -> int:
    claude, copilot = _hosts(args)
    rc = 0
    for enabled, label, fn in (
        (claude, "Claude Code", install.uninstall_claude),
        (copilot, "Copilot CLI", install.uninstall_copilot),
    ):
        if not enabled:
            continue
        try:
            changed, removed, _ = fn()
            print(f"{label}: {'removed ' + ', '.join(removed) if changed else 'nothing to remove'}")
        except install.ApplyError as e:
            print(f"error: {e}", file=sys.stderr)
            rc = 1
    if args.purge:
        reason = config.unsafe_purge_reason(config.data_dir())
        if reason:
            print(f"promptsuite-estimate uninstall: {reason}", file=sys.stderr)
            return 1
        if args.yes or input("Delete all promptsuite-estimate data? Type DELETE: ").strip() == "DELETE":
            try:
                print("Data purged." if install.purge_data() else "No data directory.")
            except install.ApplyError as exc:
                print(f"promptsuite-estimate uninstall: {exc}", file=sys.stderr)
                return 1
        else:
            print("Purge aborted.")
    print(localize("Remove the package with: python -m pip uninstall promptsuite-estimate  (or: uv pip uninstall promptsuite-estimate)"))
    return rc


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="promptsuite-estimate", description="Pre-flight full-turn token estimator.")
    p.add_argument("-V", "--version", action="store_true", help="print version")
    p.add_argument("--info", action="store_true", help="print install and data info")
    p.add_argument("--json", action="store_true", help="JSON output for --info")
    sub = p.add_subparsers(dest="cmd")

    def common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--json", action="store_true")
        sp.add_argument("--config", help="explicit user-chosen config file (never auto-discovered)")
        sp.add_argument("--cwd", help="working directory (default: current)")

    calc = sub.add_parser("calculate", help="estimate a prompt on demand")
    calc.add_argument("text", nargs="?", help="prompt text, or '-' for stdin")
    calc.add_argument("--file", "-f", action="append", help="include a file (repeatable)")
    calc.add_argument("--glob", action="append", help="include files matching a glob (repeatable)")
    calc.add_argument("--staged", action="store_true", help="include the staged git diff")
    calc.add_argument("--diff", action="store_true", help="include the working-tree git diff")
    calc.add_argument("--profile", choices=forecast.TASKS, help="override the task class")
    calc.add_argument("--effort", choices=forecast.EFFORTS, default="medium")
    calc.add_argument("--host", choices=("claude", "copilot"), default="claude")
    calc.add_argument("--max-tokens", type=int, help="exit 1 when the projected turn exceeds N")
    calc.add_argument("--max-context-pct", type=float, help="exit 1 when projected fill exceeds N%%")
    common(calc)

    ctx = sub.add_parser("context", help="show always-on host context")
    ctx.add_argument("--host", choices=("claude", "copilot", "both"), default="both")
    ctx.add_argument("--max-tokens", type=int, help="exit 1 when always-on context exceeds N")
    common(ctx)

    acc = sub.add_parser("accuracy", help="compare predictions with actuals")
    acc.add_argument("--days", type=int, default=30)
    acc.add_argument("--by", choices=("task", "repo", "host"))
    acc.add_argument("--json", action="store_true")

    cal = sub.add_parser("calibration", help="show or reset learned calibration")
    cal.add_argument("action", choices=("show", "reset"))
    cal.add_argument("--json", action="store_true")

    st = sub.add_parser("stats", help="count stored estimates")
    st.add_argument("--days", type=int, default=None, metavar="N", help="only estimates from the last N days")
    st.add_argument("--json", action="store_true")
    tl = sub.add_parser("tail", help="show recent estimates")
    tl.add_argument("-n", "--limit", type=int, default=10)
    tl.add_argument("--json", action="store_true", help="print JSON instead of a table")
    pr = sub.add_parser("prune", help="delete estimates older than N days")
    pr.add_argument("--older-than", dest="older_than", type=int, default=90, metavar="DAYS")
    pr.add_argument("--dry-run", action="store_true", help="show how many would be deleted; change nothing")

    init = sub.add_parser("init", help="install hooks (dry-run by default)")
    init.add_argument("--apply", action="store_true")
    init.add_argument("--claude", action="store_true")
    init.add_argument("--copilot", action="store_true")
    init.add_argument("--statusline", action="store_true", help="also add statusLine if none is set")
    sub.add_parser("on", help="enable advisories")
    sub.add_parser("off", help="disable advisories")
    status = sub.add_parser("status", help="show state")
    status.add_argument("--json", action="store_true")

    cfg = sub.add_parser("config", help="view or change configuration")
    cs = cfg.add_subparsers(dest="action", required=True)
    cs.add_parser("show")
    for name in _CONFIG_KEYS:
        cs.add_parser(name).add_argument("value")
    repo = cs.add_parser("repo")
    repo.add_argument("name")
    repo.add_argument("key")
    repo.add_argument("value")

    sub.add_parser("statusline", help="print a one-line estimate for a Claude statusLine")
    doc = sub.add_parser("doctor", help="check health")
    doc.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="print JSON instead of text")
    un = sub.add_parser("uninstall", help="remove hooks (optionally purge data)")
    un.add_argument("--claude", action="store_true")
    un.add_argument("--copilot", action="store_true")
    un.add_argument("--purge", action="store_true")
    un.add_argument("--yes", action="store_true")

    hk = sub.add_parser("hook", help="internal hook entrypoint")
    hk.add_argument("rest", nargs="*")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == "hook":
        return hook.run_hook(args.rest)
    if args.version:
        print(f"promptsuite-estimate {__version__}")
        return 0
    if args.info:
        return _cmd_info(bool(args.json))
    handlers = {
        "calculate": lambda: _cmd_calculate(args),
        "context": lambda: _cmd_context(args),
        "accuracy": lambda: _cmd_accuracy(args),
        "calibration": lambda: _cmd_calibration(args),
        "stats": lambda: _cmd_stats(args),
        "tail": lambda: _cmd_tail(args),
        "prune": lambda: _cmd_prune(args),
        "init": lambda: _cmd_init(args),
        "on": lambda: _cmd_toggle(True),
        "off": lambda: _cmd_toggle(False),
        "status": lambda: _cmd_status(args),
        "config": lambda: _cmd_config(args),
        "statusline": _cmd_statusline,
        "doctor": lambda: _cmd_doctor(args),
        "uninstall": lambda: _cmd_uninstall(args),
    }
    handler = handlers.get(args.cmd)
    if handler is None:
        build_parser().print_help()
        return 0
    return handler()
