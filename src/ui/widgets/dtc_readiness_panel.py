"""Panel inferior de diagnóstico: DTCs (Active/Pending/Permanent), Freeze Frame y monitores."""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
)

from ...i18n import tr
from ...models.obdex import OEM_WARNING, EnrichedDTCReport
from ...models.telemetry import DTCCode
from ...services.diagnostics import DiagnosticReport
from ...services.obdex_lookup import RELATION_LABELS, cluster_summaries
from ..theme import STATE_FG, State, mono_font
from .common import Badge, Card, muted

KIND_LABEL: dict[str, tuple[str, State]] = {
    "stored": ("Active", "crit"),
    "pending": ("Pending", "warn"),
    "permanent": ("Permanent", "crit"),
}


def _table(headers: list[str]) -> QTableWidget:
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.verticalHeader().hide()
    table.setAlternatingRowColors(True)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setShowGrid(False)
    table.horizontalHeader().setStretchLastSection(True)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    table.verticalHeader().setDefaultSectionSize(26)
    return table


def _item(text: str, color: str | None = None, mono: bool = False, bold: bool = False) -> QTableWidgetItem:
    item = QTableWidgetItem(text)
    if color:
        item.setForeground(QColor(color))
    if mono or bold:
        item.setFont(mono_font(9.5, bold=bold) if mono else item.font())
    return item


class DtcReadinessPanel(QWidget):
    refresh_requested = Signal()
    clear_requested = Signal()
    explain_freeze_frame = Signal()
    modules_requested = Signal()     # escanear airbag/ABS/TPMS… (otros módulos)
    report_requested = Signal()      # reporte PDF para el taller

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)

        # --- DTCs --------------------------------------------------------------------
        dtc_card = Card("Códigos de falla")
        self.mil = Badge("MIL —", "na")
        dtc_card.header.addWidget(self.mil)
        self.read_label = muted("", dim=True)
        dtc_card.header.addWidget(self.read_label)
        self.refresh_button = QPushButton("Releer")
        self.refresh_button.setToolTip("Vuelve a leer 03/07/0A, readiness (0101) y freeze frame (02)")
        self.refresh_button.clicked.connect(self._refresh_clicked)
        dtc_card.header.addWidget(self.refresh_button)
        self.modules_button = QPushButton("Otros módulos…")
        self.modules_button.setToolTip("Esta lista es sólo motor/emisiones (OBD-II). Los testigos de airbag, ABS o "
                                       "presión de llantas se leen en cada módulo: abre Módulos / DIDs y los escanea.")
        self.modules_button.clicked.connect(self.modules_requested)
        dtc_card.header.addWidget(self.modules_button)
        self.report_button = QPushButton("📄 Reporte PDF")
        self.report_button.setToolTip("Reporte para el taller con códigos de motor y módulos, monitores, lecturas, "
                                      "batería, consumo, mantenimiento y la conclusión de la IA")
        self.report_button.clicked.connect(self.report_requested)
        dtc_card.header.addWidget(self.report_button)
        self.clear_button = QPushButton("Borrar códigos")
        self.clear_button.setObjectName("Danger")
        self.clear_button.setToolTip("Mode 04: apaga la MIL y borra códigos almacenados/pendientes, freeze frame y "
                                     "monitores de emisiones. Pide confirmación.")
        self.clear_button.setEnabled(False)
        self.clear_button.clicked.connect(self.clear_requested)
        dtc_card.header.addWidget(self.clear_button)
        self._has_report = False
        self.dtc_table = _table(["Código", "Estado", "Descripción", "ECU"])
        self.dtc_table.horizontalHeader().setStretchLastSection(False)
        self.dtc_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.obdex_note = muted("", dim=False)    # encima de la tabla: visible aunque el panel sea bajo
        self.obdex_note.setWordWrap(True)
        self.obdex_note.hide()
        dtc_card.body.addWidget(self.obdex_note)
        dtc_card.body.addWidget(self.dtc_table)
        self.dtc_empty = muted("Sin datos: conecta el vLinker FS.", dim=True)
        dtc_card.body.addWidget(self.dtc_empty)
        row.addWidget(dtc_card, 5)

        # --- Freeze frame ---------------------------------------------------------------
        ff_card = Card("Freeze frame")
        self.ff_trigger = Badge("—", "na")
        ff_card.header.addWidget(self.ff_trigger)
        self.ff_explain = QPushButton("Explicar con IA")
        self.ff_explain.setObjectName("Chip")
        self.ff_explain.clicked.connect(self.explain_freeze_frame)
        self.ff_explain.setEnabled(False)
        ff_card.header.addWidget(self.ff_explain)
        self.ff_table = _table(["Parámetro", "Valor"])
        ff_card.body.addWidget(self.ff_table)
        row.addWidget(ff_card, 3)

        # --- Monitores --------------------------------------------------------------------
        mon_card = Card("Monitores de emisiones")
        self.mon_summary = QLabel("")
        self.mon_summary.setObjectName("Dim")
        mon_card.header.addWidget(self.mon_summary)
        self.mon_refresh = QPushButton("↻ Volver a leer")
        self.mon_refresh.setObjectName("Chip")
        self.mon_refresh.setToolTip(
            "Vuelve a pedir a la ECU el estado de los monitores (y los códigos). Las pruebas las hace la "
            "propia ECU mientras manejas: la app no puede forzarlas. Maneja un ciclo completo (arranque en "
            "frío, ciudad y carretera) y vuelve a leer para ver cuáles pasaron a «Ready».")
        self.mon_refresh.clicked.connect(self._refresh_clicked)
        self.mon_refresh.setEnabled(False)
        mon_card.header.addWidget(self.mon_refresh)
        grid_host = QWidget()
        self.mon_grid = QGridLayout(grid_host)
        self.mon_grid.setContentsMargins(0, 0, 0, 0)
        self.mon_grid.setHorizontalSpacing(6)
        self.mon_grid.setVerticalSpacing(5)
        mon_card.body.addWidget(grid_host)
        self.since_cleared = muted("", dim=False)
        self.since_cleared.setWordWrap(True)
        self.since_cleared.hide()
        mon_card.body.addWidget(self.since_cleared)
        mon_card.body.addStretch(1)
        row.addWidget(mon_card, 3)

    # ------------------------------------------------------------------ datos
    def _show_since_cleared(self, report: DiagnosticReport) -> None:
        """Km, calentamientos y minutos de motor desde el último borrado de códigos o corte de batería."""
        values = report.since_cleared
        if not values:
            self.since_cleared.hide()
            return
        parts = []
        if 0x31 in values:
            parts.append(tr("{0} km").format(f"{values[0x31]:,.0f}"))
        if 0x30 in values:
            parts.append(tr("{0} calentamientos").format(f"{values[0x30]:.0f}"))
        if 0x4E in values:
            minutes = values[0x4E]
            parts.append(tr("{0} h {1} min de motor").format(int(minutes // 60), int(minutes % 60)))
        text = tr("Desde que se borraron los códigos (o se desconectó la batería): {0}.").format(" · ".join(parts))
        fresh = values.get(0x31, 1e9) < 50 or values.get(0x30, 1e9) < 5
        incomplete = report.readiness is not None and bool(report.readiness.incomplete)
        if fresh and incomplete:
            text += " " + tr("Es poco: es normal que los monitores sigan «Incomplete»; maneja unos días y vuelve a leer.")
        elif incomplete:
            text += " " + tr("Ya es bastante manejo: si alguno sigue «Incomplete», algo impide esa prueba "
                             "(un código pendiente, el termostato, el nivel de combustible para EVAP o la batería).")
        self.since_cleared.setText(text)
        self.since_cleared.setToolTip(tr("PIDs 0131 (distancia), 0130 (calentamientos) y 014E (tiempo) desde el "
                                         "último borrado de códigos. Un corte de batería también los reinicia."))
        self.since_cleared.show()

    def _refresh_clicked(self) -> None:
        self.set_busy(True)
        self.refresh_requested.emit()

    def set_busy(self, busy: bool, clearing: bool = False) -> None:
        """«Leyendo…»/«Borrando…» mientras la ECU responde: si los códigos no cambian, al menos cambia la hora."""
        self.refresh_button.setEnabled(not busy)
        self.refresh_button.setText("Leyendo…" if busy and not clearing else "Releer")
        self.mon_refresh.setEnabled(not busy and self._has_report)
        self.mon_refresh.setText("Leyendo…" if busy and not clearing else "↻ Volver a leer")
        self.clear_button.setEnabled(not busy and self._has_report)
        self.clear_button.setText("Borrando…" if clearing else "Borrar códigos")
        if busy:
            self.read_label.setText("")

    def show_read_error(self, message: str) -> None:
        self.set_busy(False)
        self.read_label.setText("No se pudo leer")
        self.read_label.setToolTip(message)

    def set_obdex(self, reports: list[EnrichedDTCReport]) -> None:
        """Ficha OBDex local (sin IA) en el tooltip de cada código y los grupos de códigos vinculados."""
        by_code = {r.code: r for r in reports}
        for row in range(self.dtc_table.rowCount()):
            code_item, desc_item = self.dtc_table.item(row, 0), self.dtc_table.item(row, 2)
            if code_item is None or desc_item is None:
                continue
            report = by_code.get(code_item.text())
            if report is None:
                continue
            oem_tip = f"<p style='color:#e0a030'>⚠ {OEM_WARNING}</p>" if report.manufacturer_specific else ""
            if report.info is None:
                if report.manufacturer_specific:
                    for item in (code_item, desc_item):
                        item.setToolTip(f"<b>{report.code}</b> — sin ficha genérica{oem_tip}")
                    if desc_item.text() == "Descripción no disponible":
                        desc_item.setText("Código del fabricante (ver manual de servicio)")
                continue
            info = report.info
            if desc_item.text() == "Descripción no disponible":
                desc_item.setText(info.title)
            if report.related_active:
                desc_item.setText(f"{desc_item.text()}  ⟷ {', '.join(report.related_active)}")
            severity = {"high": "alta", "medium": "media", "low": "baja"}[info.severity]
            causes = "".join(f"<li>{c}</li>" for c in info.top_causes(3))
            links = "".join(f"<li>{c}: {RELATION_LABELS.get(report.relation_types.get(c, 'related'), c)}</li>"
                            for c in report.related_active)
            tip = (f"<b>{info.code} — {info.title}</b><br>Severidad: {severity}{oem_tip}"
                   f"<br><br><b>Causas más probables</b><ul>{causes}</ul>"
                   + (f"<b>Vinculado en este escaneo</b><ul>{links}</ul>" if links else "")
                   + "<small>OBDex (CC0) · base local, sin IA</small>")
            for item in (code_item, desc_item):
                item.setToolTip(tip)
        lines = cluster_summaries(reports)
        oem = [r.code for r in reports if r.manufacturer_specific]
        if oem:
            lines.append(f"⚠ {', '.join(oem)}: código(s) del fabricante. El significado varía según marca, año y "
                         "módulo: crúzalo con freeze frame, STFT/LTFT y Mode 06/readiness.")
        self.obdex_note.setText("\n".join(lines))
        self.obdex_note.setVisible(bool(lines))

    def set_report(self, report: DiagnosticReport | None) -> None:
        self._has_report = report is not None
        self.set_busy(False)
        if report is not None:
            warnings = len(report.errors)
            self.read_label.setText(f"Leído {datetime.now():%H:%M:%S}" + (f" · {warnings} aviso(s)" if warnings else ""))
            self.read_label.setToolTip("\n".join(report.errors) if warnings else "Lectura completa de la ECU")
        else:
            self.read_label.setText("")
        self.dtc_table.setRowCount(0)
        self.ff_table.setRowCount(0)
        self.obdex_note.hide()
        while self.mon_grid.count():
            taken = self.mon_grid.takeAt(0)
            widget = taken.widget() if taken is not None else None
            if widget is not None:
                widget.deleteLater()
        if report is None:
            self.mil.set_state("na", "MIL —")
            self.dtc_empty.setText("Sin datos: conecta el vLinker FS.")
            self.dtc_empty.show()
            self.ff_trigger.set_state("na", "—")
            self.ff_explain.setEnabled(False)
            self.mon_summary.setText("")
            self.since_cleared.hide()
            return
        self._show_since_cleared(report)

        readiness = report.readiness
        if readiness is not None and readiness.mil_on:
            self.mil.set_state("crit", "● Active MIL", solid=True)
        elif readiness is not None:
            self.mil.set_state("ok", "MIL apagada")
        else:
            self.mil.set_state("na", "MIL ?")

        rows: list[tuple[DTCCode, str]] = [(d, d.kind) for d in report.stored + report.pending + report.permanent]
        for dtc, kind in rows:
            label, state = KIND_LABEL.get(kind, (kind, "warn"))
            r = self.dtc_table.rowCount()
            self.dtc_table.insertRow(r)
            self.dtc_table.setItem(r, 0, _item(dtc.code, STATE_FG[state], mono=True, bold=True))
            badge = Badge(label, state)
            holder = QWidget()
            layout = QHBoxLayout(holder)
            layout.setContentsMargins(4, 0, 4, 0)
            layout.addWidget(badge)
            self.dtc_table.setCellWidget(r, 1, holder)
            self.dtc_table.setItem(r, 2, _item(dtc.description or "Descripción no disponible"))
            self.dtc_table.setItem(r, 3, _item(dtc.ecu or "—", mono=True))
        if rows:
            self.dtc_empty.hide()
        else:
            self.dtc_empty.setText("✓ Sin DTCs almacenados, pendientes ni permanentes.")
            self.dtc_empty.show()
        if report.errors:
            self.dtc_empty.setText("Avisos de lectura: " + "; ".join(report.errors))
            self.dtc_empty.show()

        ff = report.freeze_frame
        if ff is not None and ff.readings:
            self.ff_trigger.set_state("warn", f"Disparado por {ff.trigger_dtc or '?'}")
            self.ff_explain.setEnabled(True)
            for reading in ff.readings:
                r = self.ff_table.rowCount()
                self.ff_table.insertRow(r)
                self.ff_table.setItem(r, 0, _item(reading.name))
                self.ff_table.setItem(r, 1, _item(f"{reading.value:g} {reading.unit}".strip(), mono=True))
        else:
            self.ff_trigger.set_state("na", "Sin freeze frame")
            self.ff_explain.setEnabled(False)

        if readiness is None:
            self.mon_summary.setText("0101 sin respuesta")
            return
        ready = len(readiness.ready)
        incomplete = len(readiness.incomplete)
        self.mon_summary.setText(f"{ready} listos · {incomplete} incompletos · encendido {readiness.ignition}")
        for i, monitor in enumerate(readiness.monitors):
            if not monitor.available:
                state, text = "na", "N/A"
            elif monitor.complete:
                state, text = "ok", "Ready"
            else:
                state, text = "warn", "Incomplete"
            cell = QWidget()
            cell_layout = QHBoxLayout(cell)
            cell_layout.setContentsMargins(0, 0, 0, 0)
            name = QLabel(monitor.name)
            name.setStyleSheet(f"color:{STATE_FG['na'] if state == 'na' else '#E6E8EB'};")
            cell_layout.addWidget(name, 1)
            cell_layout.addWidget(Badge(text, state), 0, Qt.AlignmentFlag.AlignRight)
            self.mon_grid.addWidget(cell, i // 2, i % 2)
