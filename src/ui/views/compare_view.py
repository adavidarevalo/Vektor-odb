"""Comparación de sesiones (Fase 4): baseline vs. prueba, veredicto, exportación y validación con el copiloto IA."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ...models.extended import SessionComparison
from ...models.telemetry import SessionRecord
from ...services.session_comparator import ComparisonError, compare_sessions, export_comparison
from ...storage.database import Database
from ..state_bridge import TaskRunner
from ..theme import COLORS, STATE_FG, State, mono_font
from ..widgets.common import Badge, Card, muted

COLUMNS = ("Métrica", "Baseline", "Prueba", "Δ", "Evaluación", "Nota")
_ASSESS: dict[str, tuple[str, State]] = {
    "better": ("▲ mejora", "ok"), "worse": ("▼ empeora", "crit"), "same": ("＝ igual", "na"), "n/a": ("—", "na"),
}
_VERDICT: dict[str, tuple[str, State]] = {
    "improved": ("MEJORÓ", "ok"), "worse": ("EMPEORÓ", "crit"), "mixed": ("MIXTO", "warn"),
    "unchanged": ("SIN CAMBIOS", "info"), "inconclusive": ("NO CONCLUYENTE", "warn"),
}


class CompareView(QWidget):
    analyze_requested = Signal(int, int, str)   # baseline, prueba, contexto de la reparación
    status = Signal(str)

    def __init__(self, db: Database, runner: TaskRunner, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Root")
        self._db = db
        self._runner = runner
        self._comparison: SessionComparison | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(12)
        layout.addWidget(self._build_controls())
        layout.addWidget(self._build_verdict())
        layout.addWidget(self._build_table(), 1)

    # ------------------------------------------------------------------ construcción
    def _build_controls(self) -> Card:
        card = Card("Comparar sesiones · antes vs. después")
        row = QHBoxLayout()
        row.addWidget(QLabel("Baseline (antes)"))
        self.a_combo = QComboBox()
        self.a_combo.setMinimumWidth(320)
        row.addWidget(self.a_combo, 1)
        row.addWidget(QLabel("Prueba (después)"))
        self.b_combo = QComboBox()
        self.b_combo.setMinimumWidth(320)
        row.addWidget(self.b_combo, 1)
        self.compare_button = QPushButton("Comparar")
        self.compare_button.setObjectName("Primary")
        self.compare_button.clicked.connect(self.run_compare)
        row.addWidget(self.compare_button)
        card.body.addLayout(row)
        row2 = QHBoxLayout()
        self.context_edit = QLineEdit()
        self.context_edit.setPlaceholderText("Qué se reparó entre ambas sesiones (p.ej. «reemplacé manguera PCV y "
                                             "limpié el MAF»): se envía a la IA con la comparación")
        row2.addWidget(self.context_edit, 1)
        self.ai_button = QPushButton("⚡ Validar reparación con IA")
        self.ai_button.clicked.connect(self._ask_ai)
        row2.addWidget(self.ai_button)
        for fmt, label in (("md", "Markdown"), ("csv", "CSV"), ("json", "JSON")):
            button = QPushButton(f"Exportar {label}")
            button.clicked.connect(lambda _=False, f=fmt: self._export(f))
            row2.addWidget(button)
            setattr(self, f"export_{fmt}", button)
        card.body.addLayout(row2)
        card.body.addWidget(muted("Compara total fuel trim (STFT+LTFT) por banco en ralentí y con carga, LTFT, ECT "
                                  "máxima, voltajes, DIDs extendidos comunes (misfires por cilindro, ATF) y DTCs "
                                  "resueltos/nuevos. Si alguna sesión es corta o no llegó a temperatura, el "
                                  "veredicto queda como no concluyente.", dim=True))
        self._set_result_enabled(False)
        return card

    def _build_verdict(self) -> Card:
        card = Card("Veredicto")
        self.verdict_badge = Badge("—", "na")
        card.header.addWidget(self.verdict_badge)
        self.summary = QLabel("Elige dos sesiones del mismo vehículo y pulsa «Comparar».")
        self.summary.setWordWrap(True)
        self.summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        card.body.addWidget(self.summary)
        self.dtc_label = QLabel("")
        self.dtc_label.setWordWrap(True)
        card.body.addWidget(self.dtc_label)
        self.warnings = QLabel("")
        self.warnings.setWordWrap(True)
        self.warnings.setStyleSheet(f"color:{COLORS.warn};")
        card.body.addWidget(self.warnings)
        return card

    def _build_table(self) -> Card:
        card = Card("Métricas")
        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(len(COLUMNS) - 1, QHeaderView.ResizeMode.Stretch)
        card.body.addWidget(self.table, 1)
        return card

    def _set_result_enabled(self, enabled: bool) -> None:
        for name in ("ai_button", "export_md", "export_csv", "export_json"):
            widget = getattr(self, name, None)
            if widget is not None:
                widget.setEnabled(enabled)

    # ------------------------------------------------------------------ sesiones
    def reload(self) -> None:
        self._runner.run(lambda: self._db.list_sessions(200), on_done=self._fill_sessions)

    def _fill_sessions(self, sessions: list[SessionRecord]) -> None:
        current_a, current_b = self.a_combo.currentData(), self.b_combo.currentData()
        usable = [s for s in sessions if s.sample_count > 0]
        for combo in (self.a_combo, self.b_combo):
            combo.blockSignals(True)
            combo.clear()
            for s in usable:
                when = s.started_at.astimezone().strftime("%Y-%m-%d %H:%M")
                duration = (s.ended_at - s.started_at).total_seconds() if s.ended_at else 0
                combo.addItem(f"#{s.id} · {when} · {s.mode} · {duration:,.0f}s · {s.vin or 'sin VIN'}", s.id)
            combo.blockSignals(False)
        if usable:
            self.a_combo.setCurrentIndex(max(0, self.a_combo.findData(current_a)) if current_a is not None
                                         else min(1, len(usable) - 1))
            self.b_combo.setCurrentIndex(max(0, self.b_combo.findData(current_b)) if current_b is not None else 0)
        self.compare_button.setEnabled(len(usable) >= 2)

    def preselect(self, baseline: int, test: int) -> None:
        self.a_combo.setCurrentIndex(max(0, self.a_combo.findData(baseline)))
        self.b_combo.setCurrentIndex(max(0, self.b_combo.findData(test)))

    # ------------------------------------------------------------------ comparar
    def run_compare(self) -> None:
        a, b = self.a_combo.currentData(), self.b_combo.currentData()
        if a is None or b is None:
            return
        self.compare_button.setEnabled(False)
        self.summary.setText("Comparando…")

        def failed(exc: BaseException) -> None:
            self.compare_button.setEnabled(True)
            self.summary.setText(str(exc) if isinstance(exc, ComparisonError) else f"Error: {exc}")
            self.verdict_badge.set_state("na", "—")

        self._runner.run(lambda: compare_sessions(self._db, int(a), int(b)), on_done=self._show, on_error=failed)

    def _show(self, c: SessionComparison) -> None:
        self._comparison = c
        self.compare_button.setEnabled(True)
        label, state = _VERDICT[c.verdict]
        self.verdict_badge.set_state(state, label, solid=True)
        self.summary.setText(c.summary)
        parts = []
        if c.dtcs_resolved:
            parts.append(f"<span style='color:{COLORS.ok}'>Resueltos: {', '.join(c.dtcs_resolved)}</span>")
        if c.dtcs_new:
            parts.append(f"<span style='color:{COLORS.crit}'>Nuevos: {', '.join(c.dtcs_new)}</span>")
        if c.dtcs_persisting:
            parts.append(f"Persisten: {', '.join(c.dtcs_persisting)}")
        self.dtc_label.setText("DTCs · " + " · ".join(parts) if parts else "DTCs · sin códigos en ninguna sesión")
        self.warnings.setText("\n".join(f"⚠ {w}" for w in c.warnings))
        rows = [d for d in c.deltas if d.a is not None or d.b is not None]
        self.table.setRowCount(len(rows))
        for r, d in enumerate(rows):
            unit = f" {d.unit}" if d.unit else ""
            text, st = _ASSESS[d.assessment]
            values = [d.label, "—" if d.a is None else f"{d.a:g}{unit}", "—" if d.b is None else f"{d.b:g}{unit}",
                      "—" if d.delta is None else f"{d.delta:+g}", text, d.note or ""]
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                if col in (1, 2, 3):
                    item.setFont(mono_font(10))
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if col == 4:
                    item.setForeground(QColor(STATE_FG[st]))
                self.table.setItem(r, col, item)
        self._set_result_enabled(True)

    def _export(self, fmt: str) -> None:
        c = self._comparison
        if c is None:
            return
        default = f"vektor-comparacion-{c.baseline.session_id}-vs-{c.test.session_id}.{fmt}"
        path, _ = QFileDialog.getSaveFileName(self, "Exportar comparación", default)
        if not path:
            return
        target = Path(path)
        if target.suffix.lower().lstrip(".") not in ("md", "csv", "json"):
            target = target.with_suffix(f".{fmt}")
        self._runner.run(lambda: export_comparison(c, target),
                         on_done=lambda p: self.status.emit(f"Comparación exportada a {p}"),
                         on_error=lambda exc: self.status.emit(f"No se pudo exportar: {exc}"))

    def _ask_ai(self) -> None:
        c = self._comparison
        if c is not None:
            self.analyze_requested.emit(c.baseline.session_id, c.test.session_id, self.context_edit.text().strip())
