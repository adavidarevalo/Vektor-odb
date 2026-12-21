"""Authorization dialog: the AI asks to read the car and the user decides which commands are executed.

Each allowed reading appears with a checkbox (ticked), the command, what it is and the reason the AI gave. What
Vektor blocks (clearing DTCs, actuators, writes, VIN…) is shown disabled with the reason: it cannot
be authorized. "No autorizar" executes nothing.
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
            box = QCheckBox(f"{req.command}{target} — {req.label}")     # QCheckBox does not interpret HTML
            box.setChecked(req.allowed and connected)
            box.setEnabled(req.allowed and connected)
            font = box.font()
            font.setBold(True)
            box.setFont(font)
            box_layout.addWidget(box)
            reason = QLabel(f"Motivo: {req.request.reason}")
            reason.setTextFormat(Qt.TextFormat.PlainText)       # the text is written by the AI: never as HTML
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
