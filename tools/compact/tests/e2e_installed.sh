#!/usr/bin/env bash
# End-to-end smoke: build the wheel, `pip install` into a venv it into a clean HOME, then run
# hooks, command compaction, failure raw recovery, prompt compaction, guard, and uninstall.
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
export HOME="$tmp/home" XDG_DATA_HOME="$tmp/home/.local/share"
unset PROMPTSUITE_COMPACT_HOME PROMPTSUITE_COMPACT PROMPTSUITE_COMPACT_GUARD
mkdir -p "$HOME"
uv build --wheel --out-dir "$tmp/dist" "$here" >/dev/null
# One venv, wheels only: no console-script launchers (.exe on Windows) may appear.
python3 -m venv "$tmp/venv"
PY="$tmp/venv/bin/python"
"$PY" -m pip install -q "$tmp"/dist/*.whl
if ls "$tmp/venv/bin" | grep -q '^promptsuite'; then echo "console scripts were installed" >&2; exit 1; fi
python() { "$PY" "$@"; }
python3() { "$PY" "$@"; }

python -m promptsuite_compact init --apply >/dev/null
python -m promptsuite_compact on
python -m promptsuite_compact doctor

# Claude Code PreToolUse rewrites allowlisted command without setting permissionDecision
python3 - <<'PY'
import json, os, subprocess, sys
s = json.load(open(os.path.expanduser("~/.claude/settings.json")))
h = s["hooks"]["PreToolUse"][0]["hooks"][0]
assert os.path.isabs(h["command"]) and h["args"][0] in ("-E", "-I") and h["args"][-3:] == ["promptsuite_compact", "hook", "claude"], h
payload = json.dumps({
    "hook_event_name": "PreToolUse",
    "tool_name": "Bash",
    "tool_input": {"command": "pytest -q"},
    "cwd": os.getcwd(),
})
out = subprocess.check_output([sys.executable, "-m", "promptsuite_compact", "hook", "claude"], input=payload, text=True)
resp = json.loads(out)
assert resp["hookSpecificOutput"]["updatedInput"]["command"] .endswith(" promptsuite_compact run -- pytest -q"), resp
assert "permissionDecision" not in resp["hookSpecificOutput"], resp
PY

# Copilot CLI hook file and preToolUse rewrite
f="$HOME/.copilot/hooks/promptsuite_compact.json"; grep -q '"promptsuite_compact"' "$f"
cop_out="$(printf '%s' '{"toolName":"bash","toolArgs":{"command":"git status"},"cwd":"'"$tmp"'"}' | python -m promptsuite_compact hook copilot preToolUse)"
grep -q 'promptsuite_compact run -- git status' <<<"$cop_out"

# Run a failing command and verify exact exit code + failure raw recovery
set +e
run_out="$(python -m promptsuite_compact run -- python3 -c 'import sys; [print("dup line") for _ in range(10)]; sys.exit(3)')"
rc=$?
set -e
test "$rc" -eq 3
grep -q 'promptsuite_compact raw' <<<"$run_out"
python -m promptsuite_compact raw --list | grep -q 'exit=3'
python -m promptsuite_compact raw | grep -q 'dup line'

# Text compaction and stats
txt="$(python -m promptsuite_compact text "Hi there, could you please inspect \`src/app.py\` in order to fix it?")"
grep -q 'src/app.py' <<<"$txt"
python -m promptsuite_compact stats --by surface | grep -q 'tool'
python -m promptsuite_compact tail -n 5 | grep -q 'text:balanced'

# Version and info
python -m promptsuite_compact --version | grep -q '^promptsuite-compact [0-9]'
python -m promptsuite_compact --info | grep -q 'Claude Code: installed'

# Uninstall preserves other hooks and removes ours; --purge deletes data
python3 - <<'PY'
import json, os
p = os.path.expanduser("~/.claude/settings.json")
s = json.load(open(p))
s["hooks"]["PreToolUse"].append({"hooks": [{"type": "command", "command": "echo mine"}]})
json.dump(s, open(p, "w"))
PY
python -m promptsuite_compact uninstall | grep -q -- '-m pip uninstall promptsuite-compact'
test ! -e "$HOME/.copilot/hooks/promptsuite_compact.json"
python3 - <<'PY'
import json, os
s = json.load(open(os.path.expanduser("~/.claude/settings.json")))
assert s["hooks"] == {"PreToolUse": [{"hooks": [{"type": "command", "command": "echo mine"}]}]}, s
PY
test -f "$XDG_DATA_HOME/promptsuite-compact/promptsuite-compact.db"
python -m promptsuite_compact uninstall --purge --yes >/dev/null
test ! -e "$XDG_DATA_HOME/promptsuite-compact/promptsuite-compact.db"
echo "e2e OK"
