#!/usr/bin/env bash
# End-to-end smoke: build the wheel, `pip install` into a venv it into a clean HOME, then run
# hooks, outbound prompt blocking/redaction, PreToolUse ask/deny, scan/redact, and uninstall.
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
export HOME="$tmp/home" XDG_DATA_HOME="$tmp/home/.local/share"
unset PROMPTSUITE_SHIELD_HOME PROMPTSUITE_SHIELD
mkdir -p "$HOME"
uv build --wheel --out-dir "$tmp/dist" "$here" >/dev/null
# One venv, wheels only: no console-script launchers (.exe on Windows) may appear.
python3 -m venv "$tmp/venv"
PY="$tmp/venv/bin/python"
"$PY" -m pip install -q "$tmp"/dist/*.whl
if ls "$tmp/venv/bin" | grep -q '^promptsuite'; then echo "console scripts were installed" >&2; exit 1; fi
python() { "$PY" "$@"; }
python3() { "$PY" "$@"; }

python -m promptsuite_shield init --apply >/dev/null
python -m promptsuite_shield on
python -m promptsuite_shield doctor

# Claude Code UserPromptSubmit blocks secret and writes redacted copy (no raw secret in reason/events)
python3 - <<'PY'
import json, os, subprocess, sys
fake_key = "AKIA" + "IOSFODNN7EXAMPLE"
s = json.load(open(os.path.expanduser("~/.claude/settings.json")))
assert any(
    "promptsuite_shield" in h.get("args", [])[2:4]
    for g in s["hooks"]["UserPromptSubmit"]
    for h in g.get("hooks", [])
)
payload = json.dumps({
    "hook_event_name": "UserPromptSubmit",
    "prompt": f"Use key {fake_key} twice: {fake_key}",
    "cwd": os.getcwd(),
})
out = subprocess.check_output([sys.executable, "-m", "promptsuite_shield", "hook", "claude"], input=payload, text=True)
resp = json.loads(out)
assert resp["decision"] == "block", resp
assert fake_key not in resp["reason"], resp

redacted = open(os.path.expanduser("~/.local/share/promptsuite-shield/last-redacted.txt")).read()
assert redacted == "Use key [REDACTED:AWS_KEY:1] twice: [REDACTED:AWS_KEY:1]", redacted

events = open(os.path.expanduser("~/.local/share/promptsuite-shield/events.jsonl")).read()
assert fake_key not in events and "aws_access_key" in events, events

# PreToolUse defaults to ask (never allow) on dangerous command
tool_payload = json.dumps({
    "hook_event_name": "PreToolUse",
    "tool_name": "Bash",
    "tool_input": {"command": "rm -rf /"},
    "cwd": os.getcwd(),
})
t_out = subprocess.check_output([sys.executable, "-m", "promptsuite_shield", "hook", "claude"], input=tool_payload, text=True)
t_resp = json.loads(t_out)
assert t_resp["hookSpecificOutput"]["permissionDecision"] == "ask", t_resp
PY

# Copilot CLI hook file and preToolUse
f="$HOME/.copilot/hooks/promptsuite_shield.json"; grep -q '"promptsuite_shield"' "$f"
cop_out="$(printf '%s' '{"toolName":"view","toolArgs":{"path":"/home/u/.ssh/id_rsa"},"cwd":"'"$tmp"'"}' | python -m promptsuite_shield hook copilot preToolUse)"
grep -q '"permissionDecision": "ask"' <<<"$cop_out"

# Offline scan + SARIF + redact
leak="$tmp/leak.txt"
printf 'Use key AKIAIOSFODNN7EXAMPLE\n' > "$leak"
set +e
sarif_out="$(python -m promptsuite_shield scan "$leak" --sarif)"
rc=$?
set -e
test "$rc" -eq 1
grep -q '"version": "2.1.0"' <<<"$sarif_out"
python -m promptsuite_shield redact "$leak" | grep -q '\[REDACTED:AWS_KEY:1\]'

# Stats, tail, version, info
python -m promptsuite_shield stats --by rule | grep -q 'aws_access_key'
python -m promptsuite_shield tail -n 5 | grep -q 'BLOCK'
python -m promptsuite_shield --version | grep -q '^promptsuite-shield [0-9]'
python -m promptsuite_shield --info | grep -q 'Claude Code: installed'

# Uninstall preserves other hooks and removes ours; --purge deletes data
python3 - <<'PY'
import json, os
p = os.path.expanduser("~/.claude/settings.json")
s = json.load(open(p))
s["hooks"]["PreToolUse"].append({"hooks": [{"type": "command", "command": "echo mine"}]})
json.dump(s, open(p, "w"))
PY
python -m promptsuite_shield uninstall | grep -q -- '-m pip uninstall promptsuite-shield'
test ! -e "$HOME/.copilot/hooks/promptsuite_shield.json"
python3 - <<'PY'
import json, os
s = json.load(open(os.path.expanduser("~/.claude/settings.json")))
assert s["hooks"] == {"PreToolUse": [{"hooks": [{"type": "command", "command": "echo mine"}]}]}, s
PY
test -f "$XDG_DATA_HOME/promptsuite-shield/events.jsonl"
python -m promptsuite_shield uninstall --purge --yes >/dev/null
test ! -e "$XDG_DATA_HOME/promptsuite-shield/events.jsonl"
echo "e2e OK"
