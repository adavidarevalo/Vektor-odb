"""Barra superior: estado del vLinker FS, vehículo, caso de taller activo, odómetro, modo y Capture & Ask AI."""

from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QFont, QFontMetrics, QImage, QPainter, QPixmap, QResizeEvent
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QAbstractButton,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ...config import LOGO_SVG
from ...i18n import tr
from ...models.telemetry import SessionMode
from ...models.workshop_case import CASE_STATUS_LABELS, DiagnosticCase
from ..state_bridge import ConnectionInfo, RecordingInfo, VehicleInfo
from ..theme import State, mono_font
from .common import Badge, ElidedLabel, StatusDot
from .odometer_dialog import OdometerUnit, format_odometer

LOGO_HEIGHT_PX = 46
SHORT_MODE_LABELS = {"parked": "Parked", "driving": "Driving"}


def svg_pixmap(path: str, height: int, device_ratio: float) -> QPixmap | None:
    """Rasteriza un SVG a la altura pedida respetando la densidad de pantalla (nítido en HiDPI)."""
    renderer = QSvgRenderer(path)
    if not renderer.isValid():
        return None
    size = renderer.defaultSize()
    width = round(height * size.width() / max(1, size.height()))
    ratio = max(1.0, device_ratio)
    image = QImage(QSize(round(width * ratio), round(height * ratio)), QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    renderer.render(painter, QRectF(0, 0, image.width(), image.height()))
    painter.end()
    pixmap = QPixmap.fromImage(image)
    pixmap.setDevicePixelRatio(ratio)
    return pixmap


def _case_name(case: DiagnosticCase) -> str:
    """Placa primero; sin placa, «Caso #N». Sigue el auto y el cliente si se conocen."""
    name = case.label
    return name if case.plate else tr("Caso #{0}").format(case.id) + name.removeprefix(f"Caso #{case.id}")


class HeaderBar(QFrame):
    mode_changed = Signal(str)            # "parked" | "driving"
    capture_requested = Signal()
    connect_requested = Signal()
    disconnect_requested = Signal()
    odometer_edit_requested = Signal()
    copilot_toggled = Signal(bool)          # mostrar/ocultar la barra lateral del copiloto
    case_switch_requested = Signal()        # «Guardar y cambiar carro…»
    case_open_requested = Signal(int)       # abrir un caso reciente desde el menú
    case_new_requested = Signal()           # caso nuevo (el auto se identifica al conectar)
    case_details_requested = Signal()       # placa, cliente y notas del caso activo
    case_delete_requested = Signal(int)     # eliminar un caso (la app pide confirmación)

    def _brand(self) -> QLabel:
        """Logo SVG (assets/vektor-obd-logo.svg); si falta el archivo, la marca en texto."""
        brand = QLabel()
        brand.setToolTip("Vektor OBD — Telemetry // AI")
        pixmap = svg_pixmap(str(LOGO_SVG), LOGO_HEIGHT_PX, self.devicePixelRatioF()) if LOGO_SVG.exists() else None
        if pixmap is not None:
            brand.setPixmap(pixmap)
        else:
            brand.setText("VEKTOR<span style='color:#38BDF8'>OBD</span>")
            brand.setTextFormat(Qt.TextFormat.RichText)
            brand.setObjectName("H1")
        return brand

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("HeaderBar")
        self.setFixedHeight(68)
        row = QHBoxLayout(self)
        row.setContentsMargins(16, 8, 16, 8)
        row.setSpacing(18)

        row.addWidget(self._brand())

        # --- adaptador ---------------------------------------------------------------
        adapter = QVBoxLayout()
        adapter.setSpacing(2)
        line = QHBoxLayout()
        line.setSpacing(6)
        self.dot = StatusDot("na")
        self.adapter_title = ElidedLabel("vLinker FS desconectado", 120)
        self.adapter_title.setStyleSheet("font-weight:700;")
        line.addWidget(self.dot)
        line.addWidget(self.adapter_title, 1)   # recortable: ocupa el ancho disponible (sin espaciador)
        adapter.addLayout(line)
        self.adapter_detail = ElidedLabel("Puerto — · Protocolo — · AT RV —", 120)
        self.adapter_detail.setFont(mono_font(8.5))
        self.adapter_detail.setObjectName("Muted")
        adapter.addWidget(self.adapter_detail)
        row.addLayout(adapter, 3)

        # --- vehículo ----------------------------------------------------------------
        vehicle = QVBoxLayout()
        vehicle.setSpacing(2)
        self.vehicle_title = ElidedLabel("Sin vehículo", 120)
        self.vehicle_title.setStyleSheet("font-weight:700;")
        self.vin = ElidedLabel("VIN —", 120)
        self.vin.setFont(mono_font(8.5))
        self.vin.setObjectName("Muted")
        self.vin.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        vehicle.addWidget(self.vehicle_title)
        vehicle.addWidget(self.vin)
        row.addLayout(vehicle, 4)

        # --- caso de taller ----------------------------------------------------------
        case = QVBoxLayout()
        case.setSpacing(2)
        self.case_button = QPushButton("Sin caso ▾")
        self.case_button.setObjectName("Link")
        self.case_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.case_button.setStyleSheet("padding:1px 4px; font-weight:700; text-align:left;")
        self.case_button.setToolTip("Caso de taller activo: guardar y cambiar de carro, abrir un caso reciente")
        self.case_menu = QMenu(self.case_button)
        self.case_button.setMenu(self.case_menu)
        self.case_detail = ElidedLabel("Guarda y cambia de carro aquí", 110)
        self.case_detail.setObjectName("Muted")
        case.addWidget(self.case_button)
        case.addWidget(self.case_detail)
        row.addLayout(case, 2)
        self.set_cases(None, [])

        # --- odómetro ----------------------------------------------------------------
        odo = QVBoxLayout()
        odo.setSpacing(2)
        odo_top = QHBoxLayout()
        odo_top.setSpacing(6)
        label = QLabel("ODÓMETRO")
        label.setObjectName("SectionTitle")
        self.odo_badge = Badge("—", "na")
        odo_top.addWidget(label)
        odo_top.addWidget(self.odo_badge)
        self.odo_edit = QPushButton("✎ Editar")
        self.odo_edit.setObjectName("Link")
        self.odo_edit.setCursor(Qt.CursorShape.PointingHandCursor)
        self.odo_edit.setStyleSheet("padding:1px 6px; font-size:8.5pt;")
        self.odo_edit.setToolTip("Escribe la lectura del tablero (km o millas)")
        self.odo_edit.setEnabled(False)
        self.odo_edit.clicked.connect(self.odometer_edit_requested)
        odo_top.addWidget(self.odo_edit)
        odo_top.addStretch(1)
        self.odometer = QLabel("—")
        self.odometer.setFont(mono_font(11, bold=True))
        self._odo_unit: OdometerUnit = "km"
        self._vehicle: VehicleInfo | None = None
        odo.addLayout(odo_top)
        odo.addWidget(self.odometer)
        row.addLayout(odo, 2)

        row.addStretch(1)

        # --- REC + selector de modo ----------------------------------------------------
        self.rec = Badge("● REC", "crit", solid=True)
        self.rec.hide()
        row.addWidget(self.rec)
        segment = QHBoxLayout()
        segment.setSpacing(0)
        self._modes = QButtonGroup(self)
        self._modes.setExclusive(True)
        for mode, text in (("parked", "Parked / Diagnostics"), ("driving", "Driving / Blackbox Recorder")):
            button = QPushButton(text)
            button.setObjectName("Segment")
            button.setCheckable(True)
            button.setProperty("mode", mode)
            button.setProperty("full", text)
            button.setProperty("short", SHORT_MODE_LABELS[mode])
            button.setToolTip(text)
            button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            self._modes.addButton(button)
            segment.addWidget(button)
        first = self._modes.buttons()[0]
        first.setChecked(True)
        first.setStyleSheet("border-top-left-radius:6px; border-bottom-left-radius:6px;")
        self._modes.buttons()[1].setStyleSheet("border-top-right-radius:6px; border-bottom-right-radius:6px;")
        self._modes.buttonClicked.connect(lambda b: self.mode_changed.emit(str(b.property("mode"))))
        row.addLayout(segment)

        self.connect_button = QPushButton("Conectar")
        self.connect_button.clicked.connect(self._on_connect_clicked)
        row.addWidget(self.connect_button)
        self.capture_button = QPushButton("⚡ Capture Snapshot && Ask AI")
        self.capture_button.setObjectName("Primary")
        self.capture_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.capture_button.clicked.connect(self.capture_requested)
        self.capture_button.setToolTip("Congela la telemetría reciente, la adjunta al copiloto y enfoca el chat")
        row.addWidget(self.capture_button)
        self.copilot_button = QPushButton("◨ Copiloto")
        self.copilot_button.setObjectName("Lamp")
        self.copilot_button.setCheckable(True)
        self.copilot_button.setChecked(True)
        self.copilot_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copilot_button.setToolTip("Mostrar u ocultar la barra lateral del copiloto de IA (Ctrl+Shift+A)")
        self.copilot_button.toggled.connect(self.copilot_toggled)
        row.addWidget(self.copilot_button)
        self._connected = False
        self._compact: bool | None = None
        self._full_width = 0
        self._set_compact(False)

    # ------------------------------------------------------------------ ancho: textos completos o cortos
    def _fit(self, button: QAbstractButton) -> None:
        """Ancho fijo con la fuente YA estilizada y en negrita (el modo elegido se pinta en negrita): así el
        texto nunca se corta al cambiar de modo ni al aplicar el tema."""
        button.ensurePolished()
        bold = QFont(button.font())
        bold.setBold(True)
        button.setFixedWidth(QFontMetrics(bold).horizontalAdvance(button.text()) + 2 * 14 + 12)

    def _set_compact(self, compact: bool) -> None:
        if compact == self._compact:
            return
        self._compact = compact
        for button in self._modes.buttons():
            button.setText(str(button.property("short" if compact else "full")))
            self._fit(button)
        self.capture_button.setText("⚡ " + tr("Snapshot + IA") if compact else "⚡ Capture Snapshot && Ask AI")
        self.copilot_button.setText("◨" if compact else "◨ " + tr("Copiloto"))
        self.copilot_button.setToolTip(tr("Mostrar u ocultar la barra lateral del copiloto de IA (Ctrl+Shift+A)"))

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if not self._full_width:
            self._full_width = self.minimumSizeHint().width()       # lo que ocupa con los textos completos
        self._set_compact(self.width() < self._full_width + 40)

    # ------------------------------------------------------------------ slots
    def set_cases(self, active: DiagnosticCase | None, recent: list[DiagnosticCase]) -> None:
        """Caso activo en la barra y el menú: acciones + los casos recientes para cambiar en un clic."""
        if active is None:
            self.case_button.setText(tr("Sin caso") + " ▾")
            self.case_button.setToolTip(tr("Caso de taller activo: guardar y cambiar de carro, abrir un caso reciente"))
            self.case_detail.setText(tr("Se abre uno al conectar un auto"))
        else:
            self.case_button.setText((active.plate or tr("Caso #{0}").format(active.id)) + " ▾")
            self.case_button.setToolTip(active.label)
            detail = [tr(CASE_STATUS_LABELS[active.status])]
            detail += [p for p in (active.plate, active.customer) if p]
            if active.checkpoint is not None and active.checkpoint.dtcs:
                detail.append(tr(f"{len(active.checkpoint.dtcs)} código(s)"))
            self.case_detail.setText(" · ".join(detail))
        self.case_menu.clear()
        switch = self.case_menu.addAction(tr("Guardar y cambiar carro…"))
        switch.triggered.connect(self.case_switch_requested)
        details = self.case_menu.addAction(tr("Placa, cliente y notas del caso…"))
        details.setEnabled(active is not None)
        details.triggered.connect(self.case_details_requested)
        new = self.case_menu.addAction(tr("Nuevo caso"))
        new.triggered.connect(self.case_new_requested)
        others = [c for c in recent if active is None or c.id != active.id][:8]
        deletable = ([active] if active is not None else []) + others
        if deletable:
            delete_menu = self.case_menu.addMenu(tr("Eliminar caso"))
            for case in deletable:
                label = _case_name(case)
                if active is not None and case.id == active.id:
                    label += " (" + tr("activo") + ")"
                action = delete_menu.addAction(label + "…")
                action.triggered.connect(lambda _=False, case_id=case.id: self.case_delete_requested.emit(case_id))
        if others:
            self.case_menu.addSeparator()
            title = self.case_menu.addAction(tr("Casos recientes"))
            title.setEnabled(False)
            for other in others:
                action = self.case_menu.addAction(_case_name(other) + " · " + tr(CASE_STATUS_LABELS[other.status]))
                action.triggered.connect(lambda _=False, case_id=other.id: self.case_open_requested.emit(case_id))

    def set_copilot_visible(self, visible: bool) -> None:
        self.copilot_button.blockSignals(True)
        self.copilot_button.setChecked(visible)
        self.copilot_button.blockSignals(False)

    def _on_connect_clicked(self) -> None:
        (self.disconnect_requested if self._connected else self.connect_requested).emit()

    def set_mode(self, mode: SessionMode) -> None:
        for button in self._modes.buttons():
            button.setChecked(button.property("mode") == mode)

    def set_connection(self, info: ConnectionInfo) -> None:
        states: dict[str, State] = {"connected": "ok", "connecting": "warn", "error": "crit", "disconnected": "na"}
        self.dot.set_state(states[info.state])
        self._connected = info.state == "connected"
        title = {
            "connected": info.adapter + ("  [SIMULADOR]" if info.simulated else ""),
            "connecting": "Conectando…",
            "error": "Error de conexión",
            "disconnected": "vLinker FS desconectado",
        }[info.state]
        self.adapter_title.setText(title)
        self.adapter_title.setToolTip(info.message)
        voltage = f"{info.voltage:.1f} V" if info.voltage is not None else "—"
        if info.state == "connected":
            self.adapter_detail.setText(f"{info.port} · {info.protocol} · AT RV {voltage}")
        else:
            self.adapter_detail.setText(info.message[:90] or "Puerto — · Protocolo — · AT RV —")
        self.connect_button.setText("Desconectar" if self._connected else "Conectar")
        self.connect_button.setEnabled(info.state != "connecting")
        self.set_vehicle(self._vehicle)   # habilita/deshabilita «✎ Editar» según la conexión

    def set_odometer_unit(self, unit: OdometerUnit) -> None:
        self._odo_unit = unit
        self.set_vehicle(self._vehicle)

    def set_vehicle(self, vehicle: VehicleInfo | None) -> None:
        self._vehicle = vehicle
        self.odo_edit.setEnabled(vehicle is not None and vehicle.vin is not None and self._connected)
        if vehicle is None:
            self.vehicle_title.setText("Sin vehículo")
            self.vin.setText("VIN —")
            self.odometer.setText("—")
            self.odo_badge.set_state("na", "—")
            return
        profile = vehicle.profile
        if profile is not None:
            parts = [str(profile.year or ""), profile.make or "", profile.model or "", profile.trim or ""]
            name = " ".join(p for p in parts if p).strip() or "Vehículo sin decodificar"
            engine = profile.engine_summary() if profile.decoded else ""
            self.vehicle_title.setText(f"{name}" + (f"  ·  {engine}" if engine else ""))
        else:
            self.vehicle_title.setText("Vehículo sin VIN (la ECU no responde 0902)")
        self.vin.setText(f"VIN {vehicle.vin or '—'}")
        odo = vehicle.odometer
        if odo is None or odo.value_km is None:
            self.odometer.setText("—  (pulsa ✎ Editar)" if self.odo_edit.isEnabled() else "—")
            self.odo_badge.set_state("na", "N/A")
            self.odo_badge.setToolTip(odo.note or "" if odo else "")
        elif odo.source == "ecu":
            self.odometer.setText(format_odometer(odo.value_km, self._odo_unit))
            self.odo_badge.set_state("ok", "01 A6 · ECU")
            self.odo_badge.setToolTip("Lectura directa del PID 01A6")
        else:
            self.odometer.setText(format_odometer(odo.value_km, self._odo_unit))
            self.odo_badge.set_state("warn", "Estimated")
            self.odo_badge.setToolTip(
                f"Estimado desde tu lectura del tablero: base {format_odometer(odo.base_km or 0, self._odo_unit)} "
                f"+ {format_odometer(odo.distance_since_clear_km or 0, self._odo_unit)} recorridos desde el último "
                "borrado de códigos (0131). Pulsa ✎ Editar para corregirlo.")

    def set_recording(self, rec: RecordingInfo) -> None:
        self.rec.setVisible(rec.active)
        if rec.active:
            self.rec.setText(f"● REC #{rec.session_id}")
