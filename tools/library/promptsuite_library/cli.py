"""CLI entrypoint for `promptsuite-library`."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Any

from . import __version__, clipboard, config, engine, store, sync
from .launcher import localize
from .model import serialize_template
from .safe_print import one_line
from .safe_print import safe_print as print


def _print_info(as_json: bool = False) -> int:
    cfg = config.load_config()
    all_tpls, errs = store.collect_templates(include_builtins=True)
    by_scope = {"project": 0, "user": 0, "builtin": 0}
    for t in all_tpls:
        by_scope[t.scope] = by_scope.get(t.scope, 0) + 1
    manifest = sync.load_manifest()
    synced = manifest.get("entries", {})
    proj = config.find_project_dir()
    info: dict[str, Any] = {
        "version": __version__,
        "data_dir": str(config.data_dir()),
        "user_templates_dir": str(config.user_templates_dir()),
        "project_templates_dir": str(proj) if proj else None,
        "prefix": cfg["prefix"],
        "include_builtins": cfg["include_builtins"],
        "templates": {"total": len(all_tpls), **by_scope},
        "parse_errors": len(errs),
        "synced_files": len(synced),
        "claude_user_skills": str(config.claude_skills_dir("user")),
        "copilot_user_prompts": str(config.copilot_prompts_dir("user")),
    }
    if as_json:
        print(json.dumps(info, indent=2))
        return 0
    print(f"promptsuite-library {__version__}")
    print(f"data dir:         {info['data_dir']}")
    print(f"user templates:   {info['user_templates_dir']} ({by_scope['user']})")
    print(f"project dir:      {info['project_templates_dir'] or '(none)'} ({by_scope['project']})")
    print(f"built-in pack:    {by_scope['builtin']} templates")
    print(f"sync prefix:      {cfg['prefix']!r}")
    print(f"synced files:     {len(synced)}")
    print(f"Claude skills:    {info['claude_user_skills']}")
    print(f"Copilot prompts:  {info['copilot_user_prompts']}")
    return 0


def _cmd_list(args: argparse.Namespace) -> int:
    templates, errs = store.collect_templates(
        scope=args.scope,
        include_builtins=not args.no_builtins,
    )
    filtered = store.filter_templates(templates, tag=args.tag, query=args.query)
    if args.json:
        payload = [
            {
                "id": t.id,
                "title": t.title,
                "description": t.description,
                "scope": t.scope,
                "tags": list(t.tags),
                "version": t.version,
                "vars": list(t.vars.keys()),
                "tokens": engine.estimate_tokens(t.body),
                "source": t.source,
            }
            for t in filtered
        ]
        print(json.dumps(payload, indent=2))
    elif not filtered:
        print("No matching templates.")
    else:
        print(f"{'ID':<18} {'Scope':<8} {'Tok':>4}  {'Tags':<22} Description")
        for t in filtered:
            tags_s = ",".join(t.tags)
            print(one_line(f"{t.id:<18} {t.scope:<8} {engine.estimate_tokens(t.body):>4}  {tags_s:<22} {t.description}"))
    for path, err in errs:
        print(f"warning: could not parse {path}: {err}", file=sys.stderr)
    return 0


def _cmd_show(args: argparse.Namespace) -> int:
    tpl = store.get_template(args.id, scope=args.scope)
    if tpl is None:
        print(f"promptsuite-library show: template not found: {args.id}", file=sys.stderr)
        return 1
    if args.raw:
        sys.stdout.write(serialize_template(tpl))
        return 0
    print(one_line(f"id:          {tpl.id} ({tpl.scope}, v{tpl.version}, ~{engine.estimate_tokens(tpl.body)} tokens)"))
    print(one_line(f"title:       {tpl.title}"))
    print(one_line(f"description: {tpl.description}"))
    print(one_line(f"tags:        {', '.join(tpl.tags) or '(none)'}"))
    print(f"source:      {tpl.source}")
    if tpl.vars:
        print("vars:")
        for vname, spec in tpl.vars.items():
            flags = []
            if spec.required:
                flags.append("required")
            if spec.default is not None:
                flags.append(f"default={spec.default!r}")
            if spec.description:
                flags.append(spec.description)
            suffix = f" ({', '.join(flags)})" if flags else ""
            print(one_line(f"  - {vname}{suffix}"))
    print("\n---\n" + tpl.body.rstrip())
    return 0


def _parse_kv_pairs(items: list[str], *, flag: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in items:
        if "=" not in item:
            raise ValueError(f"{flag} expects NAME=VALUE, got {item!r}")
        k, v = item.split("=", 1)
        key = k.strip()
        if not key:
            raise ValueError(f"{flag} variable name cannot be empty: {item!r}")
        out[key] = v
    return out


def _cmd_render(args: argparse.Namespace) -> int:
    tpl = store.get_template(args.id, scope=args.scope)
    if tpl is None:
        print(f"promptsuite-library render: template not found: {args.id}", file=sys.stderr)
        return 1
    try:
        values = _parse_kv_pairs(args.var or [], flag="--var")
        file_vars = _parse_kv_pairs(args.var_file or [], flag="--var-file")
    except ValueError as e:
        print(f"promptsuite-library render: {e}", file=sys.stderr)
        return 2

    for k, fpath in file_vars.items():
        try:
            values[k] = Path(fpath).read_text(encoding="utf-8")
        except OSError as e:
            print(f"promptsuite-library render: cannot read {fpath}: {e}", file=sys.stderr)
            return 1

    # Read stdin if explicitly mapped with --stdin-var or if stdin is piped and one required var is missing
    if args.stdin_var:
        values[args.stdin_var] = sys.stdin.read()
    elif not sys.stdin.isatty():
        missing_req = [v for v in engine.required_variables(tpl) if v not in values]
        if len(missing_req) == 1:
            piped = sys.stdin.read()
            if piped:
                values[missing_req[0]] = piped

    try:
        rendered = engine.render_template(tpl, values)
    except engine.RenderError as e:
        print(f"promptsuite-library render: {e}", file=sys.stderr)
        return 2

    if args.clip:
        try:
            clipboard.write_clipboard(rendered)
        except clipboard.ClipboardError as e:
            print(f"promptsuite-library render: {e}", file=sys.stderr)
            return 1
        print(f"Copied rendered '{tpl.id}' (~{engine.estimate_tokens(rendered)} tokens) to clipboard.", file=sys.stderr)
        return 0

    sys.stdout.write(rendered)
    return 0


def _cmd_new(args: argparse.Namespace) -> int:
    tags = [t.strip() for t in (args.tags or "").split(",") if t.strip()] or None
    try:
        path = store.create_template(
            args.id,
            scope=args.scope,
            title=args.title,
            description=args.description or "Describe when to use this prompt template",
            tags=tags,
            overwrite=args.force,
        )
    except (ValueError, FileExistsError) as e:
        print(f"promptsuite-library new: {e}", file=sys.stderr)
        return 1
    print(f"Created template: {path}")
    return 0


def _cmd_fork(args: argparse.Namespace) -> int:
    try:
        path = store.fork_template(
            args.id,
            new_id=args.new_id,
            scope=args.scope,
            overwrite=args.force,
        )
    except (KeyError, ValueError, FileExistsError) as e:
        print(f"promptsuite-library fork: {e}", file=sys.stderr)
        return 1
    print(f"Forked template to: {path}")
    return 0


def _cmd_delete(args: argparse.Namespace) -> int:
    try:
        path = store.delete_template(args.id, scope=args.scope)
    except (ValueError, FileNotFoundError) as e:
        print(f"promptsuite-library delete: {e}", file=sys.stderr)
        return 1
    print(f"Deleted template: {path}")
    return 0


def _cmd_lint(args: argparse.Namespace) -> int:
    cfg = config.load_config()
    max_tokens = args.max_tokens if args.max_tokens is not None else cfg.get("default_max_tokens")
    templates, parse_errors = store.collect_templates(
        scope=args.scope,
        include_builtins=not args.no_builtins,
    )
    issues: list[engine.LintIssue] = []
    for path, msg in parse_errors:
        issues.append(engine.LintIssue(Path(path).stem, path, "error", "parse", msg))
    for tpl in templates:
        issues.extend(engine.lint_template(tpl, max_tokens=max_tokens))

    if args.json:
        print(
            json.dumps(
                [
                    {
                        "id": i.template_id,
                        "source": i.source,
                        "severity": i.severity,
                        "code": i.code,
                        "message": i.message,
                    }
                    for i in issues
                ],
                indent=2,
            )
        )
    elif not issues:
        print(f"Lint OK: {len(templates)} template(s) checked, 0 issues.")
    else:
        for i in issues:
            print(one_line(f"{i.severity.upper()} [{i.code}] {i.template_id} ({i.source}): {i.message}"))

    has_errors = any(i.severity == "error" for i in issues)
    has_warnings = any(i.severity == "warning" for i in issues)
    if has_errors or (args.strict and has_warnings):
        return 1
    return 0


def _cmd_export(args: argparse.Namespace) -> int:
    ids = store.export_bundle(
        Path(args.dest),
        scope=args.scope,
        tag=args.tag,
        include_builtins=args.include_builtins,
    )
    print(f"Exported {len(ids)} template(s) to {args.dest}")
    return 0


def _cmd_import(args: argparse.Namespace) -> int:
    try:
        res = store.import_bundle(Path(args.src), scope=args.scope, overwrite=args.force)
    except (FileNotFoundError, ValueError) as e:
        print(f"promptsuite-library import: {e}", file=sys.stderr)
        return 1
    print(
        f"Imported {len(res['imported'])} template(s) into {res['target_dir']} "
        f"(skipped {len(res['skipped'])}, errors {len(res['errors'])})"
    )
    for err in res["errors"]:
        print(f"  error: {err}", file=sys.stderr)
    return 1 if res["errors"] else 0


def _cmd_sync(args: argparse.Namespace) -> int:
    if args.target == "user" and args.scope == "project":
        print(
            "promptsuite-library sync: refusing to sync project-scope templates into user-global directories; "
            "use --target project",
            file=sys.stderr,
        )
        return 1
    cfg = config.load_config()
    include_builtins = False if args.no_builtins else bool(cfg["include_builtins"])
    templates, parse_errors = store.collect_templates(
        scope=args.scope,
        include_builtins=include_builtins,
        include_project=(args.target != "user"),
    )
    selected = store.filter_templates(templates, tag=args.tag)
    do_claude = args.claude or not args.copilot
    do_copilot = args.copilot or not args.claude

    try:
        res = sync.sync_templates(
            selected,
            claude=do_claude,
            copilot=do_copilot,
            target=args.target,
            prefix=args.prefix,
            apply=args.apply,
            prune=args.prune,
            force=args.force,
        )
    except ValueError as e:
        print(f"promptsuite-library sync: {e}", file=sys.stderr)
        return 1
    mode = "Applied" if args.apply else "Dry run (pass --apply to write)"
    print(
        f"{mode}: target={res['target']} prefix={res['prefix']!r} "
        f"write={len(res['written'])} unchanged={len(res['unchanged'])} "
        f"pruned={len(res['pruned'])} skipped_unmanaged={len(res['skipped_unmanaged'])}"
    )
    for p in res["written"]:
        print(f"  + {p}")
    for p in res["pruned"]:
        print(f"  - {p}")
    for p in res["skipped_unmanaged"]:
        print(f"  ! skipped unmanaged file (use --force to overwrite): {p}", file=sys.stderr)
    for path, err in parse_errors:
        print(f"  ! parse error {path}: {err}", file=sys.stderr)
    return 0


def _cmd_unsync(args: argparse.Namespace) -> int:
    do_claude = args.claude or not args.copilot
    do_copilot = args.copilot or not args.claude
    res = sync.unsync_templates(claude=do_claude, copilot=do_copilot, target=args.target)
    print(f"Removed {len(res['removed'])} managed file(s) (skipped {len(res['skipped'])} unmanaged).")
    return 0


def _cmd_config(args: argparse.Namespace) -> int:
    cfg = config.load_config()
    sub = args.config_cmd
    if sub in (None, "show"):
        print(json.dumps(cfg, indent=2))
        return 0
    if sub == "prefix":
        try:
            cfg["prefix"] = config.validate_prefix(args.value)
        except ValueError as e:
            print(f"promptsuite-library config: {e}", file=sys.stderr)
            return 1
        config.save_config(cfg)
        print(f"Sync prefix: {cfg['prefix']!r}")
        return 0
    if sub == "builtins":
        cfg["include_builtins"] = args.state == "on"
        config.save_config(cfg)
        print(f"Include built-ins on sync: {args.state}")
        return 0
    return 0


def _cmd_doctor(as_json: bool = False) -> int:
    cfg = config.load_config()
    templates, parse_errors = store.collect_templates(include_builtins=True)
    issues = [i for t in templates for i in engine.lint_template(t)]
    err_count = len(parse_errors) + sum(1 for i in issues if i.severity == "error")
    manifest = sync.load_manifest()
    entries = manifest.get("entries", {})
    missing_synced = [p for p in entries if not Path(p).exists()]
    ok = err_count == 0
    if as_json:
        report = {
            "ok": ok,
            "version": __version__,
            "data_dir": str(config.data_dir()),
            "templates": len(templates),
            "errors": err_count,
            "sync_prefix": cfg["prefix"],
            "synced_entries": len(entries),
            "synced_missing": len(missing_synced),
        }
        print(json.dumps(report, indent=2))
        return 0 if ok else 1
    print(f"promptsuite-library {__version__}")
    print(f"  data dir:         {config.data_dir()}")
    print(f"  templates found:  {len(templates)} (parse/lint errors: {err_count})")
    print(f"  sync prefix:      {cfg['prefix']!r}")
    print(f"  synced entries:   {len(entries)} (missing on disk: {len(missing_synced)})")
    return 0 if ok else 1


def _cmd_uninstall(args: argparse.Namespace) -> int:
    do_claude = args.claude or not args.copilot
    do_copilot = args.copilot or not args.claude
    res = sync.unsync_templates(claude=do_claude, copilot=do_copilot, target=None)
    print(f"Removed {len(res['removed'])} synced file(s).")
    if args.purge:
        ddir = config.data_dir()
        reason = config.unsafe_purge_reason(ddir)
        if reason:
            print(f"promptsuite-library uninstall: {reason}", file=sys.stderr)
            return 1
        if not args.yes:
            reply = input(f"Permanently delete {ddir}? Type DELETE to confirm: ")
            if reply.strip() != "DELETE":
                print("Purge aborted; user templates kept.")
                return 0
        if ddir.exists():
            shutil.rmtree(ddir)
            print(f"Removed data folder: {ddir}")
        else:
            print(f"Data folder already absent: {ddir}")
    print(localize("Next: remove the package with `python -m pip uninstall promptsuite-library` (or `uv pip uninstall promptsuite-library`)."))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="promptsuite-library",
        description="Plain-file Markdown prompt template library with rendering and Claude Code / Copilot sync.",
    )
    parser.add_argument("-V", "--version", action="store_true", help="print version")
    parser.add_argument("--info", action="store_true", help="print library locations, counts, and sync info")
    parser.add_argument("--json", action="store_true", help="JSON output for --info")

    sub = parser.add_subparsers(dest="cmd")

    p_list = sub.add_parser("list", help="list resolved templates (project > user > builtin)")
    p_list.add_argument("--scope", choices=store.SCOPES, default=None)
    p_list.add_argument("--tag", default=None)
    p_list.add_argument("--query", default=None)
    p_list.add_argument("--no-builtins", action="store_true")
    p_list.add_argument("--json", action="store_true")

    p_search = sub.add_parser("search", help="search templates by keyword")
    p_search.add_argument("query")
    p_search.add_argument("--scope", choices=store.SCOPES, default=None)
    p_search.add_argument("--tag", default=None)
    p_search.add_argument("--no-builtins", action="store_true")
    p_search.add_argument("--json", action="store_true")

    p_show = sub.add_parser("show", help="inspect a template's metadata, variables, and body")
    p_show.add_argument("id")
    p_show.add_argument("--scope", choices=store.SCOPES, default=None)
    p_show.add_argument("--raw", action="store_true", help="print raw Markdown with frontmatter")

    p_render = sub.add_parser("render", help="render a template with variables")
    p_render.add_argument("id")
    p_render.add_argument("--scope", choices=store.SCOPES, default=None)
    p_render.add_argument("--var", action="append", default=[], help="variable value as NAME=VALUE")
    p_render.add_argument("--var-file", action="append", default=[], help="read variable from file as NAME=PATH")
    p_render.add_argument("--stdin-var", default=None, help="bind stdin to variable NAME")
    p_render.add_argument("--clip", action="store_true", help="copy rendered prompt to clipboard")

    p_new = sub.add_parser("new", help="scaffold a new Markdown template")
    p_new.add_argument("id")
    p_new.add_argument("--scope", choices=("user", "project"), default="user")
    p_new.add_argument("--title", default=None)
    p_new.add_argument("--description", default=None)
    p_new.add_argument("--tags", default=None, help="comma-separated tags")
    p_new.add_argument("--force", action="store_true")

    p_fork = sub.add_parser("fork", help="copy an existing template into user or project scope")
    p_fork.add_argument("id")
    p_fork.add_argument("--as", dest="new_id", default=None, help="optional new template ID")
    p_fork.add_argument("--scope", choices=("user", "project"), default="user")
    p_fork.add_argument("--force", action="store_true")

    p_del = sub.add_parser("delete", help="delete a user or project template")
    p_del.add_argument("id")
    p_del.add_argument("--scope", choices=("user", "project"), default="user")

    p_lint = sub.add_parser("lint", help="validate template syntax, frontmatter, and token budgets")
    p_lint.add_argument("--scope", choices=store.SCOPES, default=None)
    p_lint.add_argument("--no-builtins", action="store_true")
    p_lint.add_argument("--max-tokens", type=int, default=None)
    p_lint.add_argument("--strict", action="store_true", help="exit 1 on warnings too")
    p_lint.add_argument("--json", action="store_true")

    p_exp = sub.add_parser("export", help="export templates offline to a .tar.gz archive or folder")
    p_exp.add_argument("dest")
    p_exp.add_argument("--scope", choices=store.SCOPES, default=None)
    p_exp.add_argument("--tag", default=None)
    p_exp.add_argument("--include-builtins", action="store_true")

    p_imp = sub.add_parser("import", help="import templates offline from a .tar.gz archive or folder")
    p_imp.add_argument("src")
    p_imp.add_argument("--scope", choices=("user", "project"), default="user")
    p_imp.add_argument("--force", action="store_true")

    p_sync = sub.add_parser("sync", help="sync templates to Claude Code skills and Copilot prompts")
    p_sync.add_argument("--apply", action="store_true", help="write synced files (dry run without --apply)")
    p_sync.add_argument("--prune", action="store_true", help="remove stale managed files no longer in selection")
    p_sync.add_argument("--claude", action="store_true", help="only Claude Code skills")
    p_sync.add_argument("--copilot", action="store_true", help="only GitHub Copilot prompts")
    p_sync.add_argument("--target", choices=("user", "project"), default="user")
    p_sync.add_argument("--scope", choices=store.SCOPES, default=None)
    p_sync.add_argument("--tag", default=None)
    p_sync.add_argument("--prefix", default=None, help="override filename/skill prefix (e.g. '' for none)")
    p_sync.add_argument("--no-builtins", action="store_true")
    p_sync.add_argument("--force", action="store_true", help="overwrite unmanaged files at target paths")

    p_unsync = sub.add_parser("unsync", help="remove managed files created by python -m promptsuite_library sync")
    p_unsync.add_argument("--claude", action="store_true")
    p_unsync.add_argument("--copilot", action="store_true")
    p_unsync.add_argument("--target", choices=("user", "project"), default=None)

    p_cfg = sub.add_parser("config", help="inspect or update promptsuite-library settings")
    cfg_sub = p_cfg.add_subparsers(dest="config_cmd")
    cfg_sub.add_parser("show")
    p_cp = cfg_sub.add_parser("prefix")
    p_cp.add_argument("value")
    p_cb = cfg_sub.add_parser("builtins")
    p_cb.add_argument("state", choices=("on", "off"))

    p_status = sub.add_parser("status", help="show library locations, counts, and sync info")
    p_status.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="JSON output")
    p_doctor = sub.add_parser("doctor", help="check library health, lint status, and synced files")
    p_doctor.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="JSON output")

    p_un = sub.add_parser("uninstall", help="remove all synced host files (and optionally purge user data)")
    p_un.add_argument("--claude", action="store_true")
    p_un.add_argument("--copilot", action="store_true")
    p_un.add_argument("--purge", action="store_true")
    p_un.add_argument("--yes", action="store_true")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.version:
        print(f"promptsuite-library {__version__}")
        return 0
    if args.info:
        return _print_info(as_json=bool(args.json))
    if args.cmd in ("list", "search"):
        return _cmd_list(args)
    if args.cmd == "show":
        return _cmd_show(args)
    if args.cmd == "render":
        return _cmd_render(args)
    if args.cmd == "new":
        return _cmd_new(args)
    if args.cmd == "fork":
        return _cmd_fork(args)
    if args.cmd == "delete":
        return _cmd_delete(args)
    if args.cmd == "lint":
        return _cmd_lint(args)
    if args.cmd == "export":
        return _cmd_export(args)
    if args.cmd == "import":
        return _cmd_import(args)
    if args.cmd == "sync":
        return _cmd_sync(args)
    if args.cmd == "unsync":
        return _cmd_unsync(args)
    if args.cmd == "config":
        return _cmd_config(args)
    if args.cmd == "status":
        return _print_info(as_json=bool(args.json))
    if args.cmd == "doctor":
        return _cmd_doctor(as_json=bool(args.json))
    if args.cmd == "uninstall":
        return _cmd_uninstall(args)
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
