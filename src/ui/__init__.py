"""Vektor OBD desktop application (Phase 3, PySide6 + pyqtgraph)."""

import os

# pyqtgraph must use the same binding as the app even if others are installed.
os.environ.setdefault("PYQTGRAPH_QT_LIB", "PySide6")
