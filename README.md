# PromptSuite

[![CI](https://github.com/lunacloud-ai-dev/prompt-suite/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/lunacloud-ai-dev/prompt-suite/actions/workflows/ci.yml?query=branch%3Amain)
[![Latest release](https://img.shields.io/endpoint?url=https%3A%2F%2Flunacloud-ai-dev.github.io%2Fprompt-suite%2Fbadges%2Frelease.json)](https://github.com/lunacloud-ai-dev/prompt-suite/releases/latest)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)](tools/suite/pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Works with Claude Code | GitHub Copilot](https://img.shields.io/badge/works%20with-Claude%20Code%20%7C%20GitHub%20Copilot-8A2BE2)](#tools)
[![Platforms: Linux | macOS | Windows](https://img.shields.io/badge/platforms-Linux%20%7C%20macOS%20%7C%20Windows-lightgrey)](.github/workflows/ci.yml)
[![Dependencies: none](https://img.shields.io/badge/dependencies-none-brightgreen)](tools/suite/pyproject.toml)

[Project website](https://lunacloud-ai-dev.github.io/prompt-suite/)

A local-first toolkit for **Claude Code** and **GitHub Copilot** (CLI and VS Code) designed to cut model costs, trim noisy context, standardize reusable prompts, prevent secret/PII leaks, and forecast and measure real token usage — running offline by default with zero external Python dependencies (with optional explicit opt-in network features such as `--github` / `--from https://...`, `telemetry anchor set --git`, and `compact ste on`). Every tool lives under [`tools/`](tools/), runs independently on Linux, macOS, and Windows, and ships together in each [PromptSuite release](https://github.com/lunacloud-ai-dev/prompt-suite/releases/latest).

## Install

**Requirements**

- **Python 3.10 or later**: [python.org downloads](https://www.python.org/downloads/)
- **pip**: [pip installation guide](https://pip.pypa.io/en/stable/installation/) (check with `python -m pip --version`)
- **uv** (optional): [uv installation guide](https://docs.astral.sh/uv/getting-started/installation/). The installer uses it when it is on your `PATH`, otherwise pip.

Run `python scripts/install.py --check` to see which of these pass. It changes nothing.

One script installs, upgrades or uninstalls every Python tool, one after another. It asks install, upgrade all, uninstall all or quit, then yes/no. It needs only Python 3.10+: it uses `uv` if it is on your `PATH`, otherwise `python -m pip`, and it never needs `sha256sum`.

```sh
python scripts/install.py                       # asks: install, upgrade all, uninstall all or quit; then yes/no
python scripts/install.py --yes                 # install everything, register hooks, no questions
python scripts/install.py --upgrade --yes       # upgrade all: reinstall every tool, refresh hooks
python scripts/install.py --uninstall --yes     # uninstall all: hooks, /promptsuite and packages
python scripts/install.py --check                   # only check Python, pip and uv
python scripts/install.py --only shield,compact --dry-run
```

**Pick your host.** Hooks go to Claude Code, Copilot CLI or both, and the installer asks about each one separately (install, upgrade and uninstall). Use `--hosts` to skip the questions:

```sh
python scripts/install.py --yes --hosts claude          # Claude Code hooks only
python scripts/install.py --yes --hosts copilot         # Copilot CLI hooks only
python scripts/install.py --yes --hosts both            # default with --yes on install (also --hooks)
python scripts/install.py --yes --hosts none            # packages only (also --no-hooks)
python scripts/install.py --upgrade --yes               # keeps the hosts that already have hooks
python scripts/install.py --repair --yes                # reinstall missing or modified code, rewrite hooks and /promptsuite
python scripts/install.py --uninstall --yes --purge       # remove code, hooks, skills, data and .bak backups
python scripts/install.py --yes --enable-all             # install, then turn every tool on (--disable-all: leave them off)
python scripts/install.py --uninstall --yes --hosts copilot   # remove Copilot hooks; Claude hooks stay, so the packages stay too
python scripts/install.py --uninstall --yes --keep-packages   # remove hooks only
```

**Repair** (`--repair`, or `r` in the menu) compares every installed tool with the release you run it from, reinstalls what is missing or differs, deletes stray files inside the packages, and removes and rewrites the hooks and `/promptsuite` skills for the chosen hosts, so edited or deleted entries return to the released form. Your settings, data and other hooks stay. **Uninstall** removes the packages, hooks and skills; your data (prompts, audit hash chain, configs) stays unless you add `--purge`, which also deletes the `.bak-*` backups; it then lists anything it could not remove. **Upgrade** reinstalls every tool and rewrites old-style hooks and the skills.

Tools install switched off. `--enable-all` / `--disable-all` (mutually exclusive, install and upgrade only) run `promptsuite on|off` for the installed tools; interactively the installer asks "Turn all tools on now?" (default no, because telemetry then records prompts). On/off is per tool, not per host. Hints printed by the installer and the tools name the exact interpreter in use, so they work even when a different `python` is first on `PATH`.

On upgrade, the questions default to the hosts that already have hooks. On uninstall, only hosts with hooks are asked; packages are removed only when no host keeps hooks.

**Upgrade all** (run it from the new release folder or checkout; your data stays):

```sh
# Windows (PowerShell or cmd)
py -3 install.py --upgrade --yes
# macOS / Linux
python3 install.py --upgrade --yes        # or: sh install.sh --upgrade --yes
```

**Uninstall all** removes every tool's hooks and status line for Claude Code and Copilot CLI, the `/promptsuite` command, and the packages. Local data (logs, SQLite, config) stays unless you delete it yourself:

```sh
# Windows (PowerShell or cmd)
py -3 install.py --uninstall --yes
# macOS / Linux
python3 install.py --uninstall --yes      # or: sh install.sh --uninstall --yes
```

Wrappers for shells: `scripts/install.sh`, `scripts/install.ps1`, `scripts/install.cmd` (use `.cmd` or `python scripts\install.py` if PowerShell scripts are blocked). A release bundle ships the same `install.py` next to the wheels, so it installs offline with no build step.

### Built for IT-managed clients

- **No `.exe` files.** Tools have no console-script entry points. Hooks and commands run `<absolute python> -E -P -m promptsuite_<tool> ...`, which also works inside the Copilot CLI sandbox. Details: [PromptSuite Shield sandbox notes](tools/shield/README.md#copilot-cli-sandbox-hook-failed-0x80070002).
- **Nothing to download or run beyond Python.** Standard library only, no `shell=True`, no `eval`/`exec`, no registry or native-library calls, and no background network access by default (only explicit opt-in commands such as `--github`, `--from https://...`, `telemetry anchor set --git`, or `compact ste on` perform network requests). CI fails if any disallowed construct appears ([guardrail tests](scripts/tests/test_managed_client.py)).
- **Nothing runs from the open project.** `-E -P` (Python 3.11+) keep the open project folder and `PYTHONPATH` off the module path; Python 3.10 uses an equivalent ([details](SECURITY.md#how-hooks-start-python)).
- **Everything installs into one interpreter**, so what IT approved (`python.exe`) is the only program that ever starts.

### Run any tool from chat: `/promptsuite`

`python -m promptsuite init --apply` (or the installer) adds one user-level skill to Claude Code (`~/.claude/skills/promptsuite`) and Copilot CLI (`~/.copilot/skills/promptsuite`):

```text
/promptsuite shield on              # python -m promptsuite_shield on
/promptsuite compact ste on         # python -m promptsuite_compact ste on
/promptsuite estimate doctor
/promptsuite                        # lists the tools
```

Python tools run through `python -m promptsuite run <tool> <args>` (the same dispatcher works in any terminal). `install`, `upgrade`, `uninstall` and `control` are not available through `/promptsuite`. Read-only commands (`status`, `doctor`, `stats`, `config show`, ...) run in chat; commands that change settings (`on`, `off`, `config ...`, `prune`) print the exact command instead, to run yourself with `!` in Claude Code or in a terminal. Claude Code's sandbox blocks the write and auto mode refuses an agent toggling guardrails.

### Security and isolation

- CI pins every GitHub Action to a commit SHA, hash-locks its tooling, and runs a red-flag scan (`eval`, `exec`, `pickle`, `os.system`, `shell=True`, `ctypes`, base64 blobs, unlisted hosts, credential paths).
- The AI PR Gate supply-chain checks (secrets, new dependencies, workflow pins) run on every PR, advisory for now.
- Shield denies commands that start Claude Code or Copilot with permission prompts skipped (`skip_permissions: block`, the default). Set `warn` to ask instead. `promptsuite doctor` warns about the same settings in your files.
- Shield also flags shell commands that run remote content through substitution or download-then-run, destructive `find -delete` and `rm -rf` variants, and writes to shell startup files, Git hooks and agent hook or settings files.
- Remote installs pin each connection to a validated public IP and accept only wheel bundles. Mission Control refuses `..` source paths.
- Run unreviewed code in the included dev container (`.devcontainer/`) or with `docker run --network none`. Full guide: [SECURITY.md](SECURITY.md).

### VS Code support

PromptSuite works from VS Code too, with the same installer and no extra packages:

- **Claude Code extension:** it shares `~/.claude/settings.json` (hooks, permissions, env) with the CLI, so the hooks the installer writes apply to the extension as well.
- **Copilot Chat (agent mode):** the installer writes hook files to `~/.copilot/hooks/`, which VS Code's Copilot harness reads. VS Code calls agent hooks a preview feature, so check the setup with `python -m promptsuite doctor`, which has a read-only VS Code section.
- **Copilot token counts in VS Code:** add the OTel key to VS Code's `settings.json` by hand. `doctor` prints the exact line. PromptSuite never edits VS Code settings.
- **Tools in VS Code's terminal:** every tool runs in the integrated terminal, for example `python -m promptsuite status`.

Not yet verified in a running VS Code. Details are in the [suite README](tools/suite/README.md#vs-code).

## Tools

### [PromptSuite CLI](tools/suite/README.md)

Unified installer, lifecycle manager (`install`, `init`, `on`/`off`, `status`, `doctor`, `upgrade`, `uninstall`), and Mission Control (`python -m promptsuite control`, web or terminal UI) across all tools. Mission Control starts read-only and unlocks actions with a one-time code. See [tool README](tools/suite/README.md) for details.

```sh
python -m promptsuite install --github && python -m promptsuite init --apply && python -m promptsuite on
python -m promptsuite status && python -m promptsuite doctor
python -m promptsuite control --open
```

#### Verify the download

Compare the archive's SHA-256 against the matching line in `SHA256SUMS` (case does not matter). With only Python (any OS, no `sha256sum`):

```sh
python scripts/install.py --verify promptsuite-<version>.zip     # reads SHA256SUMS next to it
```

Or with your OS tools:

```sh
sha256sum -c SHA256SUMS --ignore-missing      # Linux
shasum -a 256 -c SHA256SUMS --ignore-missing  # macOS
```

```powershell
Get-FileHash .\promptsuite-<version>.zip -Algorithm SHA256   # Windows PowerShell
certutil -hashfile promptsuite-<version>.zip SHA256          # Windows cmd
```

Then unzip (Windows: `Expand-Archive .\promptsuite-<version>.zip .` or `tar -xf`) and run `python install.py` inside the folder. See [install without uv](tools/suite/README.md#without-uv-pip-or-pipx).


Optional, build provenance (needs the GitHub CLI and access to the repository):

```sh
gh attestation verify promptsuite-<version>.zip --repo lunacloud-ai-dev/prompt-suite
```

GitHub stores attestations only for public repositories and organization-owned private ones. If this repository is private and user-owned, the release step that writes the attestation can silently produce none, and this command then reports that no attestation exists. In that case, rely on `SHA256SUMS` and the release notes.
### [PromptSuite Telemetry](tools/telemetry/README.md)

Local per-prompt token, latency, and tool-call tracking in SQLite (`0600`) with budgets, anomaly alerts, PR summaries, MCP server, and HTML dashboard. See [tool README](tools/telemetry/README.md) for details.

```sh
python -m promptsuite_telemetry init --apply && python -m promptsuite_telemetry on
python -m promptsuite_telemetry stats --days 7 --by model && python -m promptsuite_telemetry tail --json
python -m promptsuite_telemetry dashboard
```

### [PromptSuite Compact](tools/compact/README.md)

Deterministic local compaction for shell tool outputs (`PreToolUse`), pasted logs, and prompts — zero LLM calls, exact exit codes preserved, and a `0600` raw cache for failed runs. An optional STE rewrite (`python -m promptsuite_compact ste on`) calls a small model and is off by default. See [tool README](tools/compact/README.md) for details.

```sh
python -m promptsuite_compact init --apply && python -m promptsuite_compact on
python -m promptsuite_compact run -- pytest -q && python -m promptsuite_compact raw
python -m promptsuite_compact clip && python -m promptsuite_compact stats --days 7 --by command
```

### [PromptSuite Library](tools/library/README.md)

Plain-file Markdown prompt templates (`project` > `user` > `builtin`) with declarative variable rendering, CI linting, offline `.tar.gz` sharing, and safe native sync to Claude skills and Copilot prompts. See [tool README](tools/library/README.md) for details.

```sh
python -m promptsuite_library list && python -m promptsuite_library sync --apply
git diff | python -m promptsuite_library render code-review --clip
python -m promptsuite_library lint --strict --max-tokens 400
```

### [PromptSuite Shield](tools/shield/README.md)

Deterministic local secret/PII leak blocker (`UserPromptSubmit`), dangerous tool-call guardrail (`PreToolUse`), and offline/CI scanner storing zero raw secrets. See [tool README](tools/shield/README.md) for details.

```sh
python -m promptsuite_shield init --apply && python -m promptsuite_shield on
python -m promptsuite_shield scan --staged && python -m promptsuite_shield redact leak.log -o clean.log
python -m promptsuite_shield stats --days 7 --by rule && python -m promptsuite_shield prune --older-than 30 --dry-run
```

### [PromptSuite Estimate](tools/estimate/README.md)

Deterministic local pre-flight full-turn token estimator: cached vs fresh input, a predicted output and tool-loop range, and projected context-window fill, with advisory-only hooks (off by default), self-calibration from your own actuals, and CI gates. Tokens and percentages only, no prompt text stored. See [tool README](tools/estimate/README.md) for details.

```sh
python -m promptsuite_estimate init --apply && python -m promptsuite_estimate on
python -m promptsuite_estimate calculate "refactor @src/app.py" --effort high --max-context-pct 60
python -m promptsuite_estimate context --host both && python -m promptsuite_estimate stats --days 30
```

### [PromptSuite Flightlog](tools/flightlog/README.md)

Local-first, tamper-evident AI flight recorder ("black box") for incident evidence and proof-of-work across Claude Code and GitHub Copilot: scrubs secrets and PII on ingest, builds a two-layer SHA-256 hash chain over bounded JSONL segments with SQLite search and before/after file hashes, and exports verifiable `.zip` evidence bundles with selective disclosure and optional external anchoring or SSH signing. See [tool README](tools/flightlog/README.md) for details.

```sh
python -m promptsuite_flightlog init --apply && python -m promptsuite_flightlog on
python -m promptsuite_flightlog flights && python -m promptsuite_flightlog verify --strict
python -m promptsuite_flightlog bundle --last -o evidence.zip && python -m promptsuite_flightlog verify-bundle evidence.zip
```

---

See [`CHANGELOG.md`](CHANGELOG.md), [GitHub Releases](https://github.com/lunacloud-ai-dev/prompt-suite/releases/latest), and [`LICENSE`](LICENSE) (MIT).
