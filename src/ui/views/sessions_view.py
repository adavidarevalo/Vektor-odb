"""Historial de sesiones (SQLite): reproducción con cursor, marcadores y comparación de dos sesiones."""

from __future__ import annotations

import bisect
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QSlider,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ...analytics.derived_metrics import compute_derived_metrics
from ...analytics.snapshot_builder import snapshot_from_session
from ...models.diagnostics import DerivedMetrics
from ...models.telemetry import SessionRecord
from ...storage.database import Database
from ..state_bridge import TaskRunner
from ..theme import COLORS, STATE_FG, State, mono_font
from ..widgets.common import Badge, Card, muted
from ..widgets.multi_series_plot import REPLAY_PANELS, MultiSeriesPlot

PATTERN_STATE: dict[str, State] = {
    "within_spec": "ok", "insufficient_data": "na", "vacuum_leak_suspected": "warn",
    "fuel_delivery_suspected": "warn", "lean_overall": "warn", "rich_overall": "warn",
}


@dataclass
class SessionData:
    record: SessionRecord
    series: dict[str, list[tuple[float, float]]]
    names: dict[str, tuple[str, str]]               # clave → (nombre, unidad)
    markers: list[tuple[float, str]]
    metrics: DerivedMetrics | None
    duration_s: float
    xs: dict[str, list[float]] = field(default_factory=dict)

    def value_at(self, key: str, t: float) -> float | None:
        xs = self.xs.get(key)
        if not xs:
            return None
        i = bisect.bisect_right(xs, t) - 1
        return self.series[key][i][1] if i >= 0 else None


def load_session(db: Database, session_id: int) -> SessionData:
    record = db.get_session(session_id)
    if record is None:
        raise ValueError(f"La sesión #{session_id} no existe")
    samples = db.get_session_samples(session_id)
    t0 = record.started_at.timestamp()
    series: dict[str, list[tuple[float, float]]] = {}
    names: dict[str, tuple[str, str]] = {}
    for s in samples:
        series.setdefault(s.key, []).append((s.timestamp.timestamp() - t0, s.value))
        names.setdefault(s.key, (s.name, s.unit))
    markers = [(at.timestamp() - t0, label) for at, label in db.get_markers(session_id)]
    end = record.ended_at.timestamp() - t0 if record.ended_at else max((p[-1][0] for p in series.values()), default=0)
    metrics = compute_derived_metrics(samples, record.mode) if samples else None
    data = SessionData(record, series, names, markers, metrics, max(end, 0.0))
    data.xs = {k: [p[0] for p in v] for k, v in series.items()}
    return data


def _fmt(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 60:02d}:{s % 60:02d}"


class SessionsView(QWidget):
    analyze_session = Signal(int)          # session_id → adjuntar snapshot al copiloto
    sessions_deleted = Signal(list)        # ids borrados → otras vistas refrescan sus listas

    def __init__(self, db: Database, runner: TaskRunner, anonymize: bool = True, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._db = db
        self._runner = runner
        self.anonymize = anonymize
        self._data: SessionData | None = None
        self._compare: SessionData | None = None
        self._cursor = 0.0
        self._sessions: list[SessionRecord] = []
        root = QHBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        root.addWidget(splitter)

        # --- lista -----------------------------------------------------------------------
        list_card = Card("Sesiones grabadas")
        reload_button = QPushButton("Actualizar")
        reload_button.clicked.connect(self.reload)
        list_card.header.addWidget(reload_button)
        self.delete_button = QPushButton("Eliminar")
        self.delete_button.setObjectName("Danger")
        self.delete_button.setToolTip("Borra las sesiones seleccionadas con sus muestras y marcadores (tecla Supr). "
                                      "Ctrl/Shift + clic para elegir varias.")
        self.delete_button.setEnabled(False)
        self.delete_button.clicked.connect(self._delete_selected)
        list_card.header.addWidget(self.delete_button)
        delete_key = QShortcut(QKeySequence(QKeySequence.StandardKey.Delete), self)
        delete_key.activated.connect(self._delete_selected)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["#", "Modo", "Inicio", "Duración", "Fin", "Muestras"])
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.itemSelectionChanged.connect(self._selected)
        list_card.body.addWidget(self.table)
        splitter.addWidget(list_card)

        # --- detalle -----------------------------------------------------------------------
        detail = QWidget()
        dl = QVBoxLayout(detail)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.setSpacing(10)
        head_card = Card("Reproducción")
        self.title = QLabel("Selecciona una sesión")
        self.title.setStyleSheet("font-size:12pt; font-weight:700;")
        head_card.body.addWidget(self.title)
        self.pattern = Badge("—", "na")
        head_card.header.addWidget(self.pattern)
        controls = QHBoxLayout()
        self.play_button = QPushButton("▶ Reproducir")
        self.play_button.clicked.connect(self._toggle_play)
        controls.addWidget(self.play_button)
        self.speed = QComboBox()
        for label, factor in (("1×", 1.0), ("4×", 4.0), ("16×", 16.0), ("60×", 60.0)):
            self.speed.addItem(label, factor)
        self.speed.setCurrentIndex(1)
        controls.addWidget(self.speed)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 1000)
        self.slider.valueChanged.connect(self._slider_moved)
        controls.addWidget(self.slider, 1)
        self.time_label = QLabel("00:00 / 00:00")
        self.time_label.setFont(mono_font(10))
        controls.addWidget(self.time_label)
        controls.addSpacing(12)
        controls.addWidget(QLabel("Comparar con"))
        self.compare_combo = QComboBox()
        self.compare_combo.setMinimumWidth(150)
        self.compare_combo.currentIndexChanged.connect(self._compare_changed)
        controls.addWidget(self.compare_combo)
        head_card.body.addLayout(controls)
        actions = QHBoxLayout()
        self.ai_button = QPushButton("⚡ Analizar sesión con IA")
        self.ai_button.setObjectName("Primary")
        self.ai_button.clicked.connect(self._analyze)
        self.export_button = QPushButton("Exportar snapshot JSON…")
        self.export_button.clicked.connect(self._export)
        self.findings = muted("", dim=True)
        actions.addWidget(self.findings, 1)
        actions.addWidget(self.export_button)
        actions.addWidget(self.ai_button)
        head_card.body.addLayout(actions)
        dl.addWidget(head_card)

        body = QSplitter(Qt.Orientation.Horizontal)
        plot_card = Card("Señales · ejes separados (línea punteada = sesión comparada)")
        self.plot = MultiSeriesPlot(REPLAY_PANELS)
        plot_card.body.addWidget(self.plot)
        body.addWidget(plot_card)
        values_card = Card("Valores en el cursor")
        self.values = QTableWidget(0, 3)
        self.values.setHorizontalHeaderLabels(["PID", "Valor", "Comparada"])
        self.values.verticalHeader().hide()
        self.values.setWordWrap(False)
        self.values.setShowGrid(False)
        self.values.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.values.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.values.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        values_card.body.addWidget(self.values, 3)
        self.marker_label = QLabel("MARCADORES")
        self.marker_label.setObjectName("SectionTitle")
        values_card.body.addWidget(self.marker_label)
        self.marker_table = QTableWidget(0, 2)
        self.marker_table.setHorizontalHeaderLabels(["t", "Nota"])
        self.marker_table.verticalHeader().hide()
        self.marker_table.setShowGrid(False)
        self.marker_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.marker_table.horizontalHeader().setStretchLastSection(True)
        self.marker_table.cellDoubleClicked.connect(self._jump_to_marker)
        values_card.body.addWidget(self.marker_table, 1)
        body.addWidget(values_card)
        body.setSizes([900, 320])
        dl.addWidget(body, 1)
        splitter.addWidget(detail)
        splitter.setSizes([380, 1100])

        self._play_timer = QTimer(self)
        self._play_timer.setInterval(100)
        self._play_timer.timeout.connect(self._advance)
        self._set_enabled(False)

    # ------------------------------------------------------------------ carga
    def reload(self) -> None:
        self._runner.run(lambda: self._db.list_sessions(limit=200), on_done=self._fill)

    def _fill(self, sessions: list[SessionRecord]) -> None:
        self._sessions = sessions
        selected = self._data.record.id if self._data else None
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        for s in sessions:
            r = self.table.rowCount()
            self.table.insertRow(r)
            duration = (s.ended_at - s.started_at).total_seconds() if s.ended_at else None
            values = [str(s.id), s.mode, s.started_at.astimezone().strftime("%Y-%m-%d %H:%M"),
                      _fmt(duration) if duration is not None else "abierta", s.end_reason or "—", f"{s.sample_count:,}"]
            for c, text in enumerate(values):
                item = QTableWidgetItem(text)
                if c == 4 and s.end_reason in {"usb_disconnected", "error", "transport_error"}:
                    item.setForeground(QColor(COLORS.crit))
                self.table.setItem(r, c, item)
            if s.id == selected:
                self.table.selectRow(r)
        self.table.blockSignals(False)
        self.compare_combo.blockSignals(True)
        self.compare_combo.clear()
        self.compare_combo.addItem("— ninguna —", None)
        for s in sessions:
            self.compare_combo.addItem(f"#{s.id} · {s.mode} · {s.started_at.astimezone():%m-%d %H:%M}", s.id)
        self.compare_combo.blockSignals(False)

    def _selected_sessions(self) -> list[SessionRecord]:
        rows = sorted(index.row() for index in self.table.selectionModel().selectedRows())
        return [self._sessions[r] for r in rows if r < len(self._sessions)]

    def _selected(self) -> None:
        chosen = self._selected_sessions()
        self.delete_button.setEnabled(bool(chosen))
        if len(chosen) != 1:
            return
        session_id = chosen[0].id
        self.title.setText(f"Cargando sesión #{session_id}…")
        self._runner.run(lambda: load_session(self._db, session_id), on_done=self._loaded)

    def _loaded(self, data: SessionData) -> None:
        self._stop()
        self._data = data
        self._compare = None
        self.compare_combo.blockSignals(True)
        self.compare_combo.setCurrentIndex(0)
        self.compare_combo.blockSignals(False)
        rec = data.record
        self.title.setText(f"Sesión #{rec.id} · {rec.mode} · {rec.started_at.astimezone():%Y-%m-%d %H:%M} · "
                           f"{_fmt(data.duration_s)} · {rec.sample_count:,} muestras · {rec.protocol or ''}")
        if data.metrics is not None:
            pattern = data.metrics.fuel.pattern
            self.pattern.set_state(PATTERN_STATE.get(pattern, "na"), f"trims: {pattern}")
            self.findings.setText(" · ".join(data.metrics.findings[:3]))
        self.plot.clear()
        self.plot.update_data(data.series)
        for x, label in data.markers:
            self.plot.add_marker(x, label)
        self.marker_table.setRowCount(0)
        for x, label in data.markers:
            r = self.marker_table.rowCount()
            self.marker_table.insertRow(r)
            self.marker_table.setItem(r, 0, QTableWidgetItem(_fmt(x)))
            self.marker_table.setItem(r, 1, QTableWidgetItem(label))
        self.marker_label.setText(f"MARCADORES ({len(data.markers)}) — doble clic para saltar")
        self._set_enabled(True)
        self._set_cursor(0.0)

    def _delete_selected(self) -> None:
        chosen = self._selected_sessions()
        if not chosen:
            return
        recording = [s for s in chosen if s.ended_at is None]
        if recording:
            QMessageBox.warning(self, "Sesión en curso",
                                f"La sesión #{recording[0].id} se está grabando. Detén la grabación antes de borrarla.")
            return
        lines = "\n".join(f"#{s.id} · {s.mode} · {s.started_at.astimezone():%Y-%m-%d %H:%M} · {s.sample_count:,} muestras"
                          for s in chosen[:8])
        more = f"\n… y {len(chosen) - 8} más" if len(chosen) > 8 else ""
        answer = QMessageBox.question(
            self, "Eliminar sesiones",
            f"¿Borrar {len(chosen)} sesión(es) con sus muestras, marcadores y DIDs?\n\n{lines}{more}\n\n"
            "No se puede deshacer. Las conversaciones con la IA se conservan.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Cancel)
        if answer != QMessageBox.StandardButton.Yes:
            return
        ids = [s.id for s in chosen]
        self._runner.run(lambda: self._db.delete_sessions(ids), on_done=lambda n: self._deleted(ids, n),
                         on_error=self._delete_failed)

    def _delete_failed(self, exc: BaseException) -> None:
        QMessageBox.warning(self, "No se pudo borrar", str(exc))

    def _deleted(self, ids: list[int], count: int) -> None:
        if self._data is not None and self._data.record.id in ids:
            self._stop()
            self._data = None
            self._compare = None
            self.plot.clear()
            self.marker_table.setRowCount(0)
            self.title.setText("Selecciona una sesión")
            self.findings.setText("")
            self.pattern.set_state("na", "—")
            self._set_enabled(False)
        self.delete_button.setEnabled(False)
        self.sessions_deleted.emit(ids)
        self.reload()

    def _compare_changed(self) -> None:
        session_id = self.compare_combo.currentData()
        self.plot.clear(overlay_only=True)
        self._compare = None
        if session_id is None or self._data is None:
            self._set_cursor(self._cursor)
            return
        self._runner.run(lambda: load_session(self._db, int(session_id)), on_done=self._compare_loaded)

    def _compare_loaded(self, data: SessionData) -> None:
        self._compare = data
        self.plot.update_data(data.series, overlay=True)
        self._set_cursor(self._cursor)

    # ------------------------------------------------------------------ cursor / reproducción
    def _set_enabled(self, enabled: bool) -> None:
        for widget in (self.play_button, self.speed, self.slider, self.compare_combo, self.ai_button,
                       self.export_button):
            widget.setEnabled(enabled)

    def _slider_moved(self, value: int) -> None:
        if self._data is not None and not self._play_timer.isActive():
            self._set_cursor(self._data.duration_s * value / 1000)

    def _set_cursor(self, t: float) -> None:
        data = self._data
        if data is None:
            return
        self._cursor = max(0.0, min(t, data.duration_s))
        self.plot.set_cursor(self._cursor)
        self.slider.blockSignals(True)
        self.slider.setValue(int(1000 * self._cursor / data.duration_s) if data.duration_s else 0)
        self.slider.blockSignals(False)
        self.time_label.setText(f"{_fmt(self._cursor)} / {_fmt(data.duration_s)}")
        keys = sorted(data.series)
        self.values.setRowCount(len(keys))
        for r, key in enumerate(keys):
            name, unit = data.names[key]
            value = data.value_at(key, self._cursor)
            other = self._compare.value_at(key, self._cursor) if self._compare else None
            label = QTableWidgetItem(f"{key}  {name}")
            label.setToolTip(name)
            self.values.setItem(r, 0, label)
            cell = QTableWidgetItem("—" if value is None else f"{value:g} {unit}")
            cell.setFont(mono_font(9.5))
            self.values.setItem(r, 1, cell)
            cmp_cell = QTableWidgetItem("" if other is None else f"{other:g} {unit}")
            cmp_cell.setForeground(QColor(STATE_FG["info"]))
            self.values.setItem(r, 2, cmp_cell)

    def _toggle_play(self) -> None:
        if self._play_timer.isActive():
            self._stop()
            return
        if self._data is not None and self._cursor >= self._data.duration_s:
            self._cursor = 0.0
        self._play_timer.start()
        self.play_button.setText("❚❚ Pausa")

    def _stop(self) -> None:
        self._play_timer.stop()
        self.play_button.setText("▶ Reproducir")

    def _advance(self) -> None:
        if self._data is None:
            self._stop()
            return
        factor = float(self.speed.currentData())
        self._set_cursor(self._cursor + 0.1 * factor)
        if self._cursor >= self._data.duration_s:
            self._stop()

    def _jump_to_marker(self, row: int, _column: int) -> None:
        if self._data is not None and 0 <= row < len(self._data.markers):
            self._set_cursor(self._data.markers[row][0])

    # ------------------------------------------------------------------ acciones
    def _analyze(self) -> None:
        if self._data is not None:
            self.analyze_session.emit(self._data.record.id)

    def _export(self) -> None:
        if self._data is None:
            return
        session_id = self._data.record.id
        path, _ = QFileDialog.getSaveFileName(self, "Exportar snapshot", f"vektor-sesion-{session_id}.json",
                                              "JSON (*.json)")
        if not path:
            return
        anonymize = self.anonymize

        def export() -> str:
            snapshot = snapshot_from_session(self._db, session_id, None, anonymize)
            Path(path).write_text(snapshot.model_dump_json(indent=2, exclude_none=True), encoding="utf-8")
            return path

        self._runner.run(export, on_done=lambda p: self.findings.setText(f"✓ Snapshot exportado a {p}"))
