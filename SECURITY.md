# Security practices for PromptSuite

Scope: how this repository is protected, and how to run unreviewed code safely.

## What CI enforces (required)

The `security` job in `.github/workflows/ci.yml` must pass before `validate`:

| Check | Script | What it blocks |
|---|---|---|
| Workflow guard | `.github/scripts/check_workflows.py` | Actions not pinned to a full commit SHA, `pull_request_target`, workflows without `permissions:`, checkouts that keep credentials |
| Red-flag scan | `.github/scripts/redflag_scan.py` | `eval`/`exec`, `pickle`/`marshal` loading, `os.system`/`os.popen`, `shell=True`, `ctypes`, base64 blobs, URLs to unlisted hosts, literal credential paths (`~/.ssh`, `~/.aws`, `.netrc`, `.env`) |
| Secret scan | `.github/scripts/secret_scan.py` | Known credential formats in tracked files. Test folders with fake secrets are listed, with reasons, in `.github/repo-standard.json` |
| Structure | `.github/scripts/check_structure.py` | Missing standard files, unlisted top-level folders, working documents in `docs/` |
| Guard tests | `.github/scripts/test_*.py` | Regressions in the workflow guard, red-flag scan and secret scan |

Every exception to the red-flag scan is an entry in `ALLOWLIST` in `redflag_scan.py`, with a reason. Adding one needs review.

## What CI reports (advisory)

- **bandit** (`-ll`) runs on `tools/`, `scripts/` and `templates/`. Current findings are mostly B608 (SQL built from constants) plus one B104 false positive (a string comparison). Advisory until reviewed.
- **pip-audit** checks the hash-locked CI tools in `.github/security/requirements-ci.txt`. PromptSuite runtime dependencies are none, so this covers CI tools only.

## Dependency policy

- Runtime: stdlib only, Python 3.10+. No third-party packages in shipped code.
- CI tooling: pinned in `.github/security/requirements-ci.in`, compiled with hashes into `requirements-ci.txt`, installed with `pip install --require-hashes`.
- New dependencies need an entry in `templates/ai-pr-gate/.ci/approved-dependencies.toml` and an approver who checks the publisher, age and downloads.
- Dependabot opens weekly update PRs for GitHub Actions and the CI requirements folder. A hash-locked file must be recompiled after each update.

## Running unreviewed code (isolation)

Run new or unreviewed tools and tests with no credentials and no home folder. Two ways:

### Option 1: Dev container (VS Code, Codespaces, or the `devcontainer` CLI)

`.devcontainer/devcontainer.json` starts a Python 3.13 container with the repository only. It does not mount your home folder and sets no secrets. Its post-create step runs the red-flag scan and the guard tests.

Strict isolation notes:
- The container keeps network access so that VS Code can install its server. For a network-off run, use Option 2.
- VS Code may forward your SSH agent and git config into the container. Turn those off in the Dev Containers settings if you need strict isolation.

### Option 2: Docker command (no extension needed)

```bash
docker run --rm -it --network none \
  -v "$PWD":/work:ro -w /work \
  python:3.13-slim \
  python3 -I .github/scripts/redflag_scan.py .
```

- `--network none`: no outbound network.
- `:ro`: the repository is read-only inside the container.
- No `-v ~:...`, no `--env-file`, no `--privileged`.

To run tests, copy the repository into a throwaway volume instead of mounting it read-write.

## Agent permissions

- Never run an agent with permission prompts skipped (for example `--dangerously-skip-permissions` or `bypassPermissions`) on a machine that holds real secrets.
- The `skip_permissions` setting blocks or warns on these flags. Default: `block`. Set it to `warn` to ask instead.

## Tokens and accounts

- Use fine-grained GitHub tokens with minimum repository scope and short expiry (7 days suggested).
- Do not store long-lived tokens in the repository or in workflow secrets beyond what a job needs.
- Enable 2FA on every maintainer account.

## Release integrity

- Release archives come with a `SHA256SUMS` file. The installer checks the archive against `SHA256SUMS`. That check proves the archive matches the release's checksum file, not who built it: both come from the same release.
- The release also runs `actions/attest-build-provenance`. GitHub stores that attestation only for public or organization-owned repositories, so the repository's move to the `lunacloud-ai-dev` organization and its public visibility mean new releases should have one. Releases made before the move may not. When it exists, `gh attestation verify <archive> --repo lunacloud-ai-dev/prompt-suite` checks the builder (needs the GitHub CLI and repository access). Until then, verify the checksum and check the release's source commit yourself.

## How hooks start Python

Hooks, the status line, the `/promptsuite` command and background jobs start in the project folder you have open. `python -m` puts that folder first on the module path, so PromptSuite never uses it on its own:

| Python | Command | Why |
|---|---|---|
| 3.11+ | `<python> -E -P -m <module>` | `-P` leaves the current folder out; `-E` ignores `PYTHONPATH` and other `PYTHON*` variables |
| 3.10, virtual environment | `<python> -I -m <module>` | No `-P` in 3.10. `-I` also hides per-user packages, which a virtual environment does not need |
| 3.10, per-user packages | `<python> -E <package>/safe_run.py <module>` | Small script that removes its own folder from the path, then runs the module |

- Releases up to 6.7.5 used a plain `-m`. `python -m promptsuite doctor` and `status` report such hooks as outdated, and `python -m promptsuite init --apply` rewrites them.
- When you type a command yourself in a folder you do not trust, add the flags: `python -E -P -m promptsuite status`. Or run it from another folder.
- On Python 3.10 with per-user packages, remove hooks before you remove the packages (the installer does both). Python exits with code 2 when `safe_run.py` is missing, and Claude Code treats that as "block".

## Agent permissions

- Shield's `cmd_skip_permissions` rule denies (default) or confirms (`skip_permissions: warn`) a shell command that starts an agent with permission prompts skipped.
- `promptsuite doctor` warns when Claude Code is set to `bypassPermissions`, or a shell profile starts an agent with a skip flag. It shows the mode in force and never prints the matching line.

## Semgrep (advisory)

Semgrep runs with local rules only, from `.github/semgrep/`. It is hash-locked in `.github/security/requirements-semgrep.txt`. Never use `--config auto`: it fetches rules from the registry at run time.

## Code owners and rulesets

`.github/CODEOWNERS` names the owner for workflows, CI scripts, the installer, and `tools/_shared/`. Owners are requested as reviewers, but no approval is required (solo flow). The `validate` check already requires the `security` job, so the branch ruleset needs no change.

## Installer file modes

On POSIX, `scripts/install.py` prints a warning after an install when PromptSuite files are writable by other accounts (hook settings, hook files), or when data folders are readable by them. It never changes a mode. The printed `chmod` line is the fix.

## AI PR Gate (advisory)

The `ai-pr-gate` job in `ci.yml` runs the supply-chain checks from `templates/ai-pr-gate`: secrets, new dependencies, and workflow pins. It is advisory for now, so it does not block `validate`. It becomes required once it has run green on several PRs.


## Untrusted repositories and records

- **Git calls:** Flightlog checkpoints, `estimate calculate --diff` or `--staged` and `shield scan --staged` go through `tools/_shared/safe_git.py`. It switches off file system monitors, hooks, clean and process filters, external diff and text conversion programs, submodule checks and fetching of missing objects. If the config cannot be read, or a filter name cannot be switched off, Git is not run: Flightlog records the checkpoint without status, Estimate counts no diff, and the Shield scan stops with an error.
- **Side effect:** files that use a Git filter, such as Git LFS, are compared without it, so an unchanged file can show as changed.
- **Not covered:** Git commands you run yourself, including through Compact, and `anchor set --git`, which uses your own anchor repository.
- **Terminal output:** the tools print control characters and text-direction marks as visible text (`tools/_shared/safe_print.py`). Commands whose purpose is to pass content on do not: Compact `run`, `raw` and `text`, Library `render` and `show --raw`, Shield `redact`, and piped Telemetry `export`.
- **Evidence bundles:** `verify-bundle` reports files that the manifest does not list and duplicate names.

## Runtime hardening

- **Shield command rules:** quoted and `${HOME}` targets for `rm -rf` and `chmod -R 777`; `cmd_remote_exec_subshell` for remote content run through substitution or download-then-run; `cmd_destructive_delete` for `find -delete` on root, home or the working folder, and inline Python `shutil.rmtree`.
- **Persistence paths:** writes (not reads) to shell startup files, `.git/hooks/*`, `.claude/settings*.json` and `.copilot/hooks/*` are flagged as `path_persistence_config`.
- **Remote installs:** each HTTPS connection goes to an IP that was checked as public, and remote bundles must contain wheels. With an HTTPS proxy configured, the IP pin is skipped because the proxy resolves the host.
- **Bounded reads:** Flightlog reads transcripts in 4 MB chunks of whole lines. The telemetry MCP server refuses request lines over 1 MB. Set `PROMPTSUITE_TELEMETRY_MCP_NO_PREVIEWS=1` to refuse prompt previews.
- **Workspace confinement:** Flightlog hashes only files inside the repository root.
- **File modes:** Compact, Estimate and Flightlog create database files as 0600 on POSIX before SQLite opens them.
