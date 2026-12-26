# What's new (user-facing summary)

Curated for the site. One section per release, newest first, with only changes
users notice: skip CI, tests, refactors and internal chores. Headings are
`## <version> - <date>` with optional `### Added`, `### Changed`, `### Fixed`.
The site build shows the newest few releases up to the one being deployed.
Every release gets an entry: a curated section here wins; otherwise the build
writes one from the release's `feat`/`fix` commit titles, or "Under-the-hood
improvements" when there are none. Add a curated section for a `feat:` or
`fix:` change when the commit title is not clear to a user. Technical detail
stays in the module changelogs.

## 6.7.7 - 2026-12-26

### Fixed

- **Security: opening an untrusted repository is safer.** Flightlog, `estimate calculate --diff` and `shield scan --staged` no longer start programs that a repository's Git config names. Files that use a Git filter, such as Git LFS, can show as changed in Flightlog.
- **Flightlog redacts more.** Tool inputs with a field such as `password`, and secrets in file names, branch names, dictionary keys, marks and pins, are now removed before storage. Older records are not rewritten: they still verify, and may still hold such text.
- **`verify-bundle` is stricter.** It fails when an evidence bundle holds a file that its manifest does not list.
- **Terminal output is safer.** All tools show control characters in stored text as plain text.

## 6.7.6 - 2026-12-26

### Fixed

- **Security: hooks no longer load Python files from the project you have open.** Before, a file in an untrusted project could run when a PromptSuite hook, status line or `/promptsuite` command started, even with the tool switched off. All tools were affected.
- **What to do:** run `python scripts/install.py --upgrade` from the new release. It rewrites your hooks. If you upgraded another way, run `python -m promptsuite init --apply`, then `python -m promptsuite doctor`. Until then, do not open projects you do not trust. If you registered the telemetry MCP server or wrote your own hook or status line command, add `-E -P` before `-m` (Python 3.11+).

## 6.0.0 - 2026-12-15

### Changed

- **Everything is now called `promptsuite`.** The suite is `promptsuite` and each tool is `promptsuite-<tool>`: `promptsuite-telemetry`, `promptsuite-compact`, `promptsuite-library`, `promptsuite-shield` and `promptsuite-estimate`. Commands become `python -m promptsuite ...` and `python -m promptsuite_shield ...`, settings use `PROMPTSUITE_*` environment variables, and your data lives in `promptsuite-<tool>` folders. The GitHub repository name is unchanged and `/promptsuite` works as before.
- **Upgrading:** run the installer from the new release (`python scripts/install.py --upgrade`). It finds the old `prompt-*` install, removes its hooks and packages, and moves your data folders to the new names (it asks first). There is no compatibility layer, so old commands, environment variables and hook entries no longer work.

## 5.0.0 - 2026-12-15

### Changed

- **Prompt Router is removed.** Current Claude Code and Copilot CLI route models themselves, so PromptSuite no longer ships the router plugin, its release folders or the `/promptsuite router` command. If you installed it, run `/plugin uninstall prompt-router@prompt-suite` in Claude Code and `copilot plugin uninstall prompt-router` in Copilot CLI. `python -m prompt_suite uninstall` clears the old staging folder, and `doctor` tells you if anything is left over. Mission Control no longer shows router tiles.
- **Telemetry drops its routing features.** The `routing` command, `stats --by tier`, the MCP `routing_savings` tool, the tier column and the `last tier` status-line part are gone. The old route columns are removed from your database on first use; the rest of your data is kept.

## 4.3.0 - 2026-12-15

### Added

- **Turn every tool on or off from the installer.** `python scripts/install.py --yes --enable-all` installs and then switches telemetry, compact, shield and estimate on; `--disable-all` leaves them off. Without a flag, the installer now asks "Turn all tools on now?" (default no, because telemetry then records prompts). On/off applies to the tool, not to a single host.

- **Repair mode.** `python scripts/install.py --repair --yes` checks every installed tool against the release, reinstalls what is missing or modified, and rewrites the hooks and `/promptsuite` command for the hosts you use.
- **Complete uninstall.** `--uninstall --purge` also deletes recorded data and backup files, and the installer lists anything it could not remove. Without `--purge` your data stays, and interactive uninstall asks.

### Fixed

- **Hints now work when another `python` is first on your PATH.** Messages such as "Enable with: python -m prompt_estimate on" and "Next: python -m prompt_suite on" show the exact interpreter the tools were installed into, so you can paste them as they are.
- **`prompt_suite status` shows your hooks.** It reported "claude=not installed" and "copilot=not installed" for every tool even after install; it now recognises the current hook form.
- **No traceback in the Version column.** `compact --version` no longer crashes when its database cannot be read, and `status` never prints a failed probe's error as a version.

### Changed

- **`/promptsuite` leaves toggles to you.** Read-only commands (`status`, `doctor`, `stats`, `config show`, ...) still run in chat. Commands that change settings (`on`, `off`, `config ...`, `prune`) now print the exact command instead: in Claude Code type `!` and paste it, or use a terminal. This fixes the `Operation not permitted` error inside Claude Code's sandbox and auto mode's "Undermining Oversight" block, and keeps switching guardrails on or off in your hands.

## 4.2.0 - 2026-12-15

### Added

- **Choose Claude Code, Copilot CLI or both.** The installer now asks about each one separately when you install, upgrade or uninstall, so you can use just one. Skip the questions with `--hosts claude`, `--hosts copilot`, `--hosts both` or `--hosts none`. Upgrade remembers which hosts already have hooks. Uninstalling one host leaves the other's hooks and the packages in place.

## 4.1.0 - 2026-12-15

### Added

- **Upgrade all and uninstall all in one script.** `python scripts/install.py --upgrade --yes` reinstalls every tool and refreshes hooks; `--uninstall --yes` removes every tool, its hooks and status line for Claude Code and Copilot CLI, and the `/promptsuite` command. The menu now offers install, upgrade all, uninstall all. Examples for Windows, macOS and Linux are in the README and on the site.
- **`doctor` checks the Copilot sandbox** (Windows): it warns when the hook Python may be unreadable there, or when `PATH`, `PYTHONPATH`, `GOPATH` or `JAVA_HOME` list folders that do not exist.

### Fixed

- **Copilot CLI hooks on Windows** now use the documented `powershell` field with the absolute Python path instead of `exec`/`args`. `init --apply` converts existing entries. This targets the `0x80070002` hook startup error; we could not reproduce it ourselves, so it is not yet confirmed fixed.

## 4.0.0 - 2026-12-15

### Added

- **One installer script** (`python scripts/install.py`, also `.sh`, `.ps1`, `.cmd`): asks install or uninstall, then yes/no, and handles every tool one after another. It uses `uv` when present, otherwise plain `pip`, and can verify a download with Python (`--verify`) so Windows needs no `sha256sum`. The release bundle ships it next to the wheels.
- **`/promptsuite <tool> <command>`** in Claude Code and GitHub Copilot CLI, for example `/promptsuite shield on`, `/promptsuite compact ste on` or `/promptsuite router ste on`. `python -m prompt_suite init --apply` adds it. The same dispatcher works in a terminal: `python -m prompt_suite run <tool> <command>`.

### Fixed

- **Copilot CLI on Windows with the sandbox on:** every hook failed with `CreateProcessSecurityEnvironment failed (HRESULT 0x80070002)`. Hooks started a launcher `.exe` that the sandbox could not find. They now run an absolute Python path, and `doctor` reports a hook whose interpreter is gone. The [Prompt Shield README](https://github.com/lunacloud-ai-dev/prompt-suite/blob/main/tools/shield/README.md#copilot-cli-sandbox-hook-failed-0x80070002) lists the sandbox paths to allow if it still fails.

### Changed

- **Breaking:** no tool installs a console-script `.exe` any more, which suits IT-managed Windows clients. Run tools as `python -m prompt_<tool>` (for example `python -m prompt_shield on`); the `prompt-shield`, `prompt-compact`, `prompt-estimate`, `prompt-telemetry`, `prompt-library` and `prompt-suite` commands are gone. Run `python -m prompt_suite init --apply` once: it rewrites old hooks in place.
- Tools install into one Python (`uv pip install` or `pip install`), not into `uv tool` or `pipx` environments.
- CI now checks that no executables, `shell=True`, `eval`/`exec`, native-library or registry calls enter the code, and runs the installer on Linux, macOS and Windows.

## 3.0.0 - 2026-12-14

### Changed

- **Breaking:** `prompt-shield prune --days N` and `prompt-estimate prune --days N` are now `--older-than N`, the same flag `prompt-telemetry prune` uses.
- Every tool now accepts `-V` for the version, and `prompt-compact`, `prompt-library` and `prompt-estimate` gain `doctor --json`. `prompt-estimate tail` takes `--limit` and `--json`.
- `prompt-telemetry` with no subcommand prints help instead of an error.

## 2.0.0 - 2026-12-14

### Added

- **Mission Control** (`prompt-suite control`): one place to watch, configure, install, upgrade and uninstall every PromptSuite tool, in your browser or your terminal (`--tui`). It shows turns that are running right now, a live activity feed and job logs, and applies settings through each tool's own CLI.
- It starts read-only. Enter the one-time code from your terminal to unlock actions. `--read-only` turns actions off completely.

### Changed

- **Breaking:** `prompt-suite dashboard` is gone. Use `prompt-suite control --snapshot out.html` for the HTML export and `prompt-suite control --json` for JSON. `prompt-telemetry dashboard` is unchanged.

## 1.12.1 - 2026-12-14

### Fixed

- **Prompt Shield** catches more secret and PII formats before prompts leave your machine, and its hook and redaction checks are stricter.
- **Prompt Compact** skips any prompt that contains a secret or PII, so that text never reaches its STE rewrite model.
- **Prompt Telemetry** honours `PROMPT_TELEMETRY=0` (also `false`, `off`, `no`) to stop recording in one process. `verify` now checks external anchors.
- **PromptSuite install** and **Prompt Library** imports accept only HTTPS downloads and refuse unsafe or oversized archives and bundles.

## 1.12.0 - 2026-12-13

### Added

- **Prompt Compact** can now rewrite your prompts in Simplified Technical English (STE): short active sentences, one instruction each. It is opt-in and off by default (`prompt-compact ste on`).
- A small, low-effort model (Haiku by default, through your own `claude` CLI) does the rewrite, so it needs network access and uses a little of your quota. If anything fails, your prompt goes through unchanged. Claude Code only. Router's STE setting is unchanged.

## 1.11.0 - 2026-12-13

### Added

- New module **Prompt Estimate** (`prompt-estimate`): a pre-flight full-turn token estimator for Claude Code and GitHub Copilot CLI. It forecasts cached vs fresh input, a predicted output and tool-loop range, and projected context-window fill, using only tokens and percentages (no prices).
- Advisory-only hooks (installed off, never blocking) warn before an expensive turn, then learn from your own actuals to improve later estimates; `prompt-estimate calculate` and `context` offer CI gates (`--max-tokens`, `--max-context-pct`). No prompt text is stored, and a new Estimate accuracy card appears in the `prompt-suite` dashboard.

## 1.10.0 - 2026-12-12

### Added

- New module **Prompt Shield** (`prompt-shield`): deterministic local secret/PII leak blocker and tool-call guardrail for Claude Code and GitHub Copilot CLI (Python 3.13+, stdlib only, zero external dependencies).
- Blocks leaked secrets and optional PII before prompts leave your machine (`UserPromptSubmit`), saving a `0600` redacted copy with typed per-run IDs (`[REDACTED:AWS_KEY:1]`), and guards dangerous/exfiltration shell commands, sensitive paths (`.env`, `~/.ssh`, keys), and secret-bearing `Write`/`Edit` tool calls (`PreToolUse`, forcing `ask` by default with opt-in `deny`).
- Offline & CI utilities (`prompt-shield scan`, `scan --staged`, `--sarif`, `redact`, `clip`), append-only `0600` `events.jsonl` metadata logging with keyed HMAC fingerprints (zero raw secrets stored), and full integration into `prompt-suite` CLI and unified web dashboard.

## 1.9.0 - 2026-12-10

### Added

- Unified single-page web dashboard (`prompt-suite dashboard`): combines Router, Telemetry, Compact, and Library status, a combined daily tokens-used vs. tokens-saved chart, per-module summaries, and sortable repo/model/command tables in one offline `0600` HTML snapshot.
- Optional `--serve` mode serves the live dashboard read-only over `127.0.0.1` with auto-refresh, time-window switching (`7d`/`14d`/`30d`/`90d`), repository filtering, and strict CSP/origin protections.

## 1.8.0 - 2026-12-10

### Added

- New module **PromptSuite CLI** (`prompt-suite`): unified stdlib-only manager (`install`, `upgrade`, `init`, `status`, `doctor`, `on`/`off`, `uninstall`) across Prompt Router, Telemetry, Compact, and Library without coupling them together.
- Supports auto-detected local release bundles/checkouts, `--from <path-or-url>`, and `--github [version]` with `SHA256SUMS` verification; stages Prompt Router bundles locally, delegates hooks and library sync safely, and supports `--only`, `--skip`, and `--json`.

## 1.7.0 - 2026-12-09

### Added

- New module **Prompt Library** (`prompt-library`): plain-file Markdown prompt templates with layered resolution (project `.prompt-library/` > user > 8 built-in coding templates), declarative `{{var}}` / `{{var|default}}` / `{{#if var}}...{{/if}}` rendering, CI-friendly `lint`, and offline `.tar.gz`/folder sharing.
- Safe native host sync (`prompt-library sync --apply`): exports managed `pl-<id>` skills to Claude Code (`SKILL.md`) and prompt files to GitHub Copilot (`.prompt.md`) without overwriting hand-authored files.

## 1.6.0 - 2026-12-09

### Added

- New module **Prompt Compact** (`prompt-compact`): deterministic local compaction for noisy tool outputs (`git`, test runners, search/listing, linters, and builds) via `PreToolUse` hooks or `prompt-compact run -- <cmd>`, with exact exit codes preserved and automatic `0600` raw-output recovery for the last 20 failures (`prompt-compact raw`).
- User prompt and pasted-blob compaction (`prompt-compact text`, `prompt-compact clip`) with `safe`, `balanced`, and `aggressive` presets that preserve code blocks, inline code, URLs, paths, CLI flags, and quoted strings, plus an opt-in oversized-paste guardrail (`prompt-compact guard on`) and standalone local savings tracking (`prompt-compact stats`, `tail`).

## 1.5.2 - 2026-12-06

### Changed

- Python 3.13 or later is now required for Prompt Telemetry.

## 1.5.1 - 2026-12-06

### Fixed

- Telemetry no longer breaks the MCP connection after a failed database write.

## 1.5.0 - 2026-12-07

### Added

- Install, upgrade and uninstall commands on the site are ready to copy, with the exact version and file names.
- This "What's new" chapter.

## 1.4.0 - 2026-12-07

### Added

- `prompt-telemetry --version` shows the program and database versions.
- `prompt-telemetry --info` shows versions, install and data locations, database size and usage statistics.
- `prompt-telemetry uninstall` removes the hooks from Claude Code and GitHub Copilot, whichever are installed, and keeps your data. Add `--purge` to delete the data too (it asks you to confirm).

### Changed

- The old `prompt_telemetry` command is gone; use `prompt-telemetry`. After upgrading, run `prompt-telemetry init --apply` once so your hooks use the new name.

## 1.3.0 - 2026-12-06

First PromptSuite release.

### Added

- One download with both modules: the router for Claude Code and GitHub Copilot, and the telemetry tool, with checksums.
- Telemetry records which user ran each prompt and when.
- `prompt-telemetry verify` checks that recorded prompts were not changed afterwards, and `prompt-telemetry anchor` stores a proof outside the data folder.
- Upgrade and uninstall instructions.

### Changed

- The command is now `prompt-telemetry`. The data folder is renamed automatically on first use.
