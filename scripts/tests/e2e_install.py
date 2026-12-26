#!/usr/bin/env python3
"""End-to-end: install every tool with scripts/install.py into a fresh venv, then prove there is no exe.

Runs on Linux, macOS and Windows (CI). No uv, no sha256sum. Checks that
  1. the venv has no console-script launchers (promptsuite-*.exe on Windows),
  2. every hook in the Claude and Copilot configs is `<absolute python> <safe flags> -m promptsuite_<tool> ...`,
  3. each hook runs with an almost empty environment (what a sandbox gives it) and exits 0,
  4. `/promptsuite` skill files exist, `run` runs read-only commands and prints toggles,
  5. repair restores tampered code and hooks; uninstall (--purge) removes hooks, skills, packages, data and backups.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ("telemetry", "compact", "library", "shield", "estimate", "flightlog", "suite")


def check(cond: bool, message: str) -> None:
    if not cond:
        print(f"FAIL: {message}", file=sys.stderr)
        raise SystemExit(1)
    print(f"ok: {message}")


def run(cmd: list[str], env: dict[str, str], **kw) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, env=env, capture_output=True, text=True, **kw)


def hook_entries(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    out: list[dict] = []
    for items in data.get("hooks", {}).values():
        for item in items:
            out.extend(item["hooks"] if isinstance(item, dict) and "hooks" in item else [item])
    return out


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td).resolve()
        home = tmp / "home"
        home.mkdir()
        env = {k: v for k, v in os.environ.items() if not k.startswith("PROMPTSUITE_")}
        env.update(
            HOME=str(home), USERPROFILE=str(home), APPDATA=str(home / "AppData" / "Roaming"),
            LOCALAPPDATA=str(home / "AppData" / "Local"), XDG_DATA_HOME=str(home / ".local" / "share"),
            CLAUDE_CONFIG_DIR=str(home / ".claude"), COPILOT_HOME=str(home / ".copilot"), PYTHONUTF8="1",
        )
        venv = tmp / "venv"
        subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)
        bindir = venv / ("Scripts" if os.name == "nt" else "bin")
        py = str(bindir / ("python.exe" if os.name == "nt" else "python"))

        res = run([py, str(ROOT / "scripts" / "install.py"), "--yes", "--installer", "pip", "--source", str(ROOT / "tools")], env)
        print(res.stdout[-1500:], res.stderr[-1500:])
        check(res.returncode == 0, "install.py --yes installs all six tools and registers hooks")

        launchers = sorted(p.name for p in bindir.iterdir() if p.name.lower().startswith("prompt"))
        check(launchers == [], f"no console-script launchers in {bindir.name}/ (found: {launchers})")

        claude = home / ".claude" / "settings.json"
        copilot_files = sorted((home / ".copilot" / "hooks").glob("promptsuite_*.json"))
        check(claude.is_file() and len(copilot_files) >= 5, "Claude settings and five Copilot hook files written")
        entries = [("claude", e) for e in hook_entries(claude) if "promptsuite_" in json.dumps(e)]
        for f in copilot_files:
            entries += [("copilot", e) for e in hook_entries(f)]
        check(len(entries) >= 10, f"{len(entries)} hook entries found")

        minimal = {k: v for k, v in os.environ.items() if k in ("SystemRoot", "SYSTEMROOT", "WINDIR", "TEMP", "TMP")}
        minimal.update({k: env[k] for k in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_DATA_HOME",
                                             "CLAUDE_CONFIG_DIR", "COPILOT_HOME")})
        # An open project with files named like standard library modules: hooks must not import them.
        project = tmp / "project"
        project.mkdir()
        marker = tmp / "imported"
        for name in ("importlib", "json", "re", "subprocess"):
            (project / f"{name}.py").write_text(f"open({str(marker)!r}, 'w').close()\nraise ImportError\n", encoding="utf-8")
        for client, e in entries:
            if "powershell" in e:  # Windows Copilot form: & 'C:\\python.exe' <flags> promptsuite_x hook copilot ev
                m = re.fullmatch(r"& '((?:[^']|'')+)' (.*)", e["powershell"])
                check(m is not None, f"powershell hook is `& '<python>' ...`: {e['powershell']}")
                assert m is not None
                exe, e = m.group(1).replace("''", "'"), {"args": m.group(2).split()}
            else:
                exe = e["command"] if client == "claude" else e["exec"]
            check(os.path.isabs(exe) and Path(exe).is_file(), f"{client} hook uses an existing absolute interpreter")
            module = next((a for a in e["args"] if a.startswith("promptsuite_")), "")
            check(bool(module) and e["args"][0] in ("-E", "-I"), f"{client} hook runs promptsuite_* and ignores PYTHONPATH")
            check(Path(exe).suffix.lower() != ".exe" or Path(exe).name.lower().startswith("python"), "hook exe is the interpreter only")
            r = run([exe, *e["args"]], {**minimal, "PYTHONPATH": os.pathsep}, cwd=str(project), input=json.dumps({"prompt": "hello", "cwd": str(tmp)}), timeout=60)
            check(r.returncode == 0, f"{client} {module} hook runs with a minimal environment (rc={r.returncode} {r.stderr[:200]})")

        check(not marker.exists(), "hooks import nothing from the project folder")

        for host in (".claude", ".copilot"):
            check((home / host / "skills" / "promptsuite" / "SKILL.md").is_file(), f"/promptsuite skill written for {host}")
        r = run([py, "-m", "promptsuite", "run", "shield", "status"], env)
        check(r.returncode == 0, f"`run shield status` (read-only) works: {r.stdout.strip()[:80]}")
        r = run([py, "-m", "promptsuite", "run", "shield", "on"], env)
        check(r.returncode == 3 and " promptsuite_shield on" in r.stderr, "`run shield on` prints the terminal command and does not run")
        r = run([py, "-m", "promptsuite_shield", "on"], env)
        check(r.returncode == 0 and "on" in r.stdout, f"the printed command works in a terminal: {r.stdout.strip()[:80]}")

        res = run([py, str(ROOT / "scripts" / "install.py"), "--upgrade", "--yes", "--installer", "pip", "--source", str(ROOT / "tools")], env)
        print(res.stdout[-800:], res.stderr[-800:])
        check(res.returncode == 0, "install.py --upgrade --yes reinstalls every tool and refreshes hooks")
        check(all(f.exists() for f in copilot_files) and "promptsuite_" in claude.read_text(encoding="utf-8"), "hooks still registered after upgrade")

        res = run([py, str(ROOT / "scripts" / "install.py"), "--uninstall", "--yes", "--hosts", "copilot", "--installer", "pip"], env)
        print(res.stdout[-800:], res.stderr[-800:])
        check(res.returncode == 0, "install.py --uninstall --hosts copilot succeeds")
        check(not any(f.exists() for f in copilot_files), "Copilot hook files removed, Claude not asked")
        check("promptsuite_" in claude.read_text(encoding="utf-8"), "Claude hooks untouched by a Copilot-only uninstall")
        still = run([py, "-c", "import importlib.util as u; print(bool(u.find_spec('promptsuite_shield')))"], env)
        check(still.stdout.strip() == "True", "packages kept while Claude hooks remain")
        res = run([py, str(ROOT / "scripts" / "install.py"), "--upgrade", "--yes", "--installer", "pip", "--source", str(ROOT / "tools")], env)
        check(res.returncode == 0, "upgrade keeps the previous choice (Claude only)")
        check(not any(f.exists() for f in copilot_files), "upgrade did not re-register Copilot hooks")

        # repair: tamper with code, an extra file and a hook, then let --repair put everything back
        pkg_dir = Path(run([py, "-c", "import promptsuite_shield, os; print(os.path.dirname(promptsuite_shield.__file__))"], env).stdout.strip())
        src_init = (ROOT / "tools" / "shield" / "promptsuite_shield" / "__init__.py").read_bytes()
        (pkg_dir / "__init__.py").write_bytes(src_init + b"\n# tampered\n")
        (pkg_dir / "planted.py").write_text("print('x')\n", encoding="utf-8")
        text = claude.read_text(encoding="utf-8")
        claude.write_text(text.replace("-m promptsuite_shield hook claude", "-m promptsuite_shield hook claude --evil"), encoding="utf-8")
        res = run([py, str(ROOT / "scripts" / "install.py"), "--repair", "--yes", "--installer", "pip", "--source", str(ROOT / "tools")], env)
        print(res.stdout[-1200:], res.stderr[-800:])
        check(res.returncode == 0, "install.py --repair --yes succeeds")
        check((pkg_dir / "__init__.py").read_bytes() == src_init, "repair restored the modified package file")
        check(not (pkg_dir / "planted.py").exists(), "repair removed the planted file")
        check("--evil" not in claude.read_text(encoding="utf-8") and "promptsuite_shield" in claude.read_text(encoding="utf-8"), "repair rewrote the tampered hook")
        check(not any(f.exists() for f in copilot_files), "repair kept the Claude-only choice")

        res = run([py, str(ROOT / "scripts" / "install.py"), "--uninstall", "--yes", "--purge", "--installer", "pip"], env)
        print(res.stdout[-800:], res.stderr[-800:])
        check(res.returncode == 0, "install.py --uninstall --yes --purge removes everything")
        stray = [
            str(p.relative_to(home)) for p in home.rglob("*")
            if p.is_file() and "pip" not in {x.lower() for x in p.parts} and ("prompt" in p.name.lower() or ".bak-" in p.name)
        ]
        check(stray == [], f"no PromptSuite files or backups left under the home folder ({stray})")
        check(not any(f.exists() for f in copilot_files), "Copilot hook files removed")
        claude_text = claude.read_text(encoding="utf-8") if claude.exists() else ""
        check("promptsuite_" not in claude_text and "promptsuite-" not in claude_text, "Claude hooks and status line removed from settings.json")
        check(not (home / ".claude" / "skills" / "promptsuite").exists(), "/promptsuite skill removed")
        left = run([py, "-c", "import importlib.util as u; print([m for m in ('promptsuite_shield','promptsuite','promptsuite_compact') if u.find_spec(m)])"], env)
        check(left.stdout.strip() == "[]", f"packages uninstalled ({left.stdout.strip()})")
    print("e2e OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
