# PromptSuite Flightlog

Local-first, tamper-evident AI flight recorder ("black box") for **Claude Code** and **GitHub Copilot** (CLI and VS Code). Python 3.10+, stdlib-only, runs offline with zero external dependencies, and stores owner-only (`0600`/`0700`) evidence logs.

## What it records

- **Session & turn lifecycle:** `SessionStart`/`sessionStart`, `UserPromptSubmit`/`userPromptSubmitted`, `Stop`/`StopFailure`/`agentStop`/`errorOccurred`, `SubagentStart`/`SubagentStop`, `SessionEnd`/`sessionEnd`, plus Claude assistant transcript responses and stop reasons.
- **Tool execution & workspace proof-of-work:** `PreToolUse`/`preToolUse`, `PostToolUse`/`PostToolUseFailure`/`postToolUse`, local git checkpoints (branch, `HEAD` SHA, dirty state, `diff --stat`, optional scrubbed diff in `forensic` preset), and before/after SHA-256 hashes of files modified by write/edit tools. Hashing stays inside the repository root: a file that resolves outside it (also through a symlink) is recorded with `outside_workspace` and no hash.
- **Pilot annotations & recorder transparency:** manual `mark`/`note` incident annotations plus `recording_started`, `recording_paused`, `recording_resumed`, `recorder_gap`, `segment_seal`, `pin_added`, and `retention_prune` events inside the same hash chain.
- **Secrets are redacted before storage:** known secret formats and strict PII become `[REDACTED]` on ingest, also in file names, branch names, dictionary keys and your own marks and pins. A keyed `raw_hmac` commits to the text before redaction.
- **Safe in untrusted repositories:** Git runs without the hooks, filters and diff programs that a repository's config can name. Files that use a Git filter, such as Git LFS, can show as changed.

## Quick start

```sh
python -m promptsuite_flightlog init --apply
python -m promptsuite_flightlog on
python -m promptsuite_flightlog status
python -m promptsuite_flightlog doctor
```

Recording installs **off**. Set `PROMPTSUITE_FLIGHTLOG=0` to bypass hooks for a single process.

## Investigation & evidence export

```sh
python -m promptsuite_flightlog flights --days 7
python -m promptsuite_flightlog timeline last
python -m promptsuite_flightlog files --flight last
python -m promptsuite_flightlog mark "Investigating prod regression" --severity incident --tag inc-42
python -m promptsuite_flightlog pin last --reason "Incident inc-42 legal hold" --tag inc-42
python -m promptsuite_flightlog verify --strict
python -m promptsuite_flightlog bundle --flight last --mode proof-only -o inc-42.zip
python -m promptsuite_flightlog verify-bundle inc-42.zip
```

## Presets & storage

- **Presets:** `minimal` (metadata + hashes only), `standard` (default: redacted payloads capped at 16 KB), `forensic` (128 KB payloads + redacted `git diff` at turn boundaries).
- **Ledger:** append-only segmented JSONL under `~/.local/share/promptsuite-flightlog/segments/` (`%LOCALAPPDATA%\promptsuite-flightlog\segments` on Windows) plus a rebuildable SQLite index (`index.db`, rebuilt anytime with `reindex`).
- **Ring-buffer retention & pins:** default 500 MB / 90 days; oldest unpinned sealed segments rotate out automatically with a cryptographic checkpoint so `verify` stays intact. Pinned flights are never rotated or pruned.
- **Failure handling:** fail-open by default (writes a `recorder_gap` event when recording resumes). Enable strict mode with `config fail-closed on`.

## Docs

[Commands](docs/commands.md) · [Integrity, Anchors & Signing](docs/integrity.md) · [`CHANGELOG.md`](CHANGELOG.md)
