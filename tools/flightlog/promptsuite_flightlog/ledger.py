"""Append-only segmented JSONL hash-chain ledger, pins, ring-buffer retention, and SQLite index."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import sqlite3
import sys
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import config, filelock, redact

GENESIS = "0" * 64
RECORD_VERSION = 1
NOTE_MAX_BYTES = 16384
_SEG_RE = re.compile(r"^seg-(\d{6})\.jsonl$")

_INDEX_SCHEMA = """
CREATE TABLE IF NOT EXISTS flights (
  flight_id   TEXT PRIMARY KEY,
  client      TEXT NOT NULL,
  repo        TEXT,
  branch      TEXT,
  username    TEXT,
  started_at  TEXT NOT NULL,
  ended_at    TEXT NOT NULL,
  event_count INTEGER NOT NULL DEFAULT 0,
  tool_count  INTEGER NOT NULL DEFAULT 0,
  error_count INTEGER NOT NULL DEFAULT 0,
  status      TEXT NOT NULL DEFAULT 'open',
  pinned      INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS events (
  seq          INTEGER PRIMARY KEY,
  segment      TEXT NOT NULL,
  event_id     TEXT NOT NULL UNIQUE,
  flight_id    TEXT NOT NULL,
  ts           TEXT NOT NULL,
  client       TEXT NOT NULL,
  kind         TEXT NOT NULL,
  actor        TEXT NOT NULL,
  repo         TEXT,
  tool_name    TEXT,
  status       TEXT,
  summary      TEXT,
  search_text  TEXT,
  tags_json    TEXT,
  payload_hash TEXT NOT NULL,
  event_hash   TEXT NOT NULL,
  chain_hash   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_events_flight ON events(flight_id, seq);
CREATE INDEX IF NOT EXISTS ix_events_ts ON events(ts);
CREATE INDEX IF NOT EXISTS ix_events_kind ON events(kind);
CREATE TABLE IF NOT EXISTS file_touches (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  seq           INTEGER NOT NULL,
  flight_id     TEXT NOT NULL,
  ts            TEXT NOT NULL,
  path          TEXT NOT NULL,
  tool_name     TEXT,
  phase         TEXT,
  before_sha256 TEXT,
  after_sha256  TEXT
);
CREATE INDEX IF NOT EXISTS ix_files_flight ON file_touches(flight_id, seq);
CREATE INDEX IF NOT EXISTS ix_files_path ON file_touches(path);
"""


def canonical_json(obj: Any) -> str:
    """Deterministic ASCII JSON serialization without insignificant whitespace."""
    return json.dumps(obj, sort_keys=True, ensure_ascii=True, separators=(",", ":"))


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def compute_payload_hash(payload: dict[str, Any]) -> str:
    return sha256_text(canonical_json(payload))


def compute_event_hash(rec: dict[str, Any]) -> str:
    envelope = [
        rec["v"],
        rec["seq"],
        rec["ts"],
        rec["event_id"],
        rec["flight_id"],
        rec["client"],
        rec["kind"],
        rec["actor"],
        rec["meta"],
        rec["payload_hash"],
    ]
    return sha256_text(canonical_json(envelope))


def compute_chain_hash(prev_hash: str, event_hash: str) -> str:
    return hashlib.sha256(f"{prev_hash}\n{event_hash}".encode("ascii")).hexdigest()


def _parse_iso(ts: str | None) -> datetime | None:
    if not isinstance(ts, str) or not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


def list_segments() -> list[Path]:
    """Return all segment JSONL paths in ascending numeric order."""
    seg_dir = config.segments_dir()
    if not seg_dir.is_dir():
        return []
    found: list[tuple[int, Path]] = []
    for entry in seg_dir.iterdir():
        m = _SEG_RE.match(entry.name)
        if m and entry.is_file():
            found.append((int(m.group(1)), entry))
    found.sort(key=lambda item: item[0])
    return [p for _, p in found]


def _segment_num(path: Path) -> int:
    m = _SEG_RE.match(path.name)
    return int(m.group(1)) if m else 0


def _segment_path(num: int) -> Path:
    return config.segments_dir() / f"seg-{num:06d}.jsonl"


def read_checkpoints() -> list[dict[str, Any]]:
    """Read pruning checkpoints from checkpoints.jsonl."""
    path = config.checkpoints_path()
    if not path.is_file():
        return []
    out: list[dict[str, Any]] = []
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return out
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict) and "pruned_through_seq" in obj and "chain_hash" in obj:
            out.append(obj)
    return out


def _append_checkpoint(entry: dict[str, Any]) -> None:
    config.ensure_dirs()
    path = config.checkpoints_path()
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
    fd = os.open(str(path), flags, 0o600)
    try:
        if sys.platform != "win32":
            os.fchmod(fd, 0o600)
        os.write(fd, (canonical_json(entry) + "\n").encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)


def _tail_last_record(path: Path) -> dict[str, Any] | None:
    try:
        with path.open("rb") as fh:
            size = fh.seek(0, os.SEEK_END)
            if size == 0:
                return None
            window = min(size, 64 * 1024)
            fh.seek(size - window)
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        s = line.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
        except ValueError:
            continue
        if isinstance(obj, dict) and "seq" in obj and "chain_hash" in obj:
            return obj
    return None


def _read_segment_records(path: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            s = line.strip()
            if not s:
                continue
            obj = json.loads(s)
            if isinstance(obj, dict):
                out.append(obj)
    return out


def iter_all_records() -> list[tuple[str, dict[str, Any]]]:
    """Read `(segment_name, record)` pairs across all segments in order."""
    items: list[tuple[str, dict[str, Any]]] = []
    for seg in list_segments():
        for rec in _read_segment_records(seg):
            items.append((seg.name, rec))
    return items


def _latest_chain_state_locked() -> tuple[int, str]:
    for seg in reversed(list_segments()):
        rec = _tail_last_record(seg)
        if rec is not None:
            return int(rec["seq"]), str(rec["chain_hash"])
    cps = read_checkpoints()
    if cps:
        last = cps[-1]
        return int(last["pruned_through_seq"]), str(last["chain_hash"])
    return 0, GENESIS


def ledger_head() -> tuple[int, str]:
    """Return `(last_seq, last_chain_hash)` across segments/checkpoints."""
    segs = list_segments()
    for seg in reversed(segs):
        rec = _tail_last_record(seg)
        if rec is not None:
            return int(rec["seq"]), str(rec["chain_hash"])
    cps = read_checkpoints()
    if cps:
        last = cps[-1]
        return int(last["pruned_through_seq"]), str(last["chain_hash"])
    return 0, GENESIS


# ---- pins / legal hold -----------------------------------------------------


def load_pins() -> dict[str, Any]:
    """Load `pins.json` containing pinned flights and tags."""
    path = config.pins_path()
    empty: dict[str, Any] = {"flights": {}, "tags": {}}
    if not path.is_file():
        return empty
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty
    if not isinstance(parsed, dict):
        return empty
    flights = parsed.get("flights")
    tags = parsed.get("tags")
    return {
        "flights": dict(flights) if isinstance(flights, dict) else {},
        "tags": dict(tags) if isinstance(tags, dict) else {},
    }


def save_pins(pins: dict[str, Any]) -> None:
    config.ensure_dirs()
    config.atomic_write_text(
        config.pins_path(),
        json.dumps(pins, indent=2, sort_keys=True) + "\n",
        mode=0o600,
    )


def _flight_tags_set(rec: dict[str, Any]) -> set[str]:
    meta = rec.get("meta")
    if not isinstance(meta, dict):
        return set()
    tags = meta.get("tags")
    if isinstance(tags, list):
        return {str(t) for t in tags if isinstance(t, str)}
    return set()


# ---- SQLite index ----------------------------------------------------------


def _precreate_private(target: Path) -> None:
    """Create a new database file as 0600 before SQLite opens it (POSIX only)."""
    if sys.platform != "win32" and not target.exists():
        fd = os.open(str(target), os.O_CREAT | os.O_RDWR | getattr(os, "O_CLOEXEC", 0), 0o600)
        os.close(fd)


def _open_rw_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    _precreate_private(db_path)
    conn = sqlite3.connect(str(db_path), timeout=5.0)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.executescript(_INDEX_SCHEMA)
        if sys.platform != "win32":
            for candidate in (db_path, Path(f"{db_path}-wal"), Path(f"{db_path}-shm")):
                with contextlib.suppress(OSError):
                    os.chmod(candidate, 0o600)
        return conn
    except BaseException:
        conn.close()
        raise


def _open_ro_db(db_path: Path) -> sqlite3.Connection | None:
    if not db_path.is_file():
        return None
    try:
        return sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True, timeout=2.0)
    except sqlite3.Error:
        return None


def _as_dict(val: Any) -> dict[str, Any]:
    return val if isinstance(val, dict) else {}


def _summarize_record(rec: dict[str, Any]) -> tuple[str | None, str | None, str, str]:
    """Return `(tool_name, status, summary, search_text)` from a canonical event record."""
    kind = str(rec.get("kind") or "")
    payload = _as_dict(rec.get("payload"))
    meta = _as_dict(rec.get("meta"))
    tool_name = payload.get("tool_name") or meta.get("tool_name")
    tool_s = str(tool_name) if isinstance(tool_name, str) and tool_name else None
    status = payload.get("status") or meta.get("status")
    status_s = str(status) if isinstance(status, str) and status else None

    parts: list[str] = [kind]
    for key in ("text", "prompt", "response", "message", "reason", "command", "file_path", "error_type", "branch"):
        val = payload.get(key)
        if isinstance(val, str) and val:
            parts.append(val[:400])
    if tool_s:
        parts.append(tool_s)
    summary = " | ".join(parts[1:3])[:240] if len(parts) > 1 else kind
    search_text = " ".join(parts)[:2000]
    return tool_s, status_s, summary, search_text


def _index_record(conn: sqlite3.Connection, seg_name: str, rec: dict[str, Any], pinned_flights: set[str]) -> None:
    seq = int(rec["seq"])
    fid = str(rec["flight_id"])
    ts = str(rec["ts"])
    client = str(rec["client"])
    kind = str(rec["kind"])
    actor = str(rec["actor"])
    meta = _as_dict(rec.get("meta"))
    payload = _as_dict(rec.get("payload"))
    repo = meta.get("repo") or payload.get("repo")
    branch = meta.get("branch") or payload.get("branch")
    username = meta.get("username")
    tool_name, status, summary, search_text = _summarize_record(rec)
    raw_tags = meta.get("tags")
    tags = raw_tags if isinstance(raw_tags, list) else []

    conn.execute(
        """INSERT OR REPLACE INTO events
           (seq, segment, event_id, flight_id, ts, client, kind, actor, repo,
            tool_name, status, summary, search_text, tags_json, payload_hash, event_hash, chain_hash)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            seq,
            seg_name,
            str(rec["event_id"]),
            fid,
            ts,
            client,
            kind,
            actor,
            str(repo) if repo else None,
            tool_name,
            status,
            summary,
            search_text,
            json.dumps(tags),
            str(rec["payload_hash"]),
            str(rec["event_hash"]),
            str(rec["chain_hash"]),
        ),
    )

    is_tool = 1 if kind in {"tool_pre", "tool_post", "tool_error"} else 0
    is_err = 1 if (kind in {"tool_error", "turn_error", "error", "recorder_gap"} or status == "error") else 0
    flight_status = "closed" if kind in {"session_end", "flight_end"} else ("error" if is_err else "open")
    pinned = 1 if fid in pinned_flights else 0

    existing = conn.execute("SELECT status, pinned FROM flights WHERE flight_id=?", (fid,)).fetchone()
    if existing is None:
        conn.execute(
            """INSERT INTO flights
               (flight_id, client, repo, branch, username, started_at, ended_at,
                event_count, tool_count, error_count, status, pinned)
               VALUES (?,?,?,?,?,?,?,1,?,?,?,?)""",
            (fid, client, repo, branch, username, ts, ts, is_tool, is_err, flight_status, pinned),
        )
    else:
        next_status = "closed" if flight_status == "closed" else existing[0]
        next_pinned = max(pinned, int(existing[1]))
        if kind == "pin_added":
            next_pinned = 1
        elif kind == "pin_removed":
            next_pinned = 1 if fid in pinned_flights else 0
        conn.execute(
            """UPDATE flights
               SET repo=COALESCE(?, repo),
                   branch=COALESCE(?, branch),
                   username=COALESCE(?, username),
                   ended_at=?,
                   event_count=event_count+1,
                   tool_count=tool_count+?,
                   error_count=error_count+?,
                   status=?,
                   pinned=?
               WHERE flight_id=?""",
            (repo, branch, username, ts, is_tool, is_err, next_status, next_pinned, fid),
        )

    fpath = payload.get("file_path")
    if isinstance(fpath, str) and fpath and (
        payload.get("before_sha256") or payload.get("after_sha256") or kind in {"tool_pre", "tool_post", "file_touch"}
    ):
        phase = "post" if "after_sha256" in payload or kind == "tool_post" else "pre"
        conn.execute(
            """INSERT INTO file_touches
               (seq, flight_id, ts, path, tool_name, phase, before_sha256, after_sha256)
               VALUES (?,?,?,?,?,?,?,?)""",
            (
                seq,
                fid,
                ts,
                fpath,
                tool_name,
                phase,
                payload.get("before_sha256"),
                payload.get("after_sha256"),
            ),
        )


def _rebuild_index_unlocked() -> dict[str, Any]:
    config.ensure_dirs()
    db_path = config.index_db_path()
    pins = load_pins()
    pinned_flights = set(pins["flights"].keys())
    fd, tmp_name = tempfile.mkstemp(dir=str(db_path.parent), prefix=".index-", suffix=".db")
    os.close(fd)
    tmp_path = Path(tmp_name)
    count = 0
    try:
        conn = _open_rw_db(tmp_path)
        try:
            with conn:
                for seg in list_segments():
                    for rec in _read_segment_records(seg):
                        _index_record(conn, seg.name, rec, pinned_flights)
                        count += 1
        finally:
            conn.close()
        if sys.platform != "win32":
            os.chmod(tmp_path, 0o600)
        for suffix in ("-wal", "-shm"):
            with contextlib.suppress(OSError):
                db_path.with_name(db_path.name + suffix).unlink()
        os.replace(tmp_path, db_path)
    finally:
        if tmp_path.exists():
            with contextlib.suppress(OSError):
                tmp_path.unlink()
    return {"events_indexed": count, "db_path": str(db_path)}


def reindex() -> dict[str, Any]:
    """Rebuild SQLite index.db atomically from canonical JSONL segments."""
    config.ensure_dirs()
    with filelock.locked(config.lock_path()):
        return _rebuild_index_unlocked()


def _index_healthy(db_path: Path) -> bool:
    conn = _open_ro_db(db_path)
    if conn is None:
        return False
    try:
        conn.execute("SELECT COUNT(*) FROM events").fetchone()
        conn.execute("SELECT COUNT(*) FROM flights").fetchone()
        return True
    except sqlite3.Error:
        return False
    finally:
        conn.close()


def _ensure_index_conn() -> sqlite3.Connection:
    db_path = config.index_db_path()
    if not _index_healthy(db_path):
        reindex()
    conn = _open_ro_db(db_path)
    if conn is None:  # pragma: no cover - guarded by reindex
        raise RuntimeError("unable to open index.db")
    return conn


# ---- append & ring-buffer rotation -----------------------------------------


def _write_record_locked(
    *,
    seg_path: Path,
    seq: int,
    prev_hash: str,
    ts: str,
    flight_id: str,
    client: str,
    kind: str,
    actor: str,
    meta: dict[str, Any],
    payload: dict[str, Any],
) -> dict[str, Any]:
    payload_hash = compute_payload_hash(payload)
    rec: dict[str, Any] = {
        "v": RECORD_VERSION,
        "seq": seq,
        "ts": ts,
        "event_id": uuid.uuid4().hex[:16],
        "flight_id": flight_id,
        "client": client,
        "kind": kind,
        "actor": actor,
        "meta": meta,
        "payload_hash": payload_hash,
        "prev_hash": prev_hash,
        "payload": payload,
    }
    rec["event_hash"] = compute_event_hash(rec)
    rec["chain_hash"] = compute_chain_hash(prev_hash, rec["event_hash"])
    line = canonical_json(rec) + "\n"
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
    fd = os.open(str(seg_path), flags, 0o600)
    try:
        if sys.platform != "win32":
            os.fchmod(fd, 0o600)
        os.write(fd, line.encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)
    return rec


def _best_effort_index(seg_name: str, rec: dict[str, Any], pinned_flights: set[str]) -> None:
    try:
        conn = _open_rw_db(config.index_db_path())
        try:
            with conn:
                _index_record(conn, seg_name, rec, pinned_flights)
        finally:
            conn.close()
    except sqlite3.Error as exc:
        config.log_error("index_update", exc)


def _segment_summary(seg: Path, pinned_flights: set[str], pinned_tags: set[str]) -> dict[str, Any]:
    records = _read_segment_records(seg)
    size = seg.stat().st_size if seg.exists() else 0
    if not records:
        return {
            "path": seg,
            "name": seg.name,
            "size": size,
            "first_seq": None,
            "last_seq": None,
            "first_prev_hash": None,
            "last_chain_hash": None,
            "last_ts": None,
            "pinned": False,
        }
    pinned = False
    for r in records:
        if str(r.get("flight_id")) in pinned_flights or bool(_flight_tags_set(r) & pinned_tags):
            pinned = True
            break
    last_ts = next(
        (str(r["ts"]) for r in reversed(records) if r.get("kind") != "segment_seal"),
        str(records[-1]["ts"]),
    )
    return {
        "path": seg,
        "name": seg.name,
        "size": size,
        "first_seq": int(records[0]["seq"]),
        "last_seq": int(records[-1]["seq"]),
        "first_prev_hash": str(records[0]["prev_hash"]),
        "last_chain_hash": str(records[-1]["chain_hash"]),
        "last_ts": last_ts,
        "pinned": pinned,
    }


def _prune_segments_locked(
    *,
    max_mb: int | None,
    max_days: int | None,
    dry_run: bool,
) -> dict[str, Any]:
    segs = list_segments()
    if len(segs) <= 1:
        return {
            "dry_run": dry_run,
            "removed_segments": [],
            "freed_bytes": 0,
            "skipped_pinned": 0,
            "checkpoint": None,
        }
    sealed = segs[:-1]
    pins = load_pins()
    pinned_flights = set(pins["flights"].keys())
    pinned_tags = set(pins["tags"].keys())

    infos = [_segment_summary(s, pinned_flights, pinned_tags) for s in sealed]
    active_size = segs[-1].stat().st_size if segs[-1].exists() else 0
    total_bytes = active_size + sum(i["size"] for i in infos)
    cap_bytes = max_mb * 1024 * 1024 if (max_mb is not None and max_mb > 0) else None
    cutoff_dt = (
        datetime.now(timezone.utc) - timedelta(days=max_days)
        if (max_days is not None and max_days > 0)
        else None
    )

    candidates: list[dict[str, Any]] = []
    skipped_pinned = 0
    remaining_bytes = total_bytes
    for info in infos:
        over_age = False
        if cutoff_dt is not None and info["last_ts"]:
            dt = _parse_iso(info["last_ts"])
            if dt is not None and dt < cutoff_dt:
                over_age = True
        over_cap = cap_bytes is not None and remaining_bytes > cap_bytes
        if not over_age and not over_cap:
            continue
        if info["pinned"]:
            skipped_pinned += 1
            continue
        candidates.append(info)
        remaining_bytes -= info["size"]

    freed = sum(c["size"] for c in candidates)
    removed_names = [c["name"] for c in candidates]
    if dry_run or not candidates:
        return {
            "dry_run": dry_run,
            "removed_segments": removed_names,
            "freed_bytes": freed,
            "skipped_pinned": skipped_pinned,
            "checkpoint": None,
        }

    # Group contiguous removed segments so each removed run has a valid bridge checkpoint.
    runs: list[list[dict[str, Any]]] = []
    by_name = {c["name"]: c for c in candidates}
    cur_run: list[dict[str, Any]] = []
    for info in infos:
        if info["name"] in by_name:
            cur_run.append(info)
        elif cur_run:
            runs.append(cur_run)
            cur_run = []
    if cur_run:
        runs.append(cur_run)

    last_cp: dict[str, Any] | None = None
    for run in runs:
        non_empty = [r for r in run if r["last_seq"] is not None]
        if non_empty:
            cp = {
                "at": config.now_iso(),
                "pruned_from_seq": non_empty[0]["first_seq"],
                "pruned_through_seq": non_empty[-1]["last_seq"],
                "prev_hash": non_empty[0]["first_prev_hash"],
                "chain_hash": non_empty[-1]["last_chain_hash"],
                "segments_removed": [r["name"] for r in run],
            }
            _append_checkpoint(cp)
            last_cp = cp
        for r in run:
            Path(r["path"]).unlink(missing_ok=True)

    # Record a retention_prune transparency event into the active ledger.
    seq, prev_hash = _latest_chain_state_locked()
    active_seg = segs[-1]
    prune_rec = _write_record_locked(
        seg_path=active_seg,
        seq=seq + 1,
        prev_hash=prev_hash,
        ts=config.now_iso(),
        flight_id="system",
        client="flightlog",
        kind="retention_prune",
        actor="system",
        meta={"username": config.username(), "hostname": config.hostname()},
        payload={
            "segments_removed": removed_names,
            "freed_bytes": freed,
            "pruned_through_seq": last_cp["pruned_through_seq"] if last_cp else None,
            "checkpoint_hash": last_cp["chain_hash"] if last_cp else None,
        },
    )
    _rebuild_index_unlocked()
    return {
        "dry_run": False,
        "removed_segments": removed_names,
        "freed_bytes": freed,
        "skipped_pinned": skipped_pinned,
        "checkpoint": last_cp,
        "prune_event_seq": prune_rec["seq"],
    }


def prune_segments(
    *, max_mb: int | None = None, max_days: int | None = None, dry_run: bool = True
) -> dict[str, Any]:
    """Prune eligible sealed segments (respecting pinned flights/tags) and emit checkpoints."""
    config.ensure_dirs()
    with filelock.locked(config.lock_path()):
        return _prune_segments_locked(max_mb=max_mb, max_days=max_days, dry_run=dry_run)


def append_event(
    *,
    flight_id: str,
    client: str,
    kind: str,
    actor: str = "system",
    meta: dict[str, Any] | None = None,
    payload: dict[str, Any] | None = None,
    ts: str | None = None,
    cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Append a hash-chained event to the segmented JSONL ledger and update index.db best-effort."""
    config.ensure_dirs()
    cfg = config.load_config() if cfg is None else cfg
    max_seg = int(cfg.get("max_segment_bytes", config.DEFAULT_CONFIG["max_segment_bytes"]))
    ret_mb = int(cfg.get("retention_max_mb", config.DEFAULT_CONFIG["retention_max_mb"]))
    ret_days = int(cfg.get("retention_max_days", config.DEFAULT_CONFIG["retention_max_days"]))

    pins = load_pins()
    pinned_flights = set(pins["flights"].keys())
    clean_meta = redact.scrub_meta(meta or {})
    clean_meta.setdefault("username", config.username())
    clean_meta.setdefault("hostname", config.hostname())
    clean_payload = dict(payload or {})
    event_ts = ts or config.now_iso()

    with filelock.locked(config.lock_path()):
        segs = list_segments()
        seq, prev_hash = _latest_chain_state_locked()
        active = segs[-1] if segs else _segment_path(1)
        if active.exists() and active.stat().st_size >= max_seg:
            seal_rec = _write_record_locked(
                seg_path=active,
                seq=seq + 1,
                prev_hash=prev_hash,
                ts=config.now_iso(),
                flight_id="system",
                client="flightlog",
                kind="segment_seal",
                actor="system",
                meta={"username": config.username(), "hostname": config.hostname()},
                payload={"segment": active.name, "sealed_at_seq": seq + 1},
            )
            _best_effort_index(active.name, seal_rec, pinned_flights)
            seq = int(seal_rec["seq"])
            prev_hash = str(seal_rec["chain_hash"])
            active = _segment_path(_segment_num(active) + 1)

        rec = _write_record_locked(
            seg_path=active,
            seq=seq + 1,
            prev_hash=prev_hash,
            ts=event_ts,
            flight_id=flight_id,
            client=client,
            kind=kind,
            actor=actor,
            meta=clean_meta,
            payload=clean_payload,
        )
        _best_effort_index(active.name, rec, pinned_flights)

        if (ret_mb > 0 or ret_days > 0) and len(list_segments()) > 1:
            _prune_segments_locked(
                max_mb=ret_mb if ret_mb > 0 else None,
                max_days=ret_days if ret_days > 0 else None,
                dry_run=False,
            )
        return rec


def note_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Redact text the user typed for a mark or pin. Kept with every preset, because they asked to store it."""
    return redact.prepare_payload(payload, max_bytes=NOTE_MAX_BYTES, salt=config.get_salt())[0]


def pin_flight(flight_id: str, *, reason: str = "", tag: str | None = None) -> dict[str, Any]:
    """Pin a flight (and optional tag) for legal hold / retention immunity."""
    payload = note_payload({"flight_id": flight_id, "reason": reason, "tag": tag})
    reason = redact.scrub_text(reason)[0]
    pins = load_pins()
    entry = pins["flights"].get(flight_id, {"tags": []})
    tags = list(entry.get("tags") or [])
    if tag and tag not in tags:
        tags.append(tag)
    pins["flights"][flight_id] = {
        "reason": reason,
        "pinned_at": config.now_iso(),
        "tags": tags,
    }
    if tag:
        pins["tags"][tag] = {"reason": reason, "pinned_at": config.now_iso()}
    save_pins(pins)
    meta: dict[str, Any] = {"tags": tags} if tags else {}
    rec = append_event(
        flight_id=flight_id,
        client="flightlog",
        kind="pin_added",
        actor="user",
        meta=meta,
        payload=payload,
    )
    return {"flight_id": flight_id, "pinned": True, "seq": rec["seq"], "tags": tags}


def unpin_flight(flight_id: str) -> dict[str, Any]:
    """Remove legal-hold pin from `flight_id`."""
    pins = load_pins()
    existed = flight_id in pins["flights"]
    pins["flights"].pop(flight_id, None)
    save_pins(pins)
    rec = append_event(
        flight_id=flight_id,
        client="flightlog",
        kind="pin_removed",
        actor="user",
        payload={"flight_id": flight_id, "was_pinned": existed},
    )
    return {"flight_id": flight_id, "pinned": False, "was_pinned": existed, "seq": rec["seq"]}


# ---- verification ----------------------------------------------------------


_REQUIRED_FIELDS = (
    "v",
    "seq",
    "ts",
    "event_id",
    "flight_id",
    "client",
    "kind",
    "actor",
    "meta",
    "payload_hash",
    "prev_hash",
    "event_hash",
    "chain_hash",
)


def verify_ledger(*, anchors: list[dict[str, Any]] | None = None, strict: bool = False) -> dict[str, Any]:
    """Verify the entire segmented JSONL hash chain, checkpoints, and optional external anchors."""
    problems: list[str] = []
    segs = list_segments()
    cps = read_checkpoints()
    cp_by_start: dict[int, dict[str, Any]] = {}
    seq_hashes: dict[int, str] = {}
    max_pruned_seq = 0

    for cp in cps:
        start = cp.get("pruned_from_seq")
        end = cp.get("pruned_through_seq")
        if isinstance(start, int) and isinstance(end, int) and end >= start:
            cp_by_start[start] = cp
            seq_hashes[end] = str(cp.get("chain_hash"))
            if end > max_pruned_seq:
                max_pruned_seq = end

    prev_seq = 0
    prev_chain = GENESIS
    count = 0
    first_seq: int | None = None
    last_seq: int | None = None

    for seg in segs:
        try:
            text = seg.read_text(encoding="utf-8")
        except OSError as exc:
            problems.append(f"{seg.name}: unreadable ({exc})")
            break
        for lineno, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except ValueError as exc:
                problems.append(f"{seg.name}:{lineno}: invalid JSON ({exc})")
                break
            if not isinstance(rec, dict) or any(k not in rec for k in _REQUIRED_FIELDS):
                problems.append(f"{seg.name}:{lineno}: missing required record fields")
                break
            seq = rec["seq"]
            if not isinstance(seq, int) or isinstance(seq, bool):
                problems.append(f"{seg.name}:{lineno}: invalid seq")
                break

            if seq != prev_seq + 1:
                found_cp = cp_by_start.get(prev_seq + 1)
                if (
                    found_cp is not None
                    and found_cp.get("prev_hash") == prev_chain
                    and int(found_cp["pruned_through_seq"]) + 1 == seq
                ):
                    prev_seq = int(found_cp["pruned_through_seq"])
                    prev_chain = str(found_cp["chain_hash"])
                else:
                    problems.append(f"{seg.name}:{lineno}: seq gap ({prev_seq} -> {seq}) without matching checkpoint")
                    break

            if rec["prev_hash"] != prev_chain:
                problems.append(f"{seg.name}:{lineno}: seq {seq} prev_hash mismatch")
                break

            payload = rec.get("payload")
            if not isinstance(payload, dict):
                problems.append(f"{seg.name}:{lineno}: seq {seq} missing payload object")
                break
            if compute_payload_hash(payload) != rec["payload_hash"]:
                problems.append(f"{seg.name}:{lineno}: seq {seq} payload_hash mismatch (record tampered)")
                break
            if compute_event_hash(rec) != rec["event_hash"]:
                problems.append(f"{seg.name}:{lineno}: seq {seq} event_hash mismatch (header tampered)")
                break
            expected_chain = compute_chain_hash(prev_chain, rec["event_hash"])
            if expected_chain != rec["chain_hash"]:
                problems.append(f"{seg.name}:{lineno}: seq {seq} chain_hash mismatch")
                break

            if first_seq is None:
                first_seq = seq
            last_seq = seq
            prev_seq = seq
            prev_chain = expected_chain
            seq_hashes[seq] = expected_chain
            count += 1
        if problems:
            break

    anchors_checked = 0
    max_anchored_seq = 0
    for a in anchors or []:
        anchors_checked += 1
        aseq = a.get("seq")
        ahead = a.get("head")
        if not isinstance(aseq, int) or not isinstance(ahead, str):
            problems.append(f"anchor {a.get('at')}: malformed anchor entry")
            break
        if aseq > max_anchored_seq:
            max_anchored_seq = aseq
        recorded = seq_hashes.get(aseq)
        if recorded is None:
            if aseq > (last_seq or 0):
                problems.append(f"anchor {a.get('at')}: log stops at #{last_seq or 0}, missing anchored #{aseq} (truncated)")
            else:
                problems.append(f"anchor {a.get('at')}: seq #{aseq} not found in log or checkpoints")
            break
        if recorded != ahead:
            problems.append(f"anchor {a.get('at')}: seq #{aseq} hash differs from anchored head (rewritten)")
            break

    if strict and max_pruned_seq > 0 and max_anchored_seq < max_pruned_seq:
        problems.append(
            f"strict mode: pruned history through #{max_pruned_seq} is not covered by any external anchor"
        )

    return {
        "ok": not problems,
        "events": count,
        "segments": len(segs),
        "checkpoints": len(cps),
        "first_seq": first_seq,
        "last_seq": last_seq,
        "head": prev_chain,
        "anchors_checked": anchors_checked,
        "problems": problems,
    }


# ---- query helpers (backed by index.db) ------------------------------------


def list_flights(
    *, days: int | None = None, repo: str | None = None, pinned_only: bool = False, limit: int = 50
) -> list[dict[str, Any]]:
    conn = _ensure_index_conn()
    try:
        clauses: list[str] = []
        params: list[Any] = []
        if days is not None and days > 0:
            since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
            clauses.append("ended_at >= ?")
            params.append(since)
        if repo:
            clauses.append("repo = ?")
            params.append(repo)
        if pinned_only:
            clauses.append("pinned = 1")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            f"SELECT flight_id, client, repo, branch, username, started_at, ended_at, "
            f"event_count, tool_count, error_count, status, pinned FROM flights {where} "
            "ORDER BY ended_at DESC LIMIT ?"
        )
        rows = conn.execute(sql, (*params, limit)).fetchall()
        cols = (
            "flight_id", "client", "repo", "branch", "username", "started_at", "ended_at",
            "event_count", "tool_count", "error_count", "status", "pinned",
        )
        return [dict(zip(cols, row, strict=True)) for row in rows]
    finally:
        conn.close()


def resolve_flight_id(selector: str) -> str | None:
    """Resolve `last` or unique flight ID prefix to full `flight_id`."""
    conn = _ensure_index_conn()
    try:
        if selector == "last":
            row = conn.execute(
                "SELECT flight_id FROM flights WHERE flight_id <> 'system' ORDER BY ended_at DESC LIMIT 1"
            ).fetchone()
            return str(row[0]) if row else None
        exact = conn.execute("SELECT flight_id FROM flights WHERE flight_id=?", (selector,)).fetchone()
        if exact:
            return str(exact[0])
        matches = conn.execute(
            "SELECT flight_id FROM flights WHERE flight_id LIKE ? ORDER BY ended_at DESC LIMIT 2",
            (f"{selector}%",),
        ).fetchall()
        if len(matches) == 1:
            return str(matches[0][0])
        return None
    finally:
        conn.close()


def load_records_by_seqs(seqs: set[int]) -> dict[int, dict[str, Any]]:
    """Load full canonical records for a set of sequence numbers from segments."""
    if not seqs:
        return {}
    out: dict[int, dict[str, Any]] = {}
    for seg in list_segments():
        for rec in _read_segment_records(seg):
            s = int(rec["seq"])
            if s in seqs:
                out[s] = rec
    return out


def flight_timeline(flight_id: str, *, kind: str | None = None) -> list[dict[str, Any]]:
    conn = _ensure_index_conn()
    try:
        if kind:
            rows = conn.execute(
                "SELECT seq FROM events WHERE flight_id=? AND kind=? ORDER BY seq",
                (flight_id, kind),
            ).fetchall()
        else:
            rows = conn.execute("SELECT seq FROM events WHERE flight_id=? ORDER BY seq", (flight_id,)).fetchall()
        seqs = {int(r[0]) for r in rows}
    finally:
        conn.close()
    by_seq = load_records_by_seqs(seqs)
    return [by_seq[s] for s in sorted(by_seq)]


def get_event(selector: str) -> dict[str, Any] | None:
    """Resolve `last`, integer `seq`, or `event_id` prefix to a full ledger record."""
    conn = _ensure_index_conn()
    try:
        row: tuple[Any, ...] | None = None
        if selector == "last":
            row = conn.execute("SELECT seq FROM events ORDER BY seq DESC LIMIT 1").fetchone()
        else:
            if selector.isdigit():
                row = conn.execute("SELECT seq FROM events WHERE seq=?", (int(selector),)).fetchone()
            if row is None:
                rows = conn.execute(
                    "SELECT seq FROM events WHERE event_id LIKE ? ORDER BY seq DESC LIMIT 2",
                    (f"{selector}%",),
                ).fetchall()
                if len(rows) == 1:
                    row = rows[0]
        if row is None:
            return None
        target_seq = int(row[0])
    finally:
        conn.close()
    return load_records_by_seqs({target_seq}).get(target_seq)


def search_events(
    query: str,
    *,
    flight_id: str | None = None,
    kind: str | None = None,
    days: int | None = None,
    limit: int = 30,
) -> list[dict[str, Any]]:
    conn = _ensure_index_conn()
    try:
        clauses = ["search_text LIKE ?"]
        params: list[Any] = [f"%{query}%"]
        if flight_id:
            clauses.append("flight_id = ?")
            params.append(flight_id)
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        if days is not None and days > 0:
            since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
            clauses.append("ts >= ?")
            params.append(since)
        sql = (
            f"SELECT seq, event_id, flight_id, ts, client, kind, repo, tool_name, status, summary "
            f"FROM events WHERE {' AND '.join(clauses)} ORDER BY seq DESC LIMIT ?"
        )
        rows = conn.execute(sql, (*params, limit)).fetchall()
        cols = ("seq", "event_id", "flight_id", "ts", "client", "kind", "repo", "tool_name", "status", "summary")
        return [dict(zip(cols, r, strict=True)) for r in rows]
    finally:
        conn.close()


def query_files(
    *, flight_id: str | None = None, path_substr: str | None = None, days: int | None = None, limit: int = 50
) -> list[dict[str, Any]]:
    conn = _ensure_index_conn()
    try:
        clauses: list[str] = []
        params: list[Any] = []
        if flight_id:
            clauses.append("flight_id = ?")
            params.append(flight_id)
        if path_substr:
            clauses.append("path LIKE ?")
            params.append(f"%{path_substr}%")
        if days is not None and days > 0:
            since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
            clauses.append("ts >= ?")
            params.append(since)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            f"SELECT seq, flight_id, ts, path, tool_name, phase, before_sha256, after_sha256 "
            f"FROM file_touches {where} ORDER BY seq DESC LIMIT ?"
        )
        rows = conn.execute(sql, (*params, limit)).fetchall()
        cols = ("seq", "flight_id", "ts", "path", "tool_name", "phase", "before_sha256", "after_sha256")
        return [dict(zip(cols, r, strict=True)) for r in rows]
    finally:
        conn.close()


def stats_summary(*, days: int | None = None) -> dict[str, Any]:
    conn = _ensure_index_conn()
    try:
        since = (
            (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
            if days and days > 0
            else ""
        )
        ev_where = "WHERE ts >= ?" if since else ""
        fl_where = "WHERE ended_at >= ?" if since else ""
        ev_params = (since,) if since else ()
        total_events = int(conn.execute(f"SELECT COUNT(*) FROM events {ev_where}", ev_params).fetchone()[0])
        total_flights = int(
            conn.execute(
                f"SELECT COUNT(*) FROM flights {fl_where}" + (" AND " if fl_where else " WHERE ") + "flight_id <> 'system'",
                ev_params,
            ).fetchone()[0]
        )
        pinned_flights = int(conn.execute("SELECT COUNT(*) FROM flights WHERE pinned = 1").fetchone()[0])
        errors = int(
            conn.execute(
                f"SELECT COUNT(*) FROM events {ev_where}" + (" AND " if ev_where else " WHERE ") +
                "(status = 'error' OR kind IN ('tool_error','turn_error','error','recorder_gap'))",
                ev_params,
            ).fetchone()[0]
        )
        by_kind = {
            str(k): int(n)
            for k, n in conn.execute(
                f"SELECT kind, COUNT(*) FROM events {ev_where} GROUP BY kind ORDER BY COUNT(*) DESC, kind",
                ev_params,
            ).fetchall()
        }
        by_client = {
            str(c): int(n)
            for c, n in conn.execute(
                f"SELECT client, COUNT(*) FROM events {ev_where} GROUP BY client ORDER BY COUNT(*) DESC, client",
                ev_params,
            ).fetchall()
        }
    finally:
        conn.close()

    segs = list_segments()
    disk_bytes = sum(s.stat().st_size for s in segs if s.exists())
    return {
        "events": total_events,
        "flights": total_flights,
        "pinned_flights": pinned_flights,
        "errors": errors,
        "segments": len(segs),
        "disk_bytes": disk_bytes,
        "by_kind": by_kind,
        "by_client": by_client,
    }
