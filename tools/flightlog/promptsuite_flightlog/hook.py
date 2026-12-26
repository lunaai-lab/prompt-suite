"""Claude Code and GitHub Copilot hook handler for PromptSuite Flightlog.

Fail-open by default (logs to 0600 errors.log, sets a pending gap marker so the next
successful hook writes a visible `recorder_gap` event, and exits 0), with opt-in
`fail_closed` mode to block prompts/tools if the flight recorder cannot safely persist.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from . import anchor, config, filelock, gitinfo, ledger, redact

_CLAUDE_WRITE_TOOLS = frozenset({"Write", "Edit", "MultiEdit", "NotebookEdit"})
_COPILOT_WRITE_TOOLS = frozenset({"create", "edit", "write_file"})
_MAX_TRANSCRIPT_LINE = 2 * 1024 * 1024
_MAX_TRANSCRIPT_CHUNK_BYTES = 4 * 1024 * 1024
_MAX_PENDING_HASHES = 200


def _state_lock_path() -> Path:
    return config.data_dir() / "state.lock"


def _load_state() -> dict[str, Any]:
    path = config.state_path()
    empty: dict[str, Any] = {"transcript_offsets": {}, "pending_file_hashes": {}, "pending_gap": None}
    if not path.is_file():
        return empty
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty
    if not isinstance(parsed, dict):
        return empty
    return {
        "transcript_offsets": dict(parsed.get("transcript_offsets") or {}),
        "pending_file_hashes": dict(parsed.get("pending_file_hashes") or {}),
        "pending_gap": parsed.get("pending_gap"),
    }


def _save_state(state: dict[str, Any]) -> None:
    config.ensure_dirs()
    hashes = state.get("pending_file_hashes")
    if isinstance(hashes, dict) and len(hashes) > _MAX_PENDING_HASHES:
        keys = list(hashes.keys())[-_MAX_PENDING_HASHES:]
        state["pending_file_hashes"] = {k: hashes[k] for k in keys}
    config.atomic_write_text(config.state_path(), json.dumps(state, sort_keys=True) + "\n", mode=0o600)


def _record_gap_marker(context: str, detail: str) -> None:
    try:
        config.ensure_dirs()
        detail, _ = redact.scrub_text(detail)
        with filelock.locked(_state_lock_path()):
            st = _load_state()
            st["pending_gap"] = {"at": config.now_iso(), "context": context, "detail": detail[:240]}
            _save_state(st)
    except BaseException:
        pass


def _flush_pending_gap(cfg: dict[str, Any]) -> None:
    if not config.state_path().is_file():
        return
    with filelock.locked(_state_lock_path()):
        st = _load_state()
        gap = st.get("pending_gap")
        if not isinstance(gap, dict):
            return
        st["pending_gap"] = None
        _save_state(st)
    ledger.append_event(
        flight_id="system",
        client="flightlog",
        kind="recorder_gap",
        actor="system",
        payload={
            "gap_at": gap.get("at"),
            "gap_context": gap.get("context"),
            "detail": gap.get("detail"),
        },
        cfg=cfg,
    )


def _extract_file_path(tool_input: dict[str, Any]) -> str | None:
    for key in ("file_path", "path", "filePath"):
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _parse_copilot_args(raw_args: Any) -> dict[str, Any]:
    if isinstance(raw_args, dict):
        return raw_args
    if isinstance(raw_args, str) and raw_args.strip():
        try:
            parsed = json.loads(raw_args)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            return {"raw": raw_args}
    return {}


def _consume_claude_transcript(
    transcript_path: str,
    *,
    flight_id: str,
    repo_meta: dict[str, Any],
    cfg: dict[str, Any],
) -> None:
    tp = Path(transcript_path)
    if not tp.is_file():
        return
    with filelock.locked(_state_lock_path()):
        st = _load_state()
        offsets = st["transcript_offsets"]
        offset = int(offsets.get(transcript_path, 0) or 0)
        size = tp.stat().st_size
        if size < offset:
            offset = 0
        if size == offset:
            return
        with tp.open("rb") as fh:
            fh.seek(offset)
            chunk = fh.read(_MAX_TRANSCRIPT_CHUNK_BYTES)
        advance = len(chunk)
        if offset + len(chunk) < size:
            # Mid-file chunk: keep only whole lines. A single line longer than the
            # chunk limit is skipped so the reader never stalls on it.
            nl = chunk.rfind(b"\n")
            if nl != -1:
                chunk = chunk[: nl + 1]
                advance = len(chunk)
            else:
                chunk = b""
        new_offset = offset + advance
        offsets[transcript_path] = new_offset
        _save_state(st)

    limits = config.preset_limits(cfg)
    salt = config.get_salt()
    for raw_line in chunk.decode("utf-8", "replace").splitlines():
        if not raw_line.strip() or len(raw_line) > _MAX_TRANSCRIPT_LINE:
            continue
        try:
            entry = json.loads(raw_line)
        except ValueError:
            continue
        if not isinstance(entry, dict) or entry.get("type") != "assistant":
            continue
        msg = entry.get("message")
        if not isinstance(msg, dict):
            continue
        model = msg.get("model")
        if model == "<synthetic>":
            continue
        texts: list[str] = []
        tools: list[str] = []
        for block in msg.get("content") or []:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "text" and isinstance(block.get("text"), str):
                texts.append(block["text"])
            elif btype == "tool_use" and isinstance(block.get("name"), str):
                tools.append(block["name"])
        raw_usage = msg.get("usage")
        usage: dict[str, Any] = raw_usage if isinstance(raw_usage, dict) else {}
        raw_payload: dict[str, Any] = {
            "response": "\n".join(texts),
            "model": model,
            "stop_reason": msg.get("stop_reason"),
            "tool_uses": tools,
            "input_tokens": int(usage.get("input_tokens") or 0),
            "output_tokens": int(usage.get("output_tokens") or 0),
        }
        prepared, redactions, truncated = redact.prepare_payload(
            raw_payload, max_bytes=limits["max_payload_bytes"], salt=salt
        )
        ledger.append_event(
            flight_id=flight_id,
            client="claude-code",
            kind="assistant_turn",
            actor="assistant",
            meta={
                "repo": repo_meta["repo"],
                "branch": repo_meta["branch"],
                "redactions": redactions,
                "truncated": truncated,
            },
            payload=prepared,
            cfg=cfg,
        )


def _record_git_checkpoint(
    *,
    flight_id: str,
    client: str,
    cwd: str | None,
    stage: str,
    cfg: dict[str, Any],
) -> None:
    if not cfg.get("git_checkpoints", True):
        return
    limits = config.preset_limits(cfg)
    snap = gitinfo.git_checkpoint(cwd, include_diff=bool(limits["capture_diffs"]))
    snap["stage"] = stage
    snap["event"] = stage
    prepared, redactions, truncated = redact.prepare_payload(
        snap, max_bytes=limits["max_payload_bytes"], salt=config.get_salt()
    )
    ledger.append_event(
        flight_id=flight_id,
        client=client,
        kind="git_checkpoint",
        actor="system",
        meta={
            "repo": snap["repo"],
            "branch": snap["branch"],
            "redactions": redactions + int(snap.get("diff_redactions") or 0),
            "truncated": truncated or bool(snap.get("diff_truncated")),
        },
        payload=prepared,
        cfg=cfg,
    )


def _stash_before_hash(key: str, info: dict[str, Any]) -> None:
    with filelock.locked(_state_lock_path()):
        st = _load_state()
        st["pending_file_hashes"][key] = info
        _save_state(st)


def _pop_before_hash(key: str) -> dict[str, Any] | None:
    with filelock.locked(_state_lock_path()):
        st = _load_state()
        val = st["pending_file_hashes"].pop(key, None)
        _save_state(st)
        return val if isinstance(val, dict) else None


def _handle_event(
    *,
    client: str,
    event: str,
    flight_id: str,
    cwd: str | None,
    payload: dict[str, Any],
    cfg: dict[str, Any],
) -> None:
    _flush_pending_gap(cfg)
    repo_meta = gitinfo.read_git_meta(cwd)
    limits = config.preset_limits(cfg)
    salt = config.get_salt()
    base_meta: dict[str, Any] = {"repo": repo_meta["repo"], "branch": repo_meta["branch"], "hook_event": event}
    raw_p: dict[str, Any]

    if event in ("SessionStart", "sessionStart"):
        prepared, red, trunc = redact.prepare_payload(
            {"event": event, "cwd": cwd, "repo": repo_meta["repo"], "branch": repo_meta["branch"]},
            max_bytes=limits["max_payload_bytes"],
            salt=salt,
        )
        ledger.append_event(
            flight_id=flight_id,
            client=client,
            kind="session_start",
            actor="system",
            meta={**base_meta, "redactions": red, "truncated": trunc},
            payload=prepared,
            cfg=cfg,
        )
        _record_git_checkpoint(flight_id=flight_id, client=client, cwd=cwd, stage="session_start", cfg=cfg)
        return

    if event in ("UserPromptSubmit", "userPromptSubmitted"):
        prompt_text = payload.get("prompt")
        raw_p = {"prompt": prompt_text if isinstance(prompt_text, str) else ""}
        prepared, red, trunc = redact.prepare_payload(raw_p, max_bytes=limits["max_payload_bytes"], salt=salt)
        ledger.append_event(
            flight_id=flight_id,
            client=client,
            kind="user_prompt",
            actor="user",
            meta={**base_meta, "redactions": red, "truncated": trunc},
            payload=prepared,
            cfg=cfg,
        )
        return

    if event in ("PreToolUse", "preToolUse"):
        tool_name = str(payload.get("tool_name") or payload.get("toolName") or "")
        raw_input = payload.get("tool_input")
        tool_input: dict[str, Any] = (
            raw_input if isinstance(raw_input, dict) else _parse_copilot_args(payload.get("toolArgs"))
        )
        is_write = tool_name in _CLAUDE_WRITE_TOOLS or tool_name.lower() in _COPILOT_WRITE_TOOLS
        fpath = _extract_file_path(tool_input)
        raw_p = {"tool_name": tool_name, "tool_input": tool_input}
        if fpath:
            raw_p["file_path"] = fpath
        if is_write and fpath:
            fhash = gitinfo.hash_workspace_file(fpath, cwd)
            if fhash.get("outside_workspace"):
                raw_p["outside_workspace"] = True
            else:
                raw_p["before_sha256"] = fhash["sha256"]
                raw_p["size"] = fhash["size"]
                key = str(payload.get("tool_use_id") or f"{flight_id}:{tool_name}:{fpath}")
                _stash_before_hash(key, fhash)
        prepared, red, trunc = redact.prepare_payload(raw_p, max_bytes=limits["max_payload_bytes"], salt=salt)
        ledger.append_event(
            flight_id=flight_id,
            client=client,
            kind="tool_pre",
            actor="assistant",
            meta={**base_meta, "tool_name": tool_name, "redactions": red, "truncated": trunc},
            payload=prepared,
            cfg=cfg,
        )
        return

    if event in ("PostToolUse", "PostToolUseFailure", "postToolUse"):
        tool_name = str(payload.get("tool_name") or payload.get("toolName") or "")
        raw_input = payload.get("tool_input")
        tool_input = raw_input if isinstance(raw_input, dict) else _parse_copilot_args(payload.get("toolArgs"))
        fpath = _extract_file_path(tool_input)
        is_err = event == "PostToolUseFailure" or bool(payload.get("error") or payload.get("is_error"))
        raw_p = {
            "tool_name": tool_name,
            "tool_input": tool_input,
            "tool_output": payload.get("tool_response") or payload.get("toolResult") or payload.get("error"),
            "status": "error" if is_err else "ok",
        }
        if fpath:
            raw_p["file_path"] = fpath
            key = str(payload.get("tool_use_id") or f"{flight_id}:{tool_name}:{fpath}")
            before = _pop_before_hash(key)
            if before is not None:
                after = gitinfo.hash_workspace_file(fpath, cwd)
                raw_p["before_sha256"] = before.get("sha256")
                raw_p["after_sha256"] = after.get("sha256")
                raw_p["changed"] = before.get("sha256") != after.get("sha256")
        prepared, red, trunc = redact.prepare_payload(raw_p, max_bytes=limits["max_payload_bytes"], salt=salt)
        ledger.append_event(
            flight_id=flight_id,
            client=client,
            kind="tool_error" if is_err else "tool_post",
            actor="tool",
            meta={**base_meta, "tool_name": tool_name, "redactions": red, "truncated": trunc},
            payload=prepared,
            cfg=cfg,
        )
        return

    if event in ("SubagentStart", "SubagentStop"):
        raw_p = {
            "event": event,
            "subagent_id": payload.get("agent_id") or payload.get("subagent_id"),
            "subagent_type": payload.get("agent_type") or payload.get("subagent_type"),
        }
        prepared, red, trunc = redact.prepare_payload(raw_p, max_bytes=limits["max_payload_bytes"], salt=salt)
        ledger.append_event(
            flight_id=flight_id,
            client=client,
            kind="subagent_start" if event == "SubagentStart" else "subagent_stop",
            actor="assistant",
            meta={**base_meta, "redactions": red, "truncated": trunc},
            payload=prepared,
            cfg=cfg,
        )
        return

    if event in ("Stop", "StopFailure", "agentStop", "errorOccurred"):
        tpath = payload.get("transcript_path")
        if client == "claude-code" and isinstance(tpath, str) and tpath:
            _consume_claude_transcript(tpath, flight_id=flight_id, repo_meta=repo_meta, cfg=cfg)
        is_err = event in ("StopFailure", "errorOccurred")
        raw_p = {
            "event": event,
            "status": "error" if is_err else "done",
            "error_type": payload.get("error") or payload.get("error_type"),
            "reason": payload.get("reason") or payload.get("stop_reason"),
        }
        prepared, red, trunc = redact.prepare_payload(raw_p, max_bytes=limits["max_payload_bytes"], salt=salt)
        ledger.append_event(
            flight_id=flight_id,
            client=client,
            kind="turn_error" if is_err else "turn_stop",
            actor="system",
            meta={**base_meta, "redactions": red, "truncated": trunc},
            payload=prepared,
            cfg=cfg,
        )
        _record_git_checkpoint(flight_id=flight_id, client=client, cwd=cwd, stage=event, cfg=cfg)
        return

    if event in ("SessionEnd", "sessionEnd"):
        tpath = payload.get("transcript_path")
        if client == "claude-code" and isinstance(tpath, str) and tpath:
            _consume_claude_transcript(tpath, flight_id=flight_id, repo_meta=repo_meta, cfg=cfg)
        _record_git_checkpoint(flight_id=flight_id, client=client, cwd=cwd, stage="session_end", cfg=cfg)
        prepared, red, trunc = redact.prepare_payload(
            {"event": event, "reason": payload.get("reason"), "status": "closed"},
            max_bytes=limits["max_payload_bytes"],
            salt=salt,
        )
        ledger.append_event(
            flight_id=flight_id,
            client=client,
            kind="session_end",
            actor="system",
            meta={**base_meta, "redactions": red, "truncated": trunc},
            payload=prepared,
            cfg=cfg,
        )
        anchor.write_anchor(push=True, cfg=cfg)


def _fail_closed_response(client: str, event: str | None) -> dict[str, Any] | None:
    msg = "PromptSuite Flightlog encountered a recording error and fail_closed is enabled (see errors.log)."
    if client == "claude":
        if event == "PreToolUse":
            return {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": msg,
                }
            }
        if event == "UserPromptSubmit":
            return {"decision": "block", "reason": msg}
        return None
    if client == "copilot" and event in ("userPromptSubmitted", "preToolUse"):
        return {"permissionDecision": "deny", "permissionDecisionReason": msg}
    return None


def run_hook(argv: list[str], stdin_text: str | None = None) -> int:
    """Entrypoint for `python -m promptsuite_flightlog hook <claude|copilot> [event]`. Always exits 0."""
    raw_client = argv[0] if argv else ""
    event_hint = argv[1] if len(argv) > 1 else None
    try:
        if config.env_bypass():
            return 0
        cfg = config.load_config()
        if not cfg.get("enabled"):
            return 0
        raw = sys.stdin.read() if stdin_text is None else stdin_text
        if not raw.strip():
            return 0
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            return 0
        if raw_client == "claude":
            event = str(payload.get("hook_event_name") or event_hint or "")
            client_name = "claude-code"
            flight_id = str(payload.get("session_id") or "claude-default")
        elif raw_client == "copilot":
            event = str(event_hint or payload.get("hookEventName") or payload.get("event") or "")
            client_name = "copilot-cli"
            flight_id = str(payload.get("sessionId") or payload.get("session_id") or "copilot-default")
        else:
            return 0
        if not event:
            return 0
        event_hint = event
        cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else None
        _handle_event(
            client=client_name,
            event=event,
            flight_id=flight_id,
            cwd=cwd,
            payload=payload,
            cfg=cfg,
        )
    except BaseException as exc:  # noqa: BLE001 - hook never exits non-zero
        config.log_error(f"hook:{raw_client or 'unknown'}", exc)
        _record_gap_marker(f"hook:{raw_client}:{event_hint or ''}", repr(exc))
        try:
            cfg = config.load_config()
            if cfg.get("fail_closed") and not config.env_bypass():
                resp = _fail_closed_response(raw_client, event_hint)
                if resp is not None:
                    sys.stdout.write(json.dumps(resp) + "\n")
                    sys.stdout.flush()
        except BaseException:
            pass
    return 0
