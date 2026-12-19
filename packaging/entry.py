"""Punto de entrada del ejecutable empaquetado (PyInstaller).

Sin argumentos abre la interfaz gráfica (doble clic / menú de aplicaciones); con argumentos se comporta
exactamente como el comando `vektor` (p. ej. `vektor-obd ui --mock sedan-i4-map`, `vektor-obd scan`).
"""

from __future__ import annotations

import multiprocessing
import os
import sys

# Abierta con doble clic (Windows/macOS) no hay consola: stdout/stderr son None y cualquier print fallaría.
for _name in ("stdout", "stderr"):
    if getattr(sys, _name) is None:
        setattr(sys, _name, open(os.devnull, "w", encoding="utf-8"))  # noqa: SIM115

from vektor_obd.cli import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    args = [a for a in sys.argv[1:] if not a.startswith("-psn_")]   # macOS antiguo agrega -psn_… al abrir
    sys.exit(main(args or ["ui"]))
