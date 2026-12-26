# Changelog — PromptSuite Library

All notable changes to `tools/library/` are documented here under the unified PromptSuite version.

## [Unreleased]

### Security

- Hints name a command that does not import Python files from the current folder (`-E -P`).
- Text output writes control characters as text (for example `\x1b`), so a stored value cannot control the terminal. `render` and `show --raw` print the template as is.

### Documentation

- README lists every command and option, including `list`/`search` filters, `render --var-file/--stdin-var`, `lint`, `sync`/`unsync` host and target flags, `status`, and `uninstall`.

### Changed

- **BREAKING:** renamed `prompt-library` to `promptsuite-library`: import package `prompt_library` is now `promptsuite_library` (`python -m promptsuite_library`), env vars `PROMPT_...` are now `PROMPTSUITE_...`, the data folder is `promptsuite-library`, and the Copilot hook file is `promptsuite_library.json`. No compatibility layer. Hook entries that name a console script are no longer recognised or rewritten.

### Fixed

- Hints ("Next: ...", "Enable with: ...") print the absolute interpreter that is running instead of a bare `python`, which can be a different install.

### Changed

- Windows clipboard no longer calls PowerShell: writes use `%SystemRoot%\System32\clip.exe` by absolute path. macOS and Linux are unchanged.
- **BREAKING:** removed the `prompt-library` console script (no `.exe` launcher). Use `python -m prompt_library`.
- No console script: run `python -m prompt_library`.

- Added `-V` as a short form of `--version` and `doctor --json` (CLI alignment across tools).

- Added `prompt-library status [--json]` (same data as `--info`) for scripts and the suite.

## [1.7.0] - 2026-12-09

- Initial release of **Prompt Library** (`tools/library/`, CLI `prompt-library`).
- Plain-file Markdown template library (Python 3.13+, stdlib-only, no SQLite DB) with layered precedence: project (`.prompt-library/`) > user (`~/.local/share/prompt-library/templates/`) > built-in pack.
- Ships 8 curated starter templates (`code-review`, `bug-triage`, `test-writer`, `refactor-plan`, `pr-summary`, `explain-code`, `security-audit`, `commit-msg`).
- Declarative renderer supporting `{{var}}`, `{{var|default}}`, `{{#if var}}...{{/if}}`, CLI `--var`, `--var-file`, piped stdin binding, and `--clip` clipboard copy.
- Safe native sync/unsync (`prompt-library sync --apply`) to Claude Code skills (`SKILL.md`) and GitHub Copilot prompt files (`.prompt.md`) with default `pl-` prefix, managed markers, collision protection, and `--prune`.
- Authoring (`new`, `fork`, `delete`), CI-friendly `lint` (syntax, frontmatter, undeclared/unused vars, token budgets), and offline `.tar.gz`/folder `export` and `import`.
