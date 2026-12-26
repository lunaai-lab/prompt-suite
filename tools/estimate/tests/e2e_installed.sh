#!/usr/bin/env bash
# End-to-end smoke: build the wheel, `pip install` into a venv it into a clean HOME, then run
# init/on, the Claude Code and Copilot CLI hooks (advisory, never blocking), calibration
# from a transcript, calculate/context CI gates, and uninstall.
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
export HOME="$tmp/home" XDG_DATA_HOME="$tmp/home/.local/share"
unset PROMPTSUITE_ESTIMATE_HOME PROMPTSUITE_ESTIMATE COPILOT_OTEL_FILE_EXPORTER_PATH CLAUDE_CONFIG_DIR COPILOT_HOME
mkdir -p "$HOME" "$tmp/repo/.git"
uv build --wheel --out-dir "$tmp/dist" "$here" >/dev/null
# One venv, wheels only: no console-script launchers (.exe on Windows) may appear.
python3 -m venv "$tmp/venv"
PY="$tmp/venv/bin/python"
"$PY" -m pip install -q "$tmp"/dist/*.whl
if ls "$tmp/venv/bin" | grep -q '^promptsuite'; then echo "console scripts were installed" >&2; exit 1; fi
python() { "$PY" "$@"; }
python3() { "$PY" "$@"; }

python -m promptsuite_estimate init --apply >/dev/null
python -m promptsuite_estimate status | grep -q ': off'
python -m promptsuite_estimate on
python -m promptsuite_estimate config advisory always
python -m promptsuite_estimate doctor

printf 'project rules for the repo\n' > "$tmp/repo/CLAUDE.md"
transcript="$tmp/transcript.jsonl"
cat > "$transcript" <<'JSON'
{"type":"assistant","message":{"id":"m0","usage":{"input_tokens":10,"cache_read_input_tokens":5000,"output_tokens":5}}}
JSON

python3 - "$tmp" <<'PY'
import json, os, subprocess, sys, sys
tmp = sys.argv[1]
s = json.load(open(os.path.expanduser("~/.claude/settings.json")))
for ev in ("UserPromptSubmit", "Stop", "StopFailure"):
    assert any("promptsuite_estimate" in h.get("args", [])[2:4] for g in s["hooks"][ev] for h in g["hooks"]), ev
assert "statusLine" not in s

secret = "SUPERSECRETPROMPTBODY"
payload = {
    "hook_event_name": "UserPromptSubmit",
    "prompt": f"implement {secret} in the parser",
    "cwd": f"{tmp}/repo",
    "session_id": "e2e-1",
    "transcript_path": f"{tmp}/transcript.jsonl",
}
out = subprocess.check_output([sys.executable, "-m", "promptsuite_estimate", "hook", "claude"], input=json.dumps(payload), text=True)
resp = json.loads(out)
assert set(resp) == {"systemMessage"}, resp  # advisory only: never blocks, never adds context

with open(f"{tmp}/transcript.jsonl", "w") as f:
    f.write(json.dumps({"type": "user", "message": {"content": "go"}}) + "\n")
    f.write(json.dumps({"type": "assistant", "message": {"id": "a", "usage": {"input_tokens": 30, "cache_read_input_tokens": 5000, "output_tokens": 600}}}) + "\n")
stop = {"hook_event_name": "Stop", "cwd": f"{tmp}/repo", "session_id": "e2e-1", "transcript_path": f"{tmp}/transcript.jsonl"}
assert subprocess.check_output([sys.executable, "-m", "promptsuite_estimate", "hook", "claude"], input=json.dumps(stop), text=True) == ""

db = open(os.path.expanduser("~/.local/share/promptsuite-estimate/promptsuite-estimate.db"), "rb").read()
assert secret.encode() not in db and b"e2e-1" not in db
if os.name == "posix":
    mode = os.stat(os.path.expanduser("~/.local/share/promptsuite-estimate/promptsuite-estimate.db")).st_mode & 0o777
    assert mode == 0o600, oct(mode)
PY

python -m promptsuite_estimate stats | grep -q 'done=1'
python -m promptsuite_estimate tail -n 1 | grep -q '\[done\]'
python -m promptsuite_estimate accuracy | grep -q 'n=1'

# Copilot hook file and hook (never prints, never denies)
f="$HOME/.copilot/hooks/promptsuite_estimate.json"; grep -q '"promptsuite_estimate"' "$f"
test -z "$(printf '%s' '{"prompt":"explain this","cwd":"'"$tmp"'/repo","sessionId":"c1"}' | python -m promptsuite_estimate hook copilot userPromptSubmitted)"

# CI gates: calculate and context exit 1 on breach
python -m promptsuite_estimate calculate "explain the parser" --cwd "$tmp/repo" --json | grep -q '"turn"'
set +e
python -m promptsuite_estimate calculate "add a feature" --cwd "$tmp/repo" --max-tokens 1 >/dev/null 2>&1
rc=$?
set -e
test "$rc" -eq 1
python -m promptsuite_estimate context --cwd "$tmp/repo" --host claude | grep -q 'CLAUDE.md'

# PROMPTSUITE_ESTIMATE=0 bypasses the hook completely
test -z "$(printf '%s' '{"hook_event_name":"UserPromptSubmit","prompt":"x y z","cwd":"'"$tmp"'/repo"}' | PROMPTSUITE_ESTIMATE=0 python -m promptsuite_estimate hook claude)"

python -m promptsuite_estimate --version | grep -q '^promptsuite-estimate [0-9]'
python -m promptsuite_estimate --info | grep -q 'Claude Code: installed'

# Uninstall preserves other hooks and removes ours; --purge deletes data
python3 - <<'PY'
import json, os
p = os.path.expanduser("~/.claude/settings.json")
s = json.load(open(p))
s["hooks"]["Stop"].append({"hooks": [{"type": "command", "command": "echo mine"}]})
json.dump(s, open(p, "w"))
PY
python -m promptsuite_estimate uninstall | grep -q -- '-m pip uninstall promptsuite-estimate'
test ! -e "$f"
python3 - <<'PY'
import json, os
s = json.load(open(os.path.expanduser("~/.claude/settings.json")))
assert s["hooks"] == {"Stop": [{"hooks": [{"type": "command", "command": "echo mine"}]}]}, s
PY
test -f "$XDG_DATA_HOME/promptsuite-estimate/promptsuite-estimate.db"
python -m promptsuite_estimate uninstall --purge --yes >/dev/null
test ! -e "$XDG_DATA_HOME/promptsuite-estimate"
echo "e2e OK"
