# Changelog — PromptSuite Compact

All notable changes to `tools/compact/` are documented here under the unified PromptSuite version.

## [Unreleased]

### Security

- Hooks start Python with `-E -P` (an equivalent on 3.10), so nothing is imported from the open project. `init --apply` rewrites old hooks and `doctor` reports them. The wrapped command it writes (`promptsuite_compact run -- ...`) starts the same way.
- Text output writes control characters as text (for example `\x1b`), so a stored value cannot control the terminal. The output of wrapped commands, `raw` and `text` is passed on as is.
- The database file is created as 0600 on POSIX before SQLite opens it.

### Documentation

- README lists every command and option: `run --raw/--max-lines`, `text`, `clip`, `status`, `tail`, `doctor --json`, `guard status`, `ste status`, `init` and `uninstall` flags.

### Changed

- **BREAKING:** renamed `prompt-compact` to `promptsuite-compact`: import package `prompt_compact` is now `promptsuite_compact` (`python -m promptsuite_compact`), env vars `PROMPT_...` are now `PROMPTSUITE_...`, the data folder is `promptsuite-compact`, and the Copilot hook file is `promptsuite_compact.json`. No compatibility layer. Hook entries that name a console script are no longer recognised or rewritten.

### Fixed

- `--version` no longer crashes when the database cannot be read (locked, corrupt, not a database); the schema shows as not initialized.
- Hints ("Next: ...", "Enable with: ...") print the absolute interpreter that is running instead of a bare `python`, which can be a different install.

### Changed

- Copilot CLI hooks on Windows use the documented `powershell` field instead of `exec`/`args`; `init --apply` converts existing entries.
- Windows clipboard no longer calls PowerShell. Reads use stdlib tkinter (no subprocess); writes use `%SystemRoot%\System32\clip.exe` by absolute path. macOS and Linux are unchanged.
- **BREAKING:** removed the `prompt-compact` console script (no `.exe` launcher). Use `python -m prompt_compact`.
- `PreToolUse` rewrites now wrap commands as `<absolute python> -m prompt_compact run -- ...`; shield still unwraps them. `doctor` reports a dead hook interpreter.

- Added `-V` as a short form of `--version` and `doctor --json` (CLI alignment across tools).

- `prompt-compact status --json` prints the same machine-readable state as `--info --json`.

### Changed

- Docs: the STE rewrite section now says prompts with secrets or PII are skipped and the rewrite runs with user settings and hooks off.

## [Unreleased]

### Fixed

- Failures swallowed by hooks and the command runner (stats writes, unexpected hook errors) are now recorded as exception type only in a bounded `errors.log`; `doctor` reports recent ones. Exit codes and output are unchanged.

## [1.12.0] - 2026-12-13

- Opt-in **STE** (Simplified Technical English) prompt rewrite, off by default (`prompt-compact ste on|off`, `--model`, `--effort`, `--timeout`).
- The Claude Code `UserPromptSubmit` hook sends the prompt to a small, low-effort model (default `haiku`, effort `low`) through your own `claude` CLI, then adds the rewritten request and an STE reply-style note as context. The original prompt is never replaced.
- This is the only compact feature that calls a model, so it needs the `claude` CLI and network access. It fails open, skips slash commands, short prompts (< 60 chars) and pastes over 8,000 characters, and drops any rewrite that loses code, inline code, URLs or paths. Bypass with `PROMPT_COMPACT_STE=0`.
- Claude Code hook timeout for `UserPromptSubmit` is now 30s (was 5s); run `prompt-compact init --apply` to refresh it. Copilot CLI is not supported (its prompt hook cannot add context).
- Router's own STE feature is unchanged.

## [1.6.0] - 2026-12-09

- Initial release of **Prompt Compact** (`tools/compact/`, CLI `prompt-compact`).
- Deterministic, stdlib-only local compaction engine (Python 3.13+, zero external dependencies).
- Tool & command output compaction via conservative `PreToolUse` hooks (Claude Code & Copilot CLI) and `prompt-compact run -- <cmd>` with core coding filters: Git (`status`, `diff`, `log`), Tests (`pytest`, `unittest`, `jest`/`vitest`/`npm`/`pnpm`/`yarn test`, `go test`, `cargo test`), Search/Listing (`rg`, `grep`, `ls`, `find`), Linters/Builds (`ruff`, `mypy`, `eslint`, `tsc`, `cargo`/`npm`/`pnpm`/`yarn build`), plus generic fallback.
- Failure-only raw-output ring buffer (`0600`, last 20 failures) via `prompt-compact raw`.
- User prompt & pasted-blob compaction (`prompt-compact text`, `prompt-compact clip`) with `safe`, `balanced`, and `aggressive` presets and strict protection for code blocks, inline code, URLs, paths, flags, and quoted strings.
- Opt-in `UserPromptSubmit` oversized-paste guardrail (`prompt-compact guard on`) with one-shot retry bypass.
- Standalone local SQLite savings store (`prompt-compact stats`, `prompt-compact tail`) and user-owned `config.json` with per-repo overrides.
