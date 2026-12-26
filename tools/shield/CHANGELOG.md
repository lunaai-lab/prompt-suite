# Changelog — PromptSuite Shield

All notable changes to `tools/shield/` (`promptsuite-shield`) are recorded here under PromptSuite's unified release versions.

## [Unreleased]

### Security

- Hooks start Python with `-E -P` (an equivalent on 3.10), so nothing is imported from the open project. `init --apply` rewrites old hooks and `doctor` reports them.
- `scan --staged` runs `git diff` with file system monitors, hooks, filters, external diff and text conversion programs switched off, so a repository's own Git config cannot start a program. Submodules are not entered. The scan reads the real diff, not the output of a custom diff program. If Git cannot be run this way, the scan stops with an error.
- Text output writes control characters as text (for example `\x1b`), so a stored value cannot control the terminal.
- `cmd_remote_exec_subshell` (`CMD_REMOTE_EXEC`) catches `bash -c "$(curl …)"`, `sh <(curl …)`, `eval "$(curl …)"` and download-then-run chains.
- `cmd_destructive_delete` (`CMD_DELETE`) catches `find <root|home|cwd> … -delete` and inline Python `shutil.rmtree`.
- `cmd_remote_exec_subshell`, `cmd_destructive_delete`, `cmd_rm_rf_root` and `cmd_chmod_777_root` also match quoted targets and `${HOME}`.
- `path_persistence_config` (`PATH_PERSISTENCE`) fires on writes and edits only, for shell startup files, `.git/hooks/*`, `.claude/settings*.json` and `.copilot/hooks/*`.

### Added

- `skip_permissions` setting (`block` by default, or `warn`) and the `cmd_skip_permissions` rule. A shell command that starts Claude Code or Copilot with permission prompts skipped is denied under `block` and asks for confirmation under `warn`.

### Documentation

- README lists every command and option, including `stats --by`, `tail`, `prune --older-than/--dry-run`, `scan --preset/--sarif`, `rules` and `allow` subcommands, and `uninstall`.

### Changed

- **BREAKING:** renamed `prompt-shield` to `promptsuite-shield`: import package `prompt_shield` is now `promptsuite_shield` (`python -m promptsuite_shield`), env vars `PROMPT_...` are now `PROMPTSUITE_...`, the data folder is `promptsuite-shield`, and the Copilot hook file is `promptsuite_shield.json`. No compatibility layer. Hook entries that name a console script are no longer recognised or rewritten.

### Fixed

- Hints ("Next: ...", "Enable with: ...") print the absolute interpreter that is running instead of a bare `python`, which can be a different install.

### Changed

- Copilot CLI hooks on Windows use the documented `powershell` field (`& '<abs python>' -m prompt_shield hook copilot <event>`) instead of `exec`/`args`; `init --apply` converts existing entries. Not yet confirmed on a real sandbox.
- Windows clipboard no longer calls PowerShell. Reads use stdlib tkinter (no subprocess); writes use `%SystemRoot%\System32\clip.exe` by absolute path. macOS and Linux are unchanged.
- **BREAKING:** removed the `prompt-shield` console script (no `.exe` launcher). Use `python -m prompt_shield`.
- `doctor` reports a hook whose interpreter no longer exists. README section for the Copilot CLI sandbox error `0x80070002` and the paths to allow.

- Added `prune --dry-run`: prints how many events would be removed and leaves `events.jsonl` untouched.
- **BREAKING:** `prune --days N` is now `prune --older-than N`, matching `prompt-telemetry` and `prompt-estimate`. The old `--days` flag on `prune` is removed. Default is still 30 days.

### Fixed

- Serialized `events.jsonl` appends and `prune` with a lock file (`events.lock`), so a concurrent hook can no longer lose an event during a prune.
- `errors.log` is now bounded (64 KB cap, trims to the newest half) and only its tail is read.

## [1.10.0] - 2026-12-12

### Added

- Initial **Prompt Shield** module (`tools/shield/`, CLI `prompt-shield`): Python 3.13+ stdlib-only local secret/PII leak blocker and tool-call guardrail for Claude Code and GitHub Copilot CLI.
- Outbound prompt protection (`UserPromptSubmit` / `userPromptSubmitted`) with `safe`, `balanced` (default), and `strict` presets, typed deterministic per-run redaction (`[REDACTED:LABEL:N]`), `0600` redacted copy recovery (plus optional clipboard copy), hard blocks for high-confidence secrets, and 60s HMAC-tracked re-submit override for medium/PII findings.
- `PreToolUse` / `preToolUse` guarding for dangerous/exfiltration shell commands (unwrapping `prompt-compact run --`), sensitive file paths, and secret-bearing `Write`/`Edit` payloads — forcing `ask` confirmation by default with opt-in `deny` globally or per rule.
- Offline & CI CLI utilities: `prompt-shield scan` (files, recursive directories, stdin, and `--staged` git diff with text, `--json`, and `--sarif` outputs), `redact`, and `clip`.
- User-only configuration (`~/.local/share/prompt-shield/config.json`), custom regex rules, per-repo overrides/allowlists, fail-open default with opt-in `fail_closed`, and append-only `0600` `events.jsonl` metadata log with keyed HMAC-SHA256 fingerprints (`stats`, `tail`, `prune`).
