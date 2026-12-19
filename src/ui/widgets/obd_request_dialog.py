"""Diálogo de autorización: la IA pide leer el auto y el usuario decide qué comandos se ejecutan.

Cada lectura permitida aparece con una casilla (marcada), el comando, qué es y el motivo que dio la IA. Lo que
Vektor bloquea (borrar DTCs, actuadores, escrituras, VIN…) se muestra deshabilitado con el motivo: no se
puede autorizar. «No autorizar» no ejecuta nada.
"""

from __future__ import annotations

import html

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from ...ai.obd_requests import ValidatedRequest
from ..theme import COLORS


class OBDRequestDialog(QDialog):
    def __init__(self, requests: list[ValidatedRequest], provider: str, connected: bool,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("La IA pide leer el auto")
        self.setMinimumWidth(560)
        self._boxes: list[tuple[QCheckBox, ValidatedRequest]] = []
        root = QVBoxLayout(self)
        intro = QLabel(f"<b>{html.escape(provider)}</b> quiere leer estos datos del auto para resolver una duda. "
                       "Sólo son lecturas: no cambian nada en el auto. Marca las que autorizas.")
        intro.setWordWrap(True)
        root.addWidget(intro)

        for req in requests:
            row = QFrame()
            row.setFrameShape(QFrame.Shape.StyledPanel)
            box_layout = QVBoxLayout(row)
            box_layout.setContentsMargins(8, 6, 8, 6)
            target = f" @ {req.module}" if req.module else ""
            box = QCheckBox(f"{req.command}{target} — {req.label}")     # QCheckBox no interpreta HTML
            box.setChecked(req.allowed and connected)
            box.setEnabled(req.allowed and connected)
            font = box.font()
            font.setBold(True)
            box.setFont(font)
            box_layout.addWidget(box)
            reason = QLabel(f"Motivo: {req.request.reason}")
            reason.setTextFormat(Qt.TextFormat.PlainText)       # el texto lo escribe la IA: nunca como HTML
            reason.setWordWrap(True)
            box_layout.addWidget(reason)
            if not req.allowed:
                blocked = QLabel(f"⛔ Bloqueado por Vektor: {req.blocked_reason or ''}")
                blocked.setTextFormat(Qt.TextFormat.PlainText)
                blocked.setWordWrap(True)
                blocked.setStyleSheet(f"color:{COLORS.crit};")
                box_layout.addWidget(blocked)
            else:
                self._boxes.append((box, req))
            root.addWidget(row)

        if not connected:
            warn = QLabel("El adaptador no está conectado: conéctalo con el contacto en ON para poder ejecutar "
                          "estas lecturas.")
            warn.setWordWrap(True)
            warn.setStyleSheet(f"color:{COLORS.warn};")
            root.addWidget(warn)
        note = QLabel("Los resultados se enviarán a la IA como tu siguiente mensaje. El VIN nunca se envía.")
        note.setWordWrap(True)
        note.setStyleSheet(f"color:{COLORS.text_muted};")
        root.addWidget(note)

        buttons = QDialogButtonBox()
        self.run_button = buttons.addButton("Ejecutar las marcadas", QDialogButtonBox.ButtonRole.AcceptRole)
        self.run_button.setEnabled(bool(self._boxes) and connected)
        buttons.addButton("No autorizar", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons, alignment=Qt.AlignmentFlag.AlignRight)
        for box, _ in self._boxes:
            box.toggled.connect(lambda _on: self.run_button.setEnabled(any(b.isChecked() for b, _ in self._boxes)))

    def authorized(self) -> list[ValidatedRequest]:
        return [req for box, req in self._boxes if box.isChecked()]

    def declined(self) -> list[ValidatedRequest]:
        return [req for box, req in self._boxes if not box.isChecked()]
