"""Vista "Driving / Blackbox Recorder": lecturas grandes de alto contraste, REC, alertas y marcadores."""

from __future__ import annotations

import time

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QApplication,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ...models.telemetry import PIDReading
from ...models.vehicle import ECUCapabilities
from ...services.session_logger import VOLTAGE_KEY
from ..state_bridge import Alert, AlertThresholds, Marker, RecordingInfo
from ..theme import COLORS, STATE_BG, STATE_FG, State, mono_font
from ..widgets.common import Card, muted
from ..widgets.multi_series_plot import SignalInfo, available_signals
from ..widgets.signal_picker import SignalPickerDialog

MARKER_PRESETS = ("subida con carga", "ralentí con A/C", "fallo al acelerar", "ruido / vibración", "tironeo")
DRIVING_DEFAULT: tuple[str, ...] = ("010C", "010D", "0105", "0104", "TFT1", VOLTAGE_KEY)
MAX_READOUTS = 9
_SHORT_NAMES = {"010C": "RPM", "010D": "Velocidad", "0105": "Refrigerante", "0104": "Carga", "TFT1": "Total fuel trim",
                "TFT2": "Total fuel trim B2", VOLTAGE_KEY: "Voltaje", "0142": "Voltaje módulo"}
_DERIVED = {"TFT1": ("0106", "0107"), "TFT2": ("0108", "0109")}


class BigReadout(Card):
    """Número enorme para leer de un vistazo (alto contraste, monoespaciado)."""

    def __init__(self, title: str, unit: str, parent: QWidget | None = None) -> None:
        super().__init__(title, parent)
        self.value = QLabel("—")
        self.value.setFont(mono_font(44, bold=True))
        self.value.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        unit_label = QLabel(unit)
        unit_label.setStyleSheet(f"color:{COLORS.text_muted}; font-size:13pt;")
        row = QHBoxLayout()
        row.addWidget(self.value)
        row.addWidget(unit_label, 0, Qt.AlignmentFlag.AlignBottom)
        row.addStretch(1)
        self.body.addLayout(row)
        self.detail = QLabel("")
        self.detail.setObjectName("Dim")
        self.body.addWidget(self.detail)

    def set_value(self, text: str, state: State = "neutral", detail: str = "") -> None:
        self.value.setText(text)
        self.value.setStyleSheet(f"color:{COLORS.text if state == 'neutral' else STATE_FG[state]};")
        self.detail.setText(detail)


def _fmt_duration(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


class DrivingView(QWidget):
    record_toggled = Signal(bool)
    marker_requested = Signal(str)
    signals_changed = Signal(list)          # claves de las lecturas grandes (para guardarlas)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._thresholds = AlertThresholds()
        self._recording = RecordingInfo()
        self._caps: ECUCapabilities | None = None
        self._signals: list[str] = list(DRIVING_DEFAULT)
        self._extra: dict[str, tuple[str, str]] = {}       # DIDs del perfil vistos: clave → (nombre, unidad)
        self._latest: dict[str, PIDReading] = {}
        self.readouts: dict[str, BigReadout] = {}
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        # --- banda REC ----------------------------------------------------------------------
        self.rec_bar = QWidget()
        self.rec_bar.setObjectName("RecBar")
        rec = QHBoxLayout(self.rec_bar)
        rec.setContentsMargins(14, 10, 14, 10)
        self.rec_dot = QLabel("●")
        self.rec_dot.setStyleSheet(f"font-size:20pt; color:{COLORS.na};")
        self.rec_text = QLabel("Sin grabación")
        self.rec_text.setStyleSheet("font-size:13pt; font-weight:700;")
        self.rec_detail = QLabel("")
        self.rec_detail.setFont(mono_font(11))
        self.rec_detail.setObjectName("Muted")
        rec.addWidget(self.rec_dot)
        rec.addWidget(self.rec_text)
        rec.addSpacing(16)
        rec.addWidget(self.rec_detail, 1)
        self.rec_button = QPushButton("● Iniciar grabación")
        self.rec_button.setObjectName("Danger")
        self.rec_button.setMinimumHeight(38)
        self.rec_button.clicked.connect(lambda: self.record_toggled.emit(not self._recording.active))
        rec.addWidget(self.rec_button)
        root.addWidget(self.rec_bar)
        self._blink = False
        self._blink_timer = QTimer(self)
        self._blink_timer.setInterval(600)
        self._blink_timer.timeout.connect(self._tick)
        self._blink_timer.start()

        # --- lecturas grandes (el usuario elige cuáles) ----------------------------------------
        head = QHBoxLayout()
        head.setContentsMargins(2, 0, 0, 0)
        self.readouts_label = muted("", dim=True)
        head.addWidget(self.readouts_label, 1)
        self.params_button = QPushButton("📊 Parámetros…")
        self.params_button.setToolTip("Elegir qué lecturas grandes se muestran (hasta 9)")
        self.params_button.clicked.connect(self.choose_signals)
        head.addWidget(self.params_button)
        root.addLayout(head)
        self.grid = QGridLayout()
        self.grid.setSpacing(10)
        root.addLayout(self.grid, 3)
        self._build_readouts()

        # --- alertas + marcadores --------------------------------------------------------------
        bottom = QHBoxLayout()
        bottom.setSpacing(10)
        alerts_card = Card("Alertas")
        self.clear_alerts_button = QPushButton("Limpiar")
        self.clear_alerts_button.setToolTip("Vacía la lista de alertas de esta pantalla (no cambia los umbrales)")
        self.clear_alerts_button.clicked.connect(self.clear_alerts)
        self.clear_alerts_button.setEnabled(False)
        alerts_card.header.addWidget(self.clear_alerts_button)
        self.alert_banner = QLabel("")
        self.alert_banner.setWordWrap(True)
        self.alert_banner.hide()
        alerts_card.body.addWidget(self.alert_banner)
        self.alert_list = QListWidget()
        self.alert_list.setMinimumHeight(90)           # ocupa el alto de la tarjeta; los umbrales quedan al pie
        alerts_card.body.addWidget(self.alert_list, 1)
        self.thresholds_label = muted("", dim=True)
        alerts_card.body.addWidget(self.thresholds_label)
        bottom.addWidget(alerts_card, 1)

        marker_card = Card("Marcadores de ruta")
        entry = QHBoxLayout()
        self.marker_input = QLineEdit()
        self.marker_input.setPlaceholderText("Nota rápida (ej. subida con carga)")
        self.marker_input.returnPressed.connect(self._drop_marker)
        entry.addWidget(self.marker_input, 1)
        self.marker_button = QPushButton("⚑ Drop Marker")
        self.marker_button.setObjectName("Primary")
        self.marker_button.setMinimumHeight(34)
        self.marker_button.clicked.connect(self._drop_marker)
        entry.addWidget(self.marker_button)
        marker_card.body.addLayout(entry)
        presets = QHBoxLayout()
        presets.setSpacing(6)
        self.preset_buttons: list[QPushButton] = []
        for preset in MARKER_PRESETS:
            button = QPushButton(preset)
            button.setObjectName("Chip")
            button.clicked.connect(lambda _=False, p=preset: self.marker_requested.emit(p))
            presets.addWidget(button)
            self.preset_buttons.append(button)
        presets.addStretch(1)
        marker_card.body.addLayout(presets)
        self.marker_list = QListWidget()
        self.marker_list.setMinimumHeight(90)          # absorbe el alto sobrante (la tarjeta iguala a Alertas)
        marker_card.body.addWidget(self.marker_list, 1)
        bottom.addWidget(marker_card, 1)
        root.addLayout(bottom, 2)
        self.set_thresholds(self._thresholds)
        self.set_recording(self._recording)

    # ------------------------------------------------------------------ lecturas elegibles
    def catalog(self) -> list[SignalInfo]:
        supported = None if self._caps is None else set(self._caps.mode01)
        return available_signals(supported, self._extra)

    @property
    def selected_signals(self) -> list[str]:
        return list(self._signals)

    def set_signals(self, keys: list[str], emit: bool = False) -> None:
        keys = list(dict.fromkeys(k for k in keys if k))[:MAX_READOUTS]
        self._signals = keys or list(DRIVING_DEFAULT)
        self._build_readouts()
        if emit:
            self.signals_changed.emit(self.selected_signals)

    def choose_signals(self) -> None:
        dialog = SignalPickerDialog(
            self.catalog(), self._signals, self._caps is not None, self, title="Parámetros de Driving",
            intro="Elige las lecturas grandes de la pantalla de manejo (hasta 9). Se recuerdan para la próxima vez.",
            max_count=MAX_READOUTS, presets=(("Predeterminadas", DRIVING_DEFAULT), ("Ninguna", ())))
        if dialog.exec() == SignalPickerDialog.DialogCode.Accepted:
            self.set_signals(dialog.selection(), emit=True)

    def _info(self, key: str) -> tuple[str, str]:
        info = next((s for s in self.catalog() if s.key == key), None)
        name = _SHORT_NAMES.get(key) or (info.name if info else key.removeprefix("X:"))
        return name, (info.unit if info else "")

    def _build_readouts(self) -> None:
        while self.grid.count():
            item = self.grid.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.deleteLater()
        self.readouts = {}
        visible = [k for k in self._signals]
        columns = 3 if len(visible) > 4 else max(1, min(len(visible), 2))
        for i, key in enumerate(visible):
            name, unit = self._info(key)
            readout = BigReadout(name, unit)
            readout.setToolTip(key.removeprefix("X:"))
            self.readouts[key] = readout
            self.grid.addWidget(readout, i // columns, i % columns)
        for c in range(3):
            self.grid.setColumnStretch(c, 1 if c < columns else 0)
        self.readouts_label.setText(f"{len(visible)} lectura(s) · «Parámetros…» para cambiarlas")
        self._apply_capabilities()
        if self._latest:
            self.update_readings(self._latest)

    # ------------------------------------------------------------------ eventos de UI
    def clear_alerts(self) -> None:
        self.alert_list.clear()
        self.alert_banner.hide()
        self.clear_alerts_button.setEnabled(False)

    def _drop_marker(self) -> None:
        self.marker_requested.emit(self.marker_input.text().strip() or "marcador")
        self.marker_input.clear()

    def _tick(self) -> None:
        self._blink = not self._blink
        active = self._recording.active
        color = (COLORS.crit_strong if self._blink else COLORS.crit) if active else COLORS.na
        self.rec_dot.setStyleSheet(f"font-size:20pt; color:{color};")
        if active and self._recording.started_monotonic is not None:
            elapsed = time.monotonic() - self._recording.started_monotonic
            self.rec_detail.setText(f"SQLite · sesión #{self._recording.session_id} · {_fmt_duration(elapsed)} · "
                                    f"{self._recording.samples:,} muestras")

    # ------------------------------------------------------------------ estado
    def set_capabilities(self, caps: ECUCapabilities | None) -> None:
        self._caps = caps
        self._build_readouts()

    def _apply_capabilities(self) -> None:
        caps = self._caps
        for key, widget in self.readouts.items():
            pids = _DERIVED.get(key, (key,) if len(key) == 4 and key.startswith("01") else ())
            if caps is not None and pids and not all(caps.supports(int(p, 16) & 0xFF) for p in pids):
                widget.set_value("N/A", "na", "No soportado por la ECU")
            else:
                widget.set_value("—")

    def set_thresholds(self, thresholds: AlertThresholds) -> None:
        self._thresholds = thresholds
        self.thresholds_label.setText(
            f"Umbrales: ECT > {thresholds.ect_max_c:.0f} °C · voltaje en marcha < {thresholds.volt_min_running_v:.1f} V "
            f"o > {thresholds.volt_max_v:.1f} V · nuevo DTC · sonido {'sí' if thresholds.sound else 'no'}")

    def set_recording(self, rec: RecordingInfo) -> None:
        self._recording = rec
        if rec.active:
            self.rec_text.setText("REC — Blackbox grabando")
            self.rec_text.setStyleSheet(f"font-size:13pt; font-weight:700; color:{COLORS.crit};")
            self.rec_bar.setStyleSheet(f"#RecBar {{ background:{COLORS.crit_bg}; border:1px solid {COLORS.crit}66;"
                                       "border-radius:8px; }")
            self.rec_button.setText("■ Detener grabación")
        else:
            reason = f" (fin: {rec.end_reason})" if rec.end_reason else ""
            self.rec_text.setText(("Muestreo en vivo sin grabar · pulsa grabar para guardar la sesión"
                                   if rec.sampling else "Sin grabación") + reason)
            self.rec_text.setStyleSheet("font-size:13pt; font-weight:700;")
            self.rec_bar.setStyleSheet(f"#RecBar {{ background:{COLORS.surface}; border:1px solid {COLORS.border};"
                                       "border-radius:8px; }")
            self.rec_detail.setText(f"Última sesión #{rec.session_id}: {rec.samples:,} muestras"
                                    if rec.session_id else "")
            self.rec_button.setText("● Iniciar grabación")
        for widget in (self.marker_button, self.marker_input, *self.preset_buttons):
            widget.setEnabled(rec.active)
        self.marker_input.setPlaceholderText("Nota rápida (ej. subida con carga)" if rec.active
                                             else "Inicia la grabación para guardar marcadores")

    def update_readings(self, latest: dict[str, PIDReading]) -> None:
        self._latest = latest
        new_extra = {k: (r.name, r.unit) for k, r in latest.items() if k.startswith("X:") and k not in self._extra}
        if new_extra:
            self._extra.update(new_extra)
            if any(k in new_extra for k in self._signals):      # ahora se conoce su nombre y unidad
                self._build_readouts()
                return
        t = self._thresholds
        rpm = latest.get("010C")
        for key, widget in self.readouts.items():
            if key in _DERIVED:
                a, b = (latest.get(k) for k in _DERIVED[key])
                if a is not None and b is not None:
                    total = a.value + b.value
                    widget.set_value(f"{total:+.1f}", "ok" if abs(total) <= 10 else "warn" if abs(total) <= 20
                                     else "crit", "STFT + LTFT")
                continue
            reading = latest.get(key)
            if reading is None:
                continue
            value = reading.value
            if key == "010C":
                widget.set_value(f"{value:,.0f}", "warn" if value > 5500 else "neutral")
            elif key == "0105":
                state: State = "crit" if value > t.ect_max_c else "ok" if value >= 80 else "warn"
                widget.set_value(f"{value:.0f}", state, "calentando" if state == "warn" else "")
            elif key in (VOLTAGE_KEY, "0142"):
                running = rpm is not None and rpm.value > 400
                bad = value > t.volt_max_v or (running and value < t.volt_min_running_v)
                widget.set_value(f"{value:.2f}", "crit" if bad else "ok", "cargando" if running else "reposo")
            elif key in ("0106", "0107", "0108", "0109"):
                widget.set_value(f"{value:+.1f}", "ok" if abs(value) <= 10 else "warn" if abs(value) <= 25 else "crit")
            else:
                widget.set_value(f"{value:,.0f}" if abs(value) >= 100 else f"{value:.1f}" if abs(value) >= 10
                                 else f"{value:.2f}")

    def add_alert(self, alert: Alert) -> None:
        stamp = alert.at.astimezone().strftime("%H:%M:%S")
        item = QListWidgetItem(f"{stamp}  {alert.message}")
        item.setForeground(QColor(STATE_FG[alert.level]))
        self.alert_list.insertItem(0, item)
        # Aviso no intrusivo: banda de color que se desvanece sola a los 8 s, sin diálogos modales.
        self.alert_banner.setText(f"⚠ {alert.message}")
        self.alert_banner.setStyleSheet(f"background:{STATE_BG[alert.level]}; color:{STATE_FG[alert.level]};"
                                        f"border:1px solid {STATE_FG[alert.level]}66; border-radius:6px;"
                                        "padding:8px; font-weight:700; font-size:11pt;")
        self.alert_banner.show()
        self.clear_alerts_button.setEnabled(True)
        QTimer.singleShot(8000, self.alert_banner.hide)
        if self._thresholds.sound:
            QApplication.beep()

    def add_marker(self, marker: Marker) -> None:
        local = marker.at.astimezone().strftime("%H:%M:%S")
        self.marker_list.insertItem(0, f"⚑ {local}  #{marker.session_id}  {marker.label}")
