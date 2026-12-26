"""Markdown and self-contained offline HTML timeline evidence reports."""

from __future__ import annotations

import html
import json
from typing import Any

from .safe_print import visible


def _as_dict(val: Any) -> dict[str, Any]:
    return val if isinstance(val, dict) else {}


def _event_summary_text(rec: dict[str, Any]) -> str:
    if rec.get("payload_omitted"):
        return "[PAYLOAD OMITTED - PROOF ONLY]"
    payload = _as_dict(rec.get("payload"))
    parts: list[str] = []
    for k in ("message", "prompt", "response", "text", "command", "file_path", "reason", "error_type", "branch"):
        v = payload.get(k)
        if isinstance(v, str) and v:
            parts.append(f"{k}={v[:160]}")
    if payload.get("tool_name"):
        parts.insert(0, f"tool={payload['tool_name']}")
    if payload.get("before_sha256") or payload.get("after_sha256"):
        b = str(payload.get("before_sha256") or "-")[:10]
        a = str(payload.get("after_sha256") or "-")[:10]
        parts.append(f"sha256:{b}->{a}")
    if payload.get("omitted_by_preset"):
        parts.append("[minimal-preset]")
    return "; ".join(parts) or "-"


def _collect_sections(events: list[dict[str, Any]]) -> dict[str, Any]:
    flights: dict[str, dict[str, Any]] = {}
    git_cps: list[dict[str, Any]] = []
    file_touches: list[dict[str, Any]] = []
    marks: list[dict[str, Any]] = []

    for rec in events:
        fid = str(rec.get("flight_id") or "")
        meta = _as_dict(rec.get("meta"))
        payload = _as_dict(rec.get("payload"))
        ts = str(rec.get("ts") or "")
        kind = str(rec.get("kind") or "")

        fl = flights.setdefault(
            fid,
            {
                "flight_id": fid,
                "client": rec.get("client"),
                "repo": meta.get("repo") or payload.get("repo") or "-",
                "branch": meta.get("branch") or payload.get("branch") or "-",
                "username": meta.get("username") or "-",
                "started_at": ts,
                "ended_at": ts,
                "events": 0,
                "errors": 0,
            },
        )
        fl["ended_at"] = ts
        fl["events"] += 1
        if kind in {"tool_error", "turn_error", "error", "recorder_gap"} or payload.get("status") == "error":
            fl["errors"] += 1

        if kind == "git_checkpoint" and payload:
            git_cps.append(
                {
                    "seq": rec.get("seq"),
                    "ts": ts,
                    "flight_id": fid,
                    "repo": payload.get("repo") or "-",
                    "branch": payload.get("branch") or "-",
                    "head": str(payload.get("head") or "-")[:12],
                    "dirty": payload.get("dirty"),
                    "diff_stat": payload.get("diff_stat") or "-",
                }
            )
        if payload.get("file_path") and ("before_sha256" in payload or "after_sha256" in payload):
            file_touches.append(
                {
                    "seq": rec.get("seq"),
                    "ts": ts,
                    "flight_id": fid,
                    "path": payload.get("file_path"),
                    "tool": payload.get("tool_name") or "-",
                    "before": str(payload.get("before_sha256") or "-")[:12],
                    "after": str(payload.get("after_sha256") or "-")[:12],
                }
            )
        if kind in {"mark", "note", "pin_added", "recorder_gap"}:
            marks.append(
                {
                    "seq": rec.get("seq"),
                    "ts": ts,
                    "kind": kind,
                    "flight_id": fid,
                    "severity": payload.get("severity") or "-",
                    "tag": payload.get("tag") or "-",
                    "text": payload.get("message") or payload.get("reason") or payload.get("gap_context") or "-",
                }
            )

    return {
        "flights": list(flights.values()),
        "git_checkpoints": git_cps,
        "file_touches": file_touches,
        "marks": marks,
    }


def _md_cell(val: Any) -> str:
    return str(val).replace("|", "\\|").replace("\n", " ").replace("\r", " ")


def render_markdown(
    events: list[dict[str, Any]],
    *,
    meta: dict[str, Any],
    verify_result: dict[str, Any] | None = None,
    shield_events: list[dict[str, Any]] | None = None,
) -> str:
    """Render a forensic Markdown report for the given `events` and custody `meta`."""
    sections = _collect_sections(events)
    lines = ["# PromptSuite Flightlog Evidence Report", ""]

    lines.append("## Chain of Custody & Verification")
    lines.append("")
    lines.append(f"- **Exported at:** `{meta.get('exported_at', '-')}`")
    lines.append(f"- **Exported by:** `{meta.get('exported_by', '-')}` on `{meta.get('hostname', '-')}`")
    lines.append(f"- **Tool version:** `promptsuite-flightlog {meta.get('tool_version', '-')}`")
    lines.append(f"- **Mode:** `{meta.get('mode', 'full')}`")
    lines.append(f"- **Events:** `{len(events)}` (seq `{meta.get('first_seq')}` .. `{meta.get('last_seq')}`)")
    lines.append(f"- **Head chain hash:** `{meta.get('head_chain_hash', '-')}`")
    if verify_result is not None:
        status = "VERIFIED" if verify_result.get("ok") else "FAILED"
        lines.append(
            f"- **Integrity check:** **{status}** "
            f"(anchors checked: `{verify_result.get('anchors_checked', 0)}`)"
        )
        for prob in verify_result.get("problems", []):
            lines.append(f"  - Problem: {prob}")
    lines.append("")

    lines.append("## Flights Summary")
    lines.append("")
    if sections["flights"]:
        lines.append("| Flight | Client | Repo | Branch | User | Started | Ended | Events | Errors |")
        lines.append("|---|---|---|---|---|---|---|---:|---:|")
        for f in sections["flights"]:
            lines.append(
                f"| `{_md_cell(f['flight_id'])}` | {_md_cell(f['client'])} | {_md_cell(f['repo'])} "
                f"| {_md_cell(f['branch'])} | {_md_cell(f['username'])} | {_md_cell(f['started_at'])} "
                f"| {_md_cell(f['ended_at'])} | {f['events']} | {f['errors']} |"
            )
    else:
        lines.append("_No flights in scope._")
    lines.append("")

    if sections["marks"]:
        lines.append("## Pilot Marks, Pins & Recorder Notices")
        lines.append("")
        lines.append("| Seq | Time | Kind | Flight | Severity | Tag | Note |")
        lines.append("|---:|---|---|---|---|---|---|")
        for m in sections["marks"]:
            lines.append(
                f"| {m['seq']} | {_md_cell(m['ts'])} | `{_md_cell(m['kind'])}` | `{_md_cell(m['flight_id'])}` "
                f"| {_md_cell(m['severity'])} | {_md_cell(m['tag'])} | {_md_cell(m['text'])} |"
            )
        lines.append("")

    if sections["git_checkpoints"]:
        lines.append("## Git Proof-of-Work Checkpoints")
        lines.append("")
        lines.append("| Seq | Time | Flight | Repo | Branch | HEAD | Dirty | Diff Stat |")
        lines.append("|---:|---|---|---|---|---|---|---|")
        for g in sections["git_checkpoints"]:
            lines.append(
                f"| {g['seq']} | {_md_cell(g['ts'])} | `{_md_cell(g['flight_id'])}` | {_md_cell(g['repo'])} "
                f"| {_md_cell(g['branch'])} | `{_md_cell(g['head'])}` | {_md_cell(g['dirty'])} "
                f"| {_md_cell(g['diff_stat'])} |"
            )
        lines.append("")

    if sections["file_touches"]:
        lines.append("## Workspace File Hashes")
        lines.append("")
        lines.append("| Seq | Time | Flight | Tool | Path | Before SHA-256 | After SHA-256 |")
        lines.append("|---:|---|---|---|---|---|---|")
        for ft in sections["file_touches"]:
            lines.append(
                f"| {ft['seq']} | {_md_cell(ft['ts'])} | `{_md_cell(ft['flight_id'])}` | {_md_cell(ft['tool'])} "
                f"| `{_md_cell(ft['path'])}` | `{_md_cell(ft['before'])}` | `{_md_cell(ft['after'])}` |"
            )
        lines.append("")

    lines.append("## Chronological Timeline")
    lines.append("")
    if events:
        lines.append("| Seq | Time | Flight | Client | Kind | Actor | Summary | Chain Hash |")
        lines.append("|---:|---|---|---|---|---|---|---|")
        for rec in events:
            ch = str(rec.get("chain_hash") or "")[:12]
            lines.append(
                f"| {rec.get('seq')} | {_md_cell(rec.get('ts'))} | `{_md_cell(rec.get('flight_id'))}` "
                f"| {_md_cell(rec.get('client'))} | `{_md_cell(rec.get('kind'))}` | {_md_cell(rec.get('actor'))} "
                f"| {_md_cell(_event_summary_text(rec))} | `{ch}` |"
            )
    else:
        lines.append("_No events in scope._")
    lines.append("")

    if shield_events:
        lines.append("## Correlated Shield Guardrail Events (External Read-Only)")
        lines.append("")
        lines.append(
            "_Read-only correlation from `promptsuite-shield` for the same scope; "
            "not sealed inside the Flightlog hash chain._"
        )
        lines.append("")
        lines.append("| Time | Client | Surface | Action | Category | Rule | Repo |")
        lines.append("|---|---|---|---|---|---|---|")
        for ev in shield_events:
            lines.append(
                f"| {_md_cell(ev.get('ts', '-'))} | {_md_cell(ev.get('client', '-'))} "
                f"| {_md_cell(ev.get('surface', '-'))} | {_md_cell(ev.get('action', '-'))} "
                f"| {_md_cell(ev.get('category', '-'))} | `{_md_cell(ev.get('rule_id', '-'))}` "
                f"| {_md_cell(ev.get('repo', '-'))} |"
            )
        lines.append("")

    return visible("\n".join(lines))


_HTML_CSS = """
:root { --bg:#f7f8fa; --card:#fff; --ink:#141923; --muted:#5a6475; --line:#d9e0ea; --ok:#16794f; --warn:#a15c00; --bad:#b42318; --code:#f0f3f8; }
@media (prefers-color-scheme: dark) {
  :root { --bg:#0d1117; --card:#161b22; --ink:#e6edf3; --muted:#8b949e; --line:#30363d; --ok:#3fb950; --warn:#d29922; --bad:#f85149; --code:#0b0f14; }
}
* { box-sizing: border-box; }
body { margin:0; padding:24px; background:var(--bg); color:var(--ink); font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif; }
main { max-inline-size:1200px; margin:0 auto; display:grid; gap:16px; }
.card { background:var(--card); border:1px solid var(--line); border-radius:10px; padding:16px; }
h1,h2 { margin:0 0 10px; }
h1 { font-size:20px; }
h2 { font-size:15px; }
.meta { display:grid; grid-template-columns:repeat(auto-fit,minmax(220px,1fr)); gap:8px; }
.kv { padding:8px; background:var(--code); border-radius:6px; }
.kv .k { font-size:11px; text-transform:uppercase; color:var(--muted); }
.kv .v { font-family:ui-monospace,monospace; font-size:12px; word-break:break-all; }
.badge { display:inline-block; padding:2px 8px; border-radius:999px; font-size:12px; font-weight:600; border:1px solid var(--line); }
.badge.ok { color:var(--ok); border-color:var(--ok); }
.badge.warn { color:var(--warn); border-color:var(--warn); }
.badge.bad { color:var(--bad); border-color:var(--bad); }
table { inline-size:100%; border-collapse:collapse; font-size:13px; }
th,td { padding:6px 8px; border-bottom:1px solid var(--line); text-align:start; vertical-align:top; }
th { color:var(--muted); font-weight:600; }
code,pre { font-family:ui-monospace,monospace; font-size:12px; }
pre { margin:6px 0 0; padding:8px; background:var(--code); border-radius:6px; white-space:pre-wrap; word-break:break-word; }
details summary { cursor:pointer; color:var(--muted); font-size:12px; }
"""


def _esc(val: Any) -> str:
    return html.escape(visible(str(val)), quote=True)


def render_html(
    events: list[dict[str, Any]],
    *,
    meta: dict[str, Any],
    verify_result: dict[str, Any] | None = None,
    shield_events: list[dict[str, Any]] | None = None,
) -> str:
    """Render a self-contained offline HTML timeline report."""
    sections = _collect_sections(events)
    if verify_result is None:
        badge_cls, badge_txt = "warn", "Unverified"
    elif verify_result.get("ok"):
        badge_cls, badge_txt = "ok", "Chain Verified"
    else:
        badge_cls, badge_txt = "bad", "Verification Failed"

    mode = str(meta.get("mode", "full"))
    mode_badge = f'<span class="badge warn">{_esc(mode)}</span>'

    meta_items = [
        ("Exported At", meta.get("exported_at", "-")),
        ("Exported By", f"{meta.get('exported_by', '-')}@{meta.get('hostname', '-')}"),
        ("Tool Version", meta.get("tool_version", "-")),
        ("Sequence Range", f"{meta.get('first_seq')} .. {meta.get('last_seq')} ({len(events)} events)"),
        ("Head Chain Hash", meta.get("head_chain_hash", "-")),
    ]
    meta_html = "".join(
        f'<div class="kv"><div class="k">{_esc(k)}</div><div class="v">{_esc(v)}</div></div>'
        for k, v in meta_items
    )

    flight_rows = "".join(
        f"<tr><td><code>{_esc(f['flight_id'])}</code></td><td>{_esc(f['client'])}</td>"
        f"<td>{_esc(f['repo'])}</td><td>{_esc(f['branch'])}</td><td>{_esc(f['username'])}</td>"
        f"<td>{_esc(f['started_at'])}</td><td>{_esc(f['ended_at'])}</td>"
        f"<td>{f['events']}</td><td>{f['errors']}</td></tr>"
        for f in sections["flights"]
    ) or "<tr><td colspan='9'>No flights in scope.</td></tr>"

    timeline_rows: list[str] = []
    for rec in events:
        payload_html = (
            "<em>[Payload omitted - proof-only export]</em>"
            if rec.get("payload_omitted")
            else f"<details><summary>{_esc(_event_summary_text(rec))}</summary>"
                 f"<pre>{_esc(json.dumps(rec.get('payload'), indent=2, sort_keys=True))}</pre></details>"
        )
        redactions = (rec.get("meta") or {}).get("redactions", 0)
        red_badge = f' <span class="badge warn">redacted:{redactions}</span>' if redactions else ""
        timeline_rows.append(
            f"<tr><td>{rec.get('seq')}</td><td><code>{_esc(rec.get('ts'))}</code></td>"
            f"<td><code>{_esc(rec.get('flight_id'))}</code></td>"
            f"<td><code>{_esc(rec.get('kind'))}</code>{red_badge}</td>"
            f"<td>{_esc(rec.get('actor'))}</td><td>{payload_html}</td>"
            f"<td><code>{_esc(str(rec.get('chain_hash') or '')[:12])}</code></td></tr>"
        )
    timeline_html = "".join(timeline_rows) or "<tr><td colspan='7'>No events in scope.</td></tr>"

    shield_card = ""
    if shield_events:
        sh_rows = "".join(
            f"<tr><td><code>{_esc(ev.get('ts', '-'))}</code></td><td>{_esc(ev.get('client', '-'))}</td>"
            f"<td>{_esc(ev.get('surface', '-'))}</td><td>{_esc(ev.get('action', '-'))}</td>"
            f"<td>{_esc(ev.get('category', '-'))}</td><td><code>{_esc(ev.get('rule_id', '-'))}</code></td>"
            f"<td>{_esc(ev.get('repo', '-'))}</td></tr>"
            for ev in shield_events
        )
        shield_card = (
            '<section class="card"><h2>Correlated Shield Events (External Read-Only)</h2>'
            "<table><thead><tr><th>Time</th><th>Client</th><th>Surface</th><th>Action</th>"
            "<th>Category</th><th>Rule</th><th>Repo</th></tr></thead>"
            f"<tbody>{sh_rows}</tbody></table></section>"
        )

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>PromptSuite Flightlog Report</title>
<style>{_HTML_CSS}</style>
</head>
<body>
<main>
  <section class="card">
    <h1>PromptSuite Flightlog Evidence Report <span class="badge {badge_cls}">{_esc(badge_txt)}</span> {mode_badge}</h1>
    <div class="meta">{meta_html}</div>
  </section>
  <section class="card">
    <h2>Flights</h2>
    <table>
      <thead><tr><th>Flight</th><th>Client</th><th>Repo</th><th>Branch</th><th>User</th><th>Started</th><th>Ended</th><th>Events</th><th>Errors</th></tr></thead>
      <tbody>{flight_rows}</tbody>
    </table>
  </section>
  <section class="card">
    <h2>Chronological Event Timeline</h2>
    <table>
      <thead><tr><th>Seq</th><th>Time</th><th>Flight</th><th>Kind</th><th>Actor</th><th>Payload</th><th>Chain</th></tr></thead>
      <tbody>{timeline_html}</tbody>
    </table>
  </section>
  {shield_card}
</main>
</body>
</html>
"""
