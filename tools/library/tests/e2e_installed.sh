#!/usr/bin/env bash
# End-to-end smoke: build the wheel (verifying builtins package-data), `pip install` into a venv
# into a clean HOME, then run list, render, new, fork, lint, export/import, sync/unsync, uninstall.
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
export HOME="$tmp/home" XDG_DATA_HOME="$tmp/home/.local/share"
unset PROMPTSUITE_LIBRARY_HOME CLAUDE_CONFIG_DIR COPILOT_HOME
mkdir -p "$HOME/proj"
uv build --wheel --out-dir "$tmp/dist" "$here" >/dev/null
# One venv, wheels only: no console-script launchers (.exe on Windows) may appear.
python3 -m venv "$tmp/venv"
PY="$tmp/venv/bin/python"
"$PY" -m pip install -q "$tmp"/dist/*.whl
if ls "$tmp/venv/bin" | grep -q '^promptsuite'; then echo "console scripts were installed" >&2; exit 1; fi
python() { "$PY" "$@"; }
python3() { "$PY" "$@"; }

# Built-in pack loads cleanly from the installed wheel and passes strict lint
list_out="$(python -m promptsuite_library list)"
grep -q 'code-review' <<<"$list_out"
grep -q 'security-audit' <<<"$list_out"
python -m promptsuite_library lint --strict

# Render with --var and piped stdin auto-binding
out="$(printf 'diff --git a/x.py b/x.py\n+print(1)\n' | python -m promptsuite_library render commit-msg --var scope=library)"
grep -q 'Preferred scope: library' <<<"$out"
grep -q '+print(1)' <<<"$out"

# Author, fork, export/import offline bundle
python -m promptsuite_library new my-check --tags review,ci >/dev/null
python -m promptsuite_library fork code-review --as team-review >/dev/null
python -m promptsuite_library export "$tmp/pack.tar.gz"
rm -rf "$XDG_DATA_HOME/promptsuite-library/templates"
imp_out="$(python -m promptsuite_library import "$tmp/pack.tar.gz")"
grep -q 'Imported 2 template(s)' <<<"$imp_out"

# Sync to Claude Code skills and Copilot prompts, protecting hand-authored files
mkdir -p "$HOME/.claude/skills/pl-my-check"
echo "my custom unmanaged skill" > "$HOME/.claude/skills/pl-my-check/SKILL.md"
sync_out="$(python -m promptsuite_library sync --apply 2>&1)"
grep -q 'skipped unmanaged' <<<"$sync_out"
grep -q 'my custom unmanaged skill' "$HOME/.claude/skills/pl-my-check/SKILL.md"
test -f "$HOME/.claude/skills/pl-code-review/SKILL.md"
test -f "$HOME/.copilot/prompts/pl-code-review.prompt.md"
grep -q 'managed-by: promptsuite-library' "$HOME/.claude/skills/pl-code-review/SKILL.md"
grep -q '${input:target:' "$HOME/.copilot/prompts/pl-code-review.prompt.md"

# Doctor, version, info
python -m promptsuite_library doctor
ver_out="$(python -m promptsuite_library --version)"
grep -q '^promptsuite-library [0-9]' <<<"$ver_out"
info_out="$(python -m promptsuite_library --info)"
grep -q 'built-in pack:' <<<"$info_out"

# Unsync and uninstall preserve unmanaged files and remove only managed ones
python -m promptsuite_library unsync >/dev/null
test ! -e "$HOME/.claude/skills/pl-code-review/SKILL.md"
test ! -e "$HOME/.copilot/prompts/pl-code-review.prompt.md"
test -f "$HOME/.claude/skills/pl-my-check/SKILL.md"

un_out="$(python -m promptsuite_library uninstall --purge --yes)"
grep -q -- '-m pip uninstall promptsuite-library' <<<"$un_out"
test ! -e "$XDG_DATA_HOME/promptsuite-library"
echo "e2e OK"
