# Changelog — PromptSuite CLI

All notable changes to `tools/suite/` are documented here under the unified PromptSuite version.

## [Unreleased]

### Security

- Tool commands, `/promptsuite`, pip calls and Mission Control jobs start Python with `-E -P`, so nothing is imported from the current folder. `status` and `doctor` report hooks in the old form as outdated.
- Text output writes control characters as text (for example `\x1b`), so a stored value cannot control the terminal. Mission Control's terminal view does the same.
- Remote HTTPS installs pin each connection to a validated public IP (IPv4 and IPv6 literals and DNS names), and fall back to the next validated IP when one fails. Non-public answers are refused.
- Remote bundles must contain wheels. `.tar.gz` source distributions are accepted only from local folders.
- Warnings on stderr when `PROMPTSUITE_REPO` selects a non-default release repository, and when a download's `SHA256SUMS` comes from the archive's own host without `--sha256`.
- Mission Control rejects `..` segments in `source=path` values.
- `doctor` warns when Claude Code is set to `bypassPermissions` or a shell profile starts an agent with permission prompts skipped. It reports the Shield `skip_permissions` mode in force. Warnings only; the exit code does not change.

- `control --writable` no longer skips the single-use unlock code; every action still needs it. The flag applies to that run only.
- Mission Control refuses to bind to any address other than `127.0.0.1`, even if called from code.
- Release verification is documented: `SHA256SUMS` proves the archive matches the release's checksum file. Build provenance (`gh attestation verify`) only exists where GitHub stores attestations, which excludes this private, user-owned repository.

### Fixed

- Mission Control reads the body of a request it refuses, so the reply is not lost on Windows.
- `on` and `off` help text now lists every tool they switch (telemetry, compact, shield, estimate); library stays manual.

### Added

- `doctor` has a read-only VS Code section: it finds VS Code's user `settings.json` on Windows, macOS and Linux, reports `chat.useHooks`, `chat.hooks.showWarnings` and the Copilot OTel key, counts the Copilot hook files in `~/.copilot/hooks/`, and prints the snippets to add by hand. It never edits VS Code settings. Covered by path tests for all three platforms.
- Installer prerequisite check before any change: Python 3.13+ and pip are required (the installer stops with a pass/fail table if they fail); uv is optional and the installer uses pip without it. New `scripts/install.py --check` runs only this check.

### Changed

- **BREAKING:** renamed `prompt-suite` to `promptsuite`: import package `prompt_suite` is now `promptsuite` (`python -m promptsuite`), env vars `PROMPT_...` are now `PROMPTSUITE_...`, the data folder is `promptsuite`, and the Copilot hook file is `promptsuite.json`. No compatibility layer. Hook entries that name a console script are no longer recognised or rewritten.

### Removed

- **BREAKING:** the `router` tool is gone from `install`, `upgrade`, `init`, `on`/`off`, `status`, `doctor`, `uninstall`, Mission Control (tool card, tier-mix panel, routed KPI, `routed_pct`/`router` payload keys) and `/promptsuite` (`/promptsuite router ...`). `--only router` is rejected with the plugin uninstall commands. No more router bundle staging or `copilot plugin install`.
- Migration helpers: `uninstall` removes the legacy `<suite home>/router/` stage dir (refuses symlinks), `doctor` warns when old router plugin leftovers exist, and `scripts/install.py` prints the two plugin uninstall commands.

### Added

- Installer: `--repair` (reinstall missing or modified code, rewrite hooks and skills) and `--uninstall --purge` (data and `.bak` backups); uninstall lists leftovers. E2E covers tamper, repair and purge.
- Installer: `--enable-all` / `--disable-all` (mutually exclusive) run `prompt_suite on|off` for the installed tools after install or upgrade; an interactive "Turn all tools on now?" question (default no) covers the same.

### Fixed

- `status` reported `claude=not installed` / `copilot=not installed` for every tool because it only recognised the old console-script hook form. It now recognises `<python> -m prompt_<tool> hook <client>` in command, exec/args, bash and powershell entries.
- `status` no longer shows a failed version probe's traceback in the Version column; it falls back to the installed package metadata.
- Hints such as "Enable with: python -m prompt_estimate on" and "Next: ... prompt_suite on" now print the absolute interpreter that is running (quoted when the path has spaces), so they work when a different `python` is first on `PATH`. Applies to the installer and to telemetry, compact, library, shield, estimate and suite.

### Changed

- `/promptsuite` no longer runs settings-changing commands (`on`, `off`, `config ...`, `prune`, ...) from the agent. `run` prints the exact command for you to run with `!` (Claude Code) or in a terminal, and exits 3. Read-only commands still run. This avoids the sandbox `PermissionError` and auto mode's "Undermining Oversight" block.

- Installer: per-host questions (Claude Code, Copilot CLI) for install, upgrade and uninstall, plus `--hosts` and `--keep-packages`. It passes `--claude`/`--copilot` to `init` and each tool's `uninstall`; the suite CLI itself is unchanged.
- `scripts/install.py --upgrade` (upgrade all) and a menu entry for it; uninstall all documented for Windows, macOS and Linux. Installer e2e covers upgrade and uninstall.
- `doctor` reports a `copilot_sandbox` section and, on Windows, warns when the hook interpreter may be unreadable in Copilot's sandbox or when `PATH`/`PYTHONPATH`/`GOPATH`/`JAVA_HOME` list missing folders (a suspected, unverified cause of `0x80070002`). Diagnostic only; it changes nothing.
- Installer: `scripts/install.py --no-build-isolation` builds source installs with the setuptools already installed instead of downloading it from PyPI, and prints a note when installing from source folders. Release wheels need no build step.
- **BREAKING:** removed the `prompt-suite` console script (no `.exe` launcher). Use `python -m prompt_suite`.
- Added `python -m prompt_suite run <tool> <args>` and the `/promptsuite` skill (written by `init --apply`, removed by `uninstall`; a file you wrote yourself is never touched).
- `install` and `uninstall` use the running interpreter (`uv pip` / `pip`), not `uv tool` or `pipx`. Tools are found by import, not by `PATH`.

- Fixed `--installer pip` when the suite itself was installed with pipx (its venv has no pip, so every tool failed): the sibling tools are now installed and uninstalled with `pipx` in that case.
- Documented installing without uv (pip/pipx) and verifying checksums on Windows, macOS and Linux.

- Documented the cross-tool CLI conventions in `docs/commands.md` (flag names, preview model, `--json` vs `--format`, toggles).

- **BREAKING:** removed `prompt-suite dashboard` (and the `dashboard.html` file it wrote). Use `prompt-suite control --snapshot PATH` for the static HTML export and `prompt-suite control --json` for JSON. `prompt-telemetry dashboard` is unchanged. `status` and `--info` no longer report a dashboard path.
- Added **Mission Control** (`prompt-suite control`): a loopback web UI with live in-flight turns, a unified activity feed, lifecycle actions (install, upgrade, init, on/off, uninstall) with dry-run preview and confirmations, per-tool config forms, and a live job log; plus a stdlib terminal UI (`--tui`). Read-only until unlocked with a single-use terminal code (or `--writable`); writes also check Host, Origin, Sec-Fetch-Site and a CSRF token. `--read-only` disables all actions.
- Jobs run through a single-slot, cancellable runner that shares the `ops.lock` with the CLI.
- Moved the dashboard collector, renderer and server into the `prompt_suite.control` package.
- Serialized mutating operations (`install`, `upgrade`, `init`, `on`/`off`, `uninstall`) with an `ops.lock` file in the suite home; a second concurrent run now fails fast with a clear message and stale locks are reclaimed.
- Router staging now swaps directories with a backup and restores the previous bundle if the swap fails.
- `uninstall` refuses to delete a symlinked or out-of-tree router stage directory, and `--purge` refuses when the suite home is a filesystem root or the user's home directory.
- Dashboard server: CSP no longer allows `unsafe-inline` styles (nonce only; bar widths are applied by script), and `/api/data` rejects requests with a foreign or `null` `Origin`.

## [1.11.0] - 2026-12-13

- Registered **Prompt Estimate** (`estimate`, `prompt-estimate`) across `prompt-suite` lifecycle commands (`install`, `upgrade`, `init`, `on`/`off`, `status`, `doctor`, `uninstall`) and the release bundle.
- Added a read-only Prompt Estimate health card and **Estimate accuracy** card (prediction counts, calibrated turns, mean absolute error, warned turns, and task mix from the local SQLite database; numbers only, no prompt text) to `prompt-suite dashboard`, plus an `estimates` KPI in `--json`.

## [1.10.0] - 2026-12-12

- Registered **Prompt Shield** (`shield`, `prompt-shield`) across `prompt-suite` lifecycle commands (`install`, `upgrade`, `init`, `on`/`off`, `status`, `doctor`, `uninstall`).
- Added read-only Prompt Shield health card and guardrails summary (event counts by action and top triggered rules from `events.jsonl`, zero raw secrets exposed) to `prompt-suite dashboard`.

## [1.9.0] - 2026-12-10

- Added `prompt-suite dashboard`: unified single-page scrollable web dashboard aggregating read-only metrics from Telemetry, Router, Compact, and Library without exposing raw prompt text or coupling module internals.
- Writes a self-contained static HTML snapshot (`0600`, offline, zero open ports) by default with `7d/14d/30d/90d` window switching, repository/search filtering, sortable breakdown tables, copyable CLI commands, system-aware light/dark theme toggle, and combined daily `Tokens used` vs `Tokens saved` SVG chart.
- Added optional `--serve [--port N]` strictly read-only loopback server (`127.0.0.1`) with live auto-refresh, `Host` validation, `Sec-Fetch-Site` filtering, and per-request CSP nonces.

## [1.8.0] - 2026-12-10

- Initial release of **PromptSuite CLI** (`tools/suite/`, CLI `prompt-suite`).
- Stdlib-only Python 3.13+ package (`dependencies = []`) managing `router`, `telemetry`, `compact`, and `library` without coupling modules together.
- Added `install` and `upgrade` with local bundle/repo auto-detection, `--from <path-or-url>`, and `--github [version]` download with `SHA256SUMS` verification and zip-slip/symlink protection; prefers `uv tool install` with `pip` fallback.
- Stages `prompt-router` Claude and Copilot bundles locally under `~/.local/share/prompt-suite/router/`, invokes `copilot plugin` when available, and prints exact Claude Code `/plugin` and `--plugin-dir` commands without touching `~/.claude/plugins/`.
- Added `init` (dry-run by default; `--apply` initializes `telemetry` & `compact` hooks and syncs `library` templates while leaving recording/compaction off), `on`/`off` (including `--guard`), read-only `status`, `doctor` (`--strict`), and two-stage safe `uninstall` (`--keep-packages`, `--purge`, `--yes`).
- Added `--only` / `--skip` module filtering and `--json` output across all commands.
