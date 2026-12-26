# PromptSuite CLI Command Reference

`install`, `upgrade`, `init`, `status`, `doctor`, `on`, `off` and `uninstall` accept `--only <mods>`, `--skip <mods>`, and `--json`. `run` and `control` do not. Valid tool names are `telemetry`, `compact`, `library`, `shield`, `estimate`, and `flightlog`.

## Top-level flags

- `python -m promptsuite --version` / `-V`: Print installed `promptsuite` version.
- `python -m promptsuite --info [--json]`: Show Python version, suite data directory, auto-detected local source, and installed tool versions.

## `install` & `upgrade`

```sh
python -m promptsuite install [--from PATH_OR_URL] [--github [VERSION]] [--repo OWNER/REPO] \
  [--installer auto|uv|pip] [--force] [--dry-run] [--only MODS] [--skip MODS] [--json]

python -m promptsuite upgrade [--from PATH_OR_URL] [--github [VERSION]] [--repo OWNER/REPO] \
  [--installer auto|uv|pip] [--apply] [--dry-run] [--only MODS] [--skip MODS] [--json]
```

- **Where tools go:** into the interpreter running the suite (`uv pip install --python <it>` or `python -m pip install`, with `--user` outside a venv). Never `uv tool` or `pipx`: those add per-tool venvs and console-script `.exe` launchers. A standalone script does the same one tool at a time: `python scripts/install.py` (see the [root README](../../../README.md#install)).
- **Source precedence:** explicit `--from` > explicit `--github` > auto-detected local bundle or repo clone from the current working directory.
- **Archive & download security:** Remote `--from` URLs and `--github` downloads accept `https://` only; `--github` verifies `SHA256SUMS` using constant-time SHA-256 comparison; `.zip` and `.tar.gz` extraction rejects path traversal (`..`), absolute paths, and symlinks.
- **Removed router:** `install` no longer stages router bundles or touches Copilot plugins. `doctor` warns when leftovers of the old Prompt Router plugin are detected.

## `init`

```sh
python -m promptsuite init [--apply] [--claude] [--copilot] [--target user|project] [--prune] \
  [--only MODS] [--skip MODS] [--json]
```

- Dry-run by default. With `--apply`, runs `python -m promptsuite_telemetry init --apply`, `python -m promptsuite_compact init --apply`, `python -m promptsuite_shield init --apply`, `python -m promptsuite_estimate init --apply`, `python -m promptsuite_flightlog init --apply`, and `python -m promptsuite_library sync --apply`.
- Also writes the `/promptsuite` skill to `~/.claude/skills/promptsuite/SKILL.md` and `~/.copilot/skills/promptsuite/SKILL.md` (only for the hosts selected by `--claude`/`--copilot`; both when neither is given). `uninstall` removes it again; a file without the "managed by promptsuite" marker is left alone.
- Hooks are written as `<absolute python> -E -P -m promptsuite_<tool> hook <client>`, so nothing is imported from the open project ([Python 3.10 form](../../../SECURITY.md#how-hooks-start-python)). Hooks and status lines in the older `-m` form are rewritten; a hand-written wrapper around our command is reported by `doctor` but not changed.
- Telemetry recording, Compact `PreToolUse` compaction, Shield hooks, Estimate hooks, and Flightlog hooks stay **off** after `init --apply`.

## `run` and the `/promptsuite` slash command

```sh
python -m promptsuite run <tool> [args...]     # tool: shield, compact, estimate, flightlog, telemetry, library, suite
python -m promptsuite run list                 # tools and examples
```

`run` executes `<python> -E -P -m promptsuite_<tool> <args>` and passes through the exit code. It is what the `/promptsuite` skill calls, so no exe is involved and the interpreter path is absolute (it resolves inside the Copilot CLI sandbox).

<a id="promptsuite-slash-command"></a>

In Claude Code and Copilot CLI chat:

| Chat | Runs |
| --- | --- |
| `/promptsuite shield on` | `python -m promptsuite run shield on` |
| `/promptsuite compact ste on` | `python -m promptsuite run compact ste on` |
| `/promptsuite estimate doctor` | `python -m promptsuite run estimate doctor` |
| `/promptsuite flightlog verify` | `python -m promptsuite run flightlog verify` |
| `/promptsuite` | `run list` |

- Not available through `/promptsuite`: `suite install`, `upgrade`, `uninstall`, `control` (run them in a terminal). Arguments with shell characters are refused by the skill.
- The skill is user-level and `disable-model-invocation`: only you can start it. Claude Code gets an `allowed-tools` rule for exactly `<python> -E -P -m promptsuite run`, so it runs without a prompt (not written when the Python path contains spaces).
- **Toggles run in your terminal.** `run` executes read-only commands (`status`, `doctor`, `stats`, `tail`, `flights`, `timeline`, `show`, `files`, `verify`, `verify-bundle`, `verify-disclosure`, `report` without `-o`, `config show`, `list`, ...). Anything that changes settings (`on`, `off`, `config ...`, `prune`, `ste on`, ...) is not run: it prints the exact command and exits with code 3. In Claude Code type `!` and paste it (it runs as you, outside the sandbox); in Copilot CLI use a terminal. Reason: Claude Code's sandbox blocks writes to `~/.local/share/promptsuite-*` (`Operation not permitted`), and auto mode refuses an agent switching guardrail tools on or off. Unknown commands count as changes.

## `on` & `off`

```sh
python -m promptsuite on [--guard] [--max-tokens N] [--only MODS] [--skip MODS] [--json]
python -m promptsuite off [--guard] [--only MODS] [--skip MODS] [--json]
```

- Toggles `promptsuite-telemetry` recording, `promptsuite-compact` `PreToolUse` rewriting, `promptsuite-shield` prompt/tool-call guarding, `promptsuite-estimate` advisory hooks, and `promptsuite-flightlog` flight-recorder hooks.
- Pass `--guard` (and optional `--max-tokens` on `on`) to toggle Compact's `UserPromptSubmit` oversized-paste guardrail simultaneously.

## `status` & `doctor`

```sh
python -m promptsuite status [--only MODS] [--skip MODS] [--json]
python -m promptsuite doctor [--strict] [--only MODS] [--skip MODS] [--json]
```

- `status` is strictly read-only and reports installed state, versions, hook coverage, synced template counts and shield event counts. `--only router` is rejected with a message that the router was removed.
- `doctor` checks Python 3.10+, `uv`/`claude`/`copilot` availability, config parse health, version alignment against `promptsuite`, and runs each installed tool's `doctor` command. Pass `--strict` to exit `1` if any selected tool is missing.
- `doctor` also reports VS Code (read-only, see [VS Code](#vs-code-doctor-check)). It never changes a file and never affects the exit code, except through `--strict` for tools.
- `doctor` reports agents that run with permission prompts skipped (read-only, warnings only). It checks Claude Code's `permissions.defaultMode` in `settings.json` and shell profiles (`~/.bashrc`, `~/.zshrc`, `~/.profile` and similar) for `--dangerously-skip-permissions`, `--permission-mode bypassPermissions` or `--yolo`. It prints the file path, never the matching line. It also shows the Shield `skip_permissions` mode in force (`block` by default).

### VS Code doctor check

`doctor` looks for VS Code's user `settings.json` (Windows: `%APPDATA%\Code\User`, macOS: `~/Library/Application Support/Code/User`, Linux: `$XDG_CONFIG_HOME/Code/User` or `~/.config/Code/User`) and prints:

- `settings`: `ok`, `missing`, `invalid` or `unreadable`. JSON with comments and trailing commas is accepted.
- The values of `chat.useHooks`, `chat.hooks.showWarnings` and `github.copilot.chat.otel.outfile`. `not set` means the key is absent.
- How many `promptsuite_*.json` Copilot hook files are in `~/.copilot/hooks/`, which VS Code's Copilot harness reads.
- Whether `~/.claude/settings.json` mentions PromptSuite hooks. The Claude Code VS Code extension shares that file with the CLI.
- Hints with the exact snippet to add by hand, for example the Copilot token-count OTel key when telemetry is installed.

PromptSuite never edits VS Code's `settings.json`, because VS Code allows comments and a rewrite could drop them. Agent hooks in VS Code Copilot are a preview feature, so `doctor` cannot prove that VS Code runs them.

## `uninstall`

```sh
python -m promptsuite uninstall [--claude] [--copilot] [--purge] [--yes] [--keep-packages] \
  [--installer auto|uv|pip] [--only MODS] [--skip MODS] [--json]
```

- **Two-stage removal:** First runs each selected tool's `uninstall` to remove Claude/Copilot hooks and managed library sync files, plus removes the legacy `router/` stage dir left by older releases (only our own directory, never a symlink target). It does not touch Claude Code or Copilot plugin registries: it prints `/plugin uninstall prompt-router@prompt-suite` and `copilot plugin uninstall prompt-router` when leftovers are found. Then uninstalls sibling Python packages unless `--keep-packages` is set.
- Local SQLite databases, JSONL event logs, templates, and configs are preserved unless `--purge` is passed and confirmed by typing `DELETE` (or `--yes` in scripts).

## `control`

```sh
python -m promptsuite control [--days 7] [--open] [--tui] [--port 0] [--read-only | --writable] [--json] [--snapshot PATH]
```

`--snapshot PATH` writes a static, read-only HTML page. `--json` prints the same status data as JSON. `--tui` opens the terminal UI.

- **Web UI (default):** serves on `127.0.0.1` only (`--port 0` picks a free port). Shows tool health cards, KPIs, the daily used/saved chart, per-tool summaries, **in-flight turns** (telemetry `open`, estimate `pending`, flightlog `open`), a unified recent-activity feed, and live job logs over Server-Sent Events (polling fallback). Numbers and ids only: no prompt text, commands, paths or secrets.
- **Lifecycle:** install, upgrade, init, on/off and uninstall with a source picker (auto, GitHub release, path or URL), tool filter, and a dry-run preview for install, upgrade and init. Uninstall asks for confirmation in a modal; `--purge` needs a typed `DELETE`. Manual steps (removing the suite itself) are shown as commands.
- **Configure:** forms for compact (preset, guard, guard tokens, STE), telemetry budgets, shield (preset, tool action, fail-closed, surfaces), estimate (preset, advisory, thresholds), flightlog (preset, fail-closed, retention caps) and library (prefix, built-ins, sync). Every field is validated in the suite and then applied through the owning tool's own CLI.
- **Jobs:** one job at a time, cancellable, with a 500-line in-memory log. Jobs run as subprocesses of `promptsuite`, so they take the same `ops.lock` as the CLI.
- **Security model:** the web UI starts read-only. A single-use 8-digit code printed in the terminal (5 wrong attempts burn it) or `--writable` yields an `HttpOnly; SameSite=Strict` session cookie. Every write also requires a matching `Host`, `Origin`, `Sec-Fetch-Site`, `Content-Type: application/json` and `X-CSRF-Token`. `--read-only` never issues a session and answers `405` to every write. CSP is nonce-only (`default-src 'none'`, no `unsafe-inline`). `--writable` no longer skips the code. It is a per-run flag (nothing is saved), and the server still requires the single-use code before any action. The listener is always `127.0.0.1` and the server refuses any other address.
- **Terminal UI (`--tui`):** stdlib only; uses `curses` when available and a line-based screen otherwise (for example on Windows). Always writable. Keys: `1`-`5` or `Tab` switch screens (Status, Activity, Actions, Config, Job), `j`/`k` or arrows move, `Enter` runs or changes the selected item, `p` previews (dry run), `c` cancels the running job, `r` refreshes, `?` help, `q` quit. In the line-based fallback type a key (`up`, `down`, `tab`, `esc`, or an empty line for Enter) and press Enter.

## Conventions shared by every tool CLI

| Topic | Rule |
|---|---|
| Version | `-V`, `--version` on every CLI |
| Machine output | `--json` for one structured format. `status --json` and `doctor --json` exist on every tool. `--format` is used only where there are several formats (telemetry `export`, `sql`, `summary`, `pr-summary`; shield `scan` also has `--sarif`) |
| Tool toggle | `on` / `off`. Rules and commands use `config enable` / `config disable`. Settings take `on` / `off` |
| Targets | `--claude` / `--copilot` select hosts (both if neither). `--host` picks one host for a single calculation |
| Preview model | Config writers (`init`, `sync`) preview first and need `--apply`. Installers (`install`, `upgrade`) run unless `--dry-run`. Telemetry `prune` is a dry run unless `--yes` |
| Retention | `prune --older-than DAYS [--dry-run]` (telemetry, shield, estimate, flightlog). `--dry-run` previews and changes nothing; telemetry already defaults to a dry run unless `--yes` |
| Recent events | `tail [-n N | --limit N] [--json]` (telemetry, shield, estimate) |
| Time window | `stats --days N` (telemetry, shield, estimate, flightlog) |
| Uninstall | `uninstall [--claude] [--copilot] [--purge] [--yes]` (`--purge` asks you to type DELETE unless `--yes`) |
| No subcommand | Print help, exit 0 |
