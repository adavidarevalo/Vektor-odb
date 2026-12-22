#!/usr/bin/env python3
"""Writes app/src/main/assets/dtc_titles.tsv (code, English title) from the OBDex database (CC0).

    python3 android/tools/make_dtc_asset.py [path/to/all.min.json]

By default it reads data/obdex/all.min.json, which the desktop build downloads. The output is not versioned,
like data/: without it the app still works and shows descriptions only for its small built-in table.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "data" / "obdex" / "all.min.json"
TARGET = ROOT / "android" / "app" / "src" / "main" / "assets" / "dtc_titles.tsv"


def main() -> None:
    data = json.loads(SOURCE.read_text(encoding="utf-8"))
    rows = []
    for item in data["generic"]:
        title = (item.get("title") or {}).get("en", "").replace("\t", " ").replace("\n", " ").strip()
        if item.get("code") and title:
            rows.append(f"{item['code']}\t{title}")
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    TARGET.write_text("\n".join(sorted(rows)) + "\n", encoding="utf-8")
    print(f"{TARGET.relative_to(ROOT)}: {len(rows)} codes, {TARGET.stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()
