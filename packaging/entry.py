"""Entry point of the packaged executable (PyInstaller).

Without arguments it opens the graphical interface (double click / application menu); with arguments it behaves
exactly like the `vektor` command (e.g. `vektor-obd ui --mock sedan-i4-map`, `vektor-obd scan`).
"""

from __future__ import annotations

import multiprocessing
import os
import sys

# Opened with a double click (Windows/macOS) there is no console: stdout/stderr are None and any print would fail.
for _name in ("stdout", "stderr"):
    if getattr(sys, _name) is None:
        setattr(sys, _name, open(os.devnull, "w", encoding="utf-8"))  # noqa: SIM115

from vektor_obd.cli import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    args = [a for a in sys.argv[1:] if not a.startswith("-psn_")]   # old macOS adds -psn_… on launch
    sys.exit(main(args or ["ui"]))
