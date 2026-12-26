"""External chain anchors (--file, --git) and optional SSH signing (`ssh-keygen -Y`)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from . import config, ledger
from .launcher import module_argv

ANCHOR_NAME = "promptsuite-flightlog-anchors.jsonl"
DEFAULT_NAMESPACE = "promptsuite-flightlog"


def anchor_config(cfg: dict[str, Any] | None = None) -> dict[str, str]:
    cfg = config.load_config() if cfg is None else cfg
    a = cfg.get("anchor")
    if not isinstance(a, dict):
        return {}
    return {k: str(v) for k, v in a.items() if k in {"file", "git"} and isinstance(v, str) and v}


def set_anchor(*, file: str | None = None, git: str | None = None) -> dict[str, str]:
    cfg = config.load_config()
    a = anchor_config(cfg)
    if file:
        a["file"] = os.path.abspath(os.path.expanduser(file))
    if git:
        a["git"] = os.path.abspath(os.path.expanduser(git))
    cfg["anchor"] = a
    config.save_config(cfg)
    return a


def clear_anchor() -> None:
    cfg = config.load_config()
    cfg["anchor"] = {}
    config.save_config(cfg)


def anchor_paths(a: dict[str, str] | None = None) -> list[str]:
    a = anchor_config() if a is None else a
    paths: list[str] = []
    if a.get("file"):
        paths.append(a["file"])
    if a.get("git"):
        paths.append(os.path.join(a["git"], ANCHOR_NAME))
    return paths


def read_anchors_checked(path: str | Path) -> tuple[list[dict[str, Any]], list[str]]:
    """Read an external anchor JSONL file, returning `(entries, problems)`."""
    out: list[dict[str, Any]] = []
    problems: list[str] = []
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8")
    except OSError as exc:
        problems.append(f"anchor {p} unreadable: {exc}")
        return out, problems
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError as exc:
            problems.append(f"anchor {p} line {lineno}: invalid JSON ({exc})")
            continue
        if isinstance(obj, dict) and isinstance(obj.get("seq"), int) and isinstance(obj.get("head"), str):
            out.append(obj)
        else:
            problems.append(f"anchor {p} line {lineno}: missing seq or head")
    if not out and not problems:
        problems.append(f"anchor {p} is empty")
    return out, problems


def all_configured_anchors(cfg: dict[str, Any] | None = None) -> tuple[list[dict[str, Any]], list[str]]:
    """Read and merge entries from all configured anchor destinations."""
    entries: list[dict[str, Any]] = []
    problems: list[str] = []
    seen: set[tuple[int, str]] = set()
    for path in anchor_paths(anchor_config(cfg)):
        if not os.path.exists(path):
            continue
        rows, errs = read_anchors_checked(path)
        problems.extend(errs)
        for row in rows:
            key = (int(row["seq"]), str(row["head"]))
            if key not in seen:
                seen.add(key)
                entries.append(row)
    entries.sort(key=lambda r: int(r["seq"]))
    return entries, problems


def sign_file(
    file_path: Path,
    key_path: Path,
    *,
    namespace: str = DEFAULT_NAMESPACE,
    runner: Any = subprocess.run,
) -> Path:
    """Sign `file_path` with SSH key `key_path` using `ssh-keygen -Y sign`. Returns `.sig` path."""
    if not key_path.is_file():
        raise RuntimeError(f"SSH signing key not found: {key_path}")
    cmd = ["ssh-keygen", "-Y", "sign", "-f", str(key_path), "-n", namespace, str(file_path)]
    try:
        proc = runner(cmd, capture_output=True, text=True, timeout=15, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"ssh-keygen failed: {exc}") from None
    if proc.returncode != 0:
        msg = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
        raise RuntimeError(f"ssh-keygen -Y sign failed: {msg}")
    sig_path = file_path.with_name(file_path.name + ".sig")
    if not sig_path.is_file():
        raise RuntimeError(f"ssh-keygen did not produce signature file: {sig_path}")
    if sys.platform != "win32":
        os.chmod(sig_path, 0o600)
    return sig_path


def _find_principal(
    sig_path: Path,
    allowed_signers: Path,
    *,
    runner: Any = subprocess.run,
) -> str | None:
    try:
        proc = runner(
            ["ssh-keygen", "-Y", "find-principals", "-f", str(allowed_signers), "-s", str(sig_path)],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    for line in proc.stdout.splitlines():
        principal = line.strip()
        if principal:
            return principal
    return None


def verify_signature(
    file_path: Path,
    sig_path: Path,
    allowed_signers: Path,
    *,
    identity: str | None = None,
    namespace: str = DEFAULT_NAMESPACE,
    runner: Any = subprocess.run,
) -> tuple[bool, str]:
    """Verify `sig_path` for `file_path` against `allowed_signers`. Returns `(ok, detail)`."""
    if not allowed_signers.is_file():
        return False, f"allowed_signers file not found: {allowed_signers}"
    if not sig_path.is_file():
        return False, f"signature file not found: {sig_path}"
    principal = identity or _find_principal(sig_path, allowed_signers, runner=runner)
    if not principal:
        return False, "no matching signer principal found in allowed_signers"
    cmd = [
        "ssh-keygen",
        "-Y",
        "verify",
        "-f",
        str(allowed_signers),
        "-I",
        principal,
        "-n",
        namespace,
        "-s",
        str(sig_path),
    ]
    try:
        data = file_path.read_bytes()
        proc = runner(cmd, input=data, capture_output=True, timeout=15, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"ssh-keygen verify failed: {exc}"
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace").strip() if isinstance(proc.stderr, bytes) else str(proc.stderr)
        return False, err or f"ssh-keygen -Y verify exited {proc.returncode}"
    out = proc.stdout.decode("utf-8", "replace").strip() if isinstance(proc.stdout, bytes) else str(proc.stdout)
    return True, out or f"verified signer {principal}"


def ssh_keygen_available() -> bool:
    return shutil.which("ssh-keygen") is not None


def _git_publish(repo: str, entry: dict[str, Any]) -> None:
    msg = f"flightlog anchor #{entry['seq']}"
    cmd = module_argv(
        "promptsuite_flightlog.anchor_push",
        str(repo),
        ANCHOR_NAME,
        msg,
        str(config.errors_log_path()),
    )
    try:
        subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=(os.name != "nt"),
        )
    except OSError as exc:
        config.log_error("anchor_git", exc)


def write_anchor(*, push: bool = True, cfg: dict[str, Any] | None = None) -> tuple[dict[str, Any] | None, list[str]]:
    """Append `{seq, head, count, at}` to configured anchors if the chain head moved."""
    cfg = config.load_config() if cfg is None else cfg
    a = anchor_config(cfg)
    paths = anchor_paths(a)
    if not paths:
        return None, []
    seq, head_hash = ledger.ledger_head()
    if seq == 0:
        return None, []

    entry: dict[str, Any] = {"seq": seq, "head": head_hash, "count": seq, "at": config.now_iso()}
    written: list[str] = []
    raw_signing = cfg.get("signing")
    signing_cfg: dict[str, Any] = raw_signing if isinstance(raw_signing, dict) else {}
    ssh_key = signing_cfg.get("ssh_key")
    namespace = str(signing_cfg.get("namespace") or DEFAULT_NAMESPACE)

    for p_str in paths:
        existing = read_anchors_checked(p_str)[0] if os.path.exists(p_str) else []
        if existing and existing[-1].get("head") == head_hash:
            continue
        p = Path(p_str)
        p.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            if sys.platform != "win32":
                os.fchmod(fd, 0o600)
            os.write(fd, (json.dumps(entry, sort_keys=True) + "\n").encode("utf-8"))
        finally:
            os.close(fd)
        written.append(p_str)
        if isinstance(ssh_key, str) and ssh_key:
            try:
                sign_file(p, Path(os.path.expanduser(ssh_key)), namespace=namespace)
            except RuntimeError as exc:
                config.log_error("anchor_sign", exc)

    git_repo = a.get("git")
    if git_repo and os.path.join(git_repo, ANCHOR_NAME) in written and push:
        _git_publish(git_repo, entry)
    return entry, written
