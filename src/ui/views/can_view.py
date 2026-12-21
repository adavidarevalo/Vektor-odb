"""Monitor de bus CAN (Fase 4): filtros, ring buffer acotado y refresco con throttle.

La captura corre en el hilo de control del vLinker; esta vista NO recibe una señal por trama:
un QTimer consulta `CANSniffer.view()` 4 veces por segundo y pinta como máximo 200 tramas.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ...models.extended import CANFrame, CanIdStats
from ...obd.can_sniffer import CANSniffer, SnifferView, export_candump, export_csv
from ...storage.database import Database
from ..state_bridge import CanState, TaskRunner
from ..theme import COLORS, mono_font
from ..widgets.common import Badge, Card, KpiCard, muted

ID_COLUMNS = ("ID", "Tramas", "Periodo ms", "Jitter ms", "Hueco máx ms", "Bytes que cambian", "Último payload")
FRAME_COLUMNS = ("t (s)", "ID", "DLC", "Payload", "Δ ms")
TAIL = 200


def _set_cell(table: QTableWidget, row: int, col: int, text: str, mono: bool = False, right: bool = False,
              color: str | None = None) -> None:
    """Reutiliza el item existente: crear 1 000 items 4 veces por segundo es lo que congelaba la vista."""
    item = table.item(row, col)
    if item is None:
        item = _item(text, mono, right)
        table.setItem(row, col, item)
    elif item.text() != text:
        item.setText(text)
    if color is not None or item.foreground().color().name() != QColor(COLORS.text).name():
        item.setForeground(QColor(color or COLORS.text))


def _fit_columns_once(table: QTableWidget) -> None:
    """Ajusta las columnas al contenido UNA vez (con datos) y luego las deja fijas y redimensionables.

    `ResizeToContents` recalcula todas las filas en cada cambio de celda: con ~300 tramas/s la
    vista tardaba 5-18 s por refresco y Ubuntu marcaba la app como «no responde».
    """
    if table.property("fitted") or table.rowCount() == 0:
        return
    table.resizeColumnsToContents()
    table.setProperty("fitted", True)


def _item(text: str, mono: bool = False, right: bool = False) -> QTableWidgetItem:
    item = QTableWidgetItem(text)
    if mono:
        item.setFont(mono_font(9.5))
    if right:
        item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    return item


class CanView(QWidget):
    start_requested = Signal(str, float, int)
    stop_requested = Signal()
    save_requested = Signal(str)

    def __init__(self, db: Database, runner: TaskRunner, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Root")
        self._db = db
        self._runner = runner
        self._sniffer: CANSniffer | None = None
        self._connected = False
        self._running = False
        self._timer = QTimer(self)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self._poll)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(12)
        self.sections = QTabWidget()
        self.sections.setObjectName("SectionTabs")
        self.sections.setDocumentMode(True)
        self.sections.tabBar().setDrawBase(False)
        live = QWidget()
        live_layout = QVBoxLayout(live)
        live_layout.setContentsMargins(0, 12, 0, 0)
        live_layout.setSpacing(12)
        live_layout.addWidget(self._build_controls())
        live_layout.addLayout(self._build_kpis())
        splitter = QSplitter(Qt.Orientation.Vertical)       # una tabla sobre la otra: no suman ancho
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self._build_ids())
        splitter.addWidget(self._build_frames())
        splitter.setSizes([360, 300])
        live_layout.addWidget(splitter, 1)
        self.sections.addTab(live, "Captura en vivo")
        saved = QWidget()
        saved_layout = QVBoxLayout(saved)
        saved_layout.setContentsMargins(0, 12, 0, 0)
        saved_layout.addWidget(self._build_saved(), 1)
        self.sections.addTab(saved, "Capturas guardadas")
        layout.addWidget(self.sections, 1)
        self._sync_buttons()

    # ------------------------------------------------------------------ construcción
    def _build_controls(self) -> Card:
        card = Card("Monitor del bus CAN · vLinker FS (ATMA)")
        self.state_badge = Badge("detenido", "na")
        card.header.addWidget(self.state_badge)
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.addWidget(QLabel("Filtro"), 0, 0)
        self.filter_edit = QLineEdit()
        self.filter_edit.setFont(mono_font(10))
        self.filter_edit.setPlaceholderText("vacío = todo el bus · 7E8 · 0C9,1A0,3E9 · 700-7FF · 7EX")
        grid.addWidget(self.filter_edit, 0, 1, 1, 6)
        grid.addWidget(QLabel("Duración máx."), 1, 0)
        self.duration_spin = QSpinBox()
        self.duration_spin.setRange(1, 120)
        self.duration_spin.setValue(20)
        self.duration_spin.setSuffix(" s")
        grid.addWidget(self.duration_spin, 1, 1)
        grid.addWidget(QLabel("Ring buffer"), 1, 2)
        self.buffer_spin = QSpinBox()
        self.buffer_spin.setRange(500, 100_000)
        self.buffer_spin.setSingleStep(5000)
        self.buffer_spin.setValue(20_000)
        self.buffer_spin.setSuffix(" tramas")
        grid.addWidget(self.buffer_spin, 1, 3)
        self.start_button = QPushButton("▶ Iniciar captura")
        self.start_button.setObjectName("Primary")
        self.start_button.clicked.connect(self._start)
        grid.addWidget(self.start_button, 1, 5)
        self.stop_button = QPushButton("■ Detener")
        self.stop_button.setObjectName("Danger")
        self.stop_button.clicked.connect(self.stop_requested.emit)
        grid.addWidget(self.stop_button, 1, 6)
        grid.setColumnStretch(4, 1)
        card.body.addLayout(grid)
        row = QHBoxLayout()
        self.freeze_check = QCheckBox("Congelar vista de tramas")
        row.addWidget(self.freeze_check)
        self.attach_check = QCheckBox("Adjuntar la última captura al snapshot del copiloto")
        self.attach_check.setToolTip("Adjunta el resumen de la última captura al snapshot que recibe el copiloto")
        row.addWidget(self.attach_check)
        row.addStretch(1)
        card.body.addLayout(row)
        row = QHBoxLayout()
        self.note_edit = QLineEdit()
        self.note_edit.setPlaceholderText("Nota de la captura (opcional)")
        row.addWidget(self.note_edit, 1)
        self.save_button = QPushButton("Guardar en SQLite")
        self.save_button.clicked.connect(lambda: self.save_requested.emit(self.note_edit.text().strip()))
        row.addWidget(self.save_button)
        self.csv_button = QPushButton("Exportar CSV")
        self.csv_button.clicked.connect(lambda: self._export("csv"))
        row.addWidget(self.csv_button)
        self.dump_button = QPushButton("Exportar candump")
        self.dump_button.clicked.connect(lambda: self._export("candump"))
        row.addWidget(self.dump_button)
        card.body.addLayout(row)
        self.message = muted("Durante la captura el muestreo OBD se pausa (el puerto es uno solo) y se reanuda "
                             "al terminar. Sin filtro, un bus activo puede saturar el adaptador (BUFFER FULL): "
                             "la captura se reanuda sola, pero conviene filtrar.", dim=True)
        card.body.addWidget(self.message)
        return card

    def _build_kpis(self) -> QGridLayout:
        row = QGridLayout()
        row.setSpacing(10)
        self.kpi_frames = KpiCard("Tramas")
        self.kpi_fps = KpiCard("Tasa", "fps")
        self.kpi_ids = KpiCard("IDs únicos")
        self.kpi_dropped = KpiCard("Descartadas (buffer)")
        self.kpi_full = KpiCard("BUFFER FULL")
        self.kpi_errors = KpiCard("Errores de bus")
        for i, kpi in enumerate((self.kpi_frames, self.kpi_fps, self.kpi_ids, self.kpi_dropped, self.kpi_full,
                                 self.kpi_errors)):
            kpi.set_value("—")
            row.addWidget(kpi, i // 3, i % 3)
        return row

    def _table(self, columns: tuple[str, ...]) -> QTableWidget:
        table = QTableWidget(0, len(columns))
        table.setHorizontalHeaderLabels(columns)
        table.verticalHeader().hide()
        table.verticalHeader().setDefaultSectionSize(22)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        table.horizontalHeader().setStretchLastSection(True)
        table.horizontalHeader().setMinimumSectionSize(40)
        return table

    def _build_ids(self) -> Card:
        card = Card("IDs (ordenados por frecuencia)")
        self.ids_table = self._table(ID_COLUMNS)
        card.body.addWidget(self.ids_table, 1)
        self.anomalies = muted("", dim=False)
        card.body.addWidget(self.anomalies)
        return card

    def _build_frames(self) -> Card:
        card = Card(f"Últimas {TAIL} tramas")
        self.frames_table = self._table(FRAME_COLUMNS)
        card.body.addWidget(self.frames_table, 1)
        return card

    def _build_saved(self) -> Card:
        card = Card("Capturas guardadas")
        refresh = QPushButton("Actualizar")
        refresh.clicked.connect(self.reload_saved)
        card.header.addWidget(refresh)
        self.saved_table = self._table(("ID", "Inicio", "VIN", "Filtro", "Tramas", "Perdidas", "BUFFER FULL", "Nota"))
        self.saved_table.doubleClicked.connect(self._export_saved)
        card.body.addWidget(self.saved_table, 1)
        card.body.addWidget(muted("Doble clic en una captura para exportarla a CSV.", dim=True))
        return card

    # ------------------------------------------------------------------ acciones
    def _start(self) -> None:
        self.start_requested.emit(self.filter_edit.text().strip(), float(self.duration_spin.value()),
                                  int(self.buffer_spin.value()))

    def _export(self, kind: str) -> None:
        sniffer = self._sniffer
        if sniffer is None or sniffer.running:
            return
        frames = sniffer.frames()
        if not frames:
            return
        suffix = "csv" if kind == "csv" else "log"
        path, _ = QFileDialog.getSaveFileName(self, "Exportar captura", f"vektor-can.{suffix}",
                                              "CSV (*.csv)" if kind == "csv" else "candump (*.log)")
        if not path:
            return
        epoch = sniffer.started_at.timestamp()

        def work() -> Path:
            return export_csv(frames, Path(path)) if kind == "csv" else export_candump(frames, Path(path), epoch)

        self._runner.run(work, on_done=lambda p: self.message.setText(f"✓ {len(frames):,} tramas exportadas a {p}"))

    def _export_saved(self) -> None:
        row = self.saved_table.currentRow()
        item = self.saved_table.item(row, 0) if row >= 0 else None
        if item is None:
            return
        capture_id = int(item.text())
        path, _ = QFileDialog.getSaveFileName(self, "Exportar captura", f"vektor-can-{capture_id}.csv", "CSV (*.csv)")
        if not path:
            return

        def work() -> int:
            stored = self._db.get_can_capture(capture_id)
            if stored is None:
                raise ValueError(f"La captura #{capture_id} no existe")
            export_csv(stored[1], Path(path))
            return len(stored[1])

        self._runner.run(work, on_done=lambda n: self.message.setText(f"✓ {n:,} tramas exportadas a {path}"))

    def reload_saved(self) -> None:
        self._runner.run(self._db.list_can_captures, on_done=self._fill_saved)

    def _fill_saved(self, rows: list[dict[str, object]]) -> None:
        self.saved_table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            values = [row["id"], str(row["started_at"])[:19].replace("T", " "), row["vin"] or "—", row["filter_desc"],
                      row["frame_count"], row["dropped_count"], row["buffer_full_events"], row["note"] or ""]
            for c, value in enumerate(values):
                self.saved_table.setItem(r, c, _item(str(value)))
        if rows:
            self.saved_table.resizeColumnsToContents()   # se llena rara vez: ajustar aquí es barato

    # ------------------------------------------------------------------ estado
    def set_connected(self, connected: bool) -> None:
        self._connected = connected
        self._sync_buttons()

    def set_sniffer(self, sniffer: CANSniffer | None) -> None:
        self._sniffer = sniffer

    def set_state(self, state: CanState) -> None:
        self._running = state.running
        self.message.setText(state.message)
        self.message.setStyleSheet(f"color:{COLORS.crit};" if state.error else "")
        if state.running:
            self.state_badge.set_state("crit", "● capturando", solid=True)
            self._timer.start()
        else:
            self.state_badge.set_state("na" if state.summary is None else "ok",
                                       "detenido" if state.summary is None else "captura lista")
            self._timer.stop()
            self._poll()
            if state.summary is not None:
                self.anomalies.setText("\n".join(f"• {a}" for a in state.summary.anomalies) or "Sin anomalías.")
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        has_capture = self._sniffer is not None and not self._running and self._sniffer.total > 0
        self.start_button.setEnabled(self._connected and not self._running)
        self.stop_button.setEnabled(self._running)
        for button in (self.save_button, self.csv_button, self.dump_button):
            button.setEnabled(has_capture)
        self.filter_edit.setEnabled(not self._running)

    def _poll(self) -> None:
        sniffer = self._sniffer
        if sniffer is None:
            return
        view = sniffer.view(0 if self.freeze_check.isChecked() else TAIL)
        self._render(view)

    def _render(self, v: SnifferView) -> None:
        self.kpi_frames.set_value(f"{v.total:,}", detail=f"{v.elapsed_s:,.1f} s · {v.filter}")
        fps = v.fps if self._running else v.total / max(v.elapsed_s, 1e-6)
        load = fps / 380.0
        self.kpi_fps.set_value(f"{fps:,.0f}", "crit" if load > 0.9 else "warn" if load > 0.6 else "ok",
                               "límite USB ≈ 380 fps" if self._running else "promedio de la captura")
        self.kpi_ids.set_value(str(v.unique_ids))
        self.kpi_dropped.set_value(f"{v.evicted:,}", "warn" if v.evicted else "neutral", "las más antiguas")
        self.kpi_full.set_value(str(v.buffer_full_events), "crit" if v.buffer_full_events else "ok")
        self.kpi_errors.set_value(str(v.bus_errors + v.parse_errors), "warn" if v.bus_errors else "ok",
                                  f"bus {v.bus_errors} · parseo {v.parse_errors}")
        self._fill_ids(v.ids)
        if not self.freeze_check.isChecked():
            self._fill_frames(v.tail)

    def _fill_ids(self, ids: list[CanIdStats]) -> None:
        table = self.ids_table
        table.setUpdatesEnabled(False)
        if table.rowCount() != len(ids):
            table.setRowCount(len(ids))
        for r, st in enumerate(ids):
            values = [(st.can_id, True, False), (f"{st.count:,}", False, True),
                      ("—" if st.period_ms is None else f"{st.period_ms:.1f}", True, True),
                      ("—" if st.jitter_ms is None else f"{st.jitter_ms:.1f}", True, True),
                      ("—" if st.max_gap_ms is None else f"{st.max_gap_ms:.0f}", True, True),
                      (" ".join(str(i) for i in st.changing_bytes) or "—", True, False), (st.last_data, True, False)]
            gap_warn = bool(st.period_ms and st.max_gap_ms and st.max_gap_ms > 4 * st.period_ms + 50)
            for c, (text, mono, right) in enumerate(values):
                _set_cell(table, r, c, text, mono, right, COLORS.warn if c == 4 and gap_warn else None)
        _fit_columns_once(table)
        table.setUpdatesEnabled(True)

    def _fill_frames(self, frames: list[CANFrame]) -> None:
        table = self.frames_table
        table.setUpdatesEnabled(False)
        if table.rowCount() != len(frames):
            table.setRowCount(len(frames))
        for r, f in enumerate(reversed(frames)):
            _set_cell(table, r, 0, f"{f.t:.3f}", True, True)
            _set_cell(table, r, 1, f.id_hex, True)
            _set_cell(table, r, 2, str(f.dlc), True, True)
            _set_cell(table, r, 3, f.data_spaced, True)
            _set_cell(table, r, 4, "" if f.delta_ms is None else f"{f.delta_ms:.1f}", True, True)
        _fit_columns_once(table)
        table.setUpdatesEnabled(True)
