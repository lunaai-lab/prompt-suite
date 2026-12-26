"""Secret and PII scrubbing, HMAC digests, file hashing, and payload sizing."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from pathlib import Path
from typing import Any

from . import secrets

_SCRUB_PATTERNS: tuple[re.Pattern[str], ...] = (
    *secrets.PROVIDER_SECRET_PATTERNS,
    secrets.BEARER_TOKEN,
    secrets.TELEMETRY_SECRET_ASSIGN,
    secrets.US_SSN,
)

_MINIMAL_ALLOWED_KEYS = frozenset(
    {
        "tool_name",
        "file_path",
        "status",
        "exit_code",
        "model",
        "stop_reason",
        "hashes",
        "before_sha256",
        "after_sha256",
        "changed",
        "size",
        "counts",
        "repo",
        "branch",
        "head",
        "dirty",
        "diff_stat",
        "reason",
        "tag",
        "severity",
        "event",
        "client",
        "error_type",
        "latency_ms",
        "input_tokens",
        "output_tokens",
        "cache_read_tokens",
        "cache_write_tokens",
        "subagent_id",
        "subagent_type",
        "pruned_through_seq",
        "checkpoint_hash",
        "segments_removed",
        "flight_id",
        "gap_context",
    }
)


def scrub_text(text: str) -> tuple[str, int]:
    """Replace detected secrets and strict PII with `[REDACTED]`. Return `(scrubbed, count)`."""
    count = 0

    def _sub(match: re.Match[str]) -> str:
        nonlocal count
        val = match.group(0)
        if "[REDACTED" in val:
            return val
        count += 1
        return "[REDACTED]"

    out = text
    for pat in _SCRUB_PATTERNS:
        out = pat.sub(_sub, out)

    def _cc_sub(match: re.Match[str]) -> str:
        nonlocal count
        val = match.group(0)
        if secrets.luhn_valid(val):
            count += 1
            return "[REDACTED]"
        return val

    out = secrets.CREDIT_CARD.sub(_cc_sub, out)
    return out, count


def hmac_text(raw: str, salt: bytes) -> str:
    """Compute keyed HMAC-SHA256 hex digest (falls back to SHA-256 if salt is empty)."""
    data = raw.encode("utf-8", "replace")
    if salt:
        return hmac.new(salt, data, hashlib.sha256).hexdigest()
    return hashlib.sha256(data).hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path, *, max_bytes: int = 32 * 1024 * 1024) -> tuple[str | None, int | None]:
    """Stream-hash a regular file up to `max_bytes`. Returns `(hex_or_None, size_or_None)`."""
    try:
        if not path.is_file():
            return None, None
        size = path.stat().st_size
        if size > max_bytes:
            return None, size
        digest = hashlib.sha256()
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                digest.update(chunk)
        return digest.hexdigest(), size
    except OSError:
        return None, None


def _truncate_utf8(text: str, max_bytes: int) -> tuple[str, bool]:
    encoded = text.encode("utf-8", "replace")
    if len(encoded) <= max_bytes:
        return text, False
    cut = encoded[:max_bytes].decode("utf-8", "ignore")
    return cut, True


def _scrub_value(val: Any) -> tuple[Any, int]:
    if isinstance(val, str):
        return scrub_text(val)
    if isinstance(val, list):
        items: list[Any] = []
        total = 0
        for item in val:
            cleaned, cnt = _scrub_value(item)
            items.append(cleaned)
            total += cnt
        return items, total
    if isinstance(val, dict):
        out: dict[str, Any] = {}
        total = 0
        for k, v in val.items():
            cleaned, cnt = _scrub_value(v)
            if isinstance(v, str) and not cnt and scrub_text(f"{k}={v}")[1] > scrub_text(str(k))[1]:
                cleaned, cnt = "[REDACTED]", 1  # the key names a secret, e.g. {"password": "..."}
            key, key_cnt = scrub_text(str(k))
            unique, n = key, 2
            while unique in out:  # two keys can be the same after redaction; keep both values
                unique, n = f"{key} ({n})", n + 1
            out[unique] = cleaned
            total += cnt + key_cnt
        return out, total
    return val, 0


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=True, separators=(",", ":"))


def _shrink_payload(obj: dict[str, Any], max_bytes: int) -> tuple[dict[str, Any], bool]:
    """Shrink string values inside `obj` until its canonical JSON fits within `max_bytes`."""
    serialized = _canonical_json(obj).encode("utf-8")
    if len(serialized) <= max_bytes:
        return obj, False

    truncated = False
    cap = max(64, max_bytes // 2)
    out = dict(obj)
    for _ in range(5):
        changed = False
        for k, v in list(out.items()):
            if k == "raw_hmac":
                continue
            if isinstance(v, str) and len(v.encode("utf-8", "replace")) > cap:
                out[k], did_cut = _truncate_utf8(v, cap)
                truncated = truncated or did_cut
                changed = True
            elif isinstance(v, (dict, list)):
                s = _canonical_json(v)
                if len(s.encode("utf-8")) > cap:
                    cut, _ = _truncate_utf8(s, cap)
                    out[k] = cut
                    truncated = True
                    changed = True
        if len(_canonical_json(out).encode("utf-8")) <= max_bytes or not changed:
            break
        cap = max(32, cap // 2)

    if len(_canonical_json(out).encode("utf-8")) > max_bytes:
        # Fallback: keep raw_hmac + compact keys only.
        slim: dict[str, Any] = {}
        for k in ("raw_hmac", "tool_name", "file_path", "status", "exit_code", "reason"):
            if k in out:
                slim[k] = out[k]
        slim["truncated"] = True
        return slim, True
    if truncated:
        out["truncated"] = True
    return out, truncated


def scrub_meta(meta: dict[str, Any]) -> dict[str, Any]:
    """`meta` with secrets removed, e.g. from a branch or tool name."""
    cleaned: dict[str, Any] = _scrub_value(meta)[0]
    return cleaned


def prepare_payload(
    payload: dict[str, Any], *, max_bytes: int, salt: bytes
) -> tuple[dict[str, Any], int, bool]:
    """Compute pre-redaction `raw_hmac`, scrub secrets/PII, and bound payload size."""
    raw_hmac = hmac_text(_canonical_json(payload), salt)
    if max_bytes == 0:
        minimal: dict[str, Any] = {
            k: v for k, v in payload.items() if k in _MINIMAL_ALLOWED_KEYS
        }
        cleaned_min, redactions = _scrub_value(minimal)
        cleaned_min["raw_hmac"] = raw_hmac
        cleaned_min["omitted_by_preset"] = True
        return cleaned_min, redactions, False

    scrubbed, redactions = _scrub_value(payload)
    scrubbed["raw_hmac"] = raw_hmac
    bounded, truncated = _shrink_payload(scrubbed, max_bytes)
    return bounded, redactions, truncated
