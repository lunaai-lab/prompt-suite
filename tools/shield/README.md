# PromptSuite Shield

Deterministic local secret/PII leak blocker and tool-call guardrail for **Claude Code** and **GitHub Copilot CLI**. Zero LLM calls, zero raw secrets stored (append-only `0600` JSONL log with keyed HMAC-SHA256 fingerprints), Python 3.10+, stdlib-only, runs offline on Linux, macOS, and Windows.

Every command runs as `python -m promptsuite_shield <command>`.

## Usage

### Global flags

| Flag | Explanation |
|---|---|
| `-V`, `--version` | Print the version and exit. |
| `--info` | Print install, hook and data info. Add `--json` for JSON. |

### Scanning and redacting

```sh
python -m promptsuite_shield scan .                              # scan files and directories offline; exits 1 on findings
python -m promptsuite_shield scan --staged                       # scan added lines of `git diff --cached` (pre-commit)
python -m promptsuite_shield scan src/ --json                    # JSON output (also: --sarif for SARIF 2.1.0)
python -m promptsuite_shield scan --preset strict logs/          # override the preset for this run
cat app.log | python -m promptsuite_shield scan                  # read stdin when no paths are given
python -m promptsuite_shield redact leak.log -o clean.log        # write a redacted copy (mode 0600); IDs look like [REDACTED:AWS_KEY:1]
cat leak.log | python -m promptsuite_shield redact --stats       # read stdin; print the redaction count to stderr
python -m promptsuite_shield clip [--dry-run] [--preset P]      # redact the clipboard in place; --dry-run prints the result only
```

### Turning shielding on and off

Prompt and tool-call hooks are **off** after install.

```sh
python -m promptsuite_shield on                 # enable prompt and tool-call shielding
python -m promptsuite_shield off                # disable shielding (one-off bypass: PROMPTSUITE_SHIELD=0)
python -m promptsuite_shield status [--json]    # enabled state, preset, surfaces and hooks
python -m promptsuite_shield doctor [--json]    # config, hooks, PATH and sandbox health
```

- `UserPromptSubmit` blocks prompts that contain secrets or PII and saves a redacted copy (`0600`).
- `PreToolUse` guards dangerous commands, sensitive paths and secret writes. It asks by default and never allows automatically.
- `skip_permissions` (default `block`): a command that starts Claude Code or Copilot with permission prompts skipped is denied. Set `warn` to ask for confirmation instead, for example `python -m promptsuite_shield config skip-permissions warn`. Rule: `cmd_skip_permissions`.

### Configuration: `config`

User-only settings live in `~/.local/share/promptsuite-shield/config.json` (`%LOCALAPPDATA%\promptsuite-shield` on Windows). Repository dotfiles are never loaded.

```sh
python -m promptsuite_shield config show
python -m promptsuite_shield config preset safe|balanced|strict            # default: balanced
python -m promptsuite_shield config tool-action ask|deny                   # default: ask
python -m promptsuite_shield config fail-closed on|off                     # default: off (fail open)
python -m promptsuite_shield config copy on|off                            # copy the redacted prompt when a prompt is blocked
python -m promptsuite_shield config surface tools off                      # turn one surface off (prompts | tools)
python -m promptsuite_shield config category pii_extended on|off|default   # categories: secret, pii_strict, pii_extended, entropy, command, path
python -m promptsuite_shield config disable <rule_id>                      # turn a rule off (enable to restore)
python -m promptsuite_shield config rule-action <rule_id> ask|deny|default # per-rule action for tool calls
python -m promptsuite_shield config repo my-repo --preset safe --tool-action deny
python -m promptsuite_shield config repo my-repo --on|--off|--clear       # per-repo on/off or reset
```

### Rules: `rules`

```sh
python -m promptsuite_shield rules list [--all] [--json]      # --all includes inactive rules
python -m promptsuite_shield rules add corp_token --pattern 'CORP_[A-Z0-9]{24}' --category secret --severity high --label CORP_TOKEN --description "internal token"
python -m promptsuite_shield rules remove corp_token
```

`--category` takes the same names as `config category`. `--severity` is `high` or `medium`.

### False positives: `allow`

```sh
python -m promptsuite_shield allow list [--repo NAME] [--json]
python -m promptsuite_shield allow add --fingerprint <id>                         # one finding
python -m promptsuite_shield allow add --rule <rule_id> --path 'tests/fixtures/**'   # a rule on matching paths
python -m promptsuite_shield allow add --pattern '<text>' --repo my-repo          # a pattern, scoped to one repository
python -m promptsuite_shield allow remove --fingerprint <id>                      # same flags as add
```

### Reports and maintenance

```sh
python -m promptsuite_shield stats [--days 7] [--by rule] [--json]   # --by: rule, category, action, surface, repo, client or day
python -m promptsuite_shield tail [-n 20] [--json]                   # recent events
python -m promptsuite_shield prune --older-than 30 --dry-run         # preview; without --dry-run, deletes events older than N days
```

Events are logged without raw secrets. Use `stats` and `tail` to review what was blocked.

## Copilot CLI sandbox: hook failed (0x80070002)

**Symptom** (Windows, Copilot CLI with the sandbox on): every hook prints `Failed to start hook in the sandbox: backend_error ... CreateProcessSecurityEnvironment failed (HRESULT = 0x80070002)`, and asking Copilot to fix it ends with "I can't grant or bypass this hook permission. The sandbox policy must be updated for the hook at `...\.copilot\hooks\promptsuite_shield.json`".

**Cause.** With the sandbox enabled, [command hooks run inside it](https://docs.github.com/en/copilot/reference/hooks-reference) and the sandbox is [deny-by-default](https://docs.github.com/en/copilot/concepts/security-governance-and-network-settings/understanding-local-sandboxing): a path that is not granted cannot be used, and `PATH`/`env` in a hook grant nothing. Hooks written by earlier versions started a console-script launcher by bare name (`promptsuite-shield.exe` from the `uv tool` or `pip --user` Scripts folder). Windows error `0x80070002` is `ERROR_FILE_NOT_FOUND`: the sandbox could not resolve that launcher. This is our reading of the symptoms and the docs; the docs do not describe this exact error. The second message is Copilot refusing to widen the sandbox for itself: the policy has to be changed by you (or your admin), outside the session.

**Fix (this version).** Hooks no longer use a launcher. They run `<absolute path to python.exe> -E -P -m promptsuite_shield hook copilot <event>`. On Windows the Copilot entry uses the documented `powershell` field (`& 'C:\\...\\python.exe' -E -P -m promptsuite_shield hook copilot <event>`), because the hooks reference says to use `powershell` on Windows; macOS and Linux keep `exec`/`args`:

1. Reinstall with `python scripts/install.py` (or `python -m pip install --force-reinstall <wheel>`), then run `python -m promptsuite_shield init --apply`. It rewrites old hooks in place.
2. Start a new Copilot session (hooks are read per session; `/restart-session` also works).
3. Run `python -m promptsuite_shield doctor`. It reports a hook whose interpreter no longer exists (that case cannot fail open, because the process never starts).

**If it still fails** the sandbox cannot read your Python. Grant read access (user settings, or `/sandbox` > Filesystem, absolute paths, the whole subtree is included, no wildcards):

- The folder that holds `python.exe` and its standard library. Pythons under `%LOCALAPPDATA%\Programs\Python` are covered by the sandbox's "Allow dev tool access" toggle (on by default). Pythons from uv, a venv or another drive need an explicit read-only entry.
- Read/write for the data folder `%LOCALAPPDATA%\promptsuite-shield` if you want events logged. If it is denied the hook still exits 0 (fail-open) but cannot log.
- Managed machines: ask the admin to allow those paths in the organization policy. Settings marked `(managed)` are read-only for you.

**Check first:** `python -m promptsuite doctor` (Windows) warns when the hook interpreter is not on `PATH` or under `%LOCALAPPDATA%\Programs`, and when `PATH`, `PYTHONPATH`, `GOPATH` or `JAVA_HOME` list folders that do not exist. "Allow dev tool access" makes those folders readable, so a missing one is our suspected (unverified) trigger for `0x80070002` even when Python itself is readable. Remove the stale entries and start a new session.

**Last resorts:** remove only this tool's Copilot hooks with `python -m promptsuite_shield uninstall --copilot`, or turn the sandbox off with `/sandbox disable` (not possible when your organization sets `sandbox.allowBypass` to false).

Hooks fail open: if PromptSuite Shield itself errors, the hook exits 0 and Copilot continues (unless you set `config fail-closed on`).

## Install, update, and uninstall

### Install

Easiest: `python scripts/install.py` (asks yes/no, installs every tool one by one; uv optional). By hand:

```sh
python -m pip install ./promptsuite_shield-<version>-py3-none-any.whl
python -m promptsuite_shield init --apply           # create config and write Claude Code and Copilot CLI hooks
python -m promptsuite_shield on && python -m promptsuite_shield doctor
```

`init` without `--apply` only shows what it would write. `--claude` or `--copilot` limits it to one host.

### Update

```sh
python -m pip install --force-reinstall ./promptsuite_shield-<version>-py3-none-any.whl
python -m promptsuite_shield init --apply           # refresh hooks
```

### Uninstall

Remove hooks first, then the package:

```sh
python -m promptsuite_shield uninstall [--claude] [--copilot]     # removes hooks, keeps config and events
python -m promptsuite_shield uninstall --purge --yes              # also deletes local data
python -m pip uninstall promptsuite-shield
```

## Docs

[Rules & presets](docs/rules.md) · [`CHANGELOG.md`](CHANGELOG.md)
