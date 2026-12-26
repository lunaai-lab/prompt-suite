# Changelog

All notable changes to PromptSuite Telemetry (`promptsuite-telemetry`) are listed here. Versions follow
[Semantic Versioning](https://semver.org/). Releases ship in the PromptSuite release (tag `v<suite-version>`); before the suite they were tagged `telemetry-v<version>`.

## [Unreleased]

### Security

- Hooks start Python with `-E -P` (an equivalent on 3.10), so nothing is imported from the open project. `init --apply` rewrites old hooks and `doctor` reports them. The background anchor push starts the same way, and `init --apply` also rewrites our old `statusLine`. Change an MCP server entry by hand (see `docs/mcp.md`).
- Text output writes control characters as text (for example `\x1b`), so a stored value cannot control the terminal. This includes the status line. `export` stays exact when you pipe it or save it with `-o`.
- The MCP stdin reader refuses request lines over 1 MB with JSON-RPC error `-32600` and keeps serving.
- `PROMPTSUITE_TELEMETRY_MCP_NO_PREVIEWS` (`1`, `true`, `yes` or `on`) makes `turn_summary` refuse `include_preview=true`.
- Transcript paths from hook payloads are accepted only if they are regular `.jsonl` files (not symlinks) under the Claude config folder or the temp folder. Other paths are refused and logged to `errors.log`.
- `uninstall --purge` refuses to delete a data folder that is a symlink, a filesystem root, the home directory (or an ancestor of it), or the system temp directory.

### Documentation

- README and command reference list every command, including `summary`, `sql`, `verify`, `anchor`, `mcp`, `feedback`, `tools`, `waste`, `alerts`, `export`, `prune`, `rescan`, `statusline` and `import`. Removed the non-existent `init --force` note.

### Changed

- **BREAKING:** renamed `prompt-telemetry` to `promptsuite-telemetry`: import package `prompt_telemetry` is now `promptsuite_telemetry` (`python -m promptsuite_telemetry`), env vars `PROMPT_...` are now `PROMPTSUITE_...`, the data folder is `promptsuite-telemetry`, and the Copilot hook file is `promptsuite_telemetry.json`. No compatibility layer. Hook entries that name a console script are no longer recognised or rewritten. The data folder is `promptsuite-telemetry` and the database `promptsuite-telemetry.db`; the in-tool rename of the older `prompt_telemetry` folder is removed (the installer moves old data once).

### Fixed

- Hints ("Next: ...", "Enable with: ...") print the absolute interpreter that is running instead of a bare `python`, which can be a different install.

### Changed

- Copilot CLI hooks on Windows use the documented `powershell` field instead of `exec`/`args`; `init --apply` rewrites the file.
- `anchor set --git` now publishes with `python -m prompt_telemetry.anchor_push` instead of an inline `python -c` script (same behavior, easier for EDR allow-lists).
- **BREAKING:** removed the `prompt-telemetry` console script (no `.exe` launcher). Use `python -m prompt_telemetry`.
- Hooks, `statusLine` and MCP examples use `<python> -m prompt_telemetry`; old entries (bare names, `.exe`, shell strings) are rewritten by `init --apply`.

- `tail --limit N` is accepted as a long form of `-n N`, and running `prompt-telemetry` with no subcommand now prints help and exits 0 (it used to exit 2), like the other tools.

- Added `tail --json` (list of records with the same keys on SQLite and JSONL storage) and `prune --dry-run` (explicit form of the default; cannot be combined with `--yes`).

- Added `prompt-telemetry status --json` and `prompt-telemetry doctor --json` (`ok` plus the list of checks).

### Changed

- Docs: the `PROMPT_TELEMETRY=0` bypass (also `false`, `off`, `no`) is now documented in the README.
- Static dashboard now carries a restrictive meta Content-Security-Policy (no scripts, no network), and a test covers escaping of untrusted repo and model names.

## [1.5.2] - 2026-12-06

### Fixed

- `tail`, `summary`, `report`, the dashboard and budgets showed no Copilot CLI prompts when the OTel exporter was off:
  hook-only prompts were hidden forever. They now appear once the 10-minute trace-match window has passed
  (status `aborted`, no token data). Database schema 13 rebuilds the views on first use.

## [1.5.1] - 2026-12-06

### Fixed

- `mcp import: OperationalError('cannot start a transaction within a transaction')`: the MCP server keeps one
  connection open, and a failed COMMIT left it inside a transaction, so every later import failed. Write
  transactions now roll back when COMMIT fails, join an already-open transaction with a savepoint, and the
  server rolls back any leftover transaction after each request.

## [1.4.0] - 2026-12-07

### Upgrade note

- **Run `prompt-telemetry init --apply` after upgrading.** The deprecated `prompt_telemetry` command is gone.
  Hooks and a status line that still call it would stop recording; `init --apply` rewrites them in place
  to `prompt-telemetry` (other fields are kept), and `doctor` reports them until then.

### Removed

- The `prompt_telemetry` console-script alias. The command is `prompt-telemetry` only.

### Added

- `prompt-telemetry --version`: app version and database schema version (or "no database yet" / "upgrades on first use").
- `prompt-telemetry --info [--json]`: versions, install location, data folder, database path and size, record
  counts, first/last prompt, users, clients, installed hooks per AI tool and anchor status. Read-only; does not
  verify the chain.
- `prompt-telemetry uninstall [--claude] [--copilot] [--purge [--yes]]`: removes the hooks and status line from
  Claude Code and the Copilot CLI hooks file (either command name), keeps other hooks, writes backups. Data is
  kept unless `--purge`, which asks for confirmation and warns that audit evidence is lost.

### Documentation

- The manual hook-removal script in the README is replaced by `prompt-telemetry uninstall`.

## [1.3.0] - 2026-12-06

First PromptSuite release; telemetry uses the shared suite version. The
numbering restarted and replaces the suite-era entries.

### Added

- Each session records **who** ran its prompts: `PROMPT_TELEMETRY_USER` if set,
  otherwise the OS login name. With the prompt's UTC `started_at` this shows
  which user ran which prompt and when. Shown in `tail`, `show`, `timeline`, the
  exports and the `v_prompts.username` view column; `stats --by user` groups by
  it. Existing databases upgrade in place (schema 11); earlier rows keep a
  blank (`NULL`) user, never a guessed one.
- `timeline <session_id> [--json]`: prompts, model calls and tool calls in order
  for one session, with latency, status and errors.
- The coverage gate reports line and branch coverage separately (98% / 94%).
- `doctor` lists the three most recent errors with the log path and a next step.
- Tamper evidence for audits: every prompt is sealed into a SHA-256 hash chain (`integrity_log`, schema 12).
  `prompt-telemetry verify` recomputes it; `prompt-telemetry anchor` copies the latest hash to a file or git
  repo outside the data folder (also at session end). Exports gain `record_hash` and `chain_hash`.
  Older prompts are not certified. See [docs/integrity.md](docs/integrity.md).
- `tests/e2e_installed.sh`: installs the wheel with `uv tool install` into a clean HOME and checks that
  Claude Code and Copilot CLI hook payloads are recorded (client, username, timestamp, prompt); run in CI.
- Upgrade and uninstall steps (hooks first, optional permanent data deletion) in the README, setup guide and site.
- SHA-256 checksums and build-provenance attestations (where supported) for the
  wheel and sdist in the suite bundle.

### Changed

- The command is now `prompt-telemetry` (distribution name too). The Python package, env vars and the wheel
  file name keep underscores (Python/PEP 427 naming).
- Data folder is now `prompt-telemetry` (`~/.local/share/prompt-telemetry`, `%LOCALAPPDATA%\prompt-telemetry`).
  A legacy `prompt_telemetry` folder is renamed once on first use; if that fails it keeps being used.
  An existing `prompt_telemetry.db` keeps its file name.
- Copilot OTel import accepts more token-count attribute names and counts
  malformed `resourceSpans` as unknown instead of failing.
- README split into an install/quick-start index plus focused setup, command,
  schema, MCP, privacy/storage and troubleshooting documents.

### Fixed

- Creating the database from commands other than `init` no longer enables
  recording; invalid budget limits are rejected; `import jsonl` leaves existing
  prompts unchanged; the Windows JSONL lock gives up after three seconds;
  `doctor` handles long and blank error lines.

Older versions below were released before the suite and are numbered separately.

## [2.2.0] (before the suite) - 2026-12-04

Ships in PromptSuite 1.3.0 (with 2.1.0 and everything since 1.6.0; see 2.1.0 and the older sections below).

### Added

- **Windows and macOS support**, tested in CI on Linux, macOS and Windows.
  - Windows data folder: `%LOCALAPPDATA%\prompt_telemetry` (`PROMPT_TELEMETRY_HOME` still overrides it).
  - The JSONL store locks with `msvcrt` on Windows (it ran unlocked before).
  - Files open in binary mode, so Windows never rewrites line endings under the stored byte offsets.
  - Hooks, the status line and MCP read and write UTF-8 on Windows pipes, which default to the ANSI code page.
  - Read-only SQLite connections use a proper `file:` URI, which works with drive letters and spaces.
  - `doctor` reports that Windows ACLs protect the data folder, instead of POSIX modes it can't apply there.
- README: platform table (data folder, file privacy, `PATH`) and Windows commands for the Copilot OTel export.

## [2.1.0] (before the suite) - 2026-12-04

First release since 1.6.0 (shipped in PromptSuite 1.3.0 as 2.2.0); it also contains 1.7.0 through 2.0.1 (see their sections below). **Upgrading from 1.x is breaking:** tokens are the only usage metric and budgets are token caps (see 2.0.0).

### Added

- `doctor` shows the SQLite version and warns below 3.25, the oldest the queries run on (UPSERT needs 3.24, window functions 3.25).

### Docs

- README table of the SQLite version each common Python source links, and whether the 1.x upgrade runs in place or rebuilds tables.

## [2.0.1] (before the suite) - 2026-12-04

### Fixed

- Upgrading a 1.x database on SQLite older than 3.35 no longer fails on every hook and command. Those builds lack `ALTER TABLE DROP COLUMN`, so the upgrade rebuilds `prompts` and `llm_calls` without the money columns instead.
- `rescan --all` no longer gives prompts without model calls (for example aborted ones) a latency running up to "now". Their stored end time is kept.
- JSONL store: a `Stop` hook waiting for a lagging transcript sleeps without holding the lock, so the next prompt's hook is not delayed by up to 3 s. A prompt that arrives meanwhile finishes the stopped turn as `done`, not `aborted`.
- `import jsonl` holds the hooks' lock while it reads and moves `prompts.jsonl`, so a record appended meanwhile is not lost. A second import no longer overwrites the earlier `.imported` file, and prompts still open are reported.
- Copilot CLI prompts whose OTel trace joins a hook prompt from another session take that session's folder, so repository budgets count them. Copilot traces with no hook still count toward overall budgets only (now documented).

## [2.0.0] (before the suite) - 2026-12-04

Tokens are now the only usage metric. Every money figure, the price table and price-based estimates are gone.

### Removed (breaking)

- `prices.csv`, `prices.override.csv` and the `prices` command. The tool no longer knows any model price.
- Money columns: `prompts.cost_usd`, `cost_incomplete`, `cost_basis`, `llm_calls.cost_usd`, `price_id`, and the `prices` table. The upgrade (schema 9) drops them; token counts are kept. It needed SQLite 3.35+ (`ALTER TABLE DROP COLUMN`); fixed in 2.0.1.
- `model-fit` (CLI and MCP `model_fit`): it re-priced turns, so it has no token-only meaning.
- `routing --baseline` / `--set-baseline` and the `routing_baseline` setting.
- `doctor`'s unpriced-models check; `rescan --all` no longer re-prices.

### Changed (breaking)

- **Budgets are token caps.** `budget set --daily/--weekly/--monthly` take token counts (`2M`, `500K`, `1.5B`, `2_000_000`); config and `.prompt_telemetry.toml` keys are `daily_tokens`, `weekly_tokens`, `monthly_tokens`. Old `*_usd` keys are reported as a problem and ignored. Usage is total tokens (input + output + cache reads + cache writes); Copilot AI units do not count.
- SQL views version 2: `v_prompts`, `v_llm_calls` and `v_daily` lose their cost columns; `v_daily` now has input, output, cache and total tokens. Removals only happen in a major release.
- MCP `daily_spend` is now `daily_usage` (prompts, tokens, input and output tokens, AI units per day); `turn_summary` returns AI units instead of cost; `routing_savings` takes only `days`.
- `routing` compares measured tokens per prompt for each Prompt Router tier (input including cache, and output) with the average unrouted Claude Code prompt in the window (at least 5 needed). Indicative only: routed and unrouted prompts are different tasks.
- `waste` reports rebuilt cache tokens (and rebuilt while the cache was live) instead of an estimated cost; `alerts` uses `total_tokens` (floor 1M) instead of `cost_usd`.
- `stats`, `summary`, `tail`, `show`, the dashboard, the status line (`PT today 4.2M tok + 2.5 AIU · session 1.1M tok`) and `pr-summary` (`AI-Usage: 23 prompts, 4.2M tokens, model`) show tokens only. Copilot AI units stay as a raw count.

## [1.9.0] (before the suite) - 2026-12-04

### Added

- `model-fit` (CLI and MCP `model_fit`): small Claude Code turns run on a pricier model, re-priced at the newest priced Sonnet and Haiku (or `--to`). Thresholds `--max-output` (1500) and `--max-tools` (2). An estimate: same tokens, no quality check.
- `pr-summary` (CLI and MCP `pr_summary`): AI usage on the current repository branch as Markdown for a PR description, a `AI-Usage:` git trailer, or JSON. Prompts, sessions, models, tokens, tool calls, failed turns, router tiers, estimated cost; never prompt text.
- Redaction corpus and fuzz tests (`tests/redaction/`): every secret kind in every context, preview cuts, and end-to-end into SQLite and `prompts.jsonl`; false-positive lines; large adversarial inputs.

### Fixed

- Redaction now covers Google OAuth access tokens (`ya29.`), Slack app tokens (`xapp-`) and incoming webhooks, Hugging Face tokens (`hf_`) and `Authorization: Basic` headers. The corpus found all five leaking.
- The URL-credentials pattern was quadratic on long dotted text (about 18 s on 100 KB); its repeats are now bounded.

## [1.8.0] (before the suite) - 2026-12-04

### Changed

- **Recording is off by default.** A new install records nothing until `prompt_telemetry on`; `init` says so, and the status line shows `PT off`. Data written before the first `on` is skipped. Installs from before 1.8.0 (a database or `prompts.jsonl` already exists, and `config.json` has no `enabled` key) keep recording.
- `routing` baseline is configurable: `prompt_telemetry routing --set-baseline MODEL` saves it as `routing_baseline` in `config.json` (`--set-baseline ""` restores `claude-opus-5-5`). `--baseline` still overrides it for one run, and the MCP `routing_savings` tool uses the saved value too.
- The routing line parser accepts any lower-case effort word and any model name, so it keeps working when Prompt Router 1.5 tiers change in `tiers.json` (model aliases such as `Sonnet`, new effort levels).

## [1.7.0] (before the suite) - 2026-12-04

### Added

- Claude Code `StopFailure` hook: a turn that ends on an API error is closed with status `error` and its error type (`rate_limit`, `server_error`, `billing_error` and so on). Only the documented type is stored, never the error details or message. Run `prompt_telemetry init --apply` again to add the hook; `doctor` reports it as missing until then.
- Dashboard:
  - daily charts for spend and cache hit ratio
  - cards for cache hit ratio, estimated cache waste, anomaly alerts and failed turns
  - tables for cost per tool, the top cache-waste prompts, anomaly alerts and failed turns by error type
- Status line: `⚠ N alerts` when today's prompts trip the anomaly detector, and `last turn failed: <type>` for the session.
- `summary`, `v_prompts` (`error_type`) and `v_daily` (`failed_prompts`) count failed turns. Both view changes only add columns, so the views version stays 1.

### Changed

- Schema version 8 (`prompts.error_type`). Exports gain an `error_type` column.

## [1.6.0] (before the suite) - 2026-12-04

### Added

- Versioned SQL views `v_prompts`, `v_llm_calls`, `v_tool_calls` and `v_daily` (views version 1): a stable interface for the `sqlite3` CLI, notebooks and BI tools. Within a version, columns are only added, never renamed or removed. Prompt previews are not in the views.
- `sql "<query>" [--format table|csv|json|md]`: run a read-only query. Only reads are allowed (no writes, `ATTACH` or `PRAGMA`).
- Budgets: `budget set --daily/--weekly/--monthly USD [--repo NAME]`, `budget clear`, and `budget [--json] [--exit-code]`. Per-repository limits can also live in a `.prompt_telemetry.toml` at the repository root. The status line shows the budget closest to its limit at 80% or more, and `doctor` and `summary` list budgets. Budgets warn; they never block prompts.

### Changed

- Schema version 7 (adds the views; no table changes).

## [1.5.0] (before the suite) - 2026-12-04

### Added

- `off`, `on` and `status`: pause recording. While off, hooks do nothing, and Claude transcript entries and Copilot OTel spans timestamped in an off period are skipped when read later. The status line shows `PT off`.
- No-SQLite fallback: if this Python has no `sqlite3` module (or `PROMPT_TELEMETRY_STORE=jsonl`), Claude Code prompts are recorded to `prompts.jsonl` in the data directory. `stats`, `tail`, `show`, `export`, `summary`, `prices`, `statusline` and `doctor` work from it; other commands explain how to fix the Python install. Nothing is downloaded. `import jsonl` moves the records into SQLite later.
- `summary [--format md|json] [-o FILE]`: a readable Markdown or JSON summary (totals, by day/model/client/repo, most expensive prompts), never with previews. `summary --auto md,json` keeps `summary.md` / `summary.json` in the data directory fresh after each turn (at most every 10 minutes).
- `export --format md`: Markdown tables.

### Changed

- `tail` shows the first 20 characters of each prompt id, so you can pass it to `show` and `feedback`.
- `doctor` reports whether recording is on and which storage is in use.

## [1.4.0] (before the suite) - 2026-12-04

### Added

- `feedback <prompt_id|last> <1-5> [--note]`: rate a prompt from the command line (`--clear` removes it).
- `stats --by session`, and `--since`/`--until` (local dates, inclusive) for `stats`, `tools` and `export`.
- `tools`: calls, failures, failure rate and prompts per tool name and client.
- `prices [model]` and `prices.override.csv` in the data directory for your own rates; changes re-price stored calls.

### Changed

- GitHub Releases are titled under the suite: "PromptSuite · Telemetry <version>" (tags stay `telemetry-v<version>`).
- Schema version 6: tool calls store the tool name (Claude `tool_use.name`, Copilot `gen_ai.tool.name`). Older rows show as `(unnamed)` until `rescan --all`.

## [1.3.1] (before the suite) - 2026-12-04

### Changed

- `prices.csv` checked against Anthropic's official pricing page (2026-12-04): all existing rows were correct. Added Claude Fable 5.1 and 5, Claude Mythos 5.2, 5.1 and 5, Claude Opus 4.5 to 4.8, and Claude Opus 4 and 4.1, which were unpriced (`cost_incomplete`) before. Stored calls are re-priced automatically on upgrade.

## [1.3.0] (before the suite) - 2026-12-03

### Added

- `show <prompt_id>`: one prompt in detail with every model call; a unique id prefix is enough.
- `export`: prompts or model calls as CSV or JSON; previews only with `--include-preview`; `-o` files are `0600`.
- `prune --older-than DAYS`: age-based retention (dry run unless `--yes`; `--vacuum` compacts the file).
- `statusline`: a Claude Code status-bar segment with today's and this session's spend and the last routed tier.

## [1.2.0] (before the suite) - 2026-12-03

### Added

- `init --apply` writes the hook config: it merges the Claude Code hooks into `settings.json` (in `$CLAUDE_CONFIG_DIR`, default `~/.claude`) and writes the Copilot CLI hooks file (in `$COPILOT_HOME`, default `~/.copilot`). It backs up each changed file and refuses to edit files it cannot parse.
- Prompt Router tiers: the routing line in Claude Code replies is parsed into `route_strategy`, `route_tier`, `route_effort` and `route_escalated` (schema version 5; existing databases upgrade automatically).
- `prompt_telemetry routing` and MCP `routing_savings`: measured cost per strategy and tier, against the same tokens at a baseline model's prices.
- `stats --by tier`; MCP `turn_summary` includes the route fields.

### Changed

- `doctor` parses the hook config and lists missing events instead of searching for a substring.

### Fixed

- Claude prompts without a `prompt_id` in the hook payload get a unique id; two prompts in the same millisecond no longer share one row.

## [1.1.0] (before the suite) - 2026-12-03

### Added

- GitHub Release workflow: pushing a `telemetry-v<version>` tag runs the tests and publishes the wheel and sdist.
- `prompt_telemetry hook copilot <event>`: the Copilot hook snippet from `init --copilot` now passes the event name. Re-run `init --copilot` to pick it up; old snippets still work.
- MCP `daily_spend` returns `ai_units`.
- New prompt status `incomplete`: a Copilot trace whose root span never arrived within 10 minutes.

### Changed

- `stats`, `dashboard` and MCP `daily_spend` count whole local calendar days (`--days 1` = today), so the oldest day is no longer partial.
- The MCP server negotiates the protocol version (2024-11-05 to 2025-11-25) instead of always answering 2024-11-05.
- `waste` treats sessions that write to the 1-hour cache as having a 1-hour cache lifetime, so rebuilds after a 5-60 minute gap count as "while live" for them.
- CI pins `ruff` and `mypy`.

### Fixed

- `tail` no longer lists Copilot hook placeholder rows and rejects `-n` below 1.
- An async Claude `Stop` hook that runs after the next prompt is submitted closes the right prompt as `done`.
- Per-call tool counts no longer drop tool uses split across import batches.
- The MCP server no longer truncates Copilot export files.
- `serverInfo.version` follows the package version.

## Monorepo import

The original telemetry package version was imported into the PromptSuite monorepo and was never published as a GitHub Release.
