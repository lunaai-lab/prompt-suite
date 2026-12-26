"""Terminal UI for Mission Control (`python -m promptsuite control --tui`).

Stdlib only. Uses `curses` when it is importable and stdout is a TTY (Linux, macOS); otherwise it
falls back to a line-based screen that works anywhere (for example Windows without
`windows-curses`). Both front ends drive the same `Tui` state machine and the same `JobRunner`
as the web UI. The TUI is always writable: it runs in your own terminal.

Keys: 1-4 / Tab switch screens, j/k or arrows move, Enter run or change, p preview (dry run),
c cancel job, r refresh, ? help, q quit.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from typing import Any

from ..safe_print import one_line
from . import activity, data, jobs

SCREENS = ("Status", "Activity", "Actions", "Config", "Job")
HELP = (
    "1-5 or Tab: switch screen   j/k or Up/Down: move   Enter: run / change   "
    "p: preview (dry run)   c: cancel job   r: refresh   ?: help   q: quit"
)

# label, action, params, previewable
ACTIONS: tuple[tuple[str, str, dict[str, Any]], ...] = (
    ("install (auto source)", "install", {}),
    ("upgrade (auto source)", "upgrade", {}),
    ("upgrade from latest GitHub release", "upgrade", {"source": "github"}),
    ("init: write hooks", "init", {"apply": True}),
    ("on: enable recording + compaction", "on", {}),
    ("off: disable recording + compaction", "off", {}),
    ("uninstall (keeps local data)", "uninstall", {"confirm": True}),
    ("uninstall + purge local data", "uninstall", {"purge": True}),
)

Loader = Callable[[int], dict[str, Any]]


def _default_loader(days: int) -> dict[str, Any]:
    return data.collect_dashboard_payload(days=days)


class Tui:
    """Pure state machine: `handle_key` mutates state, `render` returns text lines."""

    def __init__(
        self,
        runner: jobs.JobRunner | None = None,
        *,
        days: int = 7,
        loader: Loader = _default_loader,
        feed: Callable[[], dict[str, Any]] = activity.collect_activity,
    ) -> None:
        self.runner = runner or jobs.JobRunner()
        self.days = days
        self._loader = loader
        self._feed = feed
        self.screen = 0
        self.cursor = 0
        self.message = ""
        self.payload: dict[str, Any] | None = None
        self.activity: dict[str, Any] = {"in_flight": [], "feed": []}
        self.prompt: tuple[str, str, Callable[[str], None]] | None = None  # label, buffer, on_submit
        self.show_help = False
        self.config_keys = list(jobs.CONFIG_FIELDS) + list(jobs.CONFIG_FLAGS)
        self.config_choice: dict[str, int] = {}

    # -- data --------------------------------------------------------------
    def refresh(self) -> None:
        try:
            self.payload = self._loader(self.days)
        except (OSError, ValueError) as exc:
            self.message = f"refresh failed: {exc}"
        self.activity = self._feed()

    # -- input -------------------------------------------------------------
    def handle_key(self, key: str) -> bool:
        """Process one key. Returns False when the user quits."""
        if self.prompt is not None:
            return self._prompt_key(key)
        self.show_help = False
        if key == "q":
            return False
        if key == "?":
            self.show_help = True
        elif key in ("1", "2", "3", "4", "5"):
            self._goto(int(key) - 1)
        elif key == "TAB":
            self._goto((self.screen + 1) % len(SCREENS))
        elif key in ("j", "DOWN"):
            self.cursor = min(self.cursor + 1, max(self._rows() - 1, 0))
        elif key in ("k", "UP"):
            self.cursor = max(self.cursor - 1, 0)
        elif key == "r":
            self.refresh()
            self.message = "refreshed"
        elif key == "c":
            self.message = "cancelling job" if self.runner.cancel() else "no job is running"
        elif key == "p":
            self._preview()
        elif key == "ENTER":
            self._enter()
        return True

    def _goto(self, index: int) -> None:
        self.screen = index
        self.cursor = 0

    def _rows(self) -> int:
        if SCREENS[self.screen] == "Actions":
            return len(ACTIONS)
        if SCREENS[self.screen] == "Config":
            return len(self.config_keys)
        return 1

    def _prompt_key(self, key: str) -> bool:
        assert self.prompt is not None
        label, buf, submit = self.prompt
        if key == "ESC":
            self.prompt = None
            self.message = "cancelled"
        elif key == "ENTER":
            self.prompt = None
            submit(buf)
        elif key == "BACKSPACE":
            self.prompt = (label, buf[:-1], submit)
        elif len(key) == 1:
            self.prompt = (label, buf + key, submit)
        return True

    def _start(self, action: str, params: dict[str, Any]) -> None:
        try:
            job = self.runner.start(action, params)
        except (jobs.ActionError, jobs.JobBusyError) as exc:
            self.message = str(exc)
            return
        self.message = f"started: {job['command']}"
        self._goto(SCREENS.index("Job"))

    def _preview(self) -> None:
        if SCREENS[self.screen] != "Actions":
            self.message = "preview applies to the Actions screen"
            return
        _label, action, params = ACTIONS[self.cursor]
        if action not in jobs.PREVIEWABLE:
            self.message = "this action has no dry-run preview"
            return
        self._start(action, {**params, "dry_run": True, "apply": False})

    def _enter(self) -> None:
        screen = SCREENS[self.screen]
        if screen == "Actions":
            _label, action, params = ACTIONS[self.cursor]
            if action == "uninstall":
                if params.get("purge"):
                    self._ask("Type DELETE to purge local data", lambda t: self._start(action, {**params, "confirm": t}))
                else:
                    self._ask("Uninstall? type y to confirm", lambda t: self._confirm_uninstall(t, params))
            else:
                self._start(action, params)
        elif screen == "Config":
            self._config_enter()
        else:
            self.message = "nothing to run here"

    def _confirm_uninstall(self, answer: str, params: dict[str, Any]) -> None:
        if answer.strip().lower() == "y":
            self._start("uninstall", params)
        else:
            self.message = "uninstall cancelled"

    def _ask(self, label: str, submit: Callable[[str], None]) -> None:
        self.prompt = (label, "", submit)

    def _config_enter(self) -> None:
        key = self.config_keys[self.cursor]
        if key in jobs.CONFIG_FLAGS:
            self._start("config", {"key": key})
            return
        options = jobs.describe_fields()[key]["options"]
        if options:
            idx = self.config_choice.get(key, -1) + 1
            self.config_choice[key] = idx % len(options)
            self._start("config", {"key": key, "value": options[idx % len(options)]})
        else:
            self._ask(f"{key} =", lambda t: self._start("config", {"key": key, "value": t}))

    # -- output ------------------------------------------------------------
    def render(self, width: int = 100, height: int = 30) -> list[str]:
        tabs = "  ".join(f"[{n}]" if i == self.screen else f" {n} " for i, n in enumerate(SCREENS))
        lines = [f"PromptSuite Mission Control  {tabs}", "-" * min(width, 100)]
        body = getattr(self, f"_screen_{SCREENS[self.screen].lower()}")(width)
        lines += body
        footer = [""]
        if self.show_help:
            footer.append(HELP)
        if self.prompt is not None:
            footer.append(f"{self.prompt[0]}: {self.prompt[1]}_")
        elif self.message:
            footer.append(self.message)
        keep = max(height - len(footer), 3)
        out = lines[:keep] + footer
        return [one_line(line)[: max(width - 1, 1)] for line in out][:height]

    def _screen_status(self, width: int) -> list[str]:
        if self.payload is None:
            return ["(press r to load)"]
        out = [f"{'Tool':<11} {'Installed':<10} {'Version':<10} State", ""]
        for name, info in self.payload["tools"].items():
            enabled = info.get("enabled")
            state = "-" if enabled is None else ("on" if enabled else "off")
            out.append(
                f"{name:<11} {'yes' if info.get('installed') else 'no':<10} {str(info.get('version') or '-'):<10} {state}"
            )
        win = self.payload["windows"][str(self.payload["default_days"])]
        k = win["kpis"]
        out += [
            "",
            f"Last {win['days']}d: used={k['tokens_used']} saved={k['tokens_saved']} prompts={k['prompts']} "
            f"shield={k['shield_events']} estimates={k['estimates']} flightlog={k.get('flightlog_events', 0)}",
        ]
        return out

    def _screen_activity(self, width: int) -> list[str]:
        out = ["In flight:"]
        flight = self.activity["in_flight"]
        out += [f"  {e['tool']:<10} {e['id']:<9} {e['client']:<10} {e['since']}" for e in flight] or ["  (none)"]
        out += ["", "Recent:"]
        out += [
            f"  {e['ts']} {e['tool']:<10} {e['kind']:<10} {e['detail']}" for e in self.activity["feed"]
        ] or ["  (none)"]
        return out

    def _list_screen(self, rows: list[str]) -> list[str]:
        return [("> " if i == self.cursor else "  ") + row for i, row in enumerate(rows)]

    def _screen_actions(self, width: int) -> list[str]:
        rows = [label for label, _a, _p in ACTIONS]
        return ["Enter runs, p previews (install/upgrade/init).", ""] + self._list_screen(rows)

    def _screen_config(self, width: int) -> list[str]:
        fields = jobs.describe_fields()
        rows = []
        for key in self.config_keys:
            opts = fields[key]["options"]
            hint = "/".join(opts) if opts else ("run" if fields[key].get("button") else "type value")
            rows.append(f"{key:<26} {hint}")
        return ["Enter applies via the tool's own CLI (enums cycle).", ""] + self._list_screen(rows)

    def _screen_job(self, width: int) -> list[str]:
        snap = self.runner.snapshot(tail=200)
        job = snap["job"]
        head = "No job has run yet." if not job else (
            f"{job['action']}: {job['state']}"
            + ("" if job["returncode"] is None else f" (exit {job['returncode']})")
            + f"  {job['command']}"
        )
        return [head, ""] + snap["log"][-60:]


def curses_loop(stdscr: Any, curses_mod: Any, tui: Tui) -> int:
    """Drive `tui` from a curses screen (injected so tests can fake it)."""
    stdscr.timeout(500)
    tui.refresh()
    ticks = 0
    while True:
        height, width = stdscr.getmaxyx()
        stdscr.erase()
        for row, line in enumerate(tui.render(width, height)):
            stdscr.addstr(row, 0, line)
        stdscr.refresh()
        code = stdscr.getch()
        if code == -1:
            ticks += 1
            if ticks % 10 == 0:
                tui.refresh()
            continue
        key = _curses_key(code, curses_mod)
        if not tui.handle_key(key):
            return 0


def _curses_key(code: int, curses_mod: Any) -> str:
    named = {
        curses_mod.KEY_UP: "UP",
        curses_mod.KEY_DOWN: "DOWN",
        curses_mod.KEY_BACKSPACE: "BACKSPACE",
        127: "BACKSPACE",
        8: "BACKSPACE",
        9: "TAB",
        10: "ENTER",
        13: "ENTER",
        27: "ESC",
    }
    if code in named:
        return named[code]
    return chr(code) if 32 <= code < 127 else ""


def plain_loop(tui: Tui, read: Callable[[str], str] = input, write: Callable[[str], None] = print) -> int:
    """Line-based fallback: type a key (or `up`, `down`, `tab`, `esc`) and press Enter."""
    names = {"up": "UP", "down": "DOWN", "tab": "TAB", "esc": "ESC", "": "ENTER"}
    tui.refresh()
    while True:
        write("\n".join(tui.render(100, 40)))
        try:
            raw = read("key> ")
        except EOFError:
            return 0
        if tui.prompt is not None and raw not in ("esc",):
            for ch in raw:
                tui.handle_key(ch)
            key = "ENTER"
        else:
            key = names.get(raw.strip().lower(), raw.strip()[:1] if raw.strip() else "ENTER")
        if not tui.handle_key(key):
            return 0


def run_tui(*, days: int = 7) -> int:
    """Entry point used by the CLI."""
    tui = Tui(days=days)
    if sys.stdin.isatty() and sys.stdout.isatty():
        try:
            import curses
        except ImportError:  # Windows without windows-curses
            return plain_loop(tui)
        return int(curses.wrapper(lambda scr: curses_loop(scr, curses, tui)))  # pragma: no cover
    return plain_loop(tui)
