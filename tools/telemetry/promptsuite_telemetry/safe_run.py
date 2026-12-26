# Vendored from tools/_shared/safe_run.py. Edit that file, then run `python tools/_shared/sync.py`.
"""Run a PromptSuite module without the current folder on the module path (Python 3.10 only).

`python -E <this file> <module> <args...>` does what `python -E -P -m <module> <args...>` does on
Python 3.11+, where `-P` exists. See launcher.py. Running this file puts its own folder first on
`sys.path`; that entry is dropped before anything is imported, so nothing in this package can
shadow the standard library.
"""

import sys

if __name__ == "__main__":
    del sys.path[0]
    import runpy

    runpy.run_module(sys.argv.pop(1), run_name="__main__", alter_sys=True)
