"""Piezas visuales pequeñas reutilizadas por vistas y widgets."""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QPainter, QPaintEvent
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

from ...i18n import tr
from ..theme import COLORS, STATE_FG, State, badge_css, mono_font


class ElidedLabel(QLabel):
    """Etiqueta de una línea que se recorta con «…» en vez de ensanchar la ventana.

    Un QLabel normal exige como ancho mínimo el de todo su texto: con el nombre largo del
    adaptador real o del vehículo, la cabecera obligaba a la ventana a crecer fuera de la pantalla.
    El texto completo queda en el tooltip.
    """

    def __init__(self, text: str = "", min_width: int = 60, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._full = ""
        self._min_width = min_width
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setText(text)

    def setText(self, text: str) -> None:
        text = tr(text)              # sobrescribe QLabel.setText: traduce aquí
        self._full = text
        self.setToolTip(text)
        super().setText(text)
        self.update()

    def full_text(self) -> str:
        return self._full

    def minimumSizeHint(self) -> QSize:
        return QSize(self._min_width, super().minimumSizeHint().height())

    def sizeHint(self) -> QSize:
        return QSize(self.fontMetrics().horizontalAdvance(self._full) + 4, super().sizeHint().height())

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setFont(self.font())
        painter.setPen(self.palette().color(self.foregroundRole()))
        rect = self.contentsRect()
        elided = self.fontMetrics().elidedText(self._full, Qt.TextElideMode.ElideRight, rect.width())
        painter.drawText(rect, int(self.alignment() | Qt.AlignmentFlag.AlignVCenter), elided)
        painter.end()


class Badge(QLabel):
    def __init__(self, text: str = "", state: State = "neutral", solid: bool = False,
                 parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.set_state(state, text, solid)

    def set_state(self, state: State, text: str | None = None, solid: bool = False) -> None:
        if text is not None:
            self.setText(text)
        self.setStyleSheet(badge_css(state, solid) + "font-size:8.5pt;")


class StatusDot(QLabel):
    def __init__(self, state: State = "na", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(10, 10)
        self.set_state(state)

    def set_state(self, state: State) -> None:
        self.setStyleSheet(f"background:{STATE_FG[state]}; border-radius:5px;")


class Card(QFrame):
    """Contenedor con fondo de superficie, borde sutil y título opcional en versalitas."""

    def __init__(self, title: str | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(12, 10, 12, 12)
        self.body.setSpacing(8)
        if title:
            header = QHBoxLayout()
            label = QLabel(title.upper())
            label.setObjectName("SectionTitle")
            header.addWidget(label)
            header.addStretch(1)
            self.header = header
            self.body.addLayout(header)


class KpiCard(Card):
    """Indicador: título, valor grande monoespaciado, unidad, detalle y color semántico."""

    def __init__(self, title: str, unit: str = "", value_pt: float = 22.0, parent: QWidget | None = None) -> None:
        super().__init__(title, parent)
        self.badge = Badge("", "neutral")
        self.badge.hide()
        self.header.addWidget(self.badge)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.value = QLabel("—")
        self.value.setFont(mono_font(value_pt, bold=True))
        self.unit = QLabel(unit)
        self.unit.setObjectName("Muted")
        row.addWidget(self.value, 0, Qt.AlignmentFlag.AlignBottom)
        row.addWidget(self.unit, 0, Qt.AlignmentFlag.AlignBottom)
        row.addStretch(1)
        self.body.addLayout(row)
        self.detail = QLabel("")
        self.detail.setObjectName("Dim")
        self.detail.setWordWrap(True)
        self.body.addWidget(self.detail)
        self.body.addStretch(1)
        self.setMinimumWidth(150)

    def set_value(self, text: str, state: State = "neutral", detail: str = "", badge: str | None = None) -> None:
        color = COLORS.text if state == "neutral" else STATE_FG[state]
        self.value.setText(text)
        self.value.setStyleSheet(f"color:{color};")
        self.detail.setText(detail)
        if badge:
            self.badge.set_state(state if state != "neutral" else "info", badge)
            self.badge.show()
        else:
            self.badge.hide()

    def set_na(self, reason: str) -> None:
        self.set_value("N/A", "na", reason, "N/A")


def hline() -> QFrame:
    line = QFrame()
    line.setFrameShape(QFrame.Shape.HLine)
    line.setStyleSheet(f"color:{COLORS.border}; background:{COLORS.border}; max-height:1px;")
    return line


def muted(text: str, dim: bool = False) -> QLabel:
    label = QLabel(text)
    label.setObjectName("Dim" if dim else "Muted")
    label.setWordWrap(True)
    return label
