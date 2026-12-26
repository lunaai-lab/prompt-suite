# Tamper Evidence, External Anchors, Signing & Selective Disclosure

## Two-layer hash chain

Every recorded event is serialized deterministically and sealed in two layers:

1. `payload_hash = SHA-256(canonical_json(payload))`
2. `event_hash = SHA-256(canonical_json([v, seq, ts, event_id, flight_id, client, kind, actor, meta, payload_hash]))`
3. `chain_hash = SHA-256(prev_hash + "\n" + event_hash)`

Each `payload` with recorded or typed content contains a keyed `raw_hmac` (`HMAC-SHA256` with per-install `hash_salt`) computed before redaction and truncation. Git checkpoints, marks and pins recorded by releases up to 6.7.6 have none.

## Ring-buffer checkpoints

When sealed unpinned segments exceed `retention_max_mb` or `retention_max_days` (or `prune --yes`), contiguous unpinned segments are removed only after recording a bridge checkpoint in `checkpoints.jsonl` and appending a `retention_prune` event to the active segment. `verify` checks continuity across checkpoints; `verify --strict` additionally requires an external anchor covering at or past the latest pruned sequence number.

## External anchors & SSH signing

- `anchor set --file PATH` appends `{seq, head, count, at}` to an external file (e.g., synced or read-append-only storage).
- `anchor set --git REPO` commits and pushes `promptsuite-flightlog-anchors.jsonl` to a separate repository in the background at session end and on demand.
- `config signing --ssh-key ~/.ssh/id_ed25519 --allowed-signers ~/.ssh/allowed_signers` signs `manifest.json` (`manifest.json.sig` via `ssh-keygen -Y sign`) in bundles and signs updated anchor files. `verify-bundle` checks file hashes, `chain_proof.jsonl` linkage up to external anchors, and the SSH signature. It also fails when the zip holds a file that the manifest does not list, or two files with one name.

## Selective disclosure (`proof-only` + `disclose`)

Exporting `--mode proof-only` removes every event's `payload` (`"payload": null, "payload_omitted": true`) while preserving `payload_hash`, `event_hash`, `chain_hash`, and `chain_proof.jsonl` linkage to external anchors. Individual events can later be revealed with `disclose <seq|event_id> -o event.json` and verified offline with `verify-disclosure bundle.zip event.json`.
