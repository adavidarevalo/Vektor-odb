"""Permite ejecutar `python -m src` (desde la raíz del repo) o `python -m vektor_obd` (instalado)."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
