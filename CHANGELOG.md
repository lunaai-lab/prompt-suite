# Changelog

PromptSuite releases use one shared version for every feature and package;
feature changes are recorded in [`tools/suite/CHANGELOG.md`](tools/suite/CHANGELOG.md),
[`tools/telemetry/CHANGELOG.md`](tools/telemetry/CHANGELOG.md),
[`tools/compact/CHANGELOG.md`](tools/compact/CHANGELOG.md),
[`tools/library/CHANGELOG.md`](tools/library/CHANGELOG.md),
[`tools/shield/CHANGELOG.md`](tools/shield/CHANGELOG.md), and
[`tools/estimate/CHANGELOG.md`](tools/estimate/CHANGELOG.md). Versions follow
[Semantic Versioning](https://semver.org/). Releases are tagged `v<version>`
(the version in [`VERSION`](VERSION)). Every merge to `main` that passes
validation is released automatically.

## [Unreleased]

### Security

- Hooks, the Claude Code status line, the `/promptsuite` command, wrapped Compact commands, anchor pushes and Mission Control jobs start Python without the open project folder or `PYTHONPATH` on the module path (`-E -P`, or an equivalent on Python 3.10). A Python file in an untrusted project could run before. All tools were affected, also when switched off. `init --apply` and `install.py --upgrade` rewrite existing hooks and status lines; `status` and `doctor` report old ones. `PYTHON*` environment variables no longer affect hooks. See [`SECURITY.md`](SECURITY.md#how-hooks-start-python).
- Flightlog checkpoints, `estimate calculate --diff` and `shield scan --staged` run Git with every program that a repository's config can name switched off. See [`SECURITY.md`](SECURITY.md#untrusted-repositories-and-records).
- Flightlog redacts Git checkpoints, dictionary keys, event metadata, marks, pins and gap details like other content. `verify-bundle` rejects files that the manifest does not list. Existing records and bundles still verify.
- All tools print control characters in stored text as visible text, so a recorded value cannot control the terminal.
- Shield denies shell commands that run remote content through command or process substitution or download-then-run (`cmd_remote_exec_subshell`), and recursive deletes of root, home or the working folder (`cmd_destructive_delete`). `rm -rf` and `chmod -R 777` now also match quoted and `${HOME}` targets.
- Shield flags writes to shell startup files, Git hooks, and Claude Code or Copilot hook and settings files (`path_persistence_config`). Reads of those paths are not flagged.
- Suite installs from remote HTTPS sources connect only to validated public IPs, so a DNS answer cannot move the connection to a private address. Remote bundles must contain wheels; source-only `.tar.gz` bundles are rejected. A custom release repository or a `SHA256SUMS` taken from the same host prints a warning. With an HTTPS proxy configured, the IP pin is skipped because the proxy resolves the host.
- Flightlog hashes only files inside the repository (symlinks are resolved). Writes outside it are recorded with `outside_workspace` and no hashes.
- Flightlog reads Claude transcripts in bounded chunks of whole lines. The telemetry MCP server refuses request lines over 1 MB. Set `PROMPTSUITE_TELEMETRY_MCP_NO_PREVIEWS=1` to refuse prompt previews.
- Mission Control refuses `..` segments in local source paths.
- Compact, Estimate and Flightlog create new SQLite database files as 0600 before SQLite opens them, and Flightlog also restricts its WAL and SHM files.
- Mission Control: `--writable` still needs the single-use unlock code, and the server only listens on `127.0.0.1`.
- Telemetry: hook transcript paths are confined to `.jsonl` files (not symlinks) under the Claude config or temp folder; `uninstall --purge` refuses broad folders.
- Docs: release provenance is described accurately. `SHA256SUMS` checks the archive; `gh attestation verify` works only where GitHub stored an attestation.
- AI PR Gate template: the gate runs the check scripts and reads the allowlists from the base commit, so a PR cannot edit its own checks or approve its own exceptions.

### Added

- CI security gates: a `security` job runs a workflow guard (every action pinned to a commit SHA, no `pull_request_target`, explicit `permissions:`, `persist-credentials: false` on checkouts) and a stdlib red-flag scan (`eval`/`exec`, `pickle`, `os.system`, `shell=True`, `ctypes`, base64 blobs, unlisted hosts, credential paths). bandit and pip-audit run as advisory checks. See [`docs/security.md`](docs/security.md).
- Isolation options for unreviewed code: `.devcontainer/devcontainer.json` and a documented `docker run --network none` command.
- Dependabot updates for GitHub Actions and the CI requirements.
- Shield `skip_permissions` setting (`block` default, or `warn`) and the `cmd_skip_permissions` rule: a command that starts an agent with permission prompts skipped is denied or confirmed.
- `promptsuite doctor` warns about agents set to skip permission prompts (Claude Code `bypassPermissions`, shell profiles).
- Semgrep (advisory) with local rules only; `.github/CODEOWNERS` for workflows, CI scripts, and the installer.
- Installer warns (POSIX, never changes a mode) when PromptSuite hook files are writable by other accounts, or data folders are readable by them.
- AI PR Gate supply-chain checks run in CI (advisory).

### Changed

- CI tooling (ruff, mypy, uv, bandit, pip-audit) is installed from a hash-locked file (`.github/security/requirements-ci.txt`) with `pip install --require-hashes`.
- CI checkouts no longer persist credentials. The reusable `release.yml` keeps its permissions from the calling job (a top-level block there would override the grant that creates tags).

### Added

- `promptsuite doctor` reports how VS Code can pick up PromptSuite (Copilot hook files, `settings.json` keys, the Claude Code extension sharing `~/.claude/settings.json`) and prints the snippets to add. It is read-only; VS Code settings are never edited.

### Changed

- **BREAKING: everything is renamed to `promptsuite`.** The suite is `promptsuite` (package, `python -m promptsuite`, data folder `promptsuite`, env vars `PROMPTSUITE_*`); each tool is `promptsuite-<tool>` (`promptsuite-telemetry`, `-compact`, `-library`, `-shield`, `-estimate`), imported and run as `python -m promptsuite_<tool>`, with data in `promptsuite-<tool>`, env vars `PROMPTSUITE_<TOOL>_*` (for example `PROMPTSUITE_TELEMETRY_USER`), Copilot hook files `promptsuite_<tool>.json` and release files `promptsuite-<version>.zip`. The GitHub repository name and the `tools/<name>/` folders do not change. There is no compatibility layer: the old module names, env vars and console-script names are gone, and the code that rewrote console-script (`.exe`) hooks is removed. `scripts/install.py` (install, upgrade, repair) finds an earlier `prompt-*` install, removes its hooks, Copilot hook files and pip packages, and moves its data folders to the new names (files inside are renamed too; it asks first).

### Removed

- **BREAKING:** the Prompt Router tool (`tools/router/`, the `prompt-router@prompt-suite` Claude Code plugin and the Copilot CLI plugin) is gone: current Claude Code and Copilot CLI have model routing built in. The release bundle no longer contains `prompt-router-*` folders, the root `.claude-plugin/marketplace.json` and the `router-validate` CI workflow are removed, and `install`, `status`, `doctor`, `init`, `on`/`off`, `upgrade`, Mission Control and `/promptsuite` no longer know a `router` tool. Migration: run `/plugin uninstall prompt-router@prompt-suite` (Claude Code) and `copilot plugin uninstall prompt-router` (Copilot CLI). `prompt_suite uninstall` removes the old `router/` stage directory and `doctor` warns about leftovers. Telemetry loses `routing`, `stats --by tier`, MCP `routing_savings` and the `route_*` columns (database schema 14 drops them on first use).

### Changed

- `/promptsuite` runs read-only commands only; settings changes (`on`, `off`, `config ...`, `prune`, ...) print the command for you to run with `!` or in a terminal (see the suite changelog).

### Fixed

- `promptsuite-estimate`: a prompt could be dropped from the estimate database when several hooks wrote at once ("database is locked" was swallowed by the fail-open hook). Lock errors are now retried.
- `prompt_suite status` now detects hooks written as `<python> -m prompt_<tool> hook ...` and no longer prints a probe traceback as a tool version (compact `--version` also no longer crashes on an unreadable database).

### Added

- `scripts/install.py --repair` (menu `r`): compares installed code with the release, reinstalls missing or modified tools, removes stray files in the packages, and rewrites hooks and `/promptsuite` for the chosen hosts.
- `scripts/install.py --uninstall --purge` also deletes tool data and the `.bak-*` backups, and uninstall reports any hook or skill it could not remove; interactive uninstall asks about the data.

- `scripts/install.py --enable-all` / `--disable-all` turn every installed tool on or off after install or upgrade, and the interactive installer asks "Turn all tools on now?" (default no).

- `scripts/install.py` asks separately for Claude Code and Copilot CLI hooks on install, upgrade and uninstall. New `--hosts claude|copilot|both|none` and `--keep-packages`; `--hooks`/`--no-hooks` stay as aliases for `both`/`none`. Upgrade defaults to the hosts that already have hooks; uninstall keeps the packages while the other host still has hooks.

- `scripts/install.py` (+ `install.sh`, `install.ps1`, `install.cmd`): asks install or uninstall, then yes/no, and installs or removes every Python tool one by one. Uses `uv pip` when `uv` is on `PATH`, else `python -m pip`; `--verify` checks a download with `hashlib` (no `sha256sum`). Shipped inside the release bundle next to the wheels.
- `/promptsuite <tool> <command>` skill for Claude Code and Copilot CLI (written by `prompt_suite init --apply`), backed by `python -m prompt_suite run`.
- CI job `installer` (Linux, macOS, Windows): installer unit tests, managed-client guardrails (no exe, no `shell=True`/`eval`/`exec`/`ctypes`/`winreg`) and an install, run-hooks-with-empty-env, uninstall end-to-end.

### Changed

- **BREAKING:** no package defines console scripts, so no `.exe` launcher is installed. Run `python -m prompt_<tool>`. Hooks, statusLine and `compact` rewrites use `<absolute python> -m prompt_<tool>`; `init --apply` rewrites old entries in place.
- **BREAKING:** the suite installs tools into the running interpreter (`uv pip install --python` or `pip install`), no longer with `uv tool` or `pipx`.

### Fixed

- Copilot CLI sandbox on Windows: hooks failed with `CreateProcessSecurityEnvironment failed (HRESULT 0x80070002)` because they started a launcher by bare name. See `tools/shield/README.md`.

### Changed

- Docs now match the shipped behaviour: the `PROMPT_TELEMETRY=0` bypass values (Telemetry), the secret/PII skip and isolated run of Compact STE, and the router's Claude Code and Copilot instructions checked for parity.

## [1.3.0] - 2026-12-06

First PromptSuite release. The numbering was restarted (the next release is 1.3.0, above the earlier names GitHub keeps reserved) and earlier
tags and releases were removed; this entry replaces the pre-restart history.

- One GitHub Release, "PromptSuite <version>", from a `v<version>` tag, with the
  suite bundle (`prompt-suite-<version>.zip` and `.tar.gz`) and `SHA256SUMS`.
  The bundle holds both features: the router host packages and the telemetry
  wheel and sdist.
- Automatic releases: every push to `main` that passes the `validate` gate is
  tagged and released. The version comes from Conventional Commits since the
  last tag (breaking → major, `feat` → minor, otherwise patch); a `VERSION`
  above the last tag is released as is. `[skip release]` in a merge commit
  message skips the release.
- `.github/rulesets/main.json`: ruleset requiring pull requests and the
  `validate` check on `main`.
- Build-provenance attestations where GitHub supports them; dry runs on pull
  requests validate the full artifact set; GitHub Actions pinned to SHAs.
- Versions are typed automatically: Conventional Commits when present, otherwise the
  wording of the commit or pull request title (`Add ...` → minor, anything else → patch;
  breaking changes only via `!` or a `BREAKING CHANGE:` footer).
- GitHub Pages site with the release downloads; README badges (release,
  coverage) kept accurate by the release pipeline.
- Modules live under `modules/` (`modules/router/`, `modules/telemetry/`).
- Telemetry records which user ran each prompt (`PROMPT_TELEMETRY_USER`, else
  the OS login).
