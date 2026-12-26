# Changelog

## [Unreleased]

### Security

- Hooks start Python with `-E -P` (an equivalent on 3.10), so nothing is imported from the open project. `init --apply` rewrites old hooks and `doctor` reports them. The background anchor push starts the same way.
- Git checkpoints run `git status` and `git diff` with file system monitors, hooks, filters, external diff and text conversion programs switched off, so a repository's own Git config cannot start a program. Submodules are not entered. A file that uses a Git filter (for example LFS) can show as changed.
- Git checkpoints go through the same redaction as other events and carry a `raw_hmac`, so a secret in a file or branch name is not stored. With the `minimal` preset they no longer hold file names.
- A value stored under a secret's name, such as `{"password": "..."}` in a tool input, is redacted. Before, only `password=...` inside a text was.
- Dictionary keys, event metadata, `mark` and `pin` text and recorder gap details are redacted too. Records written before keep their content and still verify.
- `verify-bundle` fails when the zip holds a file that the manifest does not list, or two files with one name.
- Text output writes control characters as text (for example `\x1b`), so a stored value cannot control the terminal. Reports do the same.
- Workspace hashing is confined to the repository root (or the working folder outside a repository). Paths that resolve outside it, including through symlinks, are recorded as `outside_workspace` with no size, existence or hash.
- Transcript tailing reads at most 4 MB per pass and only whole lines. A single line larger than that is skipped.
- The ledger database and its WAL and SHM files are created as 0600 on POSIX.

## 1.3.0

- Initial release of **PromptSuite Flightlog** (`promptsuite-flightlog`).
- Append-only segmented JSONL ledger with two-layer SHA-256 hash chain (`payload_hash` -> `event_hash` -> `chain_hash`) and rebuildable SQLite query index (`index.db`).
- Claude Code and GitHub Copilot (CLI & VS Code) hooks, incremental Claude transcript tailing, local git checkpoints, and before/after SHA-256 hashing of modified workspace files.
- On-ingest secret/PII scrubbing with pre-redaction keyed `raw_hmac`, `minimal` / `standard` / `forensic` presets, fail-open gap recording, and opt-in `fail_closed` mode.
- Configurable ring-buffer retention with `pin`/`unpin` legal-hold protection and cryptographic pruning checkpoints.
- External chain anchoring (`--file`, `--git`), optional `ssh-keygen -Y` signing/verification, selective disclosure (`disclose` / `verify-disclosure`), verifiable `.zip` evidence bundles (`full` and `proof-only`), and Markdown + offline HTML timeline reports with optional read-only Shield correlation.
