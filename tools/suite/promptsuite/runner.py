"""`python -m promptsuite run <tool> <args>`: run a tool as `<python> -m promptsuite_<tool>` (no console scripts)."""

from __future__ import annotations

import subprocess
import sys

from . import registry
from .launcher import localize, module_argv, py_cmd

# `/promptsuite install ...` is not offered: the slash command runs unattended in a chat.
_BLOCKED_SUITE_COMMANDS = {"install", "upgrade", "uninstall", "control"}


# Read-only commands run in the agent. Everything else (on, off, config changes, prune, ...) changes
# guardrail state under ~/.local/share/promptsuite-*, which Claude Code's sandbox blocks and auto mode refuses
# as self-modification, so the slash command prints the command for the user to run with `!` instead.
_READ_ONLY_FIRST = {
    "status", "doctor", "stats", "tail", "show", "list", "search", "render", "lint", "verify", "timeline",
    "waste", "alerts", "summary", "tools", "routing", "pr-summary", "calculate", "context", "accuracy",
    "scan", "flights", "files", "verify-bundle", "verify-disclosure", "report", "help",
}
_NESTED = {"config", "repo", "rules", "allow", "preset", "ste", "guard", "builtins", "anchor", "budget", "calibration"}
_READ_ONLY_SECOND = {"show", "list", "status"}
_COMMAND_MUTATING_FLAGS: dict[str, set[str]] = {
    "render": {"--var-file", "--clip"},
    "summary": {"--auto", "-o", "--output"},
    "report": {"-o", "--output"},
    "ste": {"--model", "--effort", "--timeout"},
    "guard": {"--max-tokens", "--copy", "--no-copy", "--preset"},
}


def _flag_names(flags: list[str]) -> set[str]:
    names: set[str] = set()
    for flag in flags:
        head = flag.split("=", 1)[0]
        names.add(head)
        if len(head) > 2 and head[0] == "-" and head[1] != "-":
            names.add(head[:2])
    return names


def is_read_only(args: list[str]) -> bool:
    if "--" in args:
        return False
    words = [a for a in args if not a.startswith("-")]
    flags = [a for a in args if a.startswith("-")]
    if not words:
        return all(f in ("-V", "--version", "-h", "--help") for f in flags) and bool(flags)
    if _flag_names(flags) & _COMMAND_MUTATING_FLAGS.get(words[0], set()):
        return False
    if words[0] in _READ_ONLY_FIRST:
        return True
    return words[0] in _NESTED and len(words) > 1 and words[1] in _READ_ONLY_SECOND


def terminal_command(module: str, args: list[str]) -> str:
    return py_cmd(module, *args)


def usage() -> str:
    lines = ["Usage: /promptsuite <tool> <command...>   (CLI: python -m promptsuite run <tool> <command...>)", ""]
    for tool in registry.PYTHON_TOOLS:
        lines.append(f"  {tool:<10} python -m promptsuite_{tool} ...   {registry.TOOL_META[tool]['description']}")
    lines.append("  suite      python -m promptsuite ...      status, doctor, on, off, init")
    lines.append("")
    lines.append("Examples: shield on | compact status | estimate doctor")
    return "\n".join(lines)


def run_tool(tool: str | None, args: list[str]) -> int:
    if args and args[0] == "--":
        args = args[1:]
    if not tool or tool == "list":
        print(usage())
        return 0
    if tool == "router":
        print("router was removed from PromptSuite (current Claude Code and Copilot CLI cover it natively). "
              "Remove the plugin: `/plugin uninstall prompt-router@prompt-suite` or "
              "`copilot plugin uninstall prompt-router`.", file=sys.stderr)
        return 2
    if tool == "suite":
        first_word = next((a for a in args if not a.startswith("-")), None)
        if first_word in _BLOCKED_SUITE_COMMANDS:
            print(localize(f"promptsuite run: `{first_word}` is not available here; run `python -m promptsuite {first_word}` "
                  "in a terminal."), file=sys.stderr)
            return 2
        module = "promptsuite"
    elif tool in registry.PYTHON_TOOLS:
        if not registry.tool_installed(tool):
            print(f"promptsuite run: {tool} is not installed; run `python scripts/install.py` "
                  + localize(f"or `python -m promptsuite install --only {tool}`."), file=sys.stderr)
            return 1
        module = registry.TOOL_META[tool]["wheel"]
    else:
        print(f"promptsuite run: unknown tool {tool!r}\n\n{usage()}", file=sys.stderr)
        return 2
    if not is_read_only(args):
        print("promptsuite run: this command changes PromptSuite settings, so it is not run from the agent "
              "(Claude Code's sandbox blocks the write and auto mode treats it as changing its own guardrails).\n"
              "Run it yourself: in Claude Code type `!` followed by the command, or paste it in a terminal.\n\n"
              f"    {terminal_command(module, args)}", file=sys.stderr)
        return 3
    try:
        return subprocess.run(module_argv(module, *args), check=False).returncode
    except OSError as exc:
        print(f"promptsuite run: {exc}", file=sys.stderr)
        return 127
