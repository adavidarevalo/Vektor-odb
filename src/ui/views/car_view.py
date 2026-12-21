"""«Mi auto»: mantenimiento, seguimiento de códigos, batería, consumo por viaje y reporte para el taller.

Todo sale de la base de datos local; con el auto conectado se usa además el odómetro en vivo.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from PySide6.QtCore import QDate, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QGridLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ...analytics.fuel_economy import METHOD_LABELS, EconomyTrend, TripEconomy, trend, vehicle_trips
from ...models.vehicle import VehicleProfile
from ...services.dtc_history import HistoryAlert, history_alerts, timeline
from ...services.maintenance import MaintenanceService, MaintenanceStatus
from ...storage.database import Database
from ..state_bridge import TaskRunner
from ..theme import COLORS, STATE_FG, State
from ..widgets.common import Badge, Card, muted
from ..widgets.nhtsa_card import NHTSACard

DUE_STATE: dict[str, State] = {"vencido": "crit", "pronto": "warn", "ok": "ok", "sin_datos": "na"}
GRADE_STATE: dict[str, State] = {"bien": "ok", "atención": "warn", "mal": "crit", "sin_dato": "na"}
LEVEL_STATE: dict[str, State] = {"crit": "crit", "warn": "warn", "info": "na"}
SOURCE_NAMES = {"connect": "conexión", "refresh": "releer", "clear": "borrado", "module_scan": "módulos",
                "module_clear": "borrado en módulo"}


@dataclass
class CarData:
    maintenance: list[MaintenanceStatus] = field(default_factory=list)
    alerts: list[HistoryAlert] = field(default_factory=list)
    checks: list[dict[str, Any]] = field(default_factory=list)
    trips: list[TripEconomy] = field(default_factory=list)
    economy: EconomyTrend | None = None
    battery: list[dict[str, Any]] = field(default_factory=list)


def _table(columns: tuple[str, ...], rows: int = 6) -> QTableWidget:
    table = QTableWidget(0, len(columns))
    table.setHorizontalHeaderLabels(columns)
    table.verticalHeader().hide()
    table.verticalHeader().setDefaultSectionSize(24)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    table.setAlternatingRowColors(True)
    table.setShowGrid(False)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    table.horizontalHeader().setStretchLastSection(True)
    table.setMinimumHeight(28 + 24 * rows)
    return table


def _item(text: str, state: State | None = None) -> QTableWidgetItem:
    item = QTableWidgetItem(text)
    if state is not None and state != "neutral":
        item.setForeground(QColor(STATE_FG[state]))
    return item


class DoneDialog(QDialog):
    """Registrar un servicio hecho: km, fecha y nota."""

    def __init__(self, label: str, km: float | None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Registrar: {label}")
        form = QFormLayout(self)
        self.km = QDoubleSpinBox()
        self.km.setRange(0, 2_000_000)
        self.km.setDecimals(0)
        self.km.setSuffix(" km")
        self.km.setSpecialValueText("sin dato")
        self.km.setValue(km or 0)
        self.date = QDateEdit(QDate.currentDate())
        self.date.setCalendarPopup(True)
        self.notes = QLineEdit()
        self.notes.setPlaceholderText("Opcional: aceite 5W-30, taller, costo…")
        form.addRow("Odómetro", self.km)
        form.addRow("Fecha", self.date)
        form.addRow("Nota", self.notes)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def values(self) -> tuple[float | None, datetime, str | None]:
        d = self.date.date()
        when = datetime(d.year(), d.month(), d.day(), 12, 0).astimezone()
        return (self.km.value() or None), when, (self.notes.text().strip() or None)


class IntervalDialog(QDialog):
    def __init__(self, status: MaintenanceStatus, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Intervalo: {status.label}")
        form = QFormLayout(self)
        self.km = QSpinBox()
        self.km.setRange(0, 300_000)
        self.km.setSingleStep(1000)
        self.km.setSuffix(" km")
        self.km.setSpecialValueText("no aplica")
        self.km.setValue(int(status.interval_km or 0))
        self.months = QSpinBox()
        self.months.setRange(0, 120)
        self.months.setSuffix(" meses")
        self.months.setSpecialValueText("no aplica")
        self.months.setValue(status.interval_months or 0)
        form.addRow("Cada", self.km)
        form.addRow("o cada", self.months)
        form.addRow(muted("Usa los intervalos de tu manual del propietario (uso severo: más cortos).", dim=True))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def values(self) -> tuple[float | None, int | None]:
        return (float(self.km.value()) or None), (self.months.value() or None)


class CarView(QWidget):
    report_requested = Signal()
    battery_requested = Signal()
    status = Signal(str)

    def __init__(self, db: Database, runner: TaskRunner, parent: QWidget | None = None, offline: bool = False) -> None:
        super().__init__(parent)
        self._db = db
        self._runner = runner
        self._vin: str | None = None
        self._profile: VehicleProfile | None = None
        self._km: float | None = None
        self._data = CarData()

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(12)
        root.addWidget(self._build_header())
        grid = QGridLayout()
        grid.setSpacing(12)
        grid.addWidget(self._build_maintenance(), 0, 0)
        grid.addWidget(self._build_history(), 0, 1)
        grid.addWidget(self._build_battery(), 1, 0)
        grid.addWidget(self._build_fuel(), 1, 1)
        self.nhtsa = NHTSACard(db, runner, offline=offline)
        self.nhtsa.status.connect(self.status.emit)
        grid.addWidget(self.nhtsa, 2, 0, 1, 2)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        root.addLayout(grid, 1)

    # ------------------------------------------------------------------ construcción
    def _build_header(self) -> Card:
        card = Card("Mi auto")
        self.report_button = QPushButton("📄 Reporte PDF para el taller")
        self.report_button.setObjectName("Primary")
        self.report_button.clicked.connect(self.report_requested.emit)
        card.header.addWidget(self.report_button)
        self.title = QLabel("Conecta el auto una vez para que la app lo conozca.")
        self.title.setStyleSheet("font-size:13pt; font-weight:600;")
        card.body.addWidget(self.title)
        card.body.addWidget(muted(
            "El reporte junta en un PDF los códigos del motor y de los módulos, los monitores, las lecturas clave, "
            "la prueba de batería, el consumo, el mantenimiento y la última conclusión de la IA: para el mecánico "
            "o al comprar/vender el auto.", dim=True))
        return card

    def _build_maintenance(self) -> Card:
        card = Card("Mantenimiento")
        self.done_button = QPushButton("Registrar hecho…")
        self.done_button.clicked.connect(self._mark_done)
        self.interval_button = QPushButton("Cambiar intervalo…")
        self.interval_button.clicked.connect(self._edit_interval)
        card.header.addWidget(self.done_button)
        card.header.addWidget(self.interval_button)
        self.maint_table = _table(("Servicio", "Estado", "Cada", "Último"), rows=8)
        self.maint_table.doubleClicked.connect(lambda _i: self._mark_done())
        card.body.addWidget(self.maint_table)
        self.km_label = muted("", dim=True)
        card.body.addWidget(self.km_label)
        card.body.addWidget(muted("Intervalos genéricos de uso normal: ajústalos a tu manual. Doble clic en una fila "
                                  "para registrar que se hizo.", dim=True))
        return card

    def _build_history(self) -> Card:
        card = Card("Seguimiento de códigos")
        self.history_badge = Badge("—", "na")
        card.header.addWidget(self.history_badge)
        self.alerts_box = QLabel("")
        self.alerts_box.setWordWrap(True)
        self.alerts_box.setTextFormat(Qt.TextFormat.RichText)
        card.body.addWidget(self.alerts_box)
        self.history_table = _table(("Fecha", "Origen", "Códigos", "Monitores / módulos sin leer"), rows=6)
        card.body.addWidget(self.history_table)
        card.body.addWidget(muted("Cada conexión, «Releer», borrado y escaneo de módulos se guarda como revisión. "
                                  "Se avisa si aparece un código nuevo, si uno vuelve después de borrarlo o si un "
                                  "monitor no termina.", dim=True))
        return card

    def _build_battery(self) -> Card:
        card = Card("Batería y carga")
        self.battery_button = QPushButton("Iniciar prueba guiada…")
        self.battery_button.setObjectName("Primary")
        self.battery_button.clicked.connect(self.battery_requested.emit)
        card.header.addWidget(self.battery_button)
        self.battery_badge = Badge("sin pruebas", "na")
        card.header.addWidget(self.battery_badge)
        self.battery_table = _table(("Fecha", "Veredicto", "Reposo", "Arranque", "Ralentí", "2000 rpm"), rows=4)
        card.body.addWidget(self.battery_table)
        card.body.addWidget(muted("4 pasos con el adaptador conectado: reposo, arranque, ralentí y 2000 rpm. Mide el "
                                  "voltaje en el conector OBD (puede marcar unas décimas menos que en los bornes).",
                                  dim=True))
        return card

    def _build_fuel(self) -> Card:
        card = Card("Consumo por viaje")
        self.fuel_badge = Badge("—", "na")
        card.header.addWidget(self.fuel_badge)
        self.fuel_trend = muted("", dim=False)
        card.body.addWidget(self.fuel_trend)
        self.fuel_table = _table(("Sesión", "Fecha", "km", "km/L", "L/100 km", "Vel. media", "Tipo"), rows=6)
        card.body.addWidget(self.fuel_table)
        self.fuel_method = muted("Se calcula con las sesiones grabadas (● Grabar) de al menos 1 km.", dim=True)
        card.body.addWidget(self.fuel_method)
        return card

    # ------------------------------------------------------------------ datos
    def set_vehicle(self, vin: str | None, profile: VehicleProfile | None, km: float | None) -> None:
        self._vin, self._profile, self._km = vin, profile, km
        self.reload()
        self.nhtsa.set_vehicle(self._vin, self._profile)

    def set_history(self, alerts: list[HistoryAlert]) -> None:
        self._data.alerts = alerts
        self.reload()

    def reload(self) -> None:
        vin, profile, km, db = self._vin, self._profile, self._km, self._db
        if vin is None:
            last = next((s.vin for s in db.list_sessions(limit=50) if s.vin), None)
            if last is not None:
                self._vin, self._profile = last, db.get_vehicle(last)
                vin, profile = self._vin, self._profile
        if vin is None:
            self._set_enabled(False)
            self.nhtsa.set_vehicle(None, None)
            return
        self.nhtsa.set_vehicle(vin, profile)
        self._set_enabled(True)
        displacement = profile.displacement_l if profile else None

        def load() -> CarData:
            trips = vehicle_trips(db, vin, displacement)
            return CarData(MaintenanceService(db).status(vin, km), history_alerts(db, vin), timeline(db, vin, 30),
                           trips, trend(trips), db.battery_tests(vin, 10))

        self._runner.run(load, on_done=self._fill)

    def _set_enabled(self, enabled: bool) -> None:
        for w in (self.done_button, self.interval_button, self.report_button):
            w.setEnabled(enabled)

    def _fill(self, data: CarData) -> None:
        self._data = data
        p = self._profile
        name = p.display_name() if p else (self._vin or "")
        self.title.setText(name + (f"  ·  {self._km:,.0f} km".replace(",", ".") if self._km else ""))
        self.km_label.setText("Odómetro: " + (f"{self._km:,.0f} km".replace(",", ".") if self._km else
                                              "desconocido (calíbralo en el encabezado o escribe los km al registrar)"))
        # mantenimiento
        t = self.maint_table
        t.setRowCount(len(data.maintenance))
        for r, s in enumerate(data.maintenance):
            every = " / ".join(x for x in (f"{s.interval_km:,.0f} km".replace(",", ".") if s.interval_km else None,
                                             f"{s.interval_months} meses" if s.interval_months else None) if x)
            last = " · ".join(x for x in (f"{s.last_km:,.0f} km".replace(",", ".") if s.last_km else None,
                                            f"{s.last_date.astimezone():%Y-%m-%d}" if s.last_date else None) if x)
            cells = [_item(s.label), _item(s.text, DUE_STATE[s.state]), _item(every or "—"), _item(last or "—")]
            for c, cell in enumerate(cells):
                t.setItem(r, c, cell)
        # seguimiento
        crit = [a for a in data.alerts if a.level == "crit"]
        warn = [a for a in data.alerts if a.level == "warn"]
        if crit:
            self.history_badge.set_state("crit", f"{len(crit)} alerta(s)")
        elif warn:
            self.history_badge.set_state("warn", f"{len(warn)} aviso(s)")
        else:
            self.history_badge.set_state("ok" if data.checks else "na", "sin novedades" if data.checks else "—")
        self.alerts_box.setText("<br>".join(
            f"<span style='color:{STATE_FG[LEVEL_STATE[a.level]]}'>• {a.text}</span>" for a in data.alerts)
            or f"<span style='color:{COLORS.text_muted}'>Sin novedades entre las últimas revisiones.</span>")
        h = self.history_table
        h.setRowCount(len(data.checks))
        for r, check in enumerate(data.checks):
            codes = ", ".join(d.get("label", d["code"]) for d in check["dtcs"]) or "—"
            texts: list[str] = [f"{check['ts'].astimezone():%Y-%m-%d %H:%M}",
                                SOURCE_NAMES.get(check["source"], check["source"]), codes,
                                ", ".join(check["incomplete"]) or "—"]
            for col, text in enumerate(texts):
                h.setItem(r, col, _item(text, "crit" if col == 2 and check["dtcs"] else None))
        # batería
        b = self.battery_table
        b.setRowCount(len(data.battery))
        for r, test in enumerate(data.battery):
            items = {i["step"]: i for i in test["result"]["items"]}
            row_cells: list[tuple[str, State | None]] = [(f"{test['ts'].astimezone():%Y-%m-%d %H:%M}", None),
                                                         (test["result"]["summary"], GRADE_STATE[test["verdict"]])]
            for step in ("rest", "crank", "idle", "rev"):
                i = items.get(step)
                row_cells.append((f"{i['value']:.2f} V" if i and i["value"] is not None else "—",
                                  GRADE_STATE[i["grade"]] if i else None))
            for col, (text, st) in enumerate(row_cells):
                b.setItem(r, col, _item(text, st))
        if data.battery:
            latest_test = data.battery[0]
            self.battery_badge.set_state(GRADE_STATE[latest_test["verdict"]], latest_test["verdict"])
        else:
            self.battery_badge.set_state("na", "sin pruebas")
        # consumo
        f = self.fuel_table
        trips = list(reversed(data.trips[-15:]))
        f.setRowCount(len(trips))
        for r, trip in enumerate(trips):
            date = datetime.fromisoformat(trip.started_at).astimezone().strftime("%Y-%m-%d %H:%M") \
                if trip.started_at else ""
            for col, v in enumerate((f"#{trip.session_id}", date, f"{trip.distance_km:.1f}", f"{trip.km_per_l}",
                                     f"{trip.l_per_100km}", f"{trip.avg_speed_kmh:.0f} km/h", trip.kind)):
                f.setItem(r, col, _item(v))
        if data.economy is not None:
            state: State = "warn" if data.economy.alert else "ok"
            self.fuel_badge.set_state(state, f"{data.economy.latest.km_per_l} km/L")
            self.fuel_trend.setText(data.economy.text)
            self.fuel_trend.setStyleSheet(f"color:{STATE_FG[state]};")
        elif data.trips:
            self.fuel_badge.set_state("info", f"{data.trips[-1].km_per_l} km/L")
            self.fuel_trend.setText("Con 4 viajes o más se compara el último contra los anteriores.")
            self.fuel_trend.setStyleSheet("")
        else:
            self.fuel_badge.set_state("na", "—")
            no_disp = self._profile is not None and not self._profile.displacement_l
            self.fuel_trend.setText("Sin viajes con datos suficientes." + (
                " Falta la cilindrada del auto para estimar el consumo." if no_disp else ""))
            self.fuel_trend.setStyleSheet("")
        methods = sorted({t.method for t in data.trips})
        if methods:
            self.fuel_method.setText("Método: " + ", ".join(METHOD_LABELS[m] for m in methods) + (
                ". El estimado por MAP sirve para comparar viajes (±15 %), no como cifra exacta."
                if "map_estimate" in methods else "."))

    # ------------------------------------------------------------------ acciones
    def _selected(self) -> MaintenanceStatus | None:
        row = self.maint_table.currentRow()
        if row < 0 or row >= len(self._data.maintenance):
            QMessageBox.information(self, "Mantenimiento", "Elige primero un servicio de la tabla.")
            return None
        return self._data.maintenance[row]

    def _mark_done(self) -> None:
        status = self._selected()
        if status is None:
            return
        dialog = DoneDialog(status.label, self._km, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        km, when, notes = dialog.values()
        MaintenanceService(self._db).mark_done(status.item_id, km, when, notes)
        self.status.emit(f"Registrado: {status.label}")
        self.reload()

    def _edit_interval(self) -> None:
        status = self._selected()
        if status is None or self._vin is None:
            return
        dialog = IntervalDialog(status, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        km, months = dialog.values()
        MaintenanceService(self._db).set_interval(self._vin, status.kind, status.label, km, months)
        self.reload()
