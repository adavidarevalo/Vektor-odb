"""Lets you run `python -m src` (from the repo root) or `python -m vektor_obd` (installed)."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
