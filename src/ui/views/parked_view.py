"""Vista "Parked / Diagnostics": KPIs adaptados al vehículo, gráficas multiescala y DTCs."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QPushButton, QSplitter, QVBoxLayout, QWidget

from ...models.telemetry import PIDReading
from ...models.vehicle import ECUCapabilities
from ...obd.decoders import FUEL_SYSTEM_STATUS
from ...services.diagnostics import DiagnosticReport
from ...services.session_logger import VOLTAGE_KEY
from ..state_bridge import RecordingInfo, StateBridge
from ..theme import State
from ..widgets.common import Badge, Card, KpiCard
from ..widgets.dtc_readiness_panel import DtcReadinessPanel
from ..widgets.multi_series_plot import (
    DEFAULT_SIGNALS,
    MultiSeriesPlot,
    SignalInfo,
    available_signals,
    panels_for,
)
from ..widgets.signal_picker import SignalPickerDialog

CLOSED_LOOP_BITS = {0x02, 0x10}


def trim_state(total: float) -> State:
    return "ok" if abs(total) <= 10 else "warn" if abs(total) <= 20 else "crit"


def voltage_state(volts: float, engine_running: bool) -> tuple[State, str]:
    if engine_running:
        if volts < 13.2:
            return "warn", "Carga baja (< 13.2 V)"
        if volts > 15.0:
            return "crit", "Sobrecarga (> 15.0 V)"
        return "ok", "Alternador cargando"
    if volts < 12.2:
        return "warn", "Batería baja en reposo"
    return "ok", "Batería en reposo"


def loop_text(code: float) -> tuple[str, State, str]:
    value = int(code)
    description = FUEL_SYSTEM_STATUS.get(value, f"Estado {value}")
    if value in CLOSED_LOOP_BITS:
        return "Closed", "ok" if value == 0x02 else "warn", description
    return "Open", "warn" if value in {0x01, 0x04} else "crit", description


class ParkedView(QWidget):
    refresh_diagnostics = Signal()
    clear_dtcs_requested = Signal()
    explain_freeze_frame = Signal()
    record_toggled = Signal(bool)
    modules_requested = Signal()
    report_requested = Signal()
    signals_changed = Signal(list)        # claves elegidas para la gráfica (para guardarlas)

    PLOT_WINDOW_S = 120.0

    def __init__(self, bridge: StateBridge, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._bridge = bridge
        self._caps: ECUCapabilities | None = None
        self._signals: list[str] = list(DEFAULT_SIGNALS)
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        kpis = QHBoxLayout()
        kpis.setSpacing(10)
        self.kpi_voltage = KpiCard("Voltaje / carga", "V")
        self.kpi_ect = KpiCard("Refrigerante (ECT)", "°C")
        self.kpi_trim_b1 = KpiCard("Total fuel trim B1", "%")
        self.kpi_trim_b2 = KpiCard("Total fuel trim B2", "%")
        self.kpi_rpm = KpiCard("RPM / carga", "rpm")
        self.kpi_loop = KpiCard("Lazo de combustible", "")
        for card in (self.kpi_voltage, self.kpi_ect, self.kpi_trim_b1, self.kpi_trim_b2, self.kpi_rpm, self.kpi_loop):
            kpis.addWidget(card)
        root.addLayout(kpis)

        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setChildrenCollapsible(False)
        plot_card = Card("Telemetría en vivo · escalas separadas")
        self.sampling_badge = Badge("sin muestreo", "na")
        plot_card.header.addWidget(self.sampling_badge)
        self.record_button = QPushButton("● Grabar en SQLite")
        self.record_button.setCheckable(True)
        self.record_button.toggled.connect(self.record_toggled)
        plot_card.header.addWidget(self.record_button)
        self.signals_button = QPushButton("📈 Señales…")
        self.signals_button.setToolTip("Elegir qué sensores se grafican (O2, MAF, avance, temperaturas…)")
        self.signals_button.clicked.connect(self.choose_signals)
        plot_card.header.insertWidget(1, self.signals_button)        # junto al título: siempre visible
        self.plot = MultiSeriesPlot(panels_for(self._signals))
        self.plot.setMinimumHeight(300)
        plot_card.body.addWidget(self.plot)
        splitter.addWidget(plot_card)
        self.dtc_panel = DtcReadinessPanel()
        self.dtc_panel.setMinimumHeight(200)
        self.dtc_panel.refresh_requested.connect(self.refresh_diagnostics)
        self.dtc_panel.clear_requested.connect(self.clear_dtcs_requested)
        self.dtc_panel.explain_freeze_frame.connect(self.explain_freeze_frame)
        self.dtc_panel.modules_requested.connect(self.modules_requested)
        self.dtc_panel.report_requested.connect(self.report_requested)
        splitter.addWidget(self.dtc_panel)
        splitter.setSizes([520, 260])
        root.addWidget(splitter, 1)
        self.set_capabilities(None)

    # ------------------------------------------------------------------ señales de la gráfica
    @property
    def selected_signals(self) -> list[str]:
        return list(self._signals)

    def catalog(self) -> list[SignalInfo]:
        supported = None if self._caps is None else set(self._caps.mode01)
        extra = {k: (r.name, r.unit) for k, r in self._bridge.latest.items() if k.startswith("X:")}
        return available_signals(supported, extra)

    def set_signals(self, keys: list[str], emit: bool = False) -> None:
        self._signals = list(dict.fromkeys(keys))
        self.plot.set_panels(panels_for(self._signals, {s.key: s for s in self.catalog()}))
        if self._bridge.history:
            self.plot.update_data({k: list(v) for k, v in self._bridge.history.items()}, x_window=self.PLOT_WINDOW_S)
        if emit:
            self.signals_changed.emit(self.selected_signals)

    def choose_signals(self) -> None:
        dialog = SignalPickerDialog(self.catalog(), self._signals, self._caps is not None, self)
        if dialog.exec() == SignalPickerDialog.DialogCode.Accepted:
            self.set_signals(dialog.selection(), emit=True)

    # ------------------------------------------------------------------ capacidades del vehículo
    def set_capabilities(self, caps: ECUCapabilities | None) -> None:
        self._caps = caps
        if caps is None:
            self.plot.set_supported(None)
            for card in (self.kpi_voltage, self.kpi_ect, self.kpi_trim_b1, self.kpi_trim_b2, self.kpi_rpm,
                         self.kpi_loop):
                card.set_value("—", "neutral", "Sin conexión")
            return
        supported = {f"01{pid:02X}" for pid in caps.mode01} | {VOLTAGE_KEY}
        self.set_signals(self._signals)          # títulos y agrupación según lo que este auto tiene
        self.plot.set_supported(supported)
        self.kpi_trim_b2.setVisible(caps.supports(0x08) or caps.supports(0x09))
        for card, pids, reason in (
            (self.kpi_ect, (0x05,), "La ECU no reporta 0105"),
            (self.kpi_trim_b1, (0x06, 0x07), "Sin 0106/0107"),
            (self.kpi_rpm, (0x0C,), "La ECU no reporta 010C"),
        ):
            if not all(caps.supports(p) for p in pids):
                card.set_na(reason)
            else:
                card.set_value("—", "neutral", "Esperando lecturas…")
        if not caps.supports(0x03):
            self.kpi_loop.set_na("0103 no soportado; ver variación de STFT")
        else:
            self.kpi_loop.set_value("—", "neutral", "Esperando lecturas…")
        self.kpi_voltage.set_value("—", "neutral", "Esperando AT RV…")

    # ------------------------------------------------------------------ datos en vivo
    def update_readings(self, latest: dict[str, PIDReading]) -> None:
        if self._caps is None:
            return
        rpm = latest.get("010C")
        running = rpm is not None and rpm.value > 400
        volt = latest.get(VOLTAGE_KEY) or latest.get("0142")
        if volt is not None:
            state, detail = voltage_state(volt.value, running)
            self.kpi_voltage.set_value(f"{volt.value:.2f}", state, detail)
        ect = latest.get("0105")
        if ect is not None:
            state = "crit" if ect.value > 105 else "ok" if ect.value >= 80 else "warn"
            detail = "Temperatura operativa" if state == "ok" else ("Motor frío / calentando" if state == "warn"
                                                                    else "Sobrecalentamiento")
            self.kpi_ect.set_value(f"{ect.value:.0f}", state, detail)
        for card, stft_key, ltft_key in ((self.kpi_trim_b1, "0106", "0107"), (self.kpi_trim_b2, "0108", "0109")):
            stft, ltft = latest.get(stft_key), latest.get(ltft_key)
            if stft is not None and ltft is not None:
                total = stft.value + ltft.value
                card.set_value(f"{total:+.1f}", trim_state(total),
                               f"STFT {stft.value:+.1f} · LTFT {ltft.value:+.1f}")
        if rpm is not None:
            load = latest.get("0104")
            self.kpi_rpm.set_value(f"{rpm.value:,.0f}", "neutral",
                                   f"Carga {load.value:.0f} %" if load is not None else "Carga N/A")
        status = latest.get("0103")
        if status is not None:
            text, state, description = loop_text(status.value)
            self.kpi_loop.set_value(text, state, description)
        history = {k: list(v) for k, v in self._bridge.history.items()}
        self.plot.update_data(history, x_window=self.PLOT_WINDOW_S)

    def set_report(self, report: DiagnosticReport | None) -> None:
        self.dtc_panel.set_report(report)

    def show_diagnostics_error(self, message: str) -> None:
        self.dtc_panel.show_read_error(message)

    def set_recording(self, rec: RecordingInfo) -> None:
        if rec.sampling:
            self.sampling_badge.set_state("crit" if rec.active else "ok",
                                          f"grabando #{rec.session_id}" if rec.active else f"en vivo · {rec.mode}")
        else:
            self.sampling_badge.set_state("na", rec.end_reason or "sin muestreo")
        self.record_button.blockSignals(True)
        self.record_button.setChecked(rec.active)
        self.record_button.setText("■ Detener grabación" if rec.active else "● Grabar en SQLite")
        self.record_button.blockSignals(False)
