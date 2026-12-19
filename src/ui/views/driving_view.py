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

MARKER_PRESETS = ("subida con carga", "ralentí con A/C", "fallo al acelerar", "ruido / vibración", "tironeo")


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

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._thresholds = AlertThresholds()
        self._recording = RecordingInfo()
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

        # --- lecturas grandes ----------------------------------------------------------------
        grid = QGridLayout()
        grid.setSpacing(10)
        self.rpm = BigReadout("RPM", "rpm")
        self.speed = BigReadout("Velocidad", "km/h")
        self.ect = BigReadout("Refrigerante", "°C")
        self.load = BigReadout("Carga", "%")
        self.trim = BigReadout("Total fuel trim", "%")
        self.volt = BigReadout("Voltaje", "V")
        for i, widget in enumerate((self.rpm, self.speed, self.ect, self.load, self.trim, self.volt)):
            grid.addWidget(widget, i // 3, i % 3)
        root.addLayout(grid, 3)

        # --- alertas + marcadores --------------------------------------------------------------
        bottom = QHBoxLayout()
        bottom.setSpacing(10)
        alerts_card = Card("Alertas")
        self.alert_banner = QLabel("")
        self.alert_banner.setWordWrap(True)
        self.alert_banner.hide()
        alerts_card.body.addWidget(self.alert_banner)
        self.alert_list = QListWidget()
        self.alert_list.setMaximumHeight(150)
        alerts_card.body.addWidget(self.alert_list)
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
        self.marker_list.setMaximumHeight(120)
        marker_card.body.addWidget(self.marker_list)
        bottom.addWidget(marker_card, 1)
        root.addLayout(bottom, 2)
        self.set_thresholds(self._thresholds)
        self.set_recording(self._recording)

    # ------------------------------------------------------------------ eventos de UI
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
        for widget, pid in ((self.rpm, 0x0C), (self.speed, 0x0D), (self.ect, 0x05), (self.load, 0x04),
                            (self.trim, 0x06)):
            if caps is not None and not caps.supports(pid):
                widget.set_value("N/A", "na", "No soportado por la ECU")
            else:
                widget.set_value("—")
        self.volt.set_value("—")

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
        t = self._thresholds
        rpm = latest.get("010C")
        if rpm is not None:
            self.rpm.set_value(f"{rpm.value:,.0f}", "warn" if rpm.value > 5500 else "neutral")
        speed = latest.get("010D")
        if speed is not None:
            self.speed.set_value(f"{speed.value:.0f}")
        ect = latest.get("0105")
        if ect is not None:
            state: State = "crit" if ect.value > t.ect_max_c else "ok" if ect.value >= 80 else "warn"
            self.ect.set_value(f"{ect.value:.0f}", state, "calentando" if state == "warn" else "")
        load = latest.get("0104")
        if load is not None:
            self.load.set_value(f"{load.value:.0f}")
        stft, ltft = latest.get("0106"), latest.get("0107")
        if stft is not None and ltft is not None:
            total = stft.value + ltft.value
            b2 = ""
            stft2, ltft2 = latest.get("0108"), latest.get("0109")
            if stft2 is not None and ltft2 is not None:
                b2 = f"B2 {stft2.value + ltft2.value:+.1f} %"
            self.trim.set_value(f"{total:+.1f}", "ok" if abs(total) <= 10 else "warn" if abs(total) <= 20 else "crit",
                                ("B1 · " + b2) if b2 else "B1")
        volt = latest.get(VOLTAGE_KEY) or latest.get("0142")
        if volt is not None:
            running = rpm is not None and rpm.value > 400
            bad = volt.value > t.volt_max_v or (running and volt.value < t.volt_min_running_v)
            self.volt.set_value(f"{volt.value:.2f}", "crit" if bad else "ok", "cargando" if running else "reposo")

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
        QTimer.singleShot(8000, self.alert_banner.hide)
        if self._thresholds.sound:
            QApplication.beep()

    def add_marker(self, marker: Marker) -> None:
        local = marker.at.astimezone().strftime("%H:%M:%S")
        self.marker_list.insertItem(0, f"⚑ {local}  #{marker.session_id}  {marker.label}")
