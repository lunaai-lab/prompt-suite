"""CLI entrypoint and human-readable formatters for `promptsuite`."""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

from . import __version__, ops, paths, registry, runner, sources
from .control import data as control_data
from .control import page as control_page
from .control import server as control_server
from .control import tui as control_tui
from .safe_print import safe_print as print


def utf8_stdio() -> None:
    """Configure UTF-8 stdio on Windows pipes."""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure and (getattr(stream, "encoding", "") or "").lower().replace("-", "") != "utf8":
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):  # pragma: no cover - stream already in use
                pass


def _print_info(*, as_json: bool = False) -> int:
    _, data = ops.run_status(list(registry.ALL_TOOLS))
    local = paths.detect_local_source()
    info = {
        "version": __version__,
        "python": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        "suite_home": data["suite_home"],
        "local_source": {"kind": local[0], "path": str(local[1])} if local else None,
        "tools": {
            mod: {
                "installed": mdata["installed"],
                "version": mdata["version"],
            }
            for mod, mdata in data["tools"].items()
        },
    }
    if as_json:
        print(json.dumps(info, indent=2))
        return 0
    print(f"promptsuite {__version__} (python {info['python']})")
    print(f"suite home:   {info['suite_home']}")
    print(f"local source: {info['local_source']['kind']} ({info['local_source']['path']})" if local else "local source: (none)")
    for mod, mdata in data["tools"].items():
        ver = mdata["version"] or "-"
        state = "installed" if mdata["installed"] else "not installed"
        print(f"  {mod:<10} {state:<14} {ver}")
    return 0


def _print_status(data: dict[str, Any]) -> None:
    print(f"PromptSuite {data['suite_version']}  (home: {data['suite_home']})")
    print(f"{'Tool':<11} {'Installed':<10} {'Version':<10} {'Details'}")
    print("-" * 74)
    for mod, info in data["tools"].items():
        inst = "yes" if info["installed"] else "no"
        ver = info["version"] or "-"
        if mod == "telemetry":
            detail = (
                f"recording={'on' if info['enabled'] else 'off'}, "
                f"claude={info['hooks']['claude_code']['status']}, "
                f"copilot={info['hooks']['copilot_cli']['status']}"
            )
        elif mod == "compact":
            detail = (
                f"compaction={'on' if info['enabled'] else 'off'} ({info['preset']}), "
                f"guard={'on' if info['guard_enabled'] else 'off'}, "
                f"claude={info['hooks']['claude_code']['status']}"
            )
        elif mod == "shield":
            detail = (
                f"shield={'on' if info['enabled'] else 'off'} ({info['preset']}, {info['tool_action']}), "
                f"claude={info['hooks']['claude_code']['status']}, "
                f"events={info['events_count']}"
            )
        elif mod == "estimate":
            detail = (
                f"estimate={'on' if info['enabled'] else 'off'} ({info['preset']}, {info['advisory']}), "
                f"claude={info['hooks']['claude_code']['status']}, "
                f"estimates={info['estimates_count']}"
            )
        elif mod == "flightlog":
            detail = (
                f"recording={'on' if info['enabled'] else 'off'} ({info['preset']}, "
                f"fail_closed={'on' if info['fail_closed'] else 'off'}), "
                f"claude={info['hooks']['claude_code']['status']}, "
                f"events={info['events_count']}"
            )
        else:
            detail = (
                f"user={info['user_templates']}, project={info['project_templates']}, "
                f"synced={info['synced_total']} (missing={info['missing_synced']})"
            )
        print(f"{mod:<11} {inst:<10} {ver:<10} {detail}")


def _print_doctor(data: dict[str, Any]) -> None:
    env = data["environment"]
    print(
        f"PromptSuite Doctor {data['suite_version']} "
        f"(python={env['python']['version']}, uv={'yes' if env['uv'] else 'no'}, "
        f"claude={'yes' if env['claude'] else 'no'}, copilot={'yes' if env['copilot'] else 'no'})"
    )
    for mod, info in data["tools"].items():
        badge = "OK" if info["ok"] else "FAIL"
        ver = info["version"] or "-"
        print(f"  [{badge}] {mod} (installed={info['installed']}, version={ver})")
        for issue in info["issues"]:
            print(f"      ! {issue}")
    vs = data.get("vscode")
    if vs:
        print(f"  VS Code: settings={vs['settings']} ({vs['settings_path']})")
        for key, value in vs["keys"].items():
            print(f"      {key}: {'not set' if value is None else json.dumps(value)}")
        print(f"      Copilot hook files: {len(vs['copilot_hook_files'])}")
        print(f"      Claude Code hooks shared with the extension: {'yes' if vs['claude_hooks_shared'] else 'no'}")
        for hint in vs["hints"]:
            print(f"      hint: {hint}")
    for warn in data["warnings"]:
        print(f"  warning: {warn}")


def _print_install_or_upgrade(data: dict[str, Any], verb: str) -> None:
    if "error" in data:
        print(f"promptsuite {verb}: {data['error']}", file=sys.stderr)
        return
    src = data["source"]
    print(
        f"promptsuite {verb}: source={src['kind']} ({src['root']})"
        + (f", installer={data['installer']}" if data["installer"] else "")
        + (" [dry-run]" if data["dry_run"] else "")
    )
    for mod, info in data["tools"].items():
        print(f"  {mod:<10} {info['status']}")
        if info.get("error"):
            print(f"    error: {info['error']}", file=sys.stderr)
        if info.get("returncode") not in (None, 0) and info.get("stderr"):
            print(f"    {info['stderr']}", file=sys.stderr)
    for mod, ref in data.get("refreshed", {}).items():
        print(f"  refreshed {mod} (exit {ref['returncode']})")
    for step in data.get("next_steps", []):
        print(f"Next: {step}")


def _print_init(data: dict[str, Any]) -> None:
    mode = "Applied" if data["apply"] else "Dry run (pass --apply to write)"
    print(f"promptsuite init ({mode}):")
    for mod, info in data["tools"].items():
        print(f"  {mod:<10} {info['status']}")
        if info.get("stdout"):
            for line in info["stdout"].splitlines():
                print(f"    {line}")
        if info.get("stderr"):
            for line in info["stderr"].splitlines():
                print(f"    {line}", file=sys.stderr)
        if info.get("error"):
            print(f"    {info['error']}", file=sys.stderr)
    for step in data["next_steps"]:
        print(f"Next: {step}")


def _print_toggle(data: dict[str, Any]) -> None:
    print(f"promptsuite {data['state']}:")
    for mod, info in data["tools"].items():
        print(f"  {mod:<10} {info['status']}")
        if info.get("guard"):
            g_ok = info["guard"]["returncode"] == 0
            print(f"    guard: {data['state'] if g_ok else 'error'}")
        if info.get("note"):
            print(f"    {info['note']}")
        if info.get("error"):
            print(f"    {info['error']}", file=sys.stderr)


def _print_uninstall(data: dict[str, Any]) -> None:
    if data["purge_aborted"]:
        print("Purge not confirmed (type DELETE or pass --yes); local data kept.")
    for mod, info in data["tools"].items():
        if not info["installed"]:
            print(f"  {mod:<10} not installed (skipped)")
            continue
        hook_rc = info["hooks"]["returncode"] if info["hooks"] else "-"
        pkg_rc = info["package"]["returncode"] if info["package"] else "kept"
        print(f"  {mod:<10} hooks={hook_rc}, package={pkg_rc}")
    legacy = data.get("legacy_router")
    if legacy and legacy.get("found"):
        print(f"  router     removed tool: stage_removed={legacy['removed_stage']}")
        for line in legacy["instructions"]:
            print(f"    {line}")
    print(f"Last step: {data['final_step']}")


def _add_tool_filters(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--only",
        action="append",
        metavar="MODS",
        help="comma-separated or repeated subset of tools (telemetry, compact, library, shield, estimate, flightlog)",
    )
    parser.add_argument(
        "--skip",
        action="append",
        metavar="MODS",
        help="comma-separated or repeated tools to exclude",
    )
    parser.add_argument("--json", action="store_true", help="output JSON")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="promptsuite",
        description="Unified installer, lifecycle manager, and health checker for PromptSuite.",
    )
    parser.add_argument("--version", "-V", action="store_true", help="print version and exit")
    parser.add_argument("--info", action="store_true", help="print suite paths and tool summary")
    parser.add_argument("--json", action="store_true", help="JSON output for --info")

    sub = parser.add_subparsers(dest="cmd")

    for name, help_text in (
        ("install", "install Python tools"),
        ("upgrade", "force-upgrade tools from bundle, repo, or GitHub release"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--from", dest="from_arg", metavar="PATH_OR_URL", help="bundle dir, archive, HTTPS URL, or repo")
        p.add_argument(
            "--github",
            nargs="?",
            const="__LATEST__",
            default=None,
            metavar="VERSION",
            help="download and verify release bundle from GitHub Releases (latest or specified version)",
        )
        p.add_argument("--repo", default=None, help=f"GitHub owner/repo (default: {sources.DEFAULT_REPO})")
        p.add_argument("--sha256", default=None, help="expected SHA-256 hex digest when installing from an HTTPS URL")
        p.add_argument("--installer", choices=("auto", "uv", "pip"), default="auto")
        p.add_argument("--dry-run", action="store_true", help="preview without installing or staging")
        if name == "install":
            p.add_argument("--force", action="store_true", help="force reinstall existing packages")
        else:
            p.add_argument("--apply", action="store_true", help="also refresh hooks and library sync after upgrade")
        _add_tool_filters(p)

    p_run = sub.add_parser(
        "run",
        help="run a tool's command as `python -m promptsuite_<tool>` (what /promptsuite calls)",
        description="Run one tool command, e.g. `run shield on` or `run compact status`. `run list` shows the tools.",
    )
    p_run.add_argument("tool", nargs="?", help="shield, compact, estimate, flightlog, telemetry, library, suite, or list")
    p_run.add_argument("tool_args", nargs=argparse.REMAINDER, help="the tool's own arguments")

    p_init = sub.add_parser("init", help="initialize hooks and template sync across tools (dry-run by default)")
    p_init.add_argument("--apply", action="store_true", help="write hook configs and synced template files")
    p_init.add_argument("--claude", action="store_true", help="only Claude Code targets")
    p_init.add_argument("--copilot", action="store_true", help="only GitHub Copilot targets")
    p_init.add_argument("--target", choices=("user", "project"), default="user", help="library sync target scope")
    p_init.add_argument("--prune", action="store_true", help="prune stale managed library sync files")
    _add_tool_filters(p_init)

    p_status = sub.add_parser("status", help="show installed state, hooks, and config across all tools")
    _add_tool_filters(p_status)

    p_doc = sub.add_parser("doctor", help="run health and version checks across all tools")
    p_doc.add_argument("--strict", action="store_true", help="fail if any selected tool is missing")
    _add_tool_filters(p_doc)

    for name, help_text in (
        ("on", "turn on telemetry recording, compact, shield, estimate and flightlog hooks (library is manual)"),
        ("off", "turn off telemetry recording, compact, shield, estimate and flightlog hooks (library is manual)"),
    ):
        p_t = sub.add_parser(name, help=help_text)
        p_t.add_argument("--guard", action="store_true", help="also toggle compact oversized-paste guardrail")
        if name == "on":
            p_t.add_argument("--max-tokens", type=int, default=None, help="set guardrail max tokens when enabling")
        _add_tool_filters(p_t)

    p_un = sub.add_parser("uninstall", help="remove hooks/sync/legacy router stage, then uninstall packages")
    p_un.add_argument("--claude", action="store_true", help="only remove Claude Code hooks/files")
    p_un.add_argument("--copilot", action="store_true", help="only remove Copilot hooks/files")
    p_un.add_argument("--purge", action="store_true", help="also delete local tool and suite data")
    p_un.add_argument("--yes", action="store_true", help="skip DELETE confirmation when used with --purge")
    p_un.add_argument("--keep-packages", action="store_true", help="remove hooks/sync only, keep Python packages")
    p_un.add_argument("--installer", choices=("auto", "uv", "pip"), default="auto")
    _add_tool_filters(p_un)

    p_ctl = sub.add_parser(
        "control",
        help="Mission Control: web UI (default) or terminal UI to watch, configure and manage all tools",
    )
    p_ctl.add_argument("--days", type=int, default=7, help="lookback window in local days (1-365, default 7)")
    p_ctl.add_argument("--open", action="store_true", help="open the web UI in the default browser")
    p_ctl.add_argument("--tui", action="store_true", help="use the terminal UI instead of the web UI")
    p_ctl.add_argument("--port", type=int, default=0, help="web UI port (default: 0 for ephemeral)")
    mode = p_ctl.add_mutually_exclusive_group()
    mode.add_argument("--read-only", action="store_true", help="web UI cannot run any action (no unlock code issued)")
    mode.add_argument(
        "--writable",
        action="store_true",
        help="web UI still needs the one-time unlock code; this flag only changes the startup banner for this run",
    )
    p_ctl.add_argument("--json", action="store_true", help="print collected status JSON and exit")
    p_ctl.add_argument("--snapshot", metavar="PATH", default=None, help="write a static read-only HTML snapshot and exit")

    return parser


def _run_control(args: argparse.Namespace) -> int:
    if args.days < 1 or args.days > 365:
        print("promptsuite control: --days must be between 1 and 365", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(control_data.collect_dashboard_payload(days=args.days), indent=2))
        return 0
    if args.snapshot:
        print(str(control_page.write_snapshot(args.snapshot, days=args.days)))
        return 0
    if args.tui:
        return control_tui.run_tui(days=args.days)
    mode = "read-only" if args.read_only else "writable" if args.writable else "locked"
    try:
        return control_server.serve_control(port=args.port, days=args.days, open_browser=args.open, mode=mode)
    except (ValueError, OSError) as exc:
        print(f"promptsuite control: {exc}", file=sys.stderr)
        return 1


def main(argv: list[str] | None = None) -> int:
    if os.name == "nt":  # pragma: no cover - exercised on Windows runner
        utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.version:
        print(f"promptsuite {__version__}")
        return 0
    if args.info:
        return _print_info(as_json=bool(args.json))
    if not args.cmd:
        parser.print_help()
        return 0

    if args.cmd == "control":
        return _run_control(args)

    if args.cmd == "run":
        return runner.run_tool(args.tool, list(args.tool_args))

    try:
        tools = registry.resolve_tools(args.only, args.skip)
    except ValueError as exc:
        print(f"promptsuite: {exc}", file=sys.stderr)
        return 2

    as_json = bool(getattr(args, "json", False))

    if args.cmd == "install":
        gh_flag = args.github is not None
        gh_ver = None if args.github in (None, "__LATEST__") else args.github
        rc, data = ops.run_install(
            tools,
            from_arg=args.from_arg,
            github=gh_flag,
            github_version=gh_ver,
            installer=args.installer,
            force=args.force,
            dry_run=args.dry_run,
            repo=args.repo,
            sha256=args.sha256,
        )
        print(json.dumps(data, indent=2)) if as_json else _print_install_or_upgrade(data, "install")
        return rc

    if args.cmd == "upgrade":
        gh_flag = args.github is not None
        gh_ver = None if args.github in (None, "__LATEST__") else args.github
        rc, data = ops.run_upgrade(
            tools,
            from_arg=args.from_arg,
            github=gh_flag,
            github_version=gh_ver,
            installer=args.installer,
            apply=args.apply,
            dry_run=args.dry_run,
            repo=args.repo,
            sha256=args.sha256,
        )
        print(json.dumps(data, indent=2)) if as_json else _print_install_or_upgrade(data, "upgrade")
        return rc

    if args.cmd == "init":
        rc, data = ops.run_init(
            tools,
            apply=args.apply,
            claude=args.claude,
            copilot=args.copilot,
            target=args.target,
            prune=args.prune,
        )
        print(json.dumps(data, indent=2)) if as_json else _print_init(data)
        return rc

    if args.cmd == "status":
        rc, data = ops.run_status(tools)
        print(json.dumps(data, indent=2)) if as_json else _print_status(data)
        return rc

    if args.cmd == "doctor":
        rc, data = ops.run_doctor(tools, strict=args.strict)
        print(json.dumps(data, indent=2)) if as_json else _print_doctor(data)
        return rc

    if args.cmd in ("on", "off"):
        enable = args.cmd == "on"
        max_tok = getattr(args, "max_tokens", None)
        if max_tok is not None and max_tok <= 0:
            print("promptsuite on: --max-tokens must be positive", file=sys.stderr)
            return 2
        rc, data = ops.run_toggle(
            tools,
            enable=enable,
            guard=args.guard,
            guard_max_tokens=max_tok,
        )
        print(json.dumps(data, indent=2)) if as_json else _print_toggle(data)
        return rc

    if args.cmd == "uninstall":
        rc, data = ops.run_uninstall(
            tools,
            claude=args.claude,
            copilot=args.copilot,
            purge=args.purge,
            yes=args.yes,
            keep_packages=args.keep_packages,
            installer=args.installer,
        )
        print(json.dumps(data, indent=2)) if as_json else _print_uninstall(data)
        return rc

    return 0  # pragma: no cover - subparsers cover every command
