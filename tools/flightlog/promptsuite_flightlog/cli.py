"""Command-line interface for PromptSuite Flightlog."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import __version__, anchor, bundle, config, hook, install, ledger, report
from .launcher import dead_interpreters, localize
from .safe_print import one_line
from .safe_print import safe_print as print

MIN_PYTHON = (3, 10)


def _utf8_stdio() -> None:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure and (getattr(stream, "encoding", "") or "").lower().replace("-", "") != "utf8":
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):  # pragma: no cover
                pass


def _out_json(obj: Any) -> None:
    print(json.dumps(obj, indent=2, sort_keys=True))


def _status_payload() -> dict[str, Any]:
    cfg = config.load_config()
    stats = ledger.stats_summary() if ledger.list_segments() else {
        "events": 0, "flights": 0, "pinned_flights": len(ledger.load_pins()["flights"]),
        "errors": 0, "segments": 0, "disk_bytes": 0, "by_kind": {}, "by_client": {},
    }
    seq, head_hash = ledger.ledger_head()
    hooks = install.hook_status()
    return {
        "version": __version__,
        "enabled": bool(cfg["enabled"]),
        "preset": cfg["preset"],
        "fail_closed": bool(cfg["fail_closed"]),
        "git_checkpoints": bool(cfg["git_checkpoints"]),
        "data_dir": str(config.data_dir()),
        "hooks": hooks,
        "events": stats["events"],
        "flights": stats["flights"],
        "pinned_flights": stats["pinned_flights"],
        "errors": stats["errors"],
        "segments": stats["segments"],
        "disk_bytes": stats["disk_bytes"],
        "head_seq": seq,
        "head_hash": head_hash,
        "retention": {
            "max_mb": cfg["retention_max_mb"],
            "max_days": cfg["retention_max_days"],
            "max_segment_bytes": cfg["max_segment_bytes"],
        },
        "anchor": anchor.anchor_config(cfg),
        "signing": cfg.get("signing", {}),
    }


def _cmd_info(*, as_json: bool) -> int:
    data = _status_payload()
    if as_json:
        _out_json(data)
        return 0
    print(f"promptsuite-flightlog {__version__}")
    print(f"data dir:     {data['data_dir']}")
    print(f"recording:    {'on' if data['enabled'] else 'off'} (preset={data['preset']}, fail_closed={data['fail_closed']})")
    print(f"ledger:       events={data['events']}, flights={data['flights']}, pinned={data['pinned_flights']}, segments={data['segments']}")
    print(f"Claude Code:  {data['hooks']['claude_code']['status']} ({data['hooks']['claude_code']['path']})")
    print(f"Copilot CLI:  {data['hooks']['copilot_cli']['status']} ({data['hooks']['copilot_cli']['path']})")
    return 0


def _cmd_status(*, as_json: bool) -> int:
    data = _status_payload()
    if as_json:
        _out_json(data)
        return 0
    state = "on" if data["enabled"] else "off"
    print(f"flightlog: {state} (preset={data['preset']}, fail_closed={data['fail_closed']})")
    print(f"data:      {data['data_dir']} ({data['disk_bytes']} bytes, {data['segments']} segments)")
    print(f"ledger:    events={data['events']}, flights={data['flights']}, pinned={data['pinned_flights']}, head=#{data['head_seq']}")
    print(f"hooks:     claude={data['hooks']['claude_code']['status']}, copilot={data['hooks']['copilot_cli']['status']}")
    a = data["anchor"]
    print(f"anchors:   {', '.join(f'{k}={v}' for k, v in a.items()) if a else 'none'}")
    return 0


def _cmd_toggle(enable: bool) -> int:
    cfg = config.load_config()
    had_events = ledger.ledger_head()[0] > 0
    cfg["enabled"] = enable
    config.save_config(cfg)
    kind = ("recording_resumed" if had_events else "recording_started") if enable else "recording_paused"
    rec = ledger.append_event(
        flight_id="system",
        client="flightlog",
        kind=kind,
        actor="user",
        payload={"enabled": enable, "preset": cfg["preset"]},
        cfg=cfg,
    )
    print(f"flightlog: {'on' if enable else 'off'} (event #{rec['seq']} {kind})")
    return 0


def _cmd_init(args: argparse.Namespace) -> int:
    claude = args.claude or not args.copilot
    copilot = args.copilot or not args.claude
    try:
        res = install.init_hooks(claude=claude, copilot=copilot, apply=args.apply)
    except install.ApplyError as exc:
        print(f"promptsuite-flightlog init: {exc}", file=sys.stderr)
        return 1
    if not args.apply:
        print("Dry run (pass --apply to write hooks):")
        if res["claude"]:
            miss = res["claude"]["missing"]
            print(f"  Claude Code: {res['claude']['path']} (missing: {', '.join(miss) if miss else 'none'})")
        if res["copilot"]:
            miss = res["copilot"]["missing"]
            print(f"  Copilot CLI: {res['copilot']['path']} (missing: {', '.join(miss) if miss else 'none'})")
        print(localize("Next: python -m promptsuite_flightlog init --apply"))
        return 0
    print("Applied hooks:")
    for name in ("claude", "copilot"):
        item = res.get(name)
        if item:
            changed, added, backup = item
            msg = f"added {len(added)} events" if changed else "already installed"
            if backup:
                msg += f" (backup: {backup})"
            print(f"  {name}: {msg}")
    print(localize("Next: python -m promptsuite_flightlog on"))
    return 0


def _cmd_uninstall(args: argparse.Namespace) -> int:
    claude = args.claude or not args.copilot
    copilot = args.copilot or not args.claude
    rc = 0
    try:
        res = install.uninstall_hooks(claude=claude, copilot=copilot)
    except install.ApplyError as exc:
        print(f"promptsuite-flightlog uninstall: {exc}", file=sys.stderr)
        return 1
    for name, item in res.items():
        changed, removed, backup = item
        if changed:
            print(f"Removed {name} hooks ({len(removed)} events)" + (f" [backup: {backup}]" if backup else ""))
    if args.purge:
        reason = config.unsafe_purge_reason(config.data_dir())
        if reason:
            print(f"promptsuite-flightlog uninstall: {reason}", file=sys.stderr)
            return 1
        if args.yes or input(f"Type DELETE to permanently remove {config.data_dir()}: ").strip() == "DELETE":
            try:
                purged = install.purge_data()
                print(f"Purged {config.data_dir()}" if purged else "Data directory does not exist.")
            except install.ApplyError as exc:
                print(f"promptsuite-flightlog uninstall: {exc}", file=sys.stderr)
                return 1
        else:
            print("Purge aborted; local data kept.")
    print(localize("Remove package with: python -m pip uninstall promptsuite-flightlog"))
    return rc


def _cmd_doctor(*, as_json: bool) -> int:
    cfg = config.load_config()
    issues: list[str] = []
    warnings: list[str] = []

    py_ok = sys.version_info >= MIN_PYTHON
    if not py_ok:
        issues.append(f"Python {sys.version_info[0]}.{sys.version_info[1]} < {MIN_PYTHON[0]}.{MIN_PYTHON[1]}")

    hooks = install.hook_status()
    for label, info in hooks.items():
        if info["status"].startswith("error"):
            issues.append(f"{label}: {info['status']}")
        elif info["status"] != "installed":
            warnings.append(f"{label}: {info['status']}")

    dead = dead_interpreters(install.claude_settings_path(), install.copilot_hooks_path())
    for d in dead:
        issues.append(f"dead hook interpreter: {d}")

    data_root = config.data_dir()
    if sys.platform != "win32" and data_root.is_dir():
        dir_mode = data_root.stat().st_mode & 0o777
        if dir_mode & 0o077:
            issues.append(f"data dir {data_root} has loose mode {oct(dir_mode)} (expected 0700)")
        for fname in ("config.json", "hash_salt", "index.db", "pins.json", "errors.log"):
            fp = data_root / fname
            if fp.is_file():
                fmode = fp.stat().st_mode & 0o777
                if fmode & 0o077:
                    issues.append(f"file {fp.name} has loose mode {oct(fmode)} (expected 0600)")

    anchors, anchor_errs = anchor.all_configured_anchors(cfg)
    issues.extend(anchor_errs)
    verify_res: dict[str, Any] = (
        ledger.verify_ledger(anchors=anchors) if ledger.list_segments() else {"ok": True, "events": 0, "problems": []}
    )
    if not verify_res["ok"]:
        issues.extend(str(p) for p in verify_res.get("problems", []))

    segs = ledger.list_segments()
    disk_bytes = sum(s.stat().st_size for s in segs if s.exists())
    cap_mb = int(cfg["retention_max_mb"])
    if cap_mb > 0 and disk_bytes > cap_mb * 1024 * 1024:
        warnings.append(f"ledger size {disk_bytes // (1024 * 1024)} MB exceeds retention_max_mb={cap_mb}")

    raw_signing = cfg.get("signing")
    signing_cfg: dict[str, Any] = raw_signing if isinstance(raw_signing, dict) else {}
    if signing_cfg.get("ssh_key") and not anchor.ssh_keygen_available():
        issues.append("signing.ssh_key is configured, but ssh-keygen is not on PATH")

    recent_errs = config.read_recent_errors(3)
    if recent_errs:
        warnings.append(f"{len(recent_errs)} recent error(s) in {config.errors_log_path()}")

    ok = not issues
    report_obj = {
        "ok": ok,
        "python": f"{sys.version_info[0]}.{sys.version_info[1]}.{sys.version_info[2]}",
        "hooks": hooks,
        "dead_interpreters": dead,
        "integrity": verify_res,
        "disk_bytes": disk_bytes,
        "recent_errors": recent_errs,
        "warnings": warnings,
        "issues": issues,
    }
    if as_json:
        _out_json(report_obj)
        return 0 if ok else 1

    print(f"PromptSuite Flightlog Doctor ({'OK' if ok else 'PROBLEM'})")
    print(f"  Python:   {report_obj['python']}")
    print(f"  Hooks:    claude={hooks['claude_code']['status']}, copilot={hooks['copilot_cli']['status']}")
    print(f"  Ledger:   events={verify_res['events']}, integrity={'ok' if verify_res['ok'] else 'FAILED'}")
    for w in warnings:
        print(f"  ! warn:   {w}")
    for err in recent_errs:
        print(f"  ! log:    {err}")
    for iss in issues:
        print(f"  ! issue:  {iss}")
    return 0 if ok else 1


def _cmd_flights(args: argparse.Namespace) -> int:
    rows = ledger.list_flights(days=args.days, repo=args.repo, pinned_only=args.pinned, limit=args.limit)
    if args.json:
        _out_json(rows)
        return 0
    if not rows:
        print("No flights recorded.")
        return 0
    print(f"{'Flight':<16} {'Client':<13} {'Repo':<18} {'Events':>6} {'Errs':>5} {'Pin':<3} {'Ended'}")
    for r in rows:
        pin = "yes" if r["pinned"] else "-"
        print(one_line(
            f"{str(r['flight_id'])[:15]:<16} {str(r['client'])[:12]:<13} "
            f"{str(r['repo'] or '-')[:17]:<18} {r['event_count']:>6} {r['error_count']:>5} "
            f"{pin:<3} {r['ended_at']}"
        ))
    return 0


def _cmd_timeline(args: argparse.Namespace) -> int:
    fid = ledger.resolve_flight_id(args.flight)
    if not fid:
        print(f"flight not found: {args.flight}", file=sys.stderr)
        return 1
    events = ledger.flight_timeline(fid, kind=args.kind)
    if args.json:
        _out_json(events)
        return 0
    if not events:
        print(f"No events for flight {fid}.")
        return 0
    for rec in events:
        print(one_line(f"#{rec['seq']:<5} {rec['ts']} {rec['kind']:<18} {rec['actor']:<10} {rec['chain_hash'][:12]}"))
    return 0


def _cmd_show(args: argparse.Namespace) -> int:
    rec = ledger.get_event(args.event)
    if not rec:
        print(f"event not found: {args.event}", file=sys.stderr)
        return 1
    if args.json:
        _out_json(rec)
        return 0
    print(one_line(f"seq={rec['seq']} id={rec['event_id']} flight={rec['flight_id']} ts={rec['ts']}"))
    print(one_line(f"client={rec['client']} kind={rec['kind']} actor={rec['actor']}"))
    print(f"payload_hash={rec['payload_hash']}")
    print(f"event_hash={rec['event_hash']}")
    print(f"chain_hash={rec['chain_hash']}")
    print(json.dumps(rec["payload"], indent=2, sort_keys=True))
    return 0


def _cmd_search(args: argparse.Namespace) -> int:
    fid = ledger.resolve_flight_id(args.flight) if args.flight else None
    rows = ledger.search_events(args.query, flight_id=fid, kind=args.kind, days=args.days, limit=args.limit)
    if args.json:
        _out_json(rows)
        return 0
    if not rows:
        print("No matching events.")
        return 0
    for r in rows:
        print(one_line(f"#{r['seq']:<5} {r['ts']} [{r['kind']}] {r['flight_id']}: {r['summary']}"))
    return 0


def _cmd_files(args: argparse.Namespace) -> int:
    fid = ledger.resolve_flight_id(args.flight) if args.flight else None
    rows = ledger.query_files(flight_id=fid, path_substr=args.path, days=args.days)
    if args.json:
        _out_json(rows)
        return 0
    if not rows:
        print("No touched file hashes recorded.")
        return 0
    for r in rows:
        b = str(r["before_sha256"] or "-")[:12]
        a = str(r["after_sha256"] or "-")[:12]
        print(one_line(f"#{r['seq']:<5} {r['ts']} {r['tool_name'] or '-':<8} {r['path']} ({b} -> {a})"))
    return 0


def _cmd_stats(args: argparse.Namespace) -> int:
    stats = ledger.stats_summary(days=args.days)
    if args.json:
        _out_json(stats)
        return 0
    print(
        f"events={stats['events']} flights={stats['flights']} pinned={stats['pinned_flights']} "
        f"errors={stats['errors']} segments={stats['segments']} bytes={stats['disk_bytes']}"
    )
    if stats["by_kind"]:
        print("by kind: " + ", ".join(f"{k}={v}" for k, v in stats["by_kind"].items()))
    return 0


def _cmd_mark(args: argparse.Namespace) -> int:
    fid = "manual"
    if args.flight:
        fid = ledger.resolve_flight_id(args.flight) or args.flight
    else:
        latest = ledger.resolve_flight_id("last")
        if latest:
            fid = latest
    tags: list[str] = []
    if args.tag:
        tags.append(args.tag)
    if args.severity == "incident" and "incident" not in tags:
        tags.append("incident")
    meta: dict[str, Any] = {"tags": tags} if tags else {}
    rec = ledger.append_event(
        flight_id=fid,
        client="flightlog",
        kind="mark",
        actor="user",
        meta=meta,
        payload=ledger.note_payload({"message": args.message, "severity": args.severity, "tag": args.tag}),
    )
    if args.json:
        _out_json(rec)
    else:
        print(f"Marked #{rec['seq']} on flight {fid} (chain={rec['chain_hash'][:12]})")
    return 0


def _cmd_pin(args: argparse.Namespace, *, unpin: bool) -> int:
    fid = ledger.resolve_flight_id(args.flight) or args.flight
    if unpin:
        res = ledger.unpin_flight(fid)
        if args.json:
            _out_json(res)
        else:
            print(f"Unpinned flight {fid} (event #{res['seq']})")
        return 0
    res = ledger.pin_flight(fid, reason=args.reason or "", tag=args.tag)
    if args.json:
        _out_json(res)
    else:
        print(f"Pinned flight {fid} (event #{res['seq']})")
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    anchors, anchor_errs = anchor.all_configured_anchors()
    res = ledger.verify_ledger(anchors=anchors, strict=args.strict)
    if anchor_errs:
        res["problems"] = [*anchor_errs, *res["problems"]]
        res["ok"] = False
    if args.json:
        _out_json(res)
        return 0 if res["ok"] else 1
    status = "OK" if res["ok"] else "FAILED"
    print(
        f"verify: {status} (events={res['events']}, segments={res['segments']}, "
        f"checkpoints={res['checkpoints']}, anchors={res['anchors_checked']}, head={res['head'][:12]})"
    )
    for prob in res["problems"]:
        print(f"  ! {prob}", file=sys.stderr)
    return 0 if res["ok"] else 1


def _cmd_anchor(args: argparse.Namespace) -> int:
    action = args.anchor_cmd or "now"
    if action == "set":
        if not args.file and not args.git:
            print("anchor set requires --file PATH or --git REPO", file=sys.stderr)
            return 2
        cfg = anchor.set_anchor(file=args.file, git=args.git)
        if args.json:
            _out_json(cfg)
        else:
            print(f"Anchor configured: {cfg}")
        return 0
    if action == "clear":
        anchor.clear_anchor()
        print("{}" if args.json else "Anchor configuration cleared.")
        return 0
    if action == "show":
        cfg = anchor.anchor_config()
        rows, errs = anchor.all_configured_anchors()
        out = {"config": cfg, "entries": rows, "problems": errs}
        if args.json:
            _out_json(out)
        else:
            print(f"Anchor config: {cfg or 'none'}")
            for r in rows[-5:]:
                print(f"  #{r['seq']} {r['head'][:12]} at {r['at']}")
        return 0
    entry, written = anchor.write_anchor(push=True)
    if args.json:
        _out_json({"entry": entry, "written": written})
    elif entry is None:
        print("No anchor written (no configured anchor or empty ledger).")
    else:
        print(f"Anchored #{entry['seq']} ({entry['head'][:12]}) -> {', '.join(written) or 'unchanged'}")
    return 0


def _cmd_bundle(args: argparse.Namespace) -> int:
    out_path = args.output or f"flightlog-bundle-{time.strftime('%Y%m%d-%H%M%S')}.zip"
    sign_flag: bool | None = True if args.sign else (False if args.no_sign else None)
    try:
        res = bundle.create_bundle(
            out_path,
            flight=args.flight,
            tag=args.tag,
            repo=args.repo,
            since=args.since,
            until=args.until,
            last=args.last,
            mode=args.mode,
            include_shield=args.include_shield,
            sign=sign_flag,
        )
    except bundle.BundleError as exc:
        print(f"promptsuite-flightlog bundle: {exc}", file=sys.stderr)
        return 1
    if args.json:
        _out_json(res)
    else:
        print(f"Wrote {res['mode']} bundle: {res['path']} ({res['events']} events, signed={res['signed']})")
    return 0


def _cmd_verify_bundle(args: argparse.Namespace) -> int:
    res = bundle.verify_bundle(
        args.bundle_path,
        allowed_signers=args.allowed_signers,
        require_signature=args.require_signature,
    )
    if args.json:
        _out_json(res)
        return 0 if res["ok"] else 1
    print(
        f"verify-bundle: {'OK' if res['ok'] else 'FAILED'} "
        f"(mode={res.get('mode')}, events={res.get('events', 0)}, "
        f"anchors={res.get('anchors_checked', 0)}, sig={res.get('signature_status')})"
    )
    for prob in res.get("problems", []):
        print(f"  ! {prob}", file=sys.stderr)
    return 0 if res["ok"] else 1


def _cmd_disclose(args: argparse.Namespace) -> int:
    try:
        doc = bundle.disclose_event(args.event, out_path=args.output)
    except bundle.BundleError as exc:
        print(f"promptsuite-flightlog disclose: {exc}", file=sys.stderr)
        return 1
    if args.json or not args.output:
        _out_json(doc)
    else:
        print(f"Wrote disclosure for event #{doc['seq']} -> {args.output}")
    return 0


def _cmd_verify_disclosure(args: argparse.Namespace) -> int:
    res = bundle.verify_disclosure(args.bundle_path, args.disclosure_path)
    if args.json:
        _out_json(res)
        return 0 if res["ok"] else 1
    print(f"verify-disclosure: {'OK' if res['ok'] else 'FAILED'}")
    for prob in res.get("problems", []):
        print(f"  ! {prob}", file=sys.stderr)
    return 0 if res["ok"] else 1


def _cmd_report(args: argparse.Namespace) -> int:
    since = None
    if args.days and args.days > 0:
        since = (datetime.now(timezone.utc) - timedelta(days=args.days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    matched, _, scope = bundle.select_events(
        flight=args.flight, tag=args.tag, repo=args.repo, since=since, last=args.last
    )
    if not matched:
        print("No matching events for report.", file=sys.stderr)
        return 1
    anchors, _ = anchor.all_configured_anchors()
    ver = ledger.verify_ledger(anchors=anchors)
    shield_evs = (
        bundle.read_shield_correlation(since=str(matched[0]["ts"]), until=str(matched[-1]["ts"]), repo=scope["repo"])
        if args.include_shield
        else None
    )
    meta = {
        "exported_at": config.now_iso(),
        "exported_by": config.username(),
        "hostname": config.hostname(),
        "tool_version": __version__,
        "mode": "report",
        "first_seq": matched[0]["seq"],
        "last_seq": matched[-1]["seq"],
        "head_chain_hash": matched[-1]["chain_hash"],
    }
    text = (
        report.render_html(matched, meta=meta, verify_result=ver, shield_events=shield_evs)
        if args.format == "html"
        else report.render_markdown(matched, meta=meta, verify_result=ver, shield_events=shield_evs)
    )
    if args.output:
        config.atomic_write_text(Path(args.output).expanduser(), text, mode=0o600)
        print(f"Wrote report to {args.output}")
    else:
        print(text)
    return 0


def _cmd_config(args: argparse.Namespace) -> int:
    cfg = config.load_config()
    sub = args.config_cmd or "show"
    if sub == "show":
        if args.json:
            _out_json(cfg)
        else:
            print(json.dumps(cfg, indent=2, sort_keys=True))
        return 0
    if sub == "preset":
        cfg["preset"] = args.value
    elif sub == "fail-closed":
        cfg["fail_closed"] = args.value == "on"
    elif sub == "git-checkpoints":
        cfg["git_checkpoints"] = args.value == "on"
    elif sub == "retention":
        if args.max_mb is not None:
            cfg["retention_max_mb"] = max(0, int(args.max_mb))
        if args.max_days is not None:
            cfg["retention_max_days"] = max(0, int(args.max_days))
    elif sub == "signing":
        signing = dict(cfg.get("signing") or {})
        if args.clear:
            signing = {"namespace": anchor.DEFAULT_NAMESPACE}
        else:
            if args.ssh_key:
                signing["ssh_key"] = os.path.abspath(os.path.expanduser(args.ssh_key))
            if args.allowed_signers:
                signing["allowed_signers"] = os.path.abspath(os.path.expanduser(args.allowed_signers))
        cfg["signing"] = signing
    config.save_config(cfg)
    if args.json:
        _out_json(cfg)
    else:
        print(f"Updated flightlog config ({sub}).")
    return 0


def _cmd_prune(args: argparse.Namespace) -> int:
    cfg = config.load_config()
    max_days = args.older_than if args.older_than is not None else cfg["retention_max_days"]
    max_mb = args.max_mb if args.max_mb is not None else cfg["retention_max_mb"]
    dry = not args.yes or args.dry_run
    res = ledger.prune_segments(
        max_mb=max_mb if max_mb > 0 else None,
        max_days=max_days if max_days > 0 else None,
        dry_run=dry,
    )
    if args.json:
        _out_json(res)
    else:
        tag = "Dry run: would remove" if res["dry_run"] else "Removed"
        print(
            f"{tag} {len(res['removed_segments'])} segment(s) ({res['freed_bytes']} bytes, "
            f"skipped_pinned={res['skipped_pinned']})"
        )
    return 0


def _cmd_reindex(*, as_json: bool) -> int:
    res = ledger.reindex()
    if as_json:
        _out_json(res)
    else:
        print(f"Reindexed {res['events_indexed']} event(s) into {res['db_path']}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="promptsuite-flightlog",
        description="Local-first, tamper-evident AI flight recorder for Claude Code and GitHub Copilot.",
    )
    p.add_argument("-V", "--version", action="store_true", help="print version and exit")
    p.add_argument("--info", action="store_true", help="print environment and ledger summary")
    p.add_argument("--json", action="store_true", help="JSON output for --info")
    sub = p.add_subparsers(dest="cmd")

    p_init = sub.add_parser("init", help="register Claude Code and Copilot CLI hooks")
    p_init.add_argument("--claude", action="store_true")
    p_init.add_argument("--copilot", action="store_true")
    p_init.add_argument("--apply", action="store_true")

    sub.add_parser("on", help="enable flight recording")
    sub.add_parser("off", help="pause flight recording")

    p_status = sub.add_parser("status", help="show current flightlog status")
    p_status.add_argument("--json", action="store_true")

    p_doc = sub.add_parser("doctor", help="check hooks, permissions, integrity, and errors")
    p_doc.add_argument("--json", action="store_true")

    p_un = sub.add_parser("uninstall", help="remove Flightlog hooks and optionally purge data")
    p_un.add_argument("--claude", action="store_true")
    p_un.add_argument("--copilot", action="store_true")
    p_un.add_argument("--purge", action="store_true")
    p_un.add_argument("--yes", action="store_true")

    p_fl = sub.add_parser("flights", help="list recorded flights/sessions")
    p_fl.add_argument("--days", type=int, default=None)
    p_fl.add_argument("--repo", default=None)
    p_fl.add_argument("--pinned", action="store_true")
    p_fl.add_argument("--limit", type=int, default=50)
    p_fl.add_argument("--json", action="store_true")

    p_tl = sub.add_parser("timeline", help="show chronological events for a flight")
    p_tl.add_argument("flight", help="flight ID, unique prefix, or 'last'")
    p_tl.add_argument("--kind", default=None)
    p_tl.add_argument("--json", action="store_true")

    p_show = sub.add_parser("show", help="inspect one sealed event in detail")
    p_show.add_argument("event", help="seq number, event_id prefix, or 'last'")
    p_show.add_argument("--json", action="store_true")

    p_search = sub.add_parser("search", help="search redacted event index")
    p_search.add_argument("query")
    p_search.add_argument("--flight", default=None)
    p_search.add_argument("--kind", default=None)
    p_search.add_argument("--days", type=int, default=None)
    p_search.add_argument("--limit", type=int, default=30)
    p_search.add_argument("--json", action="store_true")

    p_files = sub.add_parser("files", help="show touched workspace file SHA-256 history")
    p_files.add_argument("--flight", default=None)
    p_files.add_argument("--path", default=None)
    p_files.add_argument("--days", type=int, default=None)
    p_files.add_argument("--json", action="store_true")

    p_stats = sub.add_parser("stats", help="summarize ledger counts and size")
    p_stats.add_argument("--days", type=int, default=None)
    p_stats.add_argument("--json", action="store_true")

    for name in ("mark", "note"):
        pm = sub.add_parser(name, help="record a manual mark/incident note in the hash chain")
        pm.add_argument("message")
        pm.add_argument("--flight", default=None)
        pm.add_argument("--tag", default=None)
        pm.add_argument("--severity", choices=("info", "warn", "incident"), default="info")
        pm.add_argument("--json", action="store_true")

    p_pin = sub.add_parser("pin", help="pin a flight against ring-buffer rotation/pruning")
    p_pin.add_argument("flight")
    p_pin.add_argument("--reason", default="")
    p_pin.add_argument("--tag", default=None)
    p_pin.add_argument("--json", action="store_true")

    p_unpin = sub.add_parser("unpin", help="remove legal-hold pin from a flight")
    p_unpin.add_argument("flight")
    p_unpin.add_argument("--json", action="store_true")

    p_ver = sub.add_parser("verify", help="verify ledger hash chain, checkpoints, and anchors")
    p_ver.add_argument("--strict", action="store_true")
    p_ver.add_argument("--json", action="store_true")

    p_anc = sub.add_parser("anchor", help="configure or publish external chain anchors")
    p_anc.add_argument("--json", action="store_true")
    anc_sub = p_anc.add_subparsers(dest="anchor_cmd")
    anc_sub.add_parser("now", help="write anchor head now")
    anc_set = anc_sub.add_parser("set", help="set anchor destinations")
    anc_set.add_argument("--file", default=None)
    anc_set.add_argument("--git", default=None)
    anc_set.add_argument("--json", action="store_true")
    anc_show = anc_sub.add_parser("show", help="show anchor config and entries")
    anc_show.add_argument("--json", action="store_true")
    anc_clr = anc_sub.add_parser("clear", help="clear anchor config")
    anc_clr.add_argument("--json", action="store_true")

    p_bun = sub.add_parser("bundle", help="export a verifiable .zip evidence bundle")
    p_bun.add_argument("-o", "--output", default=None)
    p_bun.add_argument("--flight", default=None)
    p_bun.add_argument("--tag", default=None)
    p_bun.add_argument("--repo", default=None)
    p_bun.add_argument("--last", action="store_true")
    p_bun.add_argument("--since", default=None)
    p_bun.add_argument("--until", default=None)
    p_bun.add_argument("--mode", choices=("full", "proof-only"), default="full")
    p_bun.add_argument("--include-shield", action="store_true")
    sig_grp = p_bun.add_mutually_exclusive_group()
    sig_grp.add_argument("--sign", action="store_true")
    sig_grp.add_argument("--no-sign", action="store_true")
    p_bun.add_argument("--json", action="store_true")

    p_vb = sub.add_parser("verify-bundle", help="verify an exported evidence bundle offline")
    p_vb.add_argument("bundle_path")
    p_vb.add_argument("--allowed-signers", default=None)
    p_vb.add_argument("--require-signature", action="store_true")
    p_vb.add_argument("--json", action="store_true")

    p_dis = sub.add_parser("disclose", help="export a single event payload for selective disclosure")
    p_dis.add_argument("event")
    p_dis.add_argument("-o", "--output", default=None)
    p_dis.add_argument("--json", action="store_true")

    p_vd = sub.add_parser("verify-disclosure", help="verify a disclosed payload against a proof-only bundle")
    p_vd.add_argument("bundle_path")
    p_vd.add_argument("disclosure_path")
    p_vd.add_argument("--json", action="store_true")

    p_rep = sub.add_parser("report", help="render a Markdown or offline HTML timeline report")
    p_rep.add_argument("--flight", default=None)
    p_rep.add_argument("--tag", default=None)
    p_rep.add_argument("--repo", default=None)
    p_rep.add_argument("--last", action="store_true")
    p_rep.add_argument("--days", type=int, default=None)
    p_rep.add_argument("--format", choices=("md", "html"), default="md")
    p_rep.add_argument("--include-shield", action="store_true")
    p_rep.add_argument("-o", "--output", default=None)

    p_cfg = sub.add_parser("config", help="inspect or update Flightlog configuration")
    p_cfg.add_argument("--json", action="store_true")
    cfg_sub = p_cfg.add_subparsers(dest="config_cmd")
    cfg_show = cfg_sub.add_parser("show")
    cfg_show.add_argument("--json", action="store_true")
    cfg_pre = cfg_sub.add_parser("preset")
    cfg_pre.add_argument("value", choices=("minimal", "standard", "forensic"))
    cfg_pre.add_argument("--json", action="store_true")
    cfg_fc = cfg_sub.add_parser("fail-closed")
    cfg_fc.add_argument("value", choices=("on", "off"))
    cfg_fc.add_argument("--json", action="store_true")
    cfg_gc = cfg_sub.add_parser("git-checkpoints")
    cfg_gc.add_argument("value", choices=("on", "off"))
    cfg_gc.add_argument("--json", action="store_true")
    cfg_ret = cfg_sub.add_parser("retention")
    cfg_ret.add_argument("--max-mb", type=int, default=None)
    cfg_ret.add_argument("--max-days", type=int, default=None)
    cfg_ret.add_argument("--json", action="store_true")
    cfg_sig = cfg_sub.add_parser("signing")
    cfg_sig.add_argument("--ssh-key", default=None)
    cfg_sig.add_argument("--allowed-signers", default=None)
    cfg_sig.add_argument("--clear", action="store_true")
    cfg_sig.add_argument("--json", action="store_true")

    p_prune = sub.add_parser("prune", help="prune old unpinned sealed segments")
    p_prune.add_argument("--older-than", type=int, default=None)
    p_prune.add_argument("--max-mb", type=int, default=None)
    p_prune.add_argument("--dry-run", action="store_true")
    p_prune.add_argument("--yes", action="store_true")
    p_prune.add_argument("--json", action="store_true")

    p_re = sub.add_parser("reindex", help="rebuild SQLite index.db from canonical JSONL segments")
    p_re.add_argument("--json", action="store_true")

    p_hook = sub.add_parser("hook", help="internal host hook entrypoint")
    p_hook.add_argument("hook_args", nargs=argparse.REMAINDER)

    return p


def main(argv: list[str] | None = None) -> int:
    _utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.version:
        print(f"promptsuite-flightlog {__version__}")
        return 0
    if args.info:
        return _cmd_info(as_json=args.json)
    cmd = args.cmd
    if cmd is None:
        parser.print_help()
        return 0
    if cmd == "hook":
        return hook.run_hook(list(args.hook_args))
    if cmd == "init":
        return _cmd_init(args)
    if cmd == "on":
        return _cmd_toggle(True)
    if cmd == "off":
        return _cmd_toggle(False)
    if cmd == "status":
        return _cmd_status(as_json=args.json)
    if cmd == "doctor":
        return _cmd_doctor(as_json=args.json)
    if cmd == "uninstall":
        return _cmd_uninstall(args)
    if cmd == "flights":
        return _cmd_flights(args)
    if cmd == "timeline":
        return _cmd_timeline(args)
    if cmd == "show":
        return _cmd_show(args)
    if cmd == "search":
        return _cmd_search(args)
    if cmd == "files":
        return _cmd_files(args)
    if cmd == "stats":
        return _cmd_stats(args)
    if cmd in ("mark", "note"):
        return _cmd_mark(args)
    if cmd == "pin":
        return _cmd_pin(args, unpin=False)
    if cmd == "unpin":
        return _cmd_pin(args, unpin=True)
    if cmd == "verify":
        return _cmd_verify(args)
    if cmd == "anchor":
        return _cmd_anchor(args)
    if cmd == "bundle":
        return _cmd_bundle(args)
    if cmd == "verify-bundle":
        return _cmd_verify_bundle(args)
    if cmd == "disclose":
        return _cmd_disclose(args)
    if cmd == "verify-disclosure":
        return _cmd_verify_disclosure(args)
    if cmd == "report":
        return _cmd_report(args)
    if cmd == "config":
        return _cmd_config(args)
    if cmd == "prune":
        return _cmd_prune(args)
    if cmd == "reindex":
        return _cmd_reindex(as_json=args.json)
    return 2  # pragma: no cover
