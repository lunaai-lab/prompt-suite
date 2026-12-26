# Changelog — PromptSuite Estimate

All notable changes to `tools/estimate/` (`promptsuite-estimate`) are recorded here under PromptSuite's unified release versions.

## [Unreleased]

### Security

- Hooks start Python with `-E -P` (an equivalent on 3.10), so nothing is imported from the open project. `init --apply` rewrites old hooks and `doctor` reports them. `init --apply` also rewrites our old `statusLine`.
- `calculate --diff` and `--staged` run `git diff` with file system monitors, hooks, filters, external diff and text conversion programs switched off, so a repository's own Git config cannot start a program. Submodules are not entered.
- Text output writes control characters as text (for example `\x1b`), so a stored value cannot control the terminal.
- The database file is created as 0600 on POSIX before SQLite opens it.

### Documentation

- README lists every command and option, including `calculate` and `context` flags, `accuracy --by`, `calibration`, `stats`, `tail`, `doctor --json`, and `uninstall`.

### Changed

- **BREAKING:** renamed `prompt-estimate` to `promptsuite-estimate`: import package `prompt_estimate` is now `promptsuite_estimate` (`python -m promptsuite_estimate`), env vars `PROMPT_...` are now `PROMPTSUITE_...`, the data folder is `promptsuite-estimate`, and the Copilot hook file is `promptsuite_estimate.json`. No compatibility layer. Hook entries that name a console script are no longer recognised or rewritten.

### Fixed

- A prompt could be left out of the estimate database when several hooks wrote at once on Windows: a "database is locked" error dropped that row silently (the hook fails open). Lock errors are now retried briefly and the busy timeout is 5 seconds.
- Hints ("Next: ...", "Enable with: ...") print the absolute interpreter that is running instead of a bare `python`, which can be a different install.

### Changed

- Copilot CLI hooks on Windows use the documented `powershell` field instead of `exec`/`args`; `init --apply` converts existing entries.
- **BREAKING:** removed the `prompt-estimate` console script (no `.exe` launcher). Use `python -m prompt_estimate`.
- The `statusLine` command is `<python> -m prompt_estimate statusline`. `doctor` reports a dead hook interpreter instead of checking `PATH`.

- **BREAKING:** `prune --days N` is now `prune --older-than N`, matching `prompt-telemetry` and `prompt-shield`. The old `--days` flag on `prune` is removed.
- Added `prune --dry-run` (prints how many estimates would be deleted, changes nothing) and `stats --days N` (counts only the last N days).
- Added `-V`, `--info --json`, `doctor --json`, and `tail --limit N` / `tail --json` (CLI alignment across tools).

### Fixed

- `errors.log` is now bounded (64 KB cap, trims to the newest half) and only its tail is read.

## [1.11.0] - 2026-12-13

### Added

- Initial **Prompt Estimate** tool (`tools/estimate/`, CLI `prompt-estimate`): Python 3.13+ stdlib-only, offline, deterministic pre-flight full-turn token estimator for Claude Code and GitHub Copilot CLI.
- `calculate` (prompt text, stdin, `@file` mentions, `--file`, `--glob`, `--diff`, `--staged`, `--profile`, `--effort`) and `context` forecasts with cached vs fresh input, a low/mid/high output and tool-loop range, and projected % of the context window; `--max-tokens`, `--max-context-pct`, `--json`, and `--config` give CI gates that exit 1 on breach.
- Always-on context discovery: `CLAUDE.md` variants, `.claude/rules` (honoring `paths:`), `AGENTS.md`, `.github/copilot-instructions.md`, `.github/instructions` (honoring `applyTo:`), skill and agent frontmatter, and MCP server counts (labelled `est.`, never spawned). Live session fill comes from the latest `usage` entry in the Claude transcript.
- Advisory-only hooks that install OFF and always exit 0: Claude `UserPromptSubmit` banner (`systemMessage`, never `additionalContext`), `Stop` / `StopFailure` calibration; Copilot `userPromptSubmitted`, `agentStop` / `sessionEnd` with read-only OTel calibration. `PROMPT_ESTIMATE=0` bypasses them.
- Self-calibration (`accuracy`, `calibration show|reset`) with global, host, and repo scopes shrunk toward defaults; token factor clamped to [0.65, 1.50].
- User-only config with `relaxed` / `balanced` / `strict` presets, numeric and per-repo overrides, `0600` SQLite WAL storage with keyed HMAC hashes and no raw prompt text, opt-in `statusline` that never overwrites an existing `statusLine`, `doctor`, and safe `init` / `uninstall` with backups.
