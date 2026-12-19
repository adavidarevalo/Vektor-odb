"""Aplicación de escritorio de Vektor OBD (Fase 3, PySide6 + pyqtgraph)."""

import os

# pyqtgraph debe usar el mismo binding que la app aunque haya otros instalados.
os.environ.setdefault("PYQTGRAPH_QT_LIB", "PySide6")
