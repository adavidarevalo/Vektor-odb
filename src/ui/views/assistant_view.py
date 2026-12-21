"""Vista «Asistente»: llantas/TPMS y velocidades de rueda, salud de la transmisión y asistente por síntoma.

Usa los DIDs del perfil activo (propio u OBDb) reconocidos por rol y las lecturas estándar de Mode 01. Se
redibuja como mucho una vez por segundo: las lecturas llegan mucho más seguido y redibujar en cada una
congelaba la interfaz con perfiles grandes.
"""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ...analytics.symptoms import PID_LABELS, SYMPTOMS, Symptom
from ...analytics.wheels_transmission import (
    POSITION_LABELS,
    POSITIONS,
    Finding,
    RoleValue,
    TransmissionThresholds,
    analyze_transmission,
    analyze_wheels,
    origin_label,
    pick_roles,
)
from ...models.telemetry import PIDReading
from ...obd.module_scan import ModuleScanResult
from ...services.diagnostics import DiagnosticReport
from ..state_bridge import ExtendedState
from ..theme import COLORS, STATE_FG, State, mono_font
from ..widgets.common import ButtonSpinner, Card, KpiCard, muted

_LEVEL_STATE: dict[str, State] = {"ok": "ok", "info": "neutral", "warn": "warn", "crit": "crit"}
_LEVEL_ICON = {"ok": "✓", "info": "ℹ", "warn": "⚠", "crit": "✖"}
_ROLE_LABELS = {
    "atf_temp": "Temperatura ATF", "gear": "Marcha actual", "gear_commanded": "Marcha comandada",
    "tc_slip": "Deslizamiento del convertidor", "oil_temp": "Temperatura de aceite de motor",
    "battery_voltage": "Voltaje de batería (módulo)", "battery_soc": "Carga de batería",
    "vehicle_speed": "Velocidad (módulo)", "engine_rpm": "RPM (módulo)",
}
for _p in POSITIONS:
    _ROLE_LABELS[f"tire_pressure_{_p}"] = f"Presión {POSITION_LABELS[_p].lower()}"
    _ROLE_LABELS[f"tire_temp_{_p}"] = f"Temperatura llanta {POSITION_LABELS[_p].lower()}"
    _ROLE_LABELS[f"wheel_speed_{_p}"] = f"Velocidad de rueda {POSITION_LABELS[_p].lower()}"
FAST_ROLES = ("atf_temp", "gear", "gear_commanded", "tc_slip") + tuple(f"wheel_speed_{p}" for p in POSITIONS)


def findings_html(findings: list[Finding]) -> str:
    rows = []
    for f in findings:
        color = STATE_FG[_LEVEL_STATE[f.level]]
        detail = f"<br><span style='color:{COLORS.text_dim}'>{f.detail}</span>" if f.detail else ""
        rows.append(f"<p style='margin:0 0 6px 0'><span style='color:{color}'><b>{_LEVEL_ICON[f.level]} "
                    f"{f.title}</b></span>{detail}</p>")
    return "".join(rows)


class _TireCard(Card):
    def __init__(self, position: str) -> None:
        super().__init__(POSITION_LABELS[position])
        self.pressure = QLabel("—")
        self.pressure.setFont(mono_font(22, bold=True))
        self.body.addWidget(self.pressure)
        self.temp = muted("Temperatura —")
        self.speed = muted("Rueda —")
        self.origin = muted("", dim=True)
        self.origin.setWordWrap(True)
        for w in (self.temp, self.speed, self.origin):
            self.body.addWidget(w)

    def set_values(self, pressure: RoleValue | None, temp: RoleValue | None, speed: RoleValue | None,
                   state: State) -> None:
        if pressure is None:
            self.pressure.setText("—")
        elif pressure.value is None:
            self.pressure.setText("sin dato" if pressure.reading is not None else "…")
        else:
            self.pressure.setText(f"{pressure.value:g} {pressure.did.unit}")
        self.pressure.setStyleSheet(f"color: {STATE_FG[state]};")
        self.temp.setText(f"Temperatura {temp.value:g} {temp.did.unit}" if temp and temp.value is not None
                          else "Temperatura —")
        self.speed.setText(f"Rueda {speed.value:.1f} {speed.did.unit}" if speed and speed.value is not None
                           else "Rueda —")
        origins = sorted({r.origin for r in (pressure, temp, speed) if r is not None})
        self.origin.setText(" · ".join(origins))
        tip = [f"{_ROLE_LABELS.get(r.role, r.role)}: {r.did.name} ({r.did.target_module} "
               f"{r.did.mode} {r.did.did})" for r in (pressure, temp, speed) if r is not None]
        self.setToolTip("\n".join(tip))


class AssistantView(QWidget):
    read_now = Signal()
    ai_requested = Signal(str)            # pregunta para el copiloto (adjunta el snapshot en vivo)
    fast_keys_changed = Signal(object)    # list[str]: DIDs a leer cada segundo (vacío = como el perfil)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Root")
        self._state = ExtendedState()
        self._verifications: dict[str, str] = {}
        self._latest: dict[str, PIDReading] = {}
        self._report: DiagnosticReport | None = None
        self._scan: ModuleScanResult | None = None
        self._connected = False
        self._roles: dict[str, RoleValue] = {}
        self.thresholds = TransmissionThresholds()
        self._dirty = True
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._refresh_if_dirty)
        self._timer.start()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(12)
        controls = Card("Asistente de diagnóstico")
        top = QHBoxLayout()
        self.read_button = QPushButton("Leer ahora")
        self.read_button.setObjectName("Primary")
        self.read_button.clicked.connect(self.read_now.emit)
        self.read_spinner = ButtonSpinner(self.read_button,
                                          lambda: self._connected and self._state.match is not None)
        top.addWidget(self.read_button)
        self.fast_check = QCheckBox("Leer transmisión y ruedas cada segundo")
        self.fast_check.setToolTip("Sólo estas señales; el resto del perfil sigue cada ~10 s. Usa más el bus: "
                                   "desactívalo si la telemetría se pone lenta.")
        self.fast_check.toggled.connect(lambda _on: self._emit_fast_keys())
        top.addWidget(self.fast_check)
        top.addStretch(1)
        self.source_label = muted("", dim=True)
        self.source_label.setWordWrap(True)
        controls.header.addWidget(self.source_label)
        controls.body.addLayout(top)
        layout.addWidget(controls)
        self.tabs = QTabWidget()
        self.tabs.setObjectName("SectionTabs")        # mismas pestañas que Módulos y Monitor CAN
        self.tabs.setDocumentMode(True)
        self.tabs.tabBar().setDrawBase(False)
        self.tabs.addTab(self._build_wheels(), "Ruedas y TPMS")
        self.tabs.addTab(self._build_transmission(), "Transmisión")
        self.tabs.addTab(self._build_symptoms(), "Por síntoma")
        self.tabs.currentChanged.connect(lambda _i: self._refresh())
        layout.addWidget(self.tabs, 1)
        self.set_connected(False)

    # ------------------------------------------------------------------ construcción
    def _build_wheels(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 12, 0, 0)
        v.setSpacing(12)
        self.wheels_hint = muted("", dim=True)
        self.wheels_hint.setWordWrap(True)
        tires = Card("Presión y temperatura de llantas")
        tires.body.addWidget(self.wheels_hint)
        grid = QGridLayout()
        grid.setSpacing(10)
        self.tire_cards = {p: _TireCard(p) for p in POSITIONS}
        car = QLabel("▲ frente\n\n┌───┐\n│   │\n│   │\n└───┘")
        car.setAlignment(Qt.AlignmentFlag.AlignCenter)
        car.setFont(mono_font(12))
        car.setStyleSheet(f"color: {COLORS.text_dim};")
        grid.addWidget(self.tire_cards["fl"], 0, 0)
        grid.addWidget(car, 0, 1, 2, 1)
        grid.addWidget(self.tire_cards["fr"], 0, 2)
        grid.addWidget(self.tire_cards["rl"], 1, 0)
        grid.addWidget(self.tire_cards["rr"], 1, 2)
        grid.setColumnStretch(0, 2)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(2, 2)
        tires.body.addLayout(grid)
        v.addWidget(tires)
        card = Card("Hallazgos")
        self.wheels_findings = QLabel("")
        self.wheels_findings.setWordWrap(True)
        self.wheels_findings.setTextFormat(Qt.TextFormat.RichText)
        card.body.addWidget(self.wheels_findings)
        v.addWidget(card)
        v.addWidget(muted("Las presiones de OBDb son comunitarias: confirma con manómetro y calibra la señal en "
                          "«Módulos / DIDs» (doble clic en la fila) para que pase a «verificada en este auto».",
                          dim=True))
        v.addStretch(1)
        return page

    def _build_transmission(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 12, 0, 0)
        v.setSpacing(12)
        self.trans_hint = muted("", dim=True)
        self.trans_hint.setWordWrap(True)
        live = Card("Estado de la transmisión")
        live.body.addWidget(self.trans_hint)
        row = QGridLayout()
        row.setSpacing(10)
        self.atf_kpi = KpiCard("Temperatura ATF", "°C")
        self.gear_kpi = KpiCard("Marcha actual / comandada")
        self.slip_kpi = KpiCard("Deslizamiento convertidor", "rpm")
        self.speed_kpi = KpiCard("Velocidad · RPM")
        for i, kpi in enumerate((self.atf_kpi, self.gear_kpi, self.slip_kpi, self.speed_kpi)):
            row.addWidget(kpi, i // 2, i % 2)               # 2×2: cabe con el copiloto abierto
        live.body.addLayout(row)
        v.addWidget(live)
        card = Card("Hallazgos")
        self.trans_findings = QLabel("")
        self.trans_findings.setWordWrap(True)
        self.trans_findings.setTextFormat(Qt.TextFormat.RichText)
        card.body.addWidget(self.trans_findings)
        v.addWidget(card)
        self.trans_thresholds = muted("", dim=True)
        self.trans_thresholds.setWordWrap(True)
        card.body.addWidget(self.trans_thresholds)
        v.addStretch(1)
        return page

    def _build_symptoms(self) -> QWidget:
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 12, 0, 0)
        v.setSpacing(12)
        picker = Card("Síntoma y señales relacionadas")
        row = QHBoxLayout()
        row.addWidget(QLabel("Síntoma"))
        self.symptom_combo = QComboBox()
        for s in SYMPTOMS:
            self.symptom_combo.addItem(s.title, s.id)
        self.symptom_combo.currentIndexChanged.connect(lambda _i: self._refresh())
        row.addWidget(self.symptom_combo, 1)
        self.ask_button = QPushButton("⚡ Preguntar al copiloto con este contexto")
        self.ask_button.clicked.connect(self._ask)
        row.addWidget(self.ask_button)
        picker.body.addLayout(row)
        self.symptom_summary = muted("", dim=True)
        self.symptom_summary.setWordWrap(True)
        picker.body.addWidget(self.symptom_summary)
        self.symptom_table = QTableWidget(0, 5)
        self.symptom_table.setHorizontalHeaderLabels(["Señal", "Valor", "Unidad", "Origen", "Estado"])
        self.symptom_table.verticalHeader().hide()
        self.symptom_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        header = self.symptom_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.symptom_table.setMinimumHeight(180)
        picker.body.addWidget(self.symptom_table, 1)
        v.addWidget(picker, 2)
        bottom = QHBoxLayout()
        codes = Card("Códigos relacionados")
        self.symptom_codes = QLabel("")
        self.symptom_codes.setWordWrap(True)
        self.symptom_codes.setTextFormat(Qt.TextFormat.RichText)
        codes.body.addWidget(self.symptom_codes)
        codes.body.addStretch(1)
        bottom.addWidget(codes, 1)
        checks = Card("Pruebas físicas sugeridas")
        self.symptom_checks = QLabel("")
        self.symptom_checks.setWordWrap(True)
        self.symptom_checks.setTextFormat(Qt.TextFormat.RichText)
        checks.body.addWidget(self.symptom_checks)
        checks.body.addStretch(1)
        bottom.addWidget(checks, 2)
        v.addLayout(bottom, 1)
        return page

    # ------------------------------------------------------------------ estado entrante
    def set_connected(self, connected: bool) -> None:
        self._connected = connected
        self.read_button.setEnabled(connected and self._state.match is not None and not self.read_spinner.active)
        self._dirty = True

    def set_extended(self, state: ExtendedState, verifications: dict[str, str]) -> None:
        self._state, self._verifications = state, dict(verifications)
        self.read_button.setEnabled(self._connected and state.match is not None and not self.read_spinner.active)
        self._dirty = True

    def set_latest(self, latest: dict[str, PIDReading]) -> None:
        self._latest = latest
        self._dirty = True

    def set_report(self, report: DiagnosticReport | None) -> None:
        self._report = report
        self._dirty = True

    def set_module_scan(self, result: ModuleScanResult | None) -> None:
        self._scan = result
        self._dirty = True

    def set_atf_threshold(self, warn_c: float) -> None:
        self.thresholds = TransmissionThresholds(atf_warn_c=warn_c, atf_crit_c=max(warn_c + 10, 120.0))
        self._dirty = True

    # ------------------------------------------------------------------ lógica
    def _refresh_if_dirty(self) -> None:
        if self._dirty and self.isVisible():
            self._refresh()

    def _speed(self) -> float | None:
        reading = self._latest.get("010D")
        if reading is not None:
            return reading.value
        role = self._roles.get("vehicle_speed")
        return role.value if role else None

    def _refresh(self) -> None:
        self._dirty = False
        match = self._state.match
        dids = match.usable_dids if match else []
        self._roles = pick_roles(dids, self._state.readings, self._verifications)
        self.source_label.setText(f"Perfil: {match.spec.name}" if match else "Sin perfil de DIDs")
        index = self.tabs.currentIndex()
        if index == 0:
            self._refresh_wheels()
        elif index == 1:
            self._refresh_transmission()
        else:
            self._refresh_symptom()

    def _refresh_wheels(self) -> None:
        report = analyze_wheels(self._roles, self._speed())
        if not report.has_tpms and not report.has_wheel_speeds:
            self.wheels_hint.setText("El perfil activo no tiene señales de llantas ni de velocidad de rueda. Descarga "
                                     "el perfil de OBDb de tu modelo en «Módulos / DIDs» o agrégalas a tu perfil.")
        else:
            self.wheels_hint.setText("Cada valor sale de la versión del DID que contestó en este auto; pasa el mouse "
                                     "sobre una llanta para ver de dónde viene.")
        worst: dict[str, State] = {}
        order = {"ok": 0, "info": 0, "warn": 1, "crit": 2}
        for f in report.findings:
            if f.position and order[f.level] >= order.get(str(worst.get(f.position, "ok")), 0):
                worst[f.position] = _LEVEL_STATE[f.level]
        for pos, card in self.tire_cards.items():
            card.set_values(self._roles.get(f"tire_pressure_{pos}"), self._roles.get(f"tire_temp_{pos}"),
                      self._roles.get(f"wheel_speed_{pos}"), worst.get(pos, "neutral"))
        self.wheels_findings.setText(findings_html(report.findings) or "—")

    def _refresh_transmission(self) -> None:
        speed = self._speed()
        report = analyze_transmission(self._roles, speed, self.thresholds)
        self.trans_hint.setText("" if report.available else
                                "El perfil activo no tiene señales de la transmisión. Descarga el perfil de OBDb de tu "
                                "modelo en «Módulos / DIDs».")
        atf = self._roles.get("atf_temp")
        if report.atf_c is None:
            self.atf_kpi.set_value("—", "na")
        else:
            state: State = ("crit" if report.atf_c >= self.thresholds.atf_crit_c else
                            "warn" if report.atf_c >= self.thresholds.atf_warn_c else "ok")
            self.atf_kpi.set_value(f"{report.atf_c:.0f}", state, atf.origin if atf else "")
        gear = "—" if report.gear is None else f"{report.gear:g}"
        commanded = "—" if report.gear_commanded is None else f"{report.gear_commanded:g}"
        self.gear_kpi.set_value(f"{gear} / {commanded}", "neutral",
                                self._roles["gear"].origin if "gear" in self._roles else "")
        slip_role = self._roles.get("tc_slip")
        self.slip_kpi.set_value("—" if report.slip_rpm is None else f"{report.slip_rpm:.0f}", "neutral",
                                slip_role.origin if slip_role else "")
        rpm = self._latest.get("010C")
        self.speed_kpi.set_value(f"{'—' if speed is None else f'{speed:.0f}'} km/h · "
                                 f"{'—' if rpm is None else f'{rpm.value:.0f}'}", "neutral", "OBD-II estándar")
        self.trans_findings.setText(findings_html(report.findings) or "—")
        t = self.thresholds
        self.trans_thresholds.setText(f"Umbrales: ATF alta ≥ {t.atf_warn_c:.0f} °C, crítica ≥ {t.atf_crit_c:.0f} °C "
                                      f"(Configuración › Alertas); convertidor en crucero ≥ {t.cruise_kmh:.0f} km/h "
                                      f"debería deslizar < {t.slip_lockup_rpm:.0f} rpm.")

    def current_symptom(self) -> Symptom:
        sid = self.symptom_combo.currentData()
        return next((s for s in SYMPTOMS if s.id == sid), SYMPTOMS[0])

    def _symptom_rows(self, s: Symptom) -> list[tuple[str, str, str, str, str, State]]:
        rows: list[tuple[str, str, str, str, str, State]] = []
        for key in s.pids:
            label, unit = PID_LABELS.get(key, (key, ""))
            reading = self._latest.get(key)
            if reading is None:
                rows.append((label, "—", unit, origin_label(None), "sin lectura", "na"))
            else:
                rows.append((label, f"{reading.value:g}", reading.unit or unit, origin_label(None), "OK", "ok"))
        for role in s.roles:
            rv = self._roles.get(role)
            if rv is None:
                continue
            label = _ROLE_LABELS.get(role, role)
            if rv.value is not None:
                rows.append((label, f"{rv.value:g}", rv.did.unit, rv.origin, "OK", "ok"))
            else:
                status = rv.reading.status.upper().replace("_", " ") if rv.reading else "sin leer"
                rows.append((label, "—", rv.did.unit, rv.origin, status, "na" if rv.reading is None else "warn"))
        return rows

    def _symptom_codes(self, s: Symptom) -> list[str]:
        out: list[str] = []
        if self._report is not None:
            engine_related = any(w in ("ECM", "Motor") for w in s.module_words)
            for d in self._report.stored + self._report.pending:
                if engine_related or any(d.code.startswith(p) for p in s.dtc_prefixes):
                    out.append(f"{d.code} ({d.kind}) · motor/OBD-II{': ' + d.description if d.description else ''}")
        if self._scan is not None:
            for entry, dtc in self._scan.dtcs:
                related = any(w.lower() in entry.name.lower() for w in s.module_words) or any(
                    dtc.code.startswith(p) for p in s.dtc_prefixes)
                if related:
                    out.append(f"{dtc.label} · {entry.name} ({entry.tx})"
                               + (f": {dtc.description}" if dtc.description else ""))
        return out

    def _refresh_symptom(self) -> None:
        s = self.current_symptom()
        self.symptom_summary.setText(s.summary)
        rows = self._symptom_rows(s)
        self.symptom_table.setUpdatesEnabled(False)
        self.symptom_table.setRowCount(len(rows))
        for r, (label, value, unit, origin, status, state) in enumerate(rows):
            for c, text in enumerate((label, value, unit, origin, status)):
                item = QTableWidgetItem(text)
                if c == 1:
                    item.setFont(mono_font(10.5, bold=True))
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if c == 3:
                    item.setForeground(QColor(COLORS.ok if origin.startswith("verificada") else
                                              COLORS.warn if "sin verificar" in origin else COLORS.text_dim))
                if c == 4:
                    item.setForeground(QColor(STATE_FG[state]))
                self.symptom_table.setItem(r, c, item)
        self.symptom_table.resizeColumnsToContents()
        self.symptom_table.setUpdatesEnabled(True)
        codes = self._symptom_codes(s)
        if codes:
            self.symptom_codes.setText("<br>".join(codes))
        elif self._scan is None:
            self.symptom_codes.setText("Sin escaneo de módulos en esta conexión: usa «Escanear módulos» en "
                                       "«Módulos / DIDs» para ver los códigos de "
                                       + ", ".join(dict.fromkeys(w for w in s.module_words if w[0].isupper())) + ".")
        else:
            self.symptom_codes.setText(f"Ningún código relacionado ({datetime.now():%H:%M}).")
        self.symptom_checks.setText("<ol style='margin-left:-20px'>" + "".join(f"<li>{c}</li>" for c in s.checks)
                                    + "</ol>")

    def _ask(self) -> None:
        s = self.current_symptom()
        rows = self._symptom_rows(s)
        lines = [f"- {label}: {value} {unit} [{origin}]" for label, value, unit, origin, status, _ in rows
                 if value != "—"]
        codes = self._symptom_codes(s)
        context = "\n".join(lines) if lines else "(sin lecturas todavía)"
        question = (f"Síntoma: {s.title}. {s.question}\n\nLecturas agrupadas por el asistente (origen entre "
                    f"corchetes):\n{context}\n\nCódigos relacionados: {', '.join(codes) if codes else 'ninguno'}.")
        self.ai_requested.emit(question)

    def fast_keys(self) -> list[str]:
        if not self.fast_check.isChecked():
            return []
        match = self._state.match
        roles = pick_roles(match.usable_dids if match else [], self._state.readings, self._verifications)
        return sorted({roles[r].did.key for r in FAST_ROLES if r in roles})

    def _emit_fast_keys(self) -> None:
        self.fast_keys_changed.emit(self.fast_keys())
