# Installation and setup

## Install

Requirements: Python 3.10 or newer (CI tests on 3.10–3.14). The tool has no dependencies. It uses the `sqlite3` module that ships with Python, which must link SQLite 3.25 or newer (any current Python does; `python -m promptsuite_telemetry doctor` checks it); without the module, see [No SQLite](troubleshooting.md#no-sqlite).

Platforms: **Linux, macOS and Windows** (CI runs the tests on all three).

| | Linux / macOS | Windows |
|---|---|---|
| Data folder | `~/.local/share/promptsuite-telemetry` | `%LOCALAPPDATA%\promptsuite-telemetry` |
| Privacy of the files | Owner-only modes (`0600` files, `0700` folders) | Your user profile's ACLs (other users can't read it) |
| Command | `python -m promptsuite_telemetry` (no launcher on `PATH`, no `.exe`) | `py -3 -m promptsuite_telemetry` or `python -m promptsuite_telemetry` |
| Find the interpreter hooks use | `python -c "import sys; print(sys.executable)"` | same |

`PROMPTSUITE_TELEMETRY_HOME` overrides the data folder on every platform. The database file is `promptsuite-telemetry.db` inside it; `python -m promptsuite_telemetry doctor` prints the folder and `python -m promptsuite_telemetry --info` shows its location, size and contents.

SQLite version by Python source (typical versions; `python -m promptsuite_telemetry doctor` prints yours):

| Python 3.10+ from | Python | SQLite linked | Works | Database upgrade |
|---|---|---|---|---|
| uv (`uv python install`) | 3.10+ | 3.53 (own copy) | ✅ | in place |
| python.org installer (macOS, Windows) | 3.10+ | own copy, 3.37+ | ✅ | in place |
| Homebrew (`brew install python`) | 3.10+ | Homebrew's, current | ✅ | in place |
| Ubuntu 22.04 | 3.10 | 3.37 | ✅ | in place |
| Debian 12 | 3.11 | 3.40 | ✅ | in place |
| Ubuntu 24.04 | 3.12 | 3.45 | ✅ | in place |
| Debian 13 | 3.13 | 3.46 | ✅ | in place |
| A build linking SQLite older than 3.25 | any | < 3.25 | ❌ `doctor` warns | — |

- **Minimum: SQLite 3.25** (UPSERT needs 3.24, window functions 3.25).
- **3.35+** drops legacy money columns in place; older SQLite versions rebuild those two tables instead (same result).
- Distro Pythons link the system SQLite, so a distro row shows that release's SQLite. uv and python.org Pythons ship their own.

1. Get the package, either:
   - **Release:** download `promptsuite_telemetry-<suite-version>-py3-none-any.whl` from the [PromptSuite release](https://github.com/lunacloud-ai-dev/prompt-suite/releases/latest), or
   - **Source:** `git clone https://github.com/lunacloud-ai-dev/prompt-suite.git` and use its `tools/telemetry/` folder.
2. Install it as a command-line tool, with [uv](https://docs.astral.sh/uv/) (recommended) or pip:

   ```sh
   python -m pip install ./promptsuite_telemetry-<suite-version>-py3-none-any.whl   # release wheel
   pip install ./promptsuite/tools/telemetry                            # or with pip
   ```

3. Check it runs: `python -m promptsuite_telemetry --help`. There is no launcher on `PATH`: hooks and the status line call `<absolute python> -E -P -m promptsuite_telemetry`, so they work in sandboxes and on managed clients without further setup.

## Set up

### 1. Create the database and hooks

```sh
python -m promptsuite_telemetry init --apply     # creates the DB and writes the Claude Code and Copilot CLI hook config
python -m promptsuite_telemetry on               # start recording (off by default)
```

- **Recording is off by default.** A new install records nothing until `python -m promptsuite_telemetry on`; anything written before that (for example earlier turns of the current session) is skipped. An existing installation with recorded data keeps recording.

- Use `init --claude --apply` or `init --copilot --apply` to set up one client only.
- Plain `init` (no `--apply`) changes nothing: it creates the database and prints the snippets to paste yourself.

What `--apply` writes:

- **Claude Code:** merges the five hooks (`UserPromptSubmit`, `Stop`, `StopFailure`, `SubagentStop`, `SessionEnd`) into `settings.json` in `$CLAUDE_CONFIG_DIR` (default `~/.claude`), at user level, not in a repo. Existing settings and hooks are kept; entries already present are not added twice.
- **Copilot CLI:** writes `hooks/promptsuite_telemetry.json` in `$COPILOT_HOME` (default `~/.copilot`). These hooks add prompt previews and trigger imports; the token data comes from the OTel export below.
- Before changing a file it saves a copy next to it (`*.bak-<time>`). It refuses to touch a file that is not valid JSON or whose `hooks` has an unexpected shape, and tells you to add the snippet by hand.
- It never edits your shell profile or VS Code settings (which allow comments, so they cannot be rewritten safely). Do steps 2 and 3 yourself.

### 2. Copilot CLI: turn on the OTel file export

Add to your shell profile (`~/.bashrc`, `~/.zshrc`, ...), then open a new terminal:

```sh
export COPILOT_OTEL_FILE_EXPORTER_PATH="$HOME/.local/share/promptsuite-telemetry/otel/copilot-cli.jsonl"
```

On Windows (PowerShell; it persists for new terminals):

```powershell
[Environment]::SetEnvironmentVariable("COPILOT_OTEL_FILE_EXPORTER_PATH", "$env:LOCALAPPDATA\promptsuite-telemetry\otel\copilot-cli.jsonl", "User")
```

Leave `COPILOT_OTEL_CAPTURE_CONTENT` unset or off. If you set `PROMPTSUITE_TELEMETRY_HOME`, use its `otel/` folder instead (`init --copilot` prints the exact path).

### 3. VS Code Copilot Chat: turn on the OTel file export

`python -m promptsuite doctor` shows whether this key is already set and prints the snippet if it is missing.

Add to your VS Code user `settings.json`, with the path `init --copilot` prints:

```json
{
  "github.copilot.chat.otel.enabled": true,
  "github.copilot.chat.otel.exporterType": "file",
  "github.copilot.chat.otel.outfile": "/home/<you>/.local/share/promptsuite-telemetry/otel/vscode.jsonl"
}
```

On macOS the path starts with `/Users/<you>/`; on Windows use `C:\\Users\\<you>\\AppData\\Local\\promptsuite-telemetry\\otel\\vscode.jsonl` (JSON needs doubled backslashes).

### 4. Optional: status line (Claude Code)

Add to `~/.claude/settings.json`:

```json
{ "statusLine": { "type": "command", "command": "/abs/path/to/python -E -P -m promptsuite_telemetry statusline" } }
```

Use the absolute path of the Python that has the tool (`python -c "import sys; print(sys.executable)"`; quote it if it has spaces). `init --apply` rewrites an older `python -m promptsuite_telemetry statusline` entry to this form. On Python 3.10 use `-I` in place of `-E -P`.

It prints, for example, `PT today 4.2M tok + 2.5 AIU · session 1.1M tok`. Extra parts appear when they apply:

- `⚠ 2 alerts`: today's prompts that `alerts` flags (far above your own p95 token or tool/model-call count).
- `last turn failed: rate_limit`: the session's latest turn ended on an API error (from the `StopFailure` hook).
- a budget warning (see [Budgets](commands.md#budgets)), or `PT off` while recording is off.

- Today's tokens cover every recorded session and client (Copilot also adds its AI units), unlike Claude Code's own per-session readout.
- Figures update when a turn's `Stop` hook has imported it, so the running turn is not counted yet.
- It opens the database read-only, takes about 30 ms, and prints an empty line instead of an error. A blank line usually means the interpreter in the `statusLine` command no longer exists (for example a deleted venv): run `python -m promptsuite_telemetry init --apply` again from the Python that has the tool.
- A settings file holds one `statusLine`. To keep an existing one, call both from a small script and point `command` at it; each command's output becomes its own line:

  ```sh
  #!/bin/sh
  input=$(cat)
  printf '%s' "$input" | your-existing-statusline
  printf '%s' "$input" | python -E -P -m promptsuite_telemetry statusline
  ```

### 5. Optional: MCP server

Register `python -m promptsuite_telemetry mcp` in your MCP client to query the data from a chat (see [MCP server](mcp.md#mcp-server)).

### 6. Check the setup

```sh
python -m promptsuite_telemetry doctor     # hooks, OTel files, recent errors, file permissions, budgets
```

Send one prompt in each client, then run `python -m promptsuite_telemetry tail` to see it recorded.

## Upgrade and uninstall

- **Upgrade:** `python -m pip install --force-reinstall <new wheel or folder>` (or `pip install --force-reinstall <wheel>`), then `python -m promptsuite_telemetry init --apply` (safe to repeat; it adds only missing hooks). Use the forced form: the suite numbering restarted, so a plain upgrade can skip the new release. The database upgrades itself the next time any command or hook runs: the schema is versioned (`PRAGMA user_version`), and token counts are kept.
- **Uninstall:** `python -m promptsuite_telemetry uninstall` removes the hooks and status line from Claude Code settings and the Copilot CLI hooks file, for whichever are installed, and leaves your other hooks alone (a backup of each changed file is written). Then run `python -m pip uninstall promptsuite-telemetry` (or `pip uninstall promptsuite-telemetry`). Also unset `COPILOT_OTEL_FILE_EXPORTER_PATH` and remove any OTel and MCP settings you added; `uninstall` does not edit your shell profile or VS Code. Data is kept unless you add `--purge`.
- **Removed alias:** the `promptsuite_telemetry` command no longer exists. Hooks that still call it stop working until you run `python -m promptsuite_telemetry init --apply`, which rewrites them in place (`uninstall` also removes them under either name).
- **Delete the data (optional, permanent):** `python -m promptsuite_telemetry uninstall --purge` (asks you to type `DELETE`; `--yes` skips that) or delete the folder by hand. Details: the data folder (`~/.local/share/promptsuite-telemetry`, `%LOCALAPPDATA%\promptsuite-telemetry` on Windows, or `$PROMPTSUITE_TELEMETRY_HOME`) holds all prompt records and the evidence of who ran what. Uninstalling leaves it in place; delete it only if you are sure, after `python -m promptsuite_telemetry export` if you may need the data.
