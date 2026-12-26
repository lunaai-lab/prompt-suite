#!/usr/bin/env python3
"""Install or uninstall every PromptSuite Python tool, one after another.

    python scripts/install.py                 asks: install, upgrade all, uninstall all, or quit; then yes/no
    python scripts/install.py --yes           install everything without asking
    python scripts/install.py --upgrade --yes      reinstall every tool from the new release and refresh hooks
    python scripts/install.py --uninstall --yes    remove every tool, its hooks, the /promptsuite skill and settings entries
    python scripts/install.py --repair --yes      reinstall missing or modified tool code, then rewrite hooks and /promptsuite
    python scripts/install.py --uninstall --yes --purge   also delete the tools' data and the .bak backups (prompts, audit evidence)
    python scripts/install.py --yes --hosts claude   hooks for Claude Code only (copilot, both, none)
    python scripts/install.py --yes --enable-all     install, then turn every tool on (--disable-all: leave them off)
    python scripts/install.py --only shield,compact --dry-run

Why this exists: no console-script `.exe` launchers, no uv requirement, no `sha256sum`.
Tools install into the interpreter that runs this script (`uv pip install --python <it>` when
uv is on PATH, else `<it> -m pip install`). Hooks and `/promptsuite` then call
`<that python> -m promptsuite_<tool>`, which managed Windows clients and the Copilot CLI sandbox accept.

Stdlib only; Python 3.10+. Sources, first match wins:
  --source DIR   a directory of tools/<name> folders (a checkout) or of promptsuite_*.whl files (a release bundle)
  next to this script: ../tools (a checkout) or the bundle folder this script ships in
Verify a downloaded archive without sha256sum:
    python scripts/install.py --verify promptsuite-X.Y.Z.zip [--checksums SHA256SUMS]
    python scripts/install.py --check                      only check prerequisites: Python 3.10+, pip; uv optional
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from collections.abc import Callable, Mapping
from pathlib import Path

MIN_PYTHON = (3, 10)
HERE = Path(__file__).resolve().parent
# Install order: tools first, the suite CLI last (it registers hooks for the others).
TOOLS = ("telemetry", "compact", "library", "shield", "estimate", "flightlog", "suite")


class _Naming:
    """`PACKAGE.format("shield")` is the dist name and `MODULE.format("shield")` the import name; the suite CLI is just `promptsuite`."""

    def __init__(self, sep: str) -> None:
        self.sep = sep

    def format(self, tool: str) -> str:
        return "promptsuite" if tool == "suite" else f"promptsuite{self.sep}{tool}"


PACKAGE = _Naming("-")
MODULE = _Naming("_")
ROUTER_REMOVED_NOTE = (
    "Prompt Router was removed (current Claude Code and Copilot CLI cover it natively). If you installed the plugin, "
    "remove it: /plugin uninstall prompt-router@prompt-suite (Claude Code) or copilot plugin uninstall prompt-router (Copilot CLI)."
)


TOGGLE_TOOLS = ("telemetry", "compact", "shield", "estimate", "flightlog")  # tools `promptsuite on/off` switches (router, library are manual)


def py_cmd(*args: str) -> str:
    """`<abs python> -E -P -m <args>` for hints, quoted when the path has spaces (PowerShell `&` form on Windows)."""
    exe = os.path.abspath(sys.executable) if sys.executable else "python"
    # -E -P (3.11+) keep the folder the user is in off the module path.
    flags = ["-E", "-P", "-m"] if sys.version_info >= (3, 11) else ["-m"]
    if os.name == "nt":
        head = "& '" + exe.replace("'", "''") + "'" if re.search(r"[\s'&()]", exe) else exe
        return " ".join([head, *flags, *args])
    import shlex

    return shlex.join([exe, *flags, *args])


class InstallError(Exception):
    """A problem the user can fix; printed without a traceback."""


# ---- sources ------------------------------------------------------------------------------------


def find_source(explicit: str | None, here: Path | None = None) -> Path:
    """The directory holding tools/<name> folders or promptsuite_*.whl files."""
    here = here or Path(__file__).resolve().parent
    candidates = [Path(os.path.abspath(explicit))] if explicit else [here.parent / "tools", here, here.parent]
    for cand in candidates:
        if cand.is_dir() and (_has_tool_dirs(cand) or any(cand.glob("promptsuite_*.whl"))):
            return cand
    where = explicit or f"{here.parent / 'tools'} or {here}"
    raise InstallError(f"no PromptSuite tools found in {where}; pass --source DIR (a checkout or an unzipped release bundle)")


def _has_tool_dirs(root: Path) -> bool:
    return any((root / t / "pyproject.toml").is_file() for t in TOOLS)


def target_for(source: Path, tool: str) -> Path | None:
    """The folder or wheel to install for `tool`, or None if the source has none."""
    folder = source / tool
    if (folder / "pyproject.toml").is_file():
        return folder
    wheels = sorted(source.glob(f"{MODULE.format(tool)}-*.whl"))
    return wheels[-1] if wheels else None


# ---- verification (hashlib; no sha256sum) -------------------------------------------------------


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def expected_hash(checksums: Path, filename: str) -> str | None:
    """Look up `filename` in a `sha256sum`-style file: `<hex>  <name>` or `<hex> *<name>`."""
    try:
        text = checksums.read_text(encoding="utf-8")
    except OSError as exc:
        raise InstallError(f"cannot read {checksums}: {exc}") from None
    for line in text.splitlines():
        m = re.match(r"^([0-9a-fA-F]{64})\s+\*?(.+?)\s*$", line)
        if m and os.path.basename(m.group(2)) == filename:
            return m.group(1).lower()
    return None


def verify(archive: Path, checksums: Path | None = None) -> bool:
    checksums = checksums or archive.with_name("SHA256SUMS")
    want = expected_hash(checksums, archive.name)
    if want is None:
        raise InstallError(f"{archive.name} is not listed in {checksums}")
    got = sha256_file(archive)
    ok = got == want
    print(f"{'OK' if ok else 'MISMATCH'}: {archive.name} sha256 {got}" + ("" if ok else f" (expected {want})"))
    return ok


# ---- prerequisites ------------------------------------------------------------------------------

PREREQ_LINKS = {
    "python": "https://www.python.org/downloads/",
    "pip": "https://pip.pypa.io/en/stable/installation/",
    "uv": "https://docs.astral.sh/uv/getting-started/installation/",
}


def pip_available() -> bool:
    """`python -m pip --version` works for this interpreter. No network; only runs local pip."""
    try:
        return subprocess.run(
            [sys.executable, "-m", "pip", "--version"], capture_output=True, text=True, timeout=60, cwd=HERE
        ).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def check_prerequisites(*, pip_ok: Callable[[], bool] = pip_available, which=shutil.which) -> tuple[list[tuple[str, str, str, str]], bool]:
    """Rows of (name, status, detail, link) and whether the required ones pass.

    Python 3.10+ and pip are required. uv is optional: without it the installer uses pip."""
    rows: list[tuple[str, str, str, str]] = []
    py_ok = sys.version_info >= MIN_PYTHON
    need = f"{MIN_PYTHON[0]}.{MIN_PYTHON[1]}+"
    rows.append(("Python", "OK" if py_ok else "FAIL", f"{sys.version.split()[0]} (need {need})", PREREQ_LINKS["python"]))
    has_pip = pip_ok()
    rows.append(("pip", "OK" if has_pip else "FAIL", "python -m pip works" if has_pip else
                 "python -m pip does not work; install pip or run: python -m ensurepip --upgrade", PREREQ_LINKS["pip"]))
    has_uv = which("uv") is not None
    rows.append(("uv", "OK" if has_uv else "optional",
                 "found on PATH" if has_uv else "not found; the installer uses pip instead", PREREQ_LINKS["uv"]))
    return rows, py_ok and has_pip


def print_prerequisites(rows: list[tuple[str, str, str, str]], out=print) -> None:
    out("Prerequisites:")
    for name, status, detail, link in rows:
        out(f"  {status:<8} {name:<7} {detail}")
        if status != "OK":
            out(f"           {'':<7} install: {link}")


# ---- installer commands -------------------------------------------------------------------------


def choose_installer(choice: str = "auto") -> str:
    if choice == "uv":
        if not shutil.which("uv"):
            raise InstallError("`uv` not found on PATH; use --installer pip")
        return "uv"
    if choice == "pip":
        return "pip"
    return "uv" if shutil.which("uv") else "pip"


def in_virtualenv() -> bool:
    return sys.prefix != getattr(sys, "base_prefix", sys.prefix)


def install_cmd(
    installer: str, target: Path, *, python: str | None = None, force: bool = False, no_build_isolation: bool = False
) -> list[str]:
    py = python or sys.executable
    is_wheel = target.suffix.lower() == ".whl"
    if installer == "uv":
        return [
            "uv", "pip", "install", "--python", py,
            *(["--no-index", "--no-deps"] if is_wheel else []),
            *(["--reinstall"] if force else []),
            *(["--no-build-isolation"] if no_build_isolation else []),
            str(target),
        ]
    cmd = [py, "-m", "pip", "install"]
    if is_wheel:
        cmd.extend(["--no-index", "--no-deps", "--disable-pip-version-check"])
    if no_build_isolation:
        cmd.append("--no-build-isolation")
    if not in_virtualenv():
        cmd.append("--user")
    if force:
        cmd.append("--force-reinstall")
    return [*cmd, str(target)]


def uninstall_cmd(installer: str, package: str, *, python: str | None = None) -> list[str]:
    py = python or sys.executable
    if installer == "uv":
        return ["uv", "pip", "uninstall", "--python", py, package]
    return [py, "-m", "pip", "uninstall", "-y", package]


def is_installed(tool: str) -> bool:
    try:
        return importlib.util.find_spec(MODULE.format(tool)) is not None
    except (ImportError, ValueError):
        return False


# ---- repair: compare installed code with the source, rewrite what differs ----------------------


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def expected_files(target: Path, tool: str) -> dict[str, str]:
    """{relative path: sha256} of the package files a source folder or wheel should install."""
    module = MODULE.format(tool)
    out: dict[str, str] = {}
    if target.is_dir():
        base = target / module
        for p in base.rglob("*") if base.is_dir() else []:
            if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc":
                out[p.relative_to(base).as_posix()] = _sha(p.read_bytes())
    elif zipfile.is_zipfile(target):
        with zipfile.ZipFile(target) as z:
            for name in z.namelist():
                if name.startswith(module + "/") and not name.endswith("/") and "__pycache__" not in name:
                    out[name[len(module) + 1:]] = _sha(z.read(name))
    return out


def installed_dir(tool: str) -> Path | None:
    try:
        spec = importlib.util.find_spec(MODULE.format(tool))
    except (ImportError, ValueError):
        return None
    locs = list(spec.submodule_search_locations or []) if spec else []
    return Path(locs[0]) if locs else None


def check_package(tool: str, target: Path) -> tuple[str, list[str], list[str]]:
    """('ok'|'missing'|'modified', changed files, extra files) for one installed package."""
    root = installed_dir(tool)
    if root is None:
        return "missing", [], []
    want = expected_files(target, tool)
    have = {
        p.relative_to(root).as_posix(): _sha(p.read_bytes())
        for p in root.rglob("*") if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"
    }
    changed = sorted(n for n, h in want.items() if have.get(n) != h)
    extra = sorted(n for n in have if n not in want)
    return ("modified" if changed or extra else "ok"), changed, extra


def do_repair(
    tools: list[str], source: Path, installer: str, hosts: list[str], *, dry_run: bool, runner: Runner | None = None,
    no_build_isolation: bool = False, out=print,
) -> int:
    """Reinstall missing or modified packages, delete stray files in them, then rewrite hooks and /promptsuite.

    Hooks and skills are removed and registered again, so edited or deleted entries return to the released form.
    Your settings, data and other hooks are not touched. A skill file you edited that lost its
    "managed by promptsuite" marker is left alone by design."""
    runner = runner or run
    broken: list[str] = []
    for tool in tools:
        target = target_for(source, tool)
        if target is None:
            out(f"{PACKAGE.format(tool)}: not found in {source}")
            continue
        state, changed, extra = check_package(tool, target)
        detail = f" ({len(changed)} changed, {len(extra)} unexpected file(s))" if state == "modified" else ""
        out(f"{PACKAGE.format(tool)}: {state}{detail}")
        for name in changed[:5]:
            out(f"    differs: {name}")
        if state != "ok":
            broken.append(tool)
            root = installed_dir(tool)
            if root and not dry_run:
                for name in extra:
                    with contextlib.suppress(OSError):
                        (root / name).unlink()
    rc = 0
    if broken:
        res = do_install(broken, source, installer, force=True, dry_run=dry_run, runner=runner, out=out, no_build_isolation=no_build_isolation)
        rc = 1 if any(r in ("failed", "missing") for r in res.values()) else 0
    else:
        out("Code matches the release; nothing to reinstall.")
    if hosts and (dry_run or is_installed("suite")):
        for tool in reversed(tools):
            if is_installed(tool):
                cmd = [sys.executable, "-m", MODULE.format(tool), "uninstall", *host_flags(hosts)]
                if tool == "suite":
                    cmd.append("--keep-packages")
                if dry_run:
                    out(f"would run {' '.join(cmd)}")
                else:
                    runner(cmd)
        rc = register_hooks(dry_run=dry_run, hosts=hosts, runner=runner, out=out) or rc
    return rc


Runner = Callable[[list[str]], "subprocess.CompletedProcess[str]"]


def run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    """Run from the installer's own folder: `python -m` imports from the current folder first."""
    try:
        return subprocess.run(cmd, capture_output=True, text=True, check=False, cwd=HERE)
    except OSError as exc:
        return subprocess.CompletedProcess(cmd, 127, "", str(exc))


def _hint(stderr: str) -> str:
    if "externally-managed-environment" in stderr or "externally managed" in stderr:
        return "  hint: this Python is managed by your OS. Create a venv (python -m venv .venv), activate it, run this script again."
    if "No module named pip" in stderr:
        return "  hint: this Python has no pip. Run `python -m ensurepip --user`, or use uv (https://docs.astral.sh/uv/)."
    return ""


# ---- actions ------------------------------------------------------------------------------------


def do_install(
    tools: list[str], source: Path, installer: str, *, force: bool, dry_run: bool, runner: Runner | None = None, out=print, no_build_isolation: bool = False
) -> dict[str, str]:
    runner = runner or run
    results: dict[str, str] = {}
    for n, tool in enumerate(tools, 1):
        target = target_for(source, tool)
        label = f"[{n}/{len(tools)}] {PACKAGE.format(tool)}"
        if target is None:
            out(f"{label}: not found in {source}")
            results[tool] = "missing"
            continue
        cmd = install_cmd(installer, target, force=force, no_build_isolation=no_build_isolation)
        if target.is_dir() and not no_build_isolation and n == 1:
            out(
                "note: installing from source folders; pip downloads the build backend (setuptools) from PyPI. "
                "Use the release wheels, or pre-install setuptools and pass --no-build-isolation, to stay offline."
            )
        if dry_run:
            out(f"{label}: would run {' '.join(cmd)}")
            results[tool] = "planned"
            continue
        out(f"{label}: installing from {target} ...")
        proc = runner(cmd)
        if proc.returncode == 0:
            out(f"{label}: installed")
            results[tool] = "installed"
        else:
            out(f"{label}: FAILED (exit {proc.returncode})")
            for line in (proc.stderr or proc.stdout).strip().splitlines()[-6:]:
                out(f"    {line}")
            hint = _hint(proc.stderr or "")
            if hint:
                out(hint)
            results[tool] = "failed"
    return results


def do_uninstall(
    tools: list[str], installer: str, *, dry_run: bool, hosts: list[str] | None = None, remove_packages: bool = True,
    purge: bool = False, runner: Runner | None = None, installed: Callable[[str], bool] | None = None, out=print,
) -> dict[str, str]:
    """Remove hooks for the chosen hosts (`python -m promptsuite_<tool> uninstall [--host]`), then the package. Reverse order."""
    runner = runner or run
    installed = installed or is_installed
    hosts = list(HOSTS) if hosts is None else hosts
    results: dict[str, str] = {}
    ordered = list(reversed(tools))
    for n, tool in enumerate(ordered, 1):
        label = f"[{n}/{len(ordered)}] {PACKAGE.format(tool)}"
        if not installed(tool):
            out(f"{label}: not installed")
            results[tool] = "absent"
            continue
        steps: list[list[str]] = []
        if hosts:
            base = [sys.executable, "-m", MODULE.format(tool), "uninstall", *host_flags(hosts), *(["--purge", "--yes"] if purge else [])]
            steps.append(base + (["--keep-packages"] if tool == "suite" else []))
        if remove_packages:
            steps.append(uninstall_cmd(installer, PACKAGE.format(tool)))
        if dry_run:
            for cmd in steps:
                out(f"{label}: would run {' '.join(cmd)}")
            results[tool] = "planned"
            continue
        ok = True
        for cmd in steps:
            proc = runner(cmd)
            if proc.returncode == 0:
                continue
            is_package_step = remove_packages and cmd is steps[-1]
            out(f"{label}: {'package removal' if is_package_step else 'hook removal'} FAILED (exit {proc.returncode})")
            for line in (proc.stderr or proc.stdout).strip().splitlines()[-4:]:
                out(f"    {line}")
            ok = ok and not is_package_step
        done = "removed" if remove_packages else "hooks removed (package kept)"
        out(f"{label}: {done if ok else 'NOT removed'}")
        results[tool] = ("removed" if remove_packages else "hooks-removed") if ok else "failed"
    return results


def _config_dirs(environ: Mapping[str, str] | None = None) -> tuple[Path, Path]:
    env = os.environ if environ is None else environ
    return (
        Path(env.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude"),
        Path(env.get("COPILOT_HOME") or Path.home() / ".copilot"),
    )


def remove_backups(environ: Mapping[str, str] | None = None, *, dry_run: bool = False, out=print) -> int:
    """Delete the timestamped `.bak-*` copies our tools made of settings.json and promptsuite_*.json. Returns the count."""
    claude, copilot = _config_dirs(environ)
    found = [*claude.glob("settings.json.bak-*"), *(copilot / "hooks").glob("promptsuite_*.json.bak-*")]
    for path in found:
        out(f"{'would remove' if dry_run else 'removing'} backup {path}")
        if not dry_run:
            try:
                path.unlink()
            except OSError as exc:
                out(f"  could not remove {path}: {exc}")
    return len(found)


def leftovers(environ: Mapping[str, str] | None = None) -> list[str]:
    """Files an uninstall should have removed (hooks, /promptsuite skills) but that are still there."""
    claude, copilot = _config_dirs(environ)
    left: list[str] = []
    try:
        if _OURS_RE.search((claude / "settings.json").read_text(encoding="utf-8")):
            left.append(str(claude / "settings.json") + " (still lists PromptSuite hooks)")
    except OSError:
        pass
    left += [str(p) for p in (copilot / "hooks").glob("promptsuite_*.json")]
    left += [str(p) for p in (claude / "skills" / "promptsuite", copilot / "skills" / "promptsuite") if p.exists()]
    return left


DATA_DIR_NAMES = (
    "promptsuite-telemetry", "promptsuite-compact", "promptsuite-library",
    "promptsuite-shield", "promptsuite-estimate", "promptsuite-flightlog",
)


def file_mode_warnings(environ: Mapping[str, str] | None = None) -> list[str]:
    """POSIX only: warn about PromptSuite files other accounts can change or read. Never changes a mode.

    - Hook settings and hook files that are group- or world-writable: another account could change what runs.
    - Data folders that are group- or world-readable: they hold recorded prompts and settings.
    """
    if os.name == "nt":
        return []
    claude, copilot = _config_dirs(environ)
    warnings: list[str] = []

    def _check(path: Path, *, data: bool) -> None:
        try:
            mode = path.stat().st_mode & 0o777
        except OSError:
            return
        if mode & 0o022:
            warnings.append(
                f"{path} is writable by other accounts (mode {mode:o}); they could change what runs. "
                f"Fix: chmod go-w {path}"
            )
        elif data and mode & 0o077:
            warnings.append(
                f"{path} is readable by other accounts (mode {mode:o}); it can hold prompts and settings. "
                f"Fix: chmod -R go-rwx {path}"
            )

    for path in (claude / "settings.json", *sorted((copilot / "hooks").glob("promptsuite_*.json"))):
        if path.exists():
            _check(path, data=False)
    for base in _data_bases(environ):
        for name in DATA_DIR_NAMES:
            folder = base / name
            if folder.is_dir():
                _check(folder, data=True)
    return warnings


# ---- old names (before the promptsuite rename) ----------------------------------------------------
# No compatibility layer: the tools only know the new names. This one-off step, run by install, upgrade
# and repair, moves what the old `prompt-*` release left behind so nothing fails or is lost silently.

OLD_TOOLS = ("telemetry", "compact", "library", "shield", "estimate")
_OLD_HOOK_RE = re.compile(r"prompt[-_](?:suite|telemetry|compact|library|shield|estimate)(?![a-z])")


def _data_bases(environ: Mapping[str, str] | None = None) -> list[Path]:
    env = os.environ if environ is None else environ
    if os.name == "nt":
        return [Path(env.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")]
    return [Path(env.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")]


def old_installation(environ: Mapping[str, str] | None = None) -> dict[str, list[str]]:
    """What an earlier `prompt-*` release left: pip packages, Copilot hook files, Claude hook entries, data folders."""
    import importlib.metadata as md

    claude, copilot = _config_dirs(environ)
    found: dict[str, list[str]] = {"packages": [], "copilot_hooks": [], "claude_settings": [], "data": []}
    for name in ("prompt-suite", *(f"prompt-{t}" for t in OLD_TOOLS)):
        try:
            md.version(name)
            found["packages"].append(name)
        except md.PackageNotFoundError:
            pass
    found["copilot_hooks"] = [str(p) for p in sorted((copilot / "hooks").glob("prompt_*.json"))]
    if _strip_old_claude_hooks(claude / "settings.json", write=False):
        found["claude_settings"].append(str(claude / "settings.json"))
    for base in _data_bases(environ):
        for old in ("prompt-suite", *(f"prompt-{t}" for t in OLD_TOOLS)):
            if (base / old).is_dir():
                found["data"].append(str(base / old))
    return found


def _strip_old_claude_hooks(path: Path, *, write: bool = True) -> int:
    """Remove hook entries and the status line that still run an old `prompt_*` module. Returns how many."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    if not isinstance(data, dict):
        return 0
    removed = 0
    hooks = data.get("hooks")
    if isinstance(hooks, dict):
        for event in list(hooks):
            groups = hooks[event]
            if not isinstance(groups, list):
                continue
            kept_groups = []
            for group in groups:
                inner = group.get("hooks") if isinstance(group, dict) else None
                if isinstance(inner, list):
                    keep = [h for h in inner if not _OLD_HOOK_RE.search(json.dumps(h))]
                    removed += len(inner) - len(keep)
                    if not keep:
                        continue
                    group = {**group, "hooks": keep}
                kept_groups.append(group)
            if kept_groups:
                hooks[event] = kept_groups
            else:
                del hooks[event]
        if not hooks:
            del data["hooks"]
    status = data.get("statusLine")
    if isinstance(status, dict) and _OLD_HOOK_RE.search(json.dumps(status)):
        del data["statusLine"]
        removed += 1
    if removed and write:
        backup = path.with_name(path.name + ".bak-promptsuite-rename")
        raw_bytes = path.read_bytes()
        mode = os.stat(path).st_mode & 0o777
        try:
            bfd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(bfd, "wb") as bf:
                bf.write(raw_bytes)
            if os.name != "nt":
                os.chmod(backup, 0o600)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".settings-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(json.dumps(data, indent=2) + "\n")
            if os.name != "nt":
                os.chmod(tmp, mode)
            os.replace(tmp, path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise
    return removed


def _move_old_data(old: Path) -> str:
    """`prompt-x` -> `promptsuite-x` (`prompt-suite` -> `promptsuite`), files inside renamed the same way."""
    new_name = "promptsuite" if old.name == "prompt-suite" else old.name.replace("prompt-", "promptsuite-", 1)
    new = old.with_name(new_name)
    if new.exists():
        return f"kept {old} (the new folder {new} already exists; merge by hand)"
    os.rename(old, new)
    for child in sorted(new.iterdir()):
        for prefix in (old.name, old.name.replace("-", "_")):
            if child.name.startswith(prefix):
                child.rename(child.with_name(new_name + child.name[len(prefix):]))
                break
    return f"moved {old} -> {new}"


def migrate_old_names(
    installer: str, *, dry_run: bool, runner: Runner | None = None,
    environ: Mapping[str, str] | None = None, out=print,
) -> bool:
    """Clean up an earlier `prompt-*` install. True if the new tools can continue (nothing blocking failed)."""
    runner = runner or run
    found = old_installation(environ)
    ok = True
    for path in found["claude_settings"]:
        out(f"{'would remove' if dry_run else 'removing'} old prompt_* hooks from {path}")
        if not dry_run:
            _strip_old_claude_hooks(Path(path))
    for path in found["copilot_hooks"]:
        out(f"{'would delete' if dry_run else 'deleting'} old Copilot hook file {path}")
        if not dry_run:
            try:
                Path(path).unlink()
            except OSError as exc:
                out(f"  could not delete {path}: {exc}")
                ok = False
    for name in found["packages"]:
        cmd = uninstall_cmd(installer, name)
        if dry_run:
            out(f"would run {' '.join(cmd)}")
        elif runner(cmd).returncode != 0:
            out(f"could not uninstall the old package {name}; run: {' '.join(cmd)}")
            ok = False
    for folder in found["data"]:
        if dry_run:
            out(f"would move the old data folder {folder}")
        else:
            try:
                out(_move_old_data(Path(folder)))
            except OSError as exc:
                out(f"could not move {folder}: {exc}")
                ok = False
    return ok



HOSTS = ("claude", "copilot")
HOST_NAMES = {"claude": "Claude Code", "copilot": "Copilot CLI"}
_OURS_RE = re.compile(r"promptsuite[-_](?:shield|compact|estimate|telemetry|flightlog)")


def parse_hosts(value: str | None) -> list[str] | None:
    """`--hosts` value to a host list: claude, copilot, both, none; comma separated. None when unset."""
    if value is None:
        return None
    wanted: list[str] = []
    for part in (v.strip().lower() for v in value.split(",") if v.strip()):
        if part in ("both", "all"):
            wanted += list(HOSTS)
        elif part in HOSTS:
            wanted.append(part)
        elif part != "none":
            raise InstallError(f"unknown host {part!r}; choose from claude, copilot, both, none")
    return [h for h in HOSTS if h in wanted]


def detect_hosts(environ: Mapping[str, str] | None = None) -> list[str]:
    """Hosts that already have our hooks, so an upgrade keeps the earlier choice."""
    env = os.environ if environ is None else environ
    found: list[str] = []
    claude_dir = Path(env.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    try:
        if _OURS_RE.search((claude_dir / "settings.json").read_text(encoding="utf-8")):
            found.append("claude")
    except OSError:
        pass
    copilot_dir = Path(env.get("COPILOT_HOME") or Path.home() / ".copilot") / "hooks"
    if copilot_dir.is_dir() and any(copilot_dir.glob("promptsuite_*.json")):
        found.append("copilot")
    return found


def host_flags(hosts: list[str]) -> list[str]:
    """Flags for a tool's own `init`/`uninstall`: one host -> `--<host>`; both (or none) -> no flag."""
    return [f"--{hosts[0]}"] if len(hosts) == 1 else []


def register_hooks(
    *, dry_run: bool, hosts: list[str] | None = None, runner: Runner | None = None, out=print
) -> int:
    runner = runner or run
    hosts = list(HOSTS) if hosts is None else hosts
    cmd = [sys.executable, "-m", "promptsuite", "init", "--apply"]
    cmd += host_flags(hosts)  # one host only: the other is left untouched
    names = " and ".join(HOST_NAMES[h] for h in hosts)
    if dry_run:
        out(f"would run {' '.join(cmd)}")
        return 0
    out(f"Registering hooks and /promptsuite for {names} ...")
    proc = runner(cmd)
    for line in (proc.stdout or "").strip().splitlines():
        out(f"  {line}")
    if proc.returncode != 0:
        out(f"hook registration FAILED (exit {proc.returncode}): {(proc.stderr or '').strip()[-300:]}")
    return proc.returncode


def toggle_all(
    enable: bool, tools: list[str], *, dry_run: bool, runner: Runner | None = None, out=print
) -> int:
    """Turn every installed tool on or off with `<python> -m promptsuite on|off --only ...`.

    On/off is a per-tool switch, not per host: it applies to whichever hosts have hooks registered."""
    verb = "on" if enable else "off"
    names = [t for t in tools if t in TOGGLE_TOOLS]
    if not names:
        return 0
    cmd = [sys.executable, "-m", "promptsuite", verb, "--only", ",".join(names)]
    if dry_run:
        out(f"would run {' '.join(cmd)}")
        return 0
    out(f"Turning {', '.join(names)} {verb} ...")
    proc = (runner or run)(cmd)
    for line in (proc.stdout or "").strip().splitlines():
        out(f"  {line}")
    if proc.returncode != 0:
        out(f"turning tools {verb} FAILED (exit {proc.returncode}): {(proc.stderr or '').strip()[-300:]}")
    return proc.returncode


def choose_hosts(
    mode: str,
    args_hosts: list[str] | None,
    hooks_flag: bool | None,
    *,
    assume_yes: bool,
    input_fn: Callable[[str], str] = input,
    detected: list[str] | None = None,
) -> list[str]:
    """Hosts to act on. Flags win. Otherwise ask per host: install defaults to yes, upgrade defaults to
    what is already registered, uninstall only asks about hosts that have our hooks."""
    if args_hosts is not None:
        return args_hosts
    if hooks_flag is not None:
        return list(HOSTS) if hooks_flag else []
    have = detect_hosts() if detected is None else detected
    candidates = (have or list(HOSTS)) if mode == "uninstall" else list(HOSTS)  # uninstall cleans both if none found
    if assume_yes:  # no questions: upgrade keeps what is registered, install registers both, uninstall removes what exists
        return list(have) if mode == "upgrade" and have else list(candidates)
    chosen = []
    for host in candidates:
        default = True if mode != "upgrade" or not have else host in have
        verb = "Remove hooks and /promptsuite from" if mode == "uninstall" else "Register hooks and /promptsuite for"
        if ask_yes_no(f"{verb} {HOST_NAMES[host]}?", default=default, input_fn=input_fn):
            chosen.append(host)
    return chosen


# ---- prompts ------------------------------------------------------------------------------------


def ask_yes_no(question: str, *, default: bool = False, input_fn: Callable[[str], str] = input) -> bool:
    suffix = " [Y/n] " if default else " [y/N] "
    while True:
        try:
            reply = input_fn(question + suffix).strip().lower()
        except EOFError:
            return default
        if not reply:
            return default
        if reply in ("y", "yes"):
            return True
        if reply in ("n", "no"):
            return False
        print("Please answer y or n.")


def ask_mode(input_fn: Callable[[str], str] = input) -> str:
    """'install', 'upgrade', 'repair', 'uninstall' or 'quit'."""
    while True:
        try:
            reply = input_fn("Install (i), upgrade all (g), repair (r), uninstall all (u), or quit (q)? ").strip().lower()
        except EOFError:
            return "quit"
        for word, mode in (("i", "install"), ("g", "upgrade"), ("r", "repair"), ("u", "uninstall"), ("q", "quit")):
            if reply in (word, mode):
                return mode
        print("Please answer i, g, r, u or q.")


# ---- main ---------------------------------------------------------------------------------------


def parse_tools(only: str | None) -> list[str]:
    if not only:
        return list(TOOLS)
    wanted = [t.strip().removeprefix("promptsuite-") for t in only.split(",") if t.strip()]
    bad = [t for t in wanted if t not in TOOLS]
    if bad:
        raise InstallError(f"unknown tool(s): {', '.join(bad)}; choose from {', '.join(TOOLS)}")
    return [t for t in TOOLS if t in wanted]


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="install.py", description="Install or uninstall PromptSuite tools (no exe, no uv required).")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--install", action="store_true", help="install without choosing from the menu")
    mode.add_argument("--upgrade", action="store_true", help="upgrade every tool (reinstall from --source) and refresh hooks")
    mode.add_argument("--repair", action="store_true", help="reinstall missing or modified tool code and rewrite hooks and /promptsuite")
    mode.add_argument("--uninstall", action="store_true", help="uninstall without choosing from the menu")
    p.add_argument("-y", "--yes", action="store_true", help="do not ask for confirmation (default mode: install)")
    p.add_argument("--only", help="comma-separated tools (telemetry,compact,library,shield,estimate,flightlog,suite)")
    p.add_argument("--source", help="folder with tools/<name> directories or promptsuite_*.whl files")
    p.add_argument("--installer", choices=("auto", "uv", "pip"), default="auto")
    p.add_argument("--force", action="store_true", help="reinstall even if already installed")
    p.add_argument(
        "--no-build-isolation", action="store_true",
        help="source installs: build with the setuptools already installed instead of downloading it from PyPI",
    )
    p.add_argument("--hosts", metavar="LIST", help="hosts to act on, comma separated: claude, copilot, both or none. Install/upgrade: hosts to register. Uninstall: hosts to remove hooks from (packages are removed only when no host keeps hooks). Skips the questions")
    toggle = p.add_mutually_exclusive_group()
    toggle.add_argument("--enable-all", action="store_true", help="after install or upgrade, turn every installed tool on (telemetry, compact, shield, estimate, flightlog)")
    toggle.add_argument("--disable-all", action="store_true", help="after install or upgrade, turn every installed tool off")
    p.add_argument("--check", action="store_true", help="only check prerequisites (Python 3.10+, pip, uv optional) and exit")
    p.add_argument("--purge", action="store_true", help="uninstall: also delete the tools' data (prompts, hash chain, config) and the .bak backups; only when no host keeps hooks")
    p.add_argument("--keep-packages", action="store_true", help="uninstall: remove hooks but keep the Python packages")
    p.add_argument("--hooks", dest="hooks", action="store_true", default=None, help="same as --hosts both")
    p.add_argument("--no-hooks", dest="hooks", action="store_false", help="same as --hosts none")
    p.add_argument("--dry-run", action="store_true", help="print the commands without running them")
    p.add_argument("--verify", metavar="ARCHIVE", help="check an archive's SHA-256 against SHA256SUMS (hashlib) and exit")
    p.add_argument("--checksums", metavar="FILE", help="checksum file for --verify (default: SHA256SUMS next to the archive)")
    return p


def main(argv: list[str] | None = None, *, input_fn: Callable[[str], str] = input) -> int:
    args = build_parser().parse_args(argv)
    try:
        if sys.version_info < MIN_PYTHON:
            raise InstallError(f"Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]}+ required (this is {sys.version.split()[0]})")
        if args.verify:
            return 0 if verify(Path(args.verify), Path(args.checksums) if args.checksums else None) else 1
        rows, prereq_ok = check_prerequisites()
        print_prerequisites(rows)
        if args.check:
            return 0 if prereq_ok else 1
        if not prereq_ok:
            print("Install the FAIL items above, then run the installer again. Nothing changed.")
            return 1
        tools = parse_tools(args.only)
        installer = choose_installer(args.installer)
        mode = (
            "uninstall" if args.uninstall else "upgrade" if args.upgrade else "repair" if args.repair
            else "install" if (args.install or args.yes) else ask_mode(input_fn)
        )
        if mode == "quit":
            print("Nothing changed.")
            return 0

        print(f"Python:    {sys.executable}")
        print(f"Installer: {'uv pip' if installer == 'uv' else 'python -m pip'}  (no console-script exes are created or used)")
        print(f"Tools:     {', '.join(PACKAGE.format(t) for t in tools)}")

        hosts_arg = parse_hosts(args.hosts)
        detected = detect_hosts()

        if mode == "uninstall" and (args.enable_all or args.disable_all):
            raise InstallError("--enable-all and --disable-all apply to install or upgrade, not uninstall")
        if mode == "repair" and (args.enable_all or args.disable_all):
            raise InstallError("--enable-all and --disable-all apply to install or upgrade, not repair")
        if mode not in ("uninstall",) and args.purge:
            raise InstallError("--purge applies to uninstall only")

        if mode == "uninstall":
            hosts = choose_hosts(
                "uninstall", hosts_arg, args.hooks, assume_yes=args.yes, input_fn=input_fn, detected=detected
            )
            left = [h for h in detected if h not in hosts]
            remove_packages = not args.keep_packages and not left
            if left and not args.keep_packages:
                print(f"Hooks stay for {' and '.join(HOST_NAMES[h] for h in left)}, so the packages are kept.")
            what = ", ".join(HOST_NAMES[h] for h in hosts) or "no host"
            if not (
                args.yes
                or ask_yes_no(
                    f"Remove hooks for {what}{' and the tools' if remove_packages else ''} (your data stays)?",
                    input_fn=input_fn,
                )
            ):
                print("Nothing changed.")
                return 0
            purge = args.purge
            if not purge and not args.yes and remove_packages:
                purge = ask_yes_no(
                    "Also delete your data (recorded prompts, audit hash chain, configs, .bak backups)? This cannot be undone.",
                    input_fn=input_fn,
                )
            if purge and not remove_packages:
                print("Data and backups are kept: some hooks or packages remain.")
                purge = False
            results = do_uninstall(
                tools, installer, dry_run=args.dry_run, hosts=hosts, remove_packages=remove_packages, purge=purge
            )
            bad = [t for t, r in results.items() if r == "failed"]
            if purge:
                remove_backups(dry_run=args.dry_run)
            if remove_packages and not args.dry_run:
                left = leftovers()
                if left:
                    print("Still present (remove by hand):\n  " + "\n  ".join(left))
                    bad = bad or ["leftovers"]
                if not purge:
                    print("Your data was kept (recorded prompts, configs). Run the uninstall with --purge to delete it too.")
            print("Done." if not bad else f"Some tools could not be removed: {', '.join(bad)}")
            print(ROUTER_REMOVED_NOTE)
            return 1 if bad else 0

        upgrade = mode == "upgrade"
        source = find_source(args.source)
        print(f"Source:    {source}")
        old = old_installation()
        if any(old.values()):
            print("An installation from before the promptsuite rename was found:")
            for kind, items in old.items():
                for item in items:
                    print(f"  {kind}: {item}")
            if args.yes or ask_yes_no(
                "Remove the old hooks and packages and move the old data to the new names?", default=True, input_fn=input_fn
            ):
                migrate_old_names(installer, dry_run=args.dry_run)
            else:
                print("Left as is. Old hooks fail until they are removed (this installer can do it on the next run).")
        if mode == "repair":
            if not (args.yes or ask_yes_no("Check every tool against this source and fix what is missing or changed?", default=True, input_fn=input_fn)):
                print("Nothing changed.")
                return 0
            hosts = choose_hosts("upgrade", hosts_arg, args.hooks, assume_yes=args.yes, input_fn=input_fn, detected=detected)
            return do_repair(
                tools, source, installer, hosts, dry_run=args.dry_run, no_build_isolation=args.no_build_isolation
            )
        question = "Upgrade these tools now (hooks are refreshed, your data stays)?" if upgrade else "Install these tools now?"
        if not (args.yes or ask_yes_no(question, default=True, input_fn=input_fn)):
            print("Nothing changed.")
            return 0
        results = do_install(
            tools, source, installer, force=args.force or upgrade, dry_run=args.dry_run,
            no_build_isolation=args.no_build_isolation,
        )
        failed = [t for t, r in results.items() if r in ("failed", "missing")]
        rc = 1 if failed else 0
        if any(r in ("installed", "planned") for r in results.values()):
            hosts = choose_hosts(
                mode, hosts_arg, args.hooks, assume_yes=args.yes, input_fn=input_fn, detected=detected
            )
            if hosts and (args.dry_run or is_installed("suite")):
                rc = register_hooks(dry_run=args.dry_run, hosts=hosts) or rc
            elif hosts:
                print("promptsuite is not installed, so hooks were not registered. Install it, then run: "
                      f"{py_cmd('promptsuite', 'init', '--apply', *host_flags(hosts))}")
            else:
                print("Hooks were not registered. Later: " f"{py_cmd('promptsuite', 'init', '--apply')} [--claude|--copilot]")
        toggled = None
        if args.enable_all or args.disable_all:
            toggled = args.enable_all
        elif not args.yes and not args.dry_run and any(r == "installed" for r in results.values()):
            toggled = True if ask_yes_no(
                "Turn all tools on now? (telemetry then records prompts; you can turn them off any time)",
                default=False, input_fn=input_fn,
            ) else None
        if toggled is not None and (args.dry_run or is_installed("suite")):
            installed_tools = [t for t in tools if results.get(t) in ("installed", "planned") or is_installed(t)]
            rc = toggle_all(toggled, installed_tools, dry_run=args.dry_run) or rc
        elif toggled is not None:
            print(f"promptsuite is not installed, so tools were not turned {'on' if toggled else 'off'}.")
        print(ROUTER_REMOVED_NOTE)
        print(f"Next: {py_cmd('promptsuite', 'on')}   (turns tools on; `off` turns them off)   |   /promptsuite shield on   (inside Claude Code or Copilot)")
        if failed:
            print(f"Failed or missing: {', '.join(failed)}")
        if not args.dry_run:
            for warning in file_mode_warnings():
                print(f"Warning: {warning}")
        return rc
    except InstallError as exc:
        print(f"install.py: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:  # pragma: no cover
        print("\nInterrupted.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
