"""Evidence bundle export (.zip), selective disclosure, offline bundle verification, and Shield correlation."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sys
import tempfile
import zipfile
from pathlib import Path, PureWindowsPath
from typing import Any

from . import __version__, anchor, config, ledger, report

BUNDLE_VERSION = 1
MAX_BUNDLE_MEMBERS = 2000
MAX_BUNDLE_BYTES = 200 * 1024 * 1024
# Members a manifest cannot list: itself and its signature.
_UNLISTED_MEMBERS = {"manifest.json", "manifest.json.sig"}


class BundleError(RuntimeError):
    """Raised when bundle creation or verification fails."""


def _shield_home() -> Path:
    override = os.environ.get("PROMPTSUITE_SHIELD_HOME")
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "promptsuite-shield"
    xdg = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(xdg) / "promptsuite-shield"


def read_shield_correlation(
    *, since: str | None = None, until: str | None = None, repo: str | None = None
) -> list[dict[str, Any]]:
    """Read-only correlation against `promptsuite-shield/events.jsonl` (never writes or raises)."""
    events_file = _shield_home() / "events.jsonl"
    if not events_file.is_file():
        return []
    try:
        raw = events_file.read_text(encoding="utf-8")
    except OSError:
        return []
    out: list[dict[str, Any]] = []
    for line in raw.splitlines():
        s = line.strip()
        if not s:
            continue
        try:
            ev = json.loads(s)
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        ts = str(ev.get("ts") or "")
        if since and ts < since:
            continue
        if until and ts > until:
            continue
        if repo and str(ev.get("repo") or "") != repo:
            continue
        out.append(ev)
    return out


def _record_matches(
    rec: dict[str, Any],
    *,
    flight_id: str | None,
    tag: str | None,
    repo: str | None,
    since: str | None,
    until: str | None,
    pinned_flights_by_tag: set[str],
) -> bool:
    fid = str(rec.get("flight_id") or "")
    ts = str(rec.get("ts") or "")
    raw_meta = rec.get("meta")
    meta: dict[str, Any] = raw_meta if isinstance(raw_meta, dict) else {}
    raw_payload = rec.get("payload")
    payload: dict[str, Any] = raw_payload if isinstance(raw_payload, dict) else {}
    rec_repo = str(meta.get("repo") or payload.get("repo") or "")

    if flight_id and fid != flight_id:
        return False
    if tag:
        raw_tags = meta.get("tags")
        rec_tags = raw_tags if isinstance(raw_tags, list) else []
        if tag not in rec_tags and fid not in pinned_flights_by_tag:
            return False
    if repo and rec_repo != repo:
        return False
    if since and ts < since:
        return False
    if until and ts > until:
        return False
    return True


def select_events(
    *,
    flight: str | None = None,
    tag: str | None = None,
    repo: str | None = None,
    since: str | None = None,
    until: str | None = None,
    last: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """Select canonical records matching filters, returning `(matched, all_records, scope)`."""
    all_records = [rec for _, rec in ledger.iter_all_records()]
    resolved_flight = flight
    if last and not resolved_flight:
        for rec in reversed(all_records):
            if rec.get("flight_id") != "system":
                resolved_flight = str(rec["flight_id"])
                break
    elif resolved_flight:
        resolved = ledger.resolve_flight_id(resolved_flight)
        if resolved:
            resolved_flight = resolved

    pins = ledger.load_pins()
    pinned_flights_by_tag: set[str] = set()
    if tag:
        for fid, info in pins.get("flights", {}).items():
            if isinstance(info, dict) and tag in (info.get("tags") or []):
                pinned_flights_by_tag.add(str(fid))

    matched = [
        rec
        for rec in all_records
        if _record_matches(
            rec,
            flight_id=resolved_flight,
            tag=tag,
            repo=repo,
            since=since,
            until=until,
            pinned_flights_by_tag=pinned_flights_by_tag,
        )
    ]
    scope = {
        "flight": resolved_flight,
        "tag": tag,
        "repo": repo,
        "since": since,
        "until": until,
        "last": last,
    }
    return matched, all_records, scope


def _proof_only_record(rec: dict[str, Any]) -> dict[str, Any]:
    out = dict(rec)
    out["payload"] = None
    out["payload_omitted"] = True
    return out


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def create_bundle(
    out_path: str | Path,
    *,
    flight: str | None = None,
    tag: str | None = None,
    repo: str | None = None,
    since: str | None = None,
    until: str | None = None,
    last: bool = False,
    mode: str = "full",
    include_shield: bool = False,
    sign: bool | None = None,
    cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create a verifiable `.zip` evidence bundle and return summary metadata."""
    if mode not in ("full", "proof-only"):
        raise BundleError(f"unsupported bundle mode {mode!r}; choose 'full' or 'proof-only'")
    cfg = config.load_config() if cfg is None else cfg
    matched, all_records, scope = select_events(
        flight=flight, tag=tag, repo=repo, since=since, until=until, last=last
    )
    if not matched:
        raise BundleError("no matching events found for bundle")

    first_seq = int(matched[0]["seq"])
    last_seq = int(matched[-1]["seq"])
    anchors, _ = anchor.all_configured_anchors(cfg)
    matching_anchors = [a for a in anchors if int(a["seq"]) >= first_seq]
    max_proof_seq = max(last_seq, max((int(a["seq"]) for a in matching_anchors), default=last_seq))

    proof_records = [
        {
            "seq": rec["seq"],
            "prev_hash": rec["prev_hash"],
            "event_hash": rec["event_hash"],
            "chain_hash": rec["chain_hash"],
        }
        for rec in all_records
        if first_seq <= int(rec["seq"]) <= max_proof_seq
    ]
    exported_records = [_proof_only_record(r) for r in matched] if mode == "proof-only" else matched

    shield_events: list[dict[str, Any]] | None = None
    if include_shield:
        w_since = since or str(matched[0]["ts"])
        w_until = until or str(matched[-1]["ts"])
        shield_events = read_shield_correlation(since=w_since, until=w_until, repo=scope["repo"])

    manifest_meta = {
        "bundle_version": BUNDLE_VERSION,
        "exported_at": config.now_iso(),
        "exported_by": config.username(),
        "hostname": config.hostname(),
        "tool_version": __version__,
        "mode": mode,
        "scope": scope,
        "event_count": len(exported_records),
        "first_seq": first_seq,
        "last_seq": last_seq,
        "head_chain_hash": str(matched[-1]["chain_hash"]),
        "proof_head_seq": int(proof_records[-1]["seq"]),
        "proof_head_hash": str(proof_records[-1]["chain_hash"]),
    }

    local_verify = ledger.verify_ledger(anchors=matching_anchors)
    report_md = report.render_markdown(
        exported_records, meta=manifest_meta, verify_result=local_verify, shield_events=shield_events
    )
    report_html = report.render_html(
        exported_records, meta=manifest_meta, verify_result=local_verify, shield_events=shield_events
    )

    files_bytes: dict[str, bytes] = {
        "events.jsonl": ("\n".join(ledger.canonical_json(r) for r in exported_records) + "\n").encode("utf-8"),
        "chain_proof.jsonl": ("\n".join(ledger.canonical_json(r) for r in proof_records) + "\n").encode("utf-8"),
        "anchors.jsonl": (
            ("\n".join(ledger.canonical_json(a) for a in matching_anchors) + "\n") if matching_anchors else ""
        ).encode("utf-8"),
        "report.md": report_md.encode("utf-8"),
        "report.html": report_html.encode("utf-8"),
    }
    if shield_events is not None:
        files_bytes["correlated/shield_events.jsonl"] = (
            ("\n".join(ledger.canonical_json(e) for e in shield_events) + "\n") if shield_events else ""
        ).encode("utf-8")

    manifest = {
        **manifest_meta,
        "files": {name: _sha256_bytes(data) for name, data in sorted(files_bytes.items())},
    }
    manifest_bytes = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8")

    raw_signing = cfg.get("signing")
    signing_cfg: dict[str, Any] = raw_signing if isinstance(raw_signing, dict) else {}
    ssh_key = signing_cfg.get("ssh_key")
    want_sign = bool(sign) if sign is not None else bool(ssh_key)
    sig_bytes: bytes | None = None
    if want_sign:
        if not isinstance(ssh_key, str) or not ssh_key:
            raise BundleError("--sign requested, but no signing.ssh_key is configured")
        namespace = str(signing_cfg.get("namespace") or anchor.DEFAULT_NAMESPACE)
        with tempfile.TemporaryDirectory(prefix="fl-sign-") as td:
            mpath = Path(td) / "manifest.json"
            mpath.write_bytes(manifest_bytes)
            try:
                spath = anchor.sign_file(mpath, Path(os.path.expanduser(ssh_key)), namespace=namespace)
            except RuntimeError as exc:
                raise BundleError(str(exc)) from None
            sig_bytes = spath.read_bytes()

    target = Path(out_path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix=".bundle-", suffix=".zip")
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for name, data in files_bytes.items():
                zf.writestr(name, data)
            zf.writestr("manifest.json", manifest_bytes)
            if sig_bytes is not None:
                zf.writestr("manifest.json.sig", sig_bytes)
        if sys.platform != "win32":
            os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, target)
    finally:
        if tmp_path.exists():
            with contextlib.suppress(OSError):
                tmp_path.unlink()

    return {
        "path": str(target),
        "mode": mode,
        "events": len(exported_records),
        "first_seq": first_seq,
        "last_seq": last_seq,
        "head_chain_hash": manifest_meta["head_chain_hash"],
        "anchors": len(matching_anchors),
        "signed": sig_bytes is not None,
        "shield_correlated": len(shield_events) if shield_events is not None else 0,
    }


def _safe_zip_members(zf: zipfile.ZipFile) -> dict[str, bytes]:
    infos = zf.infolist()
    if len(infos) > MAX_BUNDLE_MEMBERS:
        raise BundleError(f"bundle exceeds max member limit ({MAX_BUNDLE_MEMBERS})")
    total_bytes = 0
    members: dict[str, bytes] = {}
    for info in infos:
        name = info.filename
        if not name or "\x00" in name or name.startswith(("/", "\\")):
            raise BundleError(f"unsafe bundle member path: {name!r}")
        win = PureWindowsPath(name)
        if win.drive or win.is_absolute():
            raise BundleError(f"unsafe bundle member path: {name!r}")
        if ".." in name.replace("\\", "/").split("/"):
            raise BundleError(f"path traversal in bundle member: {name!r}")
        if (info.external_attr >> 16) & 0o170000 == 0o120000:
            raise BundleError(f"unsafe symlink in bundle: {name!r}")
        if info.is_dir():
            continue
        if name in members:
            raise BundleError(f"duplicate bundle member: {name!r}")
        chunks: list[bytes] = []
        with zf.open(info, "r") as src:
            while True:
                chunk = src.read(65536)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > MAX_BUNDLE_BYTES:
                    raise BundleError(f"bundle exceeds maximum uncompressed size ({MAX_BUNDLE_BYTES} bytes)")
                chunks.append(chunk)
        members[name] = b"".join(chunks)
    return members


def verify_bundle(
    bundle_path: str | Path,
    *,
    allowed_signers: str | Path | None = None,
    require_signature: bool = False,
    cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Verify an exported evidence `.zip` bundle offline (file hashes, chain, anchors, optional SSH sig)."""
    path = Path(bundle_path).expanduser()
    problems: list[str] = []
    if not path.is_file():
        return {"ok": False, "path": str(path), "problems": [f"bundle not found: {path}"], "signature_status": "none"}

    try:
        with zipfile.ZipFile(path, "r") as zf:
            members = _safe_zip_members(zf)
    except (zipfile.BadZipFile, OSError, BundleError) as exc:
        return {"ok": False, "path": str(path), "problems": [str(exc)], "signature_status": "none"}

    manifest_raw = members.get("manifest.json")
    if manifest_raw is None:
        return {"ok": False, "path": str(path), "problems": ["missing manifest.json"], "signature_status": "none"}
    try:
        manifest = json.loads(manifest_raw.decode("utf-8"))
    except ValueError as exc:
        return {"ok": False, "path": str(path), "problems": [f"invalid manifest.json: {exc}"], "signature_status": "none"}

    file_hashes = manifest.get("files") if isinstance(manifest, dict) else None
    if not isinstance(file_hashes, dict):
        return {"ok": False, "path": str(path), "problems": ["manifest.json missing files map"], "signature_status": "none"}

    for rel, expected_hex in file_hashes.items():
        data = members.get(rel)
        if data is None:
            problems.append(f"manifest lists missing file: {rel}")
        elif _sha256_bytes(data) != expected_hex:
            problems.append(f"file checksum mismatch: {rel}")

    for rel in sorted(members.keys() - file_hashes.keys() - _UNLISTED_MEMBERS):
        problems.append(f"file not listed in manifest: {rel}")

    proof_by_seq: dict[int, dict[str, Any]] = {}
    proof_raw = members.get("chain_proof.jsonl", b"").decode("utf-8", "replace")
    prev_seq: int | None = None
    prev_chain: str | None = None
    for lineno, line in enumerate(proof_raw.splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError as exc:
            problems.append(f"chain_proof.jsonl:{lineno}: invalid JSON ({exc})")
            break
        seq = row.get("seq")
        ph = row.get("prev_hash")
        eh = row.get("event_hash")
        ch = row.get("chain_hash")
        if not isinstance(seq, int) or not isinstance(ph, str) or not isinstance(eh, str) or not isinstance(ch, str):
            problems.append(f"chain_proof.jsonl:{lineno}: malformed proof row")
            break
        if prev_seq is not None:
            if seq != prev_seq + 1:
                problems.append(f"chain_proof.jsonl:{lineno}: non-contiguous seq {prev_seq} -> {seq}")
                break
            if ph != prev_chain:
                problems.append(f"chain_proof.jsonl:{lineno}: prev_hash link broken at seq {seq}")
                break
        if ledger.compute_chain_hash(ph, eh) != ch:
            problems.append(f"chain_proof.jsonl:{lineno}: chain_hash mismatch at seq {seq}")
            break
        proof_by_seq[seq] = row
        prev_seq = seq
        prev_chain = ch

    events_raw = members.get("events.jsonl", b"").decode("utf-8", "replace")
    event_count = 0
    for lineno, line in enumerate(events_raw.splitlines(), 1):
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except ValueError as exc:
            problems.append(f"events.jsonl:{lineno}: invalid JSON ({exc})")
            break
        event_count += 1
        seq = rec.get("seq")
        if not isinstance(seq, int):
            problems.append(f"events.jsonl:{lineno}: missing seq")
            break
        if rec.get("payload_omitted"):
            if rec.get("payload") is not None:
                problems.append(f"events.jsonl:{lineno}: proof-only record seq {seq} has non-null payload")
                break
        else:
            payload = rec.get("payload")
            if not isinstance(payload, dict) or ledger.compute_payload_hash(payload) != rec.get("payload_hash"):
                problems.append(f"events.jsonl:{lineno}: seq {seq} payload_hash mismatch")
                break
        if ledger.compute_event_hash(rec) != rec.get("event_hash"):
            problems.append(f"events.jsonl:{lineno}: seq {seq} event_hash mismatch")
            break
        if ledger.compute_chain_hash(str(rec.get("prev_hash")), str(rec.get("event_hash"))) != rec.get("chain_hash"):
            problems.append(f"events.jsonl:{lineno}: seq {seq} chain_hash mismatch")
            break
        proof = proof_by_seq.get(seq)
        if proof is None or proof["chain_hash"] != rec["chain_hash"] or proof["event_hash"] != rec["event_hash"]:
            problems.append(f"events.jsonl:{lineno}: seq {seq} does not match chain_proof.jsonl")
            break

    anchors_checked = 0
    anchors_raw = members.get("anchors.jsonl", b"").decode("utf-8", "replace")
    for lineno, line in enumerate(anchors_raw.splitlines(), 1):
        if not line.strip():
            continue
        try:
            a = json.loads(line)
        except ValueError as exc:
            problems.append(f"anchors.jsonl:{lineno}: invalid JSON ({exc})")
            break
        anchors_checked += 1
        aseq = a.get("seq")
        ahead = a.get("head")
        proof = proof_by_seq.get(aseq) if isinstance(aseq, int) else None
        if proof is None or proof["chain_hash"] != ahead:
            problems.append(f"anchors.jsonl:{lineno}: anchor seq {aseq} does not match chain_proof.jsonl")
            break

    sig_bytes = members.get("manifest.json.sig")
    cfg = config.load_config() if cfg is None else cfg
    raw_signing = cfg.get("signing")
    signing_cfg: dict[str, Any] = raw_signing if isinstance(raw_signing, dict) else {}
    signers_path_str = str(allowed_signers) if allowed_signers else signing_cfg.get("allowed_signers")
    sig_status = "unsigned"
    if sig_bytes is not None:
        if isinstance(signers_path_str, str) and signers_path_str:
            namespace = str(signing_cfg.get("namespace") or anchor.DEFAULT_NAMESPACE)
            with tempfile.TemporaryDirectory(prefix="fl-ver-") as td:
                mfile = Path(td) / "manifest.json"
                sfile = Path(td) / "manifest.json.sig"
                mfile.write_bytes(manifest_raw)
                sfile.write_bytes(sig_bytes)
                raw_ident = signing_cfg.get("identity")
                ok_sig, detail = anchor.verify_signature(
                    mfile,
                    sfile,
                    Path(os.path.expanduser(signers_path_str)),
                    identity=str(raw_ident) if isinstance(raw_ident, str) else None,
                    namespace=namespace,
                )
            if ok_sig:
                sig_status = f"verified ({detail})"
            else:
                sig_status = "invalid"
                problems.append(f"SSH signature verification failed: {detail}")
        else:
            sig_status = "unverified_no_signers"
            if require_signature:
                problems.append("signature present but no allowed_signers file provided")
    elif require_signature:
        problems.append("bundle is not signed (missing manifest.json.sig)")

    return {
        "ok": not problems,
        "path": str(path),
        "mode": manifest.get("mode"),
        "events": event_count,
        "anchors_checked": anchors_checked,
        "signature_status": sig_status,
        "problems": problems,
    }


def disclose_event(selector: str, *, out_path: str | Path | None = None) -> dict[str, Any]:
    """Export a single event's payload for selective disclosure against a `proof-only` bundle."""
    rec = ledger.get_event(selector)
    if rec is None:
        raise BundleError(f"event not found: {selector}")
    doc = {
        "v": 1,
        "seq": rec["seq"],
        "event_id": rec["event_id"],
        "flight_id": rec["flight_id"],
        "payload_hash": rec["payload_hash"],
        "event_hash": rec["event_hash"],
        "chain_hash": rec["chain_hash"],
        "payload": rec["payload"],
    }
    if out_path is not None:
        target = Path(out_path).expanduser()
        config.atomic_write_text(target, json.dumps(doc, indent=2, sort_keys=True) + "\n", mode=0o600)
    return doc


def verify_disclosure(bundle_path: str | Path, disclosure_path: str | Path) -> dict[str, Any]:
    """Verify that a disclosed event JSON matches its sealed commitment inside `bundle_path`."""
    bver = verify_bundle(bundle_path)
    if not bver["ok"]:
        return {"ok": False, "problems": ["bundle verification failed", *bver["problems"]]}
    dpath = Path(disclosure_path).expanduser()
    try:
        disc = json.loads(dpath.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"ok": False, "problems": [f"unreadable disclosure file: {exc}"]}
    if not isinstance(disc, dict) or not isinstance(disc.get("payload"), dict):
        return {"ok": False, "problems": ["malformed disclosure object"]}

    seq = disc.get("seq")
    with zipfile.ZipFile(Path(bundle_path).expanduser(), "r") as zf:
        events_raw = zf.read("events.jsonl").decode("utf-8", "replace")
    target: dict[str, Any] | None = None
    for line in events_raw.splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        if rec.get("seq") == seq and rec.get("event_id") == disc.get("event_id"):
            target = rec
            break
    if target is None:
        return {"ok": False, "problems": [f"event seq={seq} id={disc.get('event_id')} not found in bundle"]}

    computed_ph = ledger.compute_payload_hash(disc["payload"])
    if computed_ph != target["payload_hash"] or computed_ph != disc.get("payload_hash"):
        return {"ok": False, "problems": ["disclosed payload does not match sealed payload_hash"]}
    if target["event_hash"] != disc.get("event_hash") or target["chain_hash"] != disc.get("chain_hash"):
        return {"ok": False, "problems": ["disclosed event/chain hash does not match bundle"]}
    return {
        "ok": True,
        "seq": seq,
        "event_id": disc["event_id"],
        "payload_hash": computed_ph,
        "problems": [],
    }
