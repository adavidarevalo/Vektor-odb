"""Módulos / DIDs: códigos de todos los módulos (tabla y topología, releer y borrar por módulo), perfil de DIDs
con lecturas Mode 22 en vivo y consola de lectura."""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ...i18n import tr
from ...models.extended import ExtendedReading
from ...models.telemetry import PIDReading
from ...obd.bus_manager import MS_CAN_BRANDS
from ...obd.module_clear import ModuleClearResult, clear_warnings
from ...obd.module_scan import STATE_LABELS, ModuleScanEntry, ModuleScanResult
from ..state_bridge import ExtendedState
from ..theme import COLORS, STATE_FG, State, mono_font
from ..widgets.common import Badge, Card, muted
from .topology_view import TopologyView

_STATUS: dict[str, tuple[str, State]] = {
    "ok": ("OK", "ok"), "nrc": ("NRC", "warn"), "no_data": ("NO DATA", "warn"), "error": ("ERROR", "crit"),
    "disabled": ("NO DISPONIBLE", "na"),
}
WARNING_LAMPS = ("Check engine", "Airbag", "ABS", "Tracción / ESC", "Llantas (TPMS)", "Dirección",
                 "Batería", "Aceite", "Temperatura", "Frenos")
COLUMNS = ("Módulo", "Petición", "Parámetro", "Valor", "Unidad", "Rango esperado", "Estado", "Detalle / raw")


class ModulesView(QWidget):
    profile_selected = Signal(str)       # 'auto', 'none' o nombre
    sampling_toggled = Signal(bool)
    read_now = Signal()
    reload_profiles = Signal()
    raw_requested = Signal(str, str, str)
    scan_requested = Signal(bool, bool)  # (escaneo completo, incluir MS-CAN)
    module_reread = Signal(str, str)     # (tx, bus): releer los códigos de un módulo
    module_clear = Signal(str, str)      # (tx, bus): borrar los códigos de un módulo (ya confirmado)
    ai_requested = Signal(str)           # pregunta para el copiloto (adjunta snapshot con módulos y DIDs)

    def __init__(self, profiles_dir: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Root")
        self._profiles_dir = profiles_dir
        self._state = ExtendedState()
        self._rows: dict[str, int] = {}
        self._updating = False
        self._connected = False
        self._scanning = False
        self._last_scan: ModuleScanResult | None = None
        self._selected: tuple[str, str] | None = None     # (tx, bus) del módulo elegido
        self._busy = False
        self._make: str | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(12)
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(self._build_scan_card())
        dids = QWidget()
        dl = QVBoxLayout(dids)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.setSpacing(12)
        dl.addWidget(self._build_profile_card())
        dl.addWidget(self._build_table_card(), 1)
        splitter.addWidget(dids)
        splitter.addWidget(self._build_console_card())
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 3)
        splitter.setStretchFactor(2, 1)
        splitter.setSizes([560, 320, 120])
        layout.addWidget(splitter, 1)
        self.set_connected(False)

    # ------------------------------------------------------------------ construcción
    def _build_scan_card(self) -> Card:
        card = Card("Códigos de todos los módulos · airbag, ABS, presión de llantas, carrocería")
        self.scan_badge = Badge("sin escanear", "na")
        card.header.addWidget(self.scan_badge)
        row = QHBoxLayout()
        self.quick_button = QPushButton("Escanear módulos")
        self.quick_button.setObjectName("Primary")
        self.quick_button.setToolTip("Las ~50 direcciones donde suelen estar airbag, ABS, TPMS, carrocería y tablero "
                                     "(unos 10–20 s)")
        self.quick_button.clicked.connect(lambda: self._request_scan(False))
        row.addWidget(self.quick_button)
        self.full_button = QPushButton("Escaneo completo")
        self.full_button.setToolTip("Todas las direcciones posibles (1–2 min). Úsalo si el rápido no encuentra "
                                    "el módulo del testigo.")
        self.full_button.clicked.connect(lambda: self._request_scan(True))
        row.addWidget(self.full_button)
        self.ms_can_box = QCheckBox("Incluir MS-CAN")
        self.ms_can_box.setToolTip("Escanea también el bus de velocidad media (pines 3 y 11 del conector), donde Ford, "
                                   "Lincoln y Mazda ponen carrocería, puertas y tablero. Necesita un adaptador con "
                                   "MS-CAN, como el vLinker FS.")
        row.addWidget(self.ms_can_box)
        row.addStretch(1)
        self.scan_status = muted("", dim=True)
        self.scan_status.setWordWrap(True)
        self.copy_button = QPushButton("Copiar detalle técnico")
        self.copy_button.setToolTip("Copia qué se le pidió a cada módulo y qué contestó (para depurar o compartir)")
        self.copy_button.setEnabled(False)
        self.copy_button.clicked.connect(self._copy_detail)
        row.addWidget(self.copy_button)
        self.ai_button = QPushButton("⚡ Analizar con IA")
        self.ai_button.setObjectName("Primary")
        self.ai_button.setToolTip("Envía al copiloto el escaneo de módulos, los DIDs y los testigos que marcaste")
        self.ai_button.clicked.connect(self._ask_ai_modules)
        row.addWidget(self.ai_button)
        card.body.addLayout(row)
        card.body.addWidget(self.scan_status)
        lamps = QHBoxLayout()
        lamps.addWidget(muted("Testigos encendidos:"))
        self.lamp_buttons: list[QPushButton] = []
        for name in WARNING_LAMPS:
            button = QPushButton(name)
            button.setObjectName("Lamp")
            button.setCheckable(True)
            lamps.addWidget(button)
            self.lamp_buttons.append(button)
        lamps.addStretch(1)
        card.body.addLayout(lamps)
        card.body.addWidget(muted(
            "«Códigos de falla» (Parked) sólo lee el motor y las emisiones (OBD-II). Los testigos de airbag, ABS, "
            "presión de llantas, etc. guardan su código en su propio módulo: este escaneo le pregunta a cada uno. "
            "El escaneo sólo lee. Para borrar los códigos de un módulo ya reparado, elígelo y pulsa «Borrar "
            "códigos…». Un testigo de llantas sin código suele ser presión baja real: mide con manómetro.", dim=True))
        self.scan_table = QTableWidget(0, 6)
        self.scan_table.setHorizontalHeaderLabels(["Módulo", "Dirección CAN", "Código", "Estado", "Testigo", "Descripción"])
        self.scan_table.verticalHeader().hide()
        self.scan_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.scan_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.scan_table.setAlternatingRowColors(True)
        self.scan_table.setShowGrid(False)
        header = self.scan_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setStretchLastSection(True)
        self.scan_table.itemSelectionChanged.connect(self._table_selected)
        self.topology = TopologyView()
        self.topology.module_selected.connect(self._select)
        self.scan_tabs = QTabWidget()
        self.scan_tabs.addTab(self.scan_table, "Tabla")
        self.scan_tabs.addTab(self.topology, "Topología")
        card.body.addWidget(self.scan_tabs, 1)
        actions = QHBoxLayout()
        self.module_label = muted("Elige un módulo en la tabla o en la topología.", dim=True)
        self.reread_button = QPushButton("Releer módulo")
        self.reread_button.setToolTip("Vuelve a leer sólo los códigos de este módulo")
        self.reread_button.clicked.connect(self._reread_selected)
        actions.addWidget(self.reread_button)
        self.clear_module_button = QPushButton("Borrar códigos…")
        self.clear_module_button.setObjectName("Danger")
        self.clear_module_button.setToolTip("Borra los códigos de ESTE módulo (servicio 14) y los vuelve a leer. Pide "
                                            "confirmación. Hazlo sólo después de reparar.")
        self.clear_module_button.clicked.connect(self._confirm_clear)
        actions.addWidget(self.clear_module_button)
        actions.addWidget(self.module_label, 1)
        card.body.addLayout(actions)
        self._update_module_actions()
        return card

    # ------------------------------------------------------------------ módulo elegido
    def set_make(self, make: str | None) -> None:
        """Marca del auto conectado: decide si «Incluir MS-CAN» viene marcado."""
        self._make = make
        self.ms_can_box.setChecked((make or "").upper() in MS_CAN_BRANDS)

    def _entry(self, key: tuple[str, str] | None) -> ModuleScanEntry | None:
        if key is None or self._last_scan is None:
            return None
        return next((m for m in self._last_scan.modules if (m.tx, m.bus) == key), None)

    def _table_selected(self) -> None:
        rows = self.scan_table.selectionModel().selectedRows()
        item = self.scan_table.item(rows[0].row(), 0) if rows else None
        key = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        if key:
            tx, bus = key
            self._select(tx, bus, from_table=True)

    def _select(self, tx: str, bus: str, from_table: bool = False) -> None:
        self._selected = (tx, bus)
        self.topology.select(tx, bus)
        if not from_table:
            for r in range(self.scan_table.rowCount()):
                item = self.scan_table.item(r, 0)
                if item is not None and item.data(Qt.ItemDataRole.UserRole) == (tx, bus):
                    self.scan_table.blockSignals(True)
                    self.scan_table.selectRow(r)
                    self.scan_table.blockSignals(False)
                    break
        self._update_module_actions()

    def _update_module_actions(self) -> None:
        entry = self._entry(self._selected)
        ready = self._connected and not self._scanning and not self._busy
        self.reread_button.setEnabled(entry is not None and ready)
        self.clear_module_button.setEnabled(entry is not None and entry.read_ok and ready)
        if entry is None:
            self.module_label.setText("Elige un módulo en la tabla o en la topología.")
            return
        state = (f"{len(entry.dtcs)} código(s)" if entry.dtcs else "sin códigos") if entry.read_ok \
            else "códigos no leídos: no se puede borrar"
        self.module_label.setText(f"{entry.name} · {entry.bus} {entry.tx}→{entry.rx} · {entry.protocol} · {state}")

    def _reread_selected(self) -> None:
        if self._selected is not None:
            self.module_reread.emit(*self._selected)

    def _confirm_clear(self) -> None:
        entry = self._entry(self._selected)
        if entry is None or not entry.read_ok:
            return
        codes = ", ".join(d.label for d in entry.dtcs) or tr("ninguno")
        # Cada parte se traduce por separado: el texto completo mezcla listas y varias líneas.
        text = "\n\n".join([
            tr(f"¿Borrar los códigos de {tr(entry.name)} ({entry.bus} {entry.tx})?"),
            tr(f"Códigos: {codes}"),
            "\n".join(f"• {tr(w)}" for w in clear_warnings(entry)),
            tr("Después se vuelven a leer para comprobar el resultado. No se puede deshacer."),
        ])
        box = QMessageBox(QMessageBox.Icon.Warning, "Borrar códigos del módulo", text,
                          QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel, self)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        box.button(QMessageBox.StandardButton.Yes).setText("Borrar códigos")
        if box.exec() == QMessageBox.StandardButton.Yes:
            self.module_clear.emit(entry.tx, entry.bus)

    def set_module_busy(self, text: str) -> None:
        self._busy = True
        self.scan_status.setText(text)
        self._update_module_actions()

    def set_clear_result(self, result: ModuleClearResult) -> None:
        self._busy = False
        self._update_module_actions()
        self.scan_status.setText(result.message)
        ok = result.accepted and not result.returned
        detail = "\n".join(result.trace)
        box = QMessageBox(QMessageBox.Icon.Information if ok else QMessageBox.Icon.Warning,
                          "Códigos borrados" if ok else "Revisa el resultado", result.message,
                          QMessageBox.StandardButton.Ok, self)
        box.setDetailedText(detail)
        box.exec()

    def _copy_detail(self) -> None:
        if self._last_scan is not None:
            QApplication.clipboard().setText(self._last_scan.technical_detail())
            self.scan_status.setText("Detalle técnico copiado al portapapeles")

    def _lamps(self) -> list[str]:
        return [b.text() for b in self.lamp_buttons if b.isChecked()]

    def _ask_ai_modules(self) -> None:
        lamps = self._lamps()
        scanned = self._last_scan is not None
        question = (
            "Analiza los módulos del auto (airbag/SRS, ABS, presión de llantas, dirección, carrocería…) con "
            "`module_dtcs`, `module_scan` y los DIDs de `extended`. "
            + (f"Testigos encendidos en el tablero: {', '.join(lamps)}. " if lamps else
               "No marqué testigos encendidos. ")
            + "Para cada testigo: qué módulo lo controla, si su código se pudo leer y qué significa, qué revisar "
              "primero (con pruebas físicas) y si es seguro manejar. Si el módulo de un testigo no se pudo leer, "
              "dilo claramente y explica cómo leerlo. Menciona recalls de `safety` relacionados."
            + ("" if scanned else " (Todavía no escaneé los módulos en esta conexión.)"))
        self.ai_requested.emit(question)

    def _ask_ai_dids(self) -> None:
        self.ai_requested.emit(
            "Analiza las lecturas extendidas de los módulos (`extended` y `extended_unavailable`): qué valores están "
            "fuera de lo esperado, qué relación tienen con los DTCs y la telemetría, y qué medir para confirmarlo.")

    def _request_scan(self, full: bool) -> None:
        self._scanning = True
        self._update_module_actions()
        self.quick_button.setEnabled(False)
        self.full_button.setEnabled(False)
        self.scan_badge.set_state("na", "escaneando…")
        self.scan_status.setText("Preguntando a los módulos…")
        self.scan_requested.emit(full, self.ms_can_box.isChecked())

    def start_scan(self, full: bool = False) -> None:
        """Usado desde otras vistas (botón de Parked)."""
        if self._connected and not self._scanning:
            self._request_scan(full)

    def set_scan_progress(self, done: int, total: int, tx: str) -> None:
        if total and tx:
            self.scan_status.setText(f"Preguntando a {tx} · {done + 1} de {total}")

    def set_scan_failed(self, message: str) -> None:
        self._scanning = False
        self._busy = False
        self.set_connected(self._connected)
        self.scan_badge.set_state("crit", "error")
        self.scan_status.setText(f"No se pudo escanear: {message}")

    def clear_scan(self) -> None:
        """Al cambiar de carro: no dejar a la vista los módulos del auto anterior."""
        self._last_scan = None
        self.scan_table.setRowCount(0)
        self.topology.show_message("Escanea los módulos para ver la red.")
        self.scan_status.setText("")
        self.copy_button.setEnabled(False)
        self._update_module_actions()

    def set_module_scan(self, result: ModuleScanResult) -> None:
        self._scanning = False
        self._busy = False
        self.set_connected(self._connected)
        dtcs = result.dtcs
        lamp = result.lamp_on
        unread = result.unread
        self._last_scan = result
        self.copy_button.setEnabled(True)
        if dtcs:
            state: State = "crit" if lamp else "warn"
            text = f"{len(dtcs)} código(s)" + (f" · {len(unread)} sin leer" if unread else "")
        elif unread:
            # «Sin códigos» sería falso: esos módulos contestaron pero no entregaron sus códigos.
            state, text = "warn", f"{len(unread)} módulo(s) sin leer"
        else:
            state, text = "ok", "sin códigos"
        self.scan_badge.set_state(state, text)
        kind = "completo" if result.full else "rápido"
        self.scan_status.setText(f"Escaneo {kind}: {result.probed} direcciones, {len(result.modules)} módulo(s) "
                                 f"respondieron, {len(unread)} no se pudieron leer, {result.seconds:.0f} s · "
                                 f"{datetime.now():%H:%M:%S}" + "".join(f" · {note}" for note in result.notes))
        self.topology.set_result(result, self._make)
        self.scan_table.blockSignals(True)
        self.scan_table.setRowCount(0)
        key: tuple[str, str] | None = None

        def add(values: list[str], color: str | None = None, tip: str | None = None) -> None:
            r = self.scan_table.rowCount()
            self.scan_table.insertRow(r)
            for c, text in enumerate(values):
                item = QTableWidgetItem(text)
                if c == 0 and key is not None:
                    item.setData(Qt.ItemDataRole.UserRole, key)
                if c in (1, 2):
                    item.setFont(mono_font())
                if color and c in (2, 3, 4):
                    item.setForeground(QColor(color))
                if tip:
                    item.setToolTip(tip)
                self.scan_table.setItem(r, c, item)

        # Primero lo que enciende testigos, después códigos sin testigo, módulos limpios y los que no leen.
        ordered = sorted(result.modules, key=lambda m: (not any(d.lamp for d in m.dtcs), not m.dtcs,
                                                       m.note is not None))
        for module in ordered:
            key = (module.tx, module.bus)
            address = module.tx if module.bus == "HS-CAN" else f"{module.tx} · {module.bus}"
            if module.dtcs:
                for d in module.dtcs:
                    color = COLORS.crit if d.state == "active" or d.lamp else COLORS.warn if d.state != "history" \
                        else COLORS.text_muted
                    add([module.label, address, d.label, STATE_LABELS[d.state],
                         "encendido" if d.lamp else "—", d.description or f"Sistema: {d.system}"], color,
                        f"Estado 0x{d.status:02X} · {d.system}")
            else:
                if module.read_ok:
                    add([module.label, address, "—", "sin códigos", "—",
                         "Leído" + (" (sesión extendida)" if module.extended_session else "") +
                         ": el módulo no tiene códigos guardados"], None, "\n".join(module.trace))
                else:
                    add([module.label, address, "?", "NO LEÍDO", "?", module.note or ""], COLORS.warn,
                        "\n".join(module.trace))
        if not result.modules:
            key = None
            add(["—", "—", "—", "—", "—", "Ningún módulo respondió. Pon el contacto en ON y prueba el escaneo completo."])
        self.scan_table.blockSignals(False)
        if self._entry(self._selected) is not None and self._selected is not None:
            self._select(*self._selected)
        else:
            self._selected = None
            self._update_module_actions()

    def _build_profile_card(self) -> Card:
        card = Card("Perfil de DIDs del vehículo")
        self.profile_badge = Badge("sin perfil", "na")
        card.header.addWidget(self.profile_badge)
        row = QHBoxLayout()
        row.addWidget(QLabel("Perfil"))
        self.profile_combo = QComboBox()
        self.profile_combo.setMinimumWidth(300)
        self.profile_combo.currentIndexChanged.connect(self._profile_changed)
        row.addWidget(self.profile_combo, 1)
        self.sample_check = QCheckBox("Muestrear con la sesión (Mode 22 entre ciclos Mode 01)")
        self.sample_check.setChecked(True)
        self.sample_check.toggled.connect(self.sampling_toggled.emit)
        row.addWidget(self.sample_check)
        self.read_button = QPushButton("Leer ahora")
        self.read_button.setObjectName("Primary")
        self.read_button.clicked.connect(self.read_now.emit)
        row.addWidget(self.read_button)
        reload_button = QPushButton("Recargar perfiles")
        reload_button.clicked.connect(self.reload_profiles.emit)
        row.addWidget(reload_button)
        folder = QPushButton("Abrir carpeta")
        folder.setToolTip(self._profiles_dir)
        folder.clicked.connect(self._open_folder)
        row.addWidget(folder)
        card.body.addLayout(row)
        self.profile_info = muted("", dim=True)
        card.body.addWidget(self.profile_info)
        card.body.addWidget(muted(
            "Datos en vivo que no están en el OBD-II estándar (temperatura de la transmisión, fallas por cilindro, "
            "nivel de combustible del tablero…). Cada marca los guarda en direcciones distintas, así que hace falta "
            "un perfil (archivo YAML) para tu modelo: sin perfil esta tabla queda vacía. Esto NO es para los "
            "testigos: para eso usa «Códigos de todos los módulos» arriba.", dim=True))
        return card

    def _build_table_card(self) -> Card:
        card = Card("Lecturas extendidas")
        self.updated_label = muted("", dim=True)
        card.header.addWidget(self.updated_label)
        self.dids_ai_button = QPushButton("⚡ Analizar DIDs con IA")
        self.dids_ai_button.setEnabled(False)
        self.dids_ai_button.clicked.connect(self._ask_ai_dids)
        card.header.addWidget(self.dids_ai_button)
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

    def _build_console_card(self) -> Card:
        card = Card("Consola de lectura (sólo servicios 01, 09, 18, 19, 21, 22)")
        row = QHBoxLayout()
        self.tx_edit = QLineEdit()
        self.tx_edit.setPlaceholderText("TX 7E1 / 18DA18F1")
        self.rx_edit = QLineEdit()
        self.rx_edit.setPlaceholderText("RX 7E9 / 18DAF118")
        self.req_edit = QLineEdit()
        self.req_edit.setPlaceholderText("Petición hex, p.ej. 22 1101")
        for edit, width in ((self.tx_edit, 150), (self.rx_edit, 150)):
            edit.setFont(mono_font(10))
            edit.setMaximumWidth(width)
            row.addWidget(edit)
        self.req_edit.setFont(mono_font(10))
        self.req_edit.returnPressed.connect(self._send_raw)
        row.addWidget(self.req_edit, 1)
        self.send_button = QPushButton("Enviar")
        self.send_button.clicked.connect(self._send_raw)
        row.addWidget(self.send_button)
        card.body.addLayout(row)
        self.console = QPlainTextEdit()
        self.console.setReadOnly(True)
        self.console.setFont(mono_font(9.5))
        self.console.setMaximumBlockCount(500)
        card.body.addWidget(self.console, 1)
        return card

    # ------------------------------------------------------------------ eventos
    def _open_folder(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(self._profiles_dir))

    def _profile_changed(self, _index: int) -> None:
        if not self._updating:
            data = self.profile_combo.currentData()
            self.profile_selected.emit(str(data) if data else "auto")

    def _send_raw(self) -> None:
        tx, rx, req = self.tx_edit.text().strip(), self.rx_edit.text().strip(), self.req_edit.text().strip()
        if not (tx and rx and req):
            self.console.appendPlainText("· Completa TX, RX y la petición hex")
            return
        self.console.appendPlainText(f"> {tx}/{rx}  {req.upper()}")
        self.raw_requested.emit(tx, rx, req)

    def show_raw_result(self, replies: list[tuple[str, str]]) -> None:
        if not replies:
            self.console.appendPlainText("  NO DATA (el módulo no respondió)")
        for ecu, payload in replies:
            tag = "  NRC" if payload.startswith("7F") else ""
            self.console.appendPlainText(f"  {ecu}: {payload}{tag}")

    def show_raw_error(self, message: str) -> None:
        self.console.appendPlainText(f"  ✗ {message}")

    # ------------------------------------------------------------------ estado entrante
    def set_connected(self, connected: bool) -> None:
        self.read_button.setEnabled(connected and self._state.match is not None)
        self._connected = connected
        self.quick_button.setEnabled(connected and not self._scanning)
        self.full_button.setEnabled(connected and not self._scanning)
        self._update_module_actions()
        self.send_button.setEnabled(connected)
        if not connected:
            self.profile_badge.set_state("na", "sin conexión")

    def set_state(self, state: ExtendedState) -> None:
        self._state = state
        self._updating = True
        self.profile_combo.clear()
        self.profile_combo.addItem("Automático (mejor coincidencia)", "auto")
        for m in state.matches:
            self.profile_combo.addItem(f"{m.spec.name}  ·  {len(m.usable_dids)} DIDs", m.spec.name)
        self.profile_combo.addItem("Ninguno (sólo OBD-II genérico)", "none")
        self._updating = False
        self.sample_check.blockSignals(True)
        self.sample_check.setChecked(state.enabled)
        self.sample_check.blockSignals(False)
        match = state.match
        if match is None:
            self.profile_badge.set_state("na", "sin perfil")
            text = "Ningún perfil aplica a este vehículo." if state.matches == [] else "Perfil desactivado."
            if state.profile_errors:
                text += f"  {len(state.profile_errors)} archivo(s) con errores: {state.profile_errors[0][:160]}"
            self.profile_info.setText(text + "  Para crearlo copia profiles/templates/plantilla-uds.yaml (ver "
                                      "README, «Perfil de DIDs»). Los testigos no necesitan perfil.")
            self._fill_rows([])
        else:
            self.profile_badge.set_state("ok", match.spec.name)
            extra = ""
            if match.redundant_dids:
                extra = "  ·  Redundantes con Mode 01: " + ", ".join(d.key for d, _ in match.redundant_dids)
            if match.incompatible_dids:
                extra += f"  ·  {len(match.incompatible_dids)} DIDs incompatibles con este bus"
            source = f"  ·  Fuente: {match.spec.source}" if match.spec.source else ""
            self.profile_info.setText("Coincide por " + "; ".join(match.reasons) + source + extra)
            self._fill_rows([d.key for d in match.usable_dids])
        self.read_button.setEnabled(match is not None)
        self._render_readings(state.readings)

    def _fill_rows(self, keys: list[str]) -> None:
        match = self._state.match
        self.table.setRowCount(len(keys))
        self._rows = {}
        specs = {d.key: d for d in match.spec.dids} if match else {}
        for row, key in enumerate(keys):
            spec = specs[key]
            module = match.spec.module(spec.target_module) if match else None
            values = [f"{module.name if module else spec.target_module}", f"{spec.mode} {spec.did}", spec.name, "—",
                      spec.unit, self._range(spec.expected_min, spec.expected_max), "—", ""]
            for col, text in enumerate(values):
                item = QTableWidgetItem(text)
                if col == 3:
                    item.setFont(mono_font(10.5, bold=True))
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if col == 1:
                    item.setFont(mono_font(9.5))
                    item.setToolTip(f"tx {spec.tx_header or (module.tx_header if module else '')} · "
                                    f"rx {spec.rx_header or (module.rx_header if module else '')} · "
                                    f"fórmula {spec.formula} sobre {spec.length} byte(s) desde {spec.start_byte}")
                self.table.setItem(row, col, item)
            self._rows[key] = row

    @staticmethod
    def _range(lo: float | None, hi: float | None) -> str:
        if lo is None and hi is None:
            return ""
        return f"{'' if lo is None else f'{lo:g}'} … {'' if hi is None else f'{hi:g}'}"

    def _render_readings(self, readings: dict[str, ExtendedReading]) -> None:
        self.dids_ai_button.setEnabled(bool(readings))
        match = self._state.match
        specs = {d.key: d for d in match.spec.dids} if match else {}
        latest: datetime | None = None
        for key, reading in readings.items():
            row = self._rows.get(key)
            if row is None:
                continue
            label, state = _STATUS.get(reading.status, (reading.status, "neutral"))
            spec = specs.get(key)
            value_item = self.table.item(row, 3)
            status_item = self.table.item(row, 6)
            detail_item = self.table.item(row, 7)
            if value_item is None or status_item is None or detail_item is None:
                continue
            if reading.value is not None:
                value_item.setText(f"{reading.value:g}")
                out = spec is not None and ((spec.expected_min is not None and reading.value < spec.expected_min)
                                            or (spec.expected_max is not None and reading.value > spec.expected_max))
                value_item.setForeground(QColor(COLORS.crit if out else COLORS.text))
            elif reading.status != "ok":
                value_item.setText("—")
            status_item.setText(label)
            status_item.setForeground(QColor(STATE_FG[state]))
            detail_item.setText(reading.detail or reading.raw_hex)
            if latest is None or reading.timestamp > latest:
                latest = reading.timestamp
        if latest is not None:
            self.updated_label.setText(f"última lectura {latest.astimezone():%H:%M:%S}")

    def update_live(self, latest: dict[str, PIDReading]) -> None:
        """Valores 'X:<key>' que llegan con el muestreo (más frecuentes que el estado por DID)."""
        for key, reading in latest.items():
            if not key.startswith("X:"):
                continue
            row = self._rows.get(key[2:])
            item = self.table.item(row, 3) if row is not None else None
            if item is not None:
                item.setText(f"{reading.value:g}")
