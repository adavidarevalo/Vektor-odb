"""Automonitoreo (Mode 06): resultados de las pruebas internas de la ECU y fallos incipientes.

Cada fila es una prueba con su valor, los límites de la propia ECU y el margen que le queda. «Cerca del
límite» marca lo que todavía no enciende la MIL pero va camino a hacerlo; «Anterior» compara con la
última lectura guardada para ver la tendencia.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QHBoxLayout,
    QHeaderView,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ...models.monitoring import MonitorReport, MonitorTestResult, TestStatus, fmt
from ...obd.mode06 import mid_group
from ...storage.database import Database
from ..state_bridge import TaskRunner
from ..theme import COLORS, State, mono_font
from ..widgets.common import Badge, Card, muted

STATUS_TEXT: dict[TestStatus, tuple[str, State]] = {
    "fail": ("✗ Falla", "crit"),
    "near": ("▲ Cerca del límite", "warn"),
    "pass": ("✓ Pasa", "ok"),
    "incomplete": ("… Sin completar", "na"),
}
_STATUS_BY_NAME: dict[str, tuple[str, State]] = {str(k): v for k, v in STATUS_TEXT.items()}
STATE_COLOR: dict[State, str] = {"crit": COLORS.crit, "warn": COLORS.warn, "ok": COLORS.ok, "na": COLORS.text_muted}
COLUMNS = ("Estado", "Monitor", "Prueba", "Valor", "Mínimo", "Máximo", "Unidad", "Margen", "Anterior", "Sistema",
           "ECU")
HISTORY_COLUMNS = ("Fecha", "Valor", "Mínimo", "Máximo", "Estado")


def _cell(text: str, mono: bool = False, right: bool = False, color: str | None = None) -> QTableWidgetItem:
    item = QTableWidgetItem(text)
    if mono:
        item.setFont(mono_font(9.5))
    if right:
        item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    if color:
        item.setForeground(QColor(color))
    return item


def alerts_prompt(report: MonitorReport) -> str:
    """Pregunta para el copiloto con las alertas del Mode 06 (las pruebas fuera o cerca del límite)."""
    lines = [f"- {t.mid_name} · {t.tid_name}: {fmt(t.value)} {t.unit} (límites {fmt(t.min_limit)}…{fmt(t.max_limit)}"
             f"{'' if t.margin_pct is None else f', margen {t.margin_pct:.1f} %'}) → {STATUS_TEXT[t.status][0]}"
             + ("" if t.previous_value is None else f"; lectura anterior {fmt(t.previous_value)}")
             for t in report.alerts]
    return ("Revisa estos resultados de pruebas de automonitoreo (Mode 06). ¿Qué fallos incipientes indican, "
            "cómo se relacionan con los DTC y la telemetría del snapshot, y qué pruebas físicas harías primero?\n"
            + "\n".join(lines))


class MonitorView(QWidget):
    read_requested = Signal()
    ask_ai_requested = Signal(str)

    def __init__(self, db: Database, runner: TaskRunner, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._db = db
        self._runner = runner
        self._report: MonitorReport | None = None
        self._connected = False
        self._shown: list[MonitorTestResult] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(12)
        root.addWidget(self._build_controls())
        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(self._build_table())
        split.addWidget(self._build_history())
        split.setStretchFactor(0, 4)
        split.setStretchFactor(1, 1)
        root.addWidget(split, 1)
        self._sync_buttons()

    # ------------------------------------------------------------------ construcción
    def _build_controls(self) -> Card:
        card = Card("Pruebas de automonitoreo (Mode 06)")
        self.read_button = QPushButton("Leer pruebas")
        self.read_button.setObjectName("Primary")
        self.read_button.clicked.connect(self._read_clicked)
        card.header.addWidget(self.read_button)
        self.ai_button = QPushButton("⚡ Analizar alertas con IA")
        self.ai_button.clicked.connect(self._ask_ai)
        card.header.addWidget(self.ai_button)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.badges: dict[TestStatus, Badge] = {}
        for status in ("fail", "near", "pass", "incomplete"):
            text, state = STATUS_TEXT[status]
            badge = Badge(f"{text}: —", state)
            self.badges[status] = badge
            row.addWidget(badge)
        row.addStretch(1)
        self.only_alerts = QCheckBox("Sólo alertas (fallas y cerca del límite)")
        self.only_alerts.toggled.connect(lambda _: self._fill())
        row.addWidget(self.only_alerts)
        card.body.addLayout(row)
        self.status = muted("Conecta el vLinker FS y pulsa «Leer pruebas».", dim=False)
        card.body.addWidget(self.status)
        card.body.addWidget(muted(
            "La ECU corre estas pruebas por su cuenta (catalizador, sensores O2, EVAP, EGR/VVT, fallas de "
            "encendido…) y guarda el valor medido junto a sus límites. Una prueba «cerca del límite» (< 10 % "
            "del rango) o con fallas de encendido contadas es un fallo incipiente: todavía no enciende la MIL. "
            "«Sin completar» significa que la ECU aún no la corrió (p. ej. tras borrar códigos). Cada lectura "
            "se guarda para comparar la tendencia. Las pruebas 0x80+ las define el fabricante.", dim=True))
        return card

    def _table_widget(self, columns: tuple[str, ...]) -> QTableWidget:
        table = QTableWidget(0, len(columns))
        table.setHorizontalHeaderLabels(columns)
        table.verticalHeader().hide()
        table.verticalHeader().setDefaultSectionSize(24)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setAlternatingRowColors(True)
        table.setShowGrid(False)
        header = table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(True)
        return table

    def _build_table(self) -> Card:
        card = Card("Resultados")
        self.table = self._table_widget(COLUMNS)
        self.table.itemSelectionChanged.connect(self._selection_changed)
        card.body.addWidget(self.table, 1)
        return card

    def _build_history(self) -> Card:
        card = Card("Historial de la prueba seleccionada")
        self.history_title = muted("Selecciona una prueba para ver sus lecturas guardadas.", dim=True)
        card.body.addWidget(self.history_title)
        self.history = self._table_widget(HISTORY_COLUMNS)
        self.history.setMinimumHeight(120)
        card.body.addWidget(self.history, 1)
        return card

    # ------------------------------------------------------------------ estado
    def set_connected(self, connected: bool) -> None:
        self._connected = connected
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        busy = self.read_button.text() != "Leer pruebas"
        self.read_button.setEnabled(self._connected and not busy)
        self.ai_button.setEnabled(bool(self._report and self._report.alerts) and not busy)

    def _read_clicked(self) -> None:
        self.read_button.setText("Leyendo…")
        self.status.setText("Consultando los monitores soportados y sus pruebas…")
        self._sync_buttons()
        self.read_requested.emit()

    def show_error(self, message: str) -> None:
        self.read_button.setText("Leer pruebas")
        self.status.setText(f"No se pudieron leer las pruebas: {message}")
        self._sync_buttons()

    def set_report(self, report: MonitorReport) -> None:
        self._report = report
        self.read_button.setText("Leer pruebas")
        when = report.read_at.astimezone().strftime("%H:%M:%S")
        if report.unsupported_reason:
            self.status.setText(f"Leído {when}: {report.unsupported_reason}")
        else:
            extra = f" · {len(report.errors)} aviso(s)" if report.errors else ""
            self.status.setText(f"Leído {when}: {len(report.tests)} pruebas de {len(report.supported_mids)} "
                                f"monitores{extra}.")
            self.status.setToolTip("\n".join(report.errors))
        for status, badge in self.badges.items():
            text, state = STATUS_TEXT[status]
            badge.set_state(state, f"{text}: {report.count(status)}")
        self._fill()
        self._sync_buttons()

    def _fill(self) -> None:
        report = self._report
        tests = [] if report is None else (report.alerts if self.only_alerts.isChecked() else report.tests)
        self._shown = tests
        table = self.table
        table.setUpdatesEnabled(False)
        table.setRowCount(len(tests))
        for r, t in enumerate(tests):
            text, state = STATUS_TEXT[t.status]
            color = STATE_COLOR[state]
            margin = "—" if t.margin_pct is None else f"{t.margin_pct:.1f} %"
            if t.previous_value is None:
                previous = "—"
            else:
                delta = t.value - t.previous_value
                arrow = "=" if abs(delta) < 1e-9 else ("↑" if delta > 0 else "↓")
                previous = f"{fmt(t.previous_value)} {arrow}"
            row = [
                _cell(text, color=color), _cell(t.mid_name), _cell(t.tid_name),
                _cell(fmt(t.value), True, True, color if t.status in ("fail", "near") else None),
                _cell(fmt(t.min_limit), True, True), _cell(fmt(t.max_limit), True, True), _cell(t.unit),
                _cell(margin, True, True, color if t.status in ("fail", "near") else None),
                _cell(previous, True, True), _cell(mid_group(t.mid)), _cell(t.ecu, True),
            ]
            tip = "\n".join(x for x in (f"MID 0x{t.mid:02X} · TID 0x{t.tid:02X} · UASID 0x{t.uasid:02X}", t.note) if x)
            for c, item in enumerate(row):
                item.setToolTip(tip)
                table.setItem(r, c, item)
        if tests and not table.property("fitted"):
            table.resizeColumnsToContents()
            for col, cap in ((1, 260), (2, 280)):       # nombres largos: tooltip y columna redimensionable
                table.setColumnWidth(col, min(table.columnWidth(col), cap))
            table.setProperty("fitted", True)
        table.setUpdatesEnabled(True)
        if not tests:
            self.history.setRowCount(0)

    # ------------------------------------------------------------------ historial e IA
    def _selection_changed(self) -> None:
        rows = {i.row() for i in self.table.selectedItems()}
        report = self._report
        if not rows or report is None or report.vin is None:
            return
        t = self._shown[min(rows)]
        vin = report.vin
        self.history_title.setText(f"{t.mid_name} · {t.tid_name} ({t.ecu})")
        self._runner.run(lambda: self._db.monitor_history(vin, t.ecu, t.mid, t.tid), on_done=self._fill_history)

    def _fill_history(self, rows: list[dict[str, object]]) -> None:
        self.history.setRowCount(len(rows))
        for r, row in enumerate(rows):
            status = str(row["status"])
            text, state = _STATUS_BY_NAME.get(status, (status, "na"))
            values = [str(row["read_at"])[:19].replace("T", " "), fmt(float(str(row["value"]))),
                      fmt(float(str(row["min_limit"]))), fmt(float(str(row["max_limit"]))), text]
            for c, value in enumerate(values):
                self.history.setItem(r, c, _cell(value, c in (1, 2, 3), c in (1, 2, 3),
                                                 STATE_COLOR[state] if c == 4 else None))
        if rows:
            self.history.resizeColumnsToContents()

    def _ask_ai(self) -> None:
        if self._report is not None and self._report.alerts:
            self.ask_ai_requested.emit(alerts_prompt(self._report))
