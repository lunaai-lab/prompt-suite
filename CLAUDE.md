# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

PromptSuite is a local-first, stdlib-only (zero runtime dependencies) Python 3.10+ toolkit of hooks and CLIs for Claude Code and GitHub Copilot. It must run on Linux, macOS and Windows and on IT-managed clients.

## Repository conventions

- Every tool lives in its own folder under `tools/` (today: `tools/telemetry/`, `tools/compact/`, `tools/library/`, `tools/shield/`, `tools/estimate/`, `tools/flightlog/`, `tools/suite/`). Put any new tool in `tools/<name>/`, never at the repository root.
- `scripts/` holds the standalone installer (`install.py` + wrappers) and its tests; it is not a tool. No tool may define console scripts or ship executables: hooks and docs use `python -m promptsuite_<tool>` (guarded by `scripts/tests/test_managed_client.py`). Shared hook-launcher code is `tools/_shared/launcher.py`.
- Each tool has its own `README.md`, `CHANGELOG.md`, tests and docs; Python tools share `.github/workflows/python-tool-ci.yml` (called by `ci.yml` for `tools/<name>/**`).
- Names: the suite is `promptsuite` (import `promptsuite`); each tool is `promptsuite-<tool>` (import `promptsuite_<tool>`, data `promptsuite-<tool>`, env `PROMPTSUITE_<TOOL>_*`, Copilot hook file `promptsuite_<tool>.json`). The GitHub repo name and the `tools/<name>/` folders keep their names.
- One suite version in `VERSION`; tool package versions match it. Release notes: root `CHANGELOG.md` plus each tool's section.
- Releases are automatic on merge to `main` after `validate` passes. Use Conventional Commits (`feat:`, `fix:`, `feat!:`) so the version bump is right. `release.yml` rewrites `VERSION` and every `__version__`; don't bump them by hand unless releasing a manual version.
- Layout follows `lunacloud-repo-template`: `docs/` is the website only; plans, decision records and AI files go in `private_docs/` (public here, so nothing confidential). Files listed as managed there are changed there; deviations are listed with reasons in `.github/repo-standard.json`.
- `feat:`/`fix:` PRs should add a user-facing entry to `docs/whats-new.md` (a reminder workflow flags it otherwise).

## Architecture

- **Independent packages.** Each `tools/<name>/` is a separately installable setuptools package (`pyproject.toml`, version from `<pkg>/__init__.py`). No package imports another.
- **Vendored shared code.** `tools/_shared/*.py` (launcher, safe_run, envflag, boundedlog, filelock, clipboard, secrets) is the canonical source; `tools/_shared/sync.py` copies it into each package per its `MANIFEST`. Edit only the `_shared` file, then run `python tools/_shared/sync.py`. CI fails on drift (`--check`).
- **Suite package** (`tools/suite/promptsuite`) is the lifecycle manager: `install`, `init`, `on`/`off`, `status`, `doctor`, `upgrade`, `uninstall`, the `run <tool>` dispatcher behind the `/promptsuite` skill, and Mission Control (`control`).
- **Hooks** are registered into `~/.claude/settings.json` and `~/.copilot/hooks/promptsuite_<tool>.json` as `<absolute python> -E -P -m promptsuite_<tool> ...`. Hooks start in the user's project, so build every command with `launcher.module_argv`/`module_args`, never a bare `[sys.executable, "-m", ...]`. Tools install switched off; on/off is per tool, not per host.
- **Hard constraints** enforced by CI (`.github/scripts/redflag_scan.py`, `scripts/tests/test_managed_client.py`): no `eval`/`exec`, `pickle`, `os.system`, `shell=True`, `ctypes`, base64 blobs, URL hosts outside the allowlist, credential paths, console scripts, or third-party runtime deps. Network access only in explicit opt-in commands.
- **Workflows** must pin actions to commit SHAs, set `permissions`, and use `persist-credentials: false` (`.github/scripts/check_workflows.py`). CI tooling is hash-locked in `.github/security/requirements-*.txt`.

## Commands

Tests use stdlib `unittest`; run from inside the tool folder.

```sh
cd tools/<tool>
python -m unittest discover -s tests -v                 # all tests for one tool
python -m unittest tests.test_rules -v                  # one module
python -m unittest tests.test_rules.SomeTest.test_x     # one test
python ../../.github/scripts/check_coverage.py          # CI test step: needs >=98% line, >=94% branch coverage
bash tests/e2e_installed.sh                             # e2e smoke (non-Windows; needs uv)

pip install -e '.[dev]' && ruff check . && mypy         # lint (ruff + mypy, config in pyproject.toml)
python ../_shared/sync.py --check                       # vendored copies match tools/_shared
```

Claude Code Stop hook: `.claude/settings.json` runs `.claude/hooks/stop_tests.py` after every turn. It runs `scripts/tests` and every `tools/<name>/tests` suite with the commands above, prints output only on failure, and blocks the stop (exit 2) until they pass. It lets the stop through when `stop_hook_active` is set, so a persistent failure cannot loop. The hook uses pytest when it is installed and falls back to `unittest` otherwise. Tests that need an external tool skip when it is missing (e.g. the flightlog `ssh-keygen` tests) and still run in CI.

Repo-level checks (run from the root):

```sh
bash scripts/check.sh                                   # all guards and unit tests below
python -m unittest discover -s scripts/tests -v         # installer + managed-client guardrails
python scripts/tests/e2e_install.py                     # install, run hooks, uninstall
python3 -I .github/scripts/redflag_scan.py .
python3 -I .github/scripts/check_workflows.py .github/workflows
python3 -I -m unittest discover -s .github/scripts -p 'test_*.py' -v
python scripts/install.py --only shield,compact --dry-run
```

When adding a tool, also wire it into `ci.yml` (job selector + call), the `python-tool-ci.yml` dispatch options, `release.yml` version rewrites, `tools/_shared/sync.py` if it vendors shared files, and the several hard-coded tool lists in `scripts/install.py` (`TOOLS`, `TOGGLE_TOOLS`, package names, `_OURS_RE`, `--only` help).
