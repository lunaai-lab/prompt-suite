#!/usr/bin/env python3
"""Copy the canonical files in tools/_shared/ into each package that vendors them.

    python tools/_shared/sync.py          rewrite the vendored copies
    python tools/_shared/sync.py --check  list copies that differ and exit 1 (used in CI)

Packages stay standalone and stdlib-only: every package ships its own copy, so no
package imports from another. Edit the canonical file here, never the copy.
"""

from __future__ import annotations

import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent

# canonical file -> package directories (relative to tools/) that vendor it unchanged
MANIFEST: dict[str, tuple[str, ...]] = {
    "boundedlog.py": (
        "shield/promptsuite_shield",
        "compact/promptsuite_compact",
        "estimate/promptsuite_estimate",
        "flightlog/promptsuite_flightlog",
    ),
    "clipboard.py": ("shield/promptsuite_shield", "compact/promptsuite_compact"),
    "envflag.py": (
        "telemetry/promptsuite_telemetry",
        "shield/promptsuite_shield",
        "compact/promptsuite_compact",
        "estimate/promptsuite_estimate",
        "flightlog/promptsuite_flightlog",
    ),
    "filelock.py": ("shield/promptsuite_shield", "flightlog/promptsuite_flightlog"),
    "launcher.py": (
        "suite/promptsuite",
        "library/promptsuite_library",
        "telemetry/promptsuite_telemetry",
        "shield/promptsuite_shield",
        "compact/promptsuite_compact",
        "estimate/promptsuite_estimate",
        "flightlog/promptsuite_flightlog",
    ),
    "safe_git.py": (
        "shield/promptsuite_shield",
        "estimate/promptsuite_estimate",
        "flightlog/promptsuite_flightlog",
    ),
    "safe_print.py": (
        "suite/promptsuite",
        "library/promptsuite_library",
        "telemetry/promptsuite_telemetry",
        "shield/promptsuite_shield",
        "compact/promptsuite_compact",
        "estimate/promptsuite_estimate",
        "flightlog/promptsuite_flightlog",
    ),
    "safe_run.py": (
        "suite/promptsuite",
        "library/promptsuite_library",
        "telemetry/promptsuite_telemetry",
        "shield/promptsuite_shield",
        "compact/promptsuite_compact",
        "estimate/promptsuite_estimate",
        "flightlog/promptsuite_flightlog",
    ),
    "secrets.py": (
        "telemetry/promptsuite_telemetry",
        "shield/promptsuite_shield",
        "compact/promptsuite_compact",
        "flightlog/promptsuite_flightlog",
    ),
}

HEADER = "# Vendored from tools/_shared/{name}. Edit that file, then run `python tools/_shared/sync.py`.\n"


def wanted(name: str) -> str:
    return HEADER.format(name=name) + (Path(__file__).resolve().parent / name).read_text(encoding="utf-8")


def drift() -> list[Path]:
    out: list[Path] = []
    for name, dests in MANIFEST.items():
        text = wanted(name)
        for dest in dests:
            target = TOOLS / dest / name
            if not target.is_file() or target.read_text(encoding="utf-8") != text:
                out.append(target)
    return out


def main(argv: list[str]) -> int:
    stale = drift()
    if "--check" in argv:
        if stale:
            print("Vendored copies differ from tools/_shared (run python tools/_shared/sync.py):", file=sys.stderr)
            for p in stale:
                print(f"  {p.relative_to(TOOLS.parent)}", file=sys.stderr)
            return 1
        print("Vendored copies match tools/_shared.")
        return 0
    for target in stale:
        with target.open("w", encoding="utf-8", newline="\n") as f:
            f.write(wanted(target.name))
        print(f"updated {target.relative_to(TOOLS.parent)}")
    if not stale:
        print("Nothing to update.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
