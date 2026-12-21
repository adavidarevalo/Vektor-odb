"""Módulos / DIDs: códigos de todos los módulos (tabla y topología, releer y borrar por módulo), perfil de DIDs
con lecturas Mode 22 en vivo y consola de lectura."""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QKeySequence, QResizeEvent, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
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
from ..widgets.common import Badge, ButtonSpinner, Card, NoteLabel, muted
from ..widgets.obdb_dialog import attribution_html
from .topology_view import TopologyView

_STATUS: dict[str, tuple[str, State]] = {
    "ok": ("OK", "ok"), "nrc": ("NRC", "warn"), "no_data": ("NO DATA", "warn"), "error": ("ERROR", "crit"),
    "disabled": ("NO DISPONIBLE", "na"),
}
WARNING_LAMPS = ("Check engine", "Airbag", "ABS", "Tracción / ESC", "Llantas (TPMS)", "Dirección",
                 "Batería", "Aceite", "Temperatura", "Frenos")
UNVERIFIED_LABEL = "comunitaria, sin verificar"
VERIFIED_LABEL = "verificada en este auto"
COLUMNS = ("Módulo", "Petición", "Parámetro", "Valor", "Unidad", "Rango esperado", "Estado", "Detalle / raw")


class ModulesView(QWidget):
    profile_selected = Signal(str)       # 'auto', 'none' o nombre
    sampling_toggled = Signal(bool)
    read_now = Signal()
    reload_profiles = Signal()
    obdb_requested = Signal()            # «Descargar perfil de OBDb…»
    calibrate_requested = Signal(str)    # key del DID: «Calibrar con una medición…»
    forget_support_requested = Signal()  # olvidar los DIDs que «no existen» en este auto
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
        self._verifications: dict[str, str] = {}
        self._profile_text = ""
        self._calibrating = False
        self._structure: tuple[object, ...] | None = None
        self._rendered: dict[str, tuple[object, ...]] = {}
        self._inventory = ""
        self._inventory_detail = ""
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
        # Cada sección en su pestaña: códigos de módulos, DIDs del perfil y consola no compiten por el alto.
        self.sections = QTabWidget()
        self.sections.setObjectName("SectionTabs")
        self.sections.setDocumentMode(True)
        self.sections.tabBar().setDrawBase(False)
        self._expanded: str | None = None             # 'dids' mientras la tabla de lecturas oculta el perfil
        self._scan_card = self._build_scan_card()
        self.sections.addTab(self._scan_card, "Códigos de módulos")
        dids = QWidget()
        dl = QVBoxLayout(dids)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.setSpacing(12)
        self._profile_card = self._build_profile_card()
        self._profile_card.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        self._dids_pane = dids
        dl.addWidget(self._profile_card)
        self._table_card = self._build_table_card()
        dl.addWidget(self._table_card, 1)
        self.sections.addTab(dids, "DIDs del vehículo")
        self._console_card = self._build_console_card()
        self.sections.addTab(self._console_card, "Consola de lectura")
        layout.addWidget(self.sections, 1)
        escape = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        escape.activated.connect(self._collapse)
        self.set_connected(False)

    # ------------------------------------------------------------------ construcción
    def _build_scan_card(self) -> Card:
        card = Card("Códigos de todos los módulos")
        card.setToolTip("Airbag, ABS, presión de llantas, carrocería, tablero…")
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
        self.scan_status = NoteLabel()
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
        lamps_title = muted("Testigos encendidos (márcalos para el análisis):")
        lamps_title.setContentsMargins(0, 6, 0, 0)
        card.body.addWidget(lamps_title)
        lamps = QGridLayout()
        lamps.setHorizontalSpacing(6)
        lamps.setVerticalSpacing(6)
        self.lamp_buttons: list[QPushButton] = []
        per_row = 5                                   # en filas: nunca obligan a la vista a ser más ancha
        for i, name in enumerate(WARNING_LAMPS):
            button = QPushButton(name)
            button.setObjectName("Lamp")
            button.setCheckable(True)
            lamps.addWidget(button, i // per_row, i % per_row)
            self.lamp_buttons.append(button)
        width = max(b.sizeHint().width() for b in self.lamp_buttons) + 8
        for button in self.lamp_buttons:               # mismo ancho: una cuadrícula pareja, no escalonada
            button.setFixedWidth(width)
        lamps.setColumnStretch(per_row, 1)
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
        self.profile_combo.setMinimumWidth(220)
        self.profile_combo.setMaximumWidth(520)
        self.profile_combo.currentIndexChanged.connect(self._profile_changed)
        row.addWidget(self.profile_combo, 1)
        actions = row
        self.read_button = QPushButton("Leer ahora")
        self.read_button.setObjectName("Primary")
        self.read_button.clicked.connect(self.read_now.emit)
        self.read_spinner = ButtonSpinner(self.read_button,
                                          lambda: self._connected and self._state.match is not None)
        actions.addWidget(self.read_button)
        reload_button = QPushButton("Recargar perfiles")
        reload_button.clicked.connect(self.reload_profiles.emit)
        actions.addWidget(reload_button)
        folder = QPushButton("Abrir carpeta")
        folder.setToolTip(self._profiles_dir)
        folder.clicked.connect(self._open_folder)
        actions.addWidget(folder)
        actions.addStretch(1)
        card.body.addLayout(actions)
        actions = QHBoxLayout()
        self.sample_check = QCheckBox("Muestrear con la sesión")
        self.sample_check.setToolTip("Lee los DIDs (Mode 22) entre ciclos Mode 01 mientras hay sesión")
        self.sample_check.setChecked(True)
        self.sample_check.toggled.connect(self.sampling_toggled.emit)
        self.obdb_button = QPushButton("Descargar perfil de OBDb para este modelo…")
        self.obdb_button.setToolTip("Señales comunitarias de github.com/OBDb (CC BY-SA 4.0), sin verificar en tu auto")
        self.obdb_button.clicked.connect(self.obdb_requested.emit)
        actions.addWidget(self.obdb_button)
        self.obdb_auto_check = QCheckBox("Automático al conectar o abrir un caso")
        self.obdb_auto_check.setToolTip("Si el perfil de OBDb de ese auto todavía no está guardado, se descarga solo "
                                        "en segundo plano (necesita internet). Comunitario, sin verificar.")
        actions.addWidget(self.obdb_auto_check)
        actions.addStretch(1)
        actions.addWidget(self.sample_check)
        card.body.addLayout(actions)
        self.profile_info = NoteLabel()
        card.body.addWidget(self.profile_info)
        self.attribution = QLabel(attribution_html())
        self.attribution.setObjectName("Dim")
        self.attribution.setWordWrap(True)
        self.attribution.setTextFormat(Qt.TextFormat.RichText)
        self.attribution.setOpenExternalLinks(True)
        self.attribution.setVisible(False)
        card.body.addWidget(self.attribution)
        card.body.addWidget(muted(
            "Datos en vivo fuera del OBD-II estándar (transmisión, fallas por cilindro, tablero…). Hace falta un "
            "perfil para tu modelo, tuyo o descargado de OBDb. No sirve para los testigos: para eso usa «Códigos de "
            "todos los módulos».", dim=True))
        return card

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._fit_profile_card()

    def _fit_profile_card(self) -> None:
        """La tarjeta del perfil nunca se comprime: con textos que se ajustan de línea, Qt no sabe su alto mínimo
        hasta conocer el ancho. El divisor le quita alto a la tabla, no a los botones ni a la atribución."""
        if self._expanded is not None:
            return
        layout = self._profile_card.layout()
        width = self._profile_card.width() or self.width()
        if layout is None or width <= 0:
            return
        needed = layout.totalHeightForWidth(width) if layout.hasHeightForWidth() else layout.totalSizeHint().height()
        if needed > 0 and needed != self._profile_card.minimumHeight():
            self._profile_card.setMinimumHeight(needed)
            table = max(self._table_card.minimumSizeHint().height(), 170)
            self._dids_pane.setMinimumHeight(needed + 12 + table)

    def _build_table_card(self) -> Card:
        card = Card("Lecturas extendidas")
        self.updated_label = muted("", dim=True)
        card.header.addWidget(self.updated_label)
        self.dids_ai_button = QPushButton("⚡ Analizar DIDs con IA")
        self.dids_ai_button.setEnabled(False)
        self.dids_ai_button.clicked.connect(self._ask_ai_dids)
        card.header.addWidget(self.dids_ai_button)
        self.calibrate_button = QPushButton("Calibrar con una medición…")
        self.calibrate_button.setToolTip("Compara la fila elegida con un instrumento (manómetro, termómetro…) y "
                                         "corrige la lectura sólo para este auto.")
        self.calibrate_button.setEnabled(False)
        self.calibrate_button.clicked.connect(self._calibrate_selected)
        card.header.addWidget(self.calibrate_button)
        self.forget_button = QPushButton("Volver a probar todo")
        self.forget_button.setToolTip("Olvida qué peticiones «no existen» en este auto (NRC 0x11/0x12/0x31): la "
                                      "próxima lectura vuelve a probarlas todas.")
        self.forget_button.clicked.connect(self.forget_support_requested.emit)
        self.forget_button.setVisible(False)
        card.header.addWidget(self.forget_button)
        self.dids_expand_button = self._expand_button("dids")
        card.header.addWidget(self.dids_expand_button)
        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        header = self.table.horizontalHeader()
        # Interactive + un ajuste al llenar: con ResizeToContents cada valor nuevo re-medía todas las filas.
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(len(COLUMNS) - 1, QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self._update_calibrate_button)
        self.table.itemDoubleClicked.connect(lambda _item: self._calibrate_selected())
        card.body.addWidget(self.table, 1)
        return card

    # ------------------------------------------------------------------ expandir una tabla
    def _expand_button(self, which: str) -> QPushButton:
        button = QPushButton("⤢ Expandir")
        button.setToolTip("Muestra sólo esta tabla, a toda la altura de la vista (Esc para volver)")
        button.clicked.connect(lambda: self._toggle_expand(which))
        return button

    def _toggle_expand(self, which: str) -> None:
        """Con pestañas, cada sección ya usa toda la altura; en «DIDs» expandir oculta el perfil para dejarle
        todo el alto a la tabla de lecturas (Esc para volver)."""
        if which != "dids":
            return
        if self._expanded == which:
            self._collapse()
            return
        self._expanded = which
        self._profile_card.setVisible(False)
        self._dids_pane.setMinimumHeight(0)
        self.dids_expand_button.setText("⤡ Contraer")

    def _collapse(self) -> None:
        if self._expanded is None:
            return
        self._expanded = None
        self._profile_card.setVisible(True)
        self.dids_expand_button.setText("⤢ Expandir")
        self._profile_card.setMinimumHeight(0)       # obliga a recalcular el alto de la tarjeta del perfil
        self._fit_profile_card()

    def _selected_key(self) -> str | None:
        rows = {i.row() for i in self.table.selectedItems()}
        if len(rows) != 1:
            return None
        row = rows.pop()
        return next((k for k, r in self._rows.items() if r == row), None)

    def _update_calibrate_button(self) -> None:
        if self._calibrating:
            return
        key = self._selected_key()
        reading = self._state.readings.get(key) if key else None
        self.calibrate_button.setEnabled(self._connected and reading is not None and reading.status == "ok"
                                         and reading.value is not None)

    def _calibrate_selected(self) -> None:
        key = self._selected_key()
        if key is not None and self.calibrate_button.isEnabled() and not self._calibrating:
            self.set_calibrating(True)
            self.calibrate_requested.emit(key)

    def set_calibrating(self, busy: bool, text: str = "⏳ Abriendo…") -> None:
        """Indicador de carga en el botón y cursor de espera mientras se abre el diálogo o se guarda."""
        if busy == self._calibrating and not busy:
            return
        if busy and not self._calibrating:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        elif not busy and self._calibrating:
            QApplication.restoreOverrideCursor()
        self._calibrating = busy
        self.calibrate_button.setText(text if busy else "Calibrar con una medición…")
        if busy:
            self.calibrate_button.setEnabled(False)
            self.calibrate_button.repaint()           # que se vea ya, antes de abrir el diálogo
        else:
            self._update_calibrate_button()

    def set_knowledge(self, verifications: dict[str, str], inventory: str, detail: str = "",
                      has_unsupported: bool = False) -> None:
        """Calibraciones (key → resumen) e inventario de soporte del VIN conectado: una línea + detalle en tooltip."""
        changed = verifications != self._verifications
        self._verifications = dict(verifications)
        self._inventory, self._inventory_detail = inventory, detail
        self._show_profile_info()
        self.forget_button.setVisible(has_unsupported)
        if changed and self._state.match is not None:
            self._fill_rows([d.key for d in self._state.match.usable_dids])
            self._render_readings(self._state.readings)

    def _build_console_card(self) -> Card:
        card = Card("Consola de lectura (sólo servicios de lectura)")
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
        self.read_button.setEnabled(connected and self._state.match is not None and not self.read_spinner.active)
        self._connected = connected
        self.quick_button.setEnabled(connected and not self._scanning)
        self.full_button.setEnabled(connected and not self._scanning)
        self._update_module_actions()
        self.send_button.setEnabled(connected)
        if not connected:
            self.profile_badge.set_state("na", "sin conexión")
        self._update_calibrate_button()

    def set_state(self, state: ExtendedState) -> None:
        """Llega cada segundo mientras se muestrea: si sólo cambiaron las lecturas, actualiza esas celdas. Reconstruir
        la tabla entera (cientos de filas con un perfil de OBDb) en cada lectura congelaba la interfaz."""
        active = state.match
        structure = (tuple((m.spec.name, len(m.usable_dids)) for m in state.matches), state.active, state.enabled,
                     tuple(state.profile_errors), tuple(d.key for d in active.usable_dids) if active else ())
        if structure == self._structure:
            self._state = state
            self._render_readings(state.readings)
            self._update_calibrate_button()
            return
        self._structure = structure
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
            self._profile_text = (text + "  Para crearlo copia profiles/templates/plantilla-uds.yaml (ver README, "
                                  "«Perfil de DIDs»). Los testigos no necesitan perfil.")
            self._fill_rows([])
        else:
            self.profile_badge.set_state("ok", match.spec.name)
            extra = ""
            if match.redundant_dids:
                extra = "  ·  Redundantes con Mode 01: " + ", ".join(d.key for d, _ in match.redundant_dids)
            if match.incompatible_dids:
                extra += f"  ·  {len(match.incompatible_dids)} DIDs incompatibles con este bus"
            community = sum(1 for d in match.usable_dids if not d.verified)
            source = "" if community else (f"  ·  Fuente: {match.spec.source}" if match.spec.source else "")
            if community:
                extra += f"  ·  {community} señales comunitarias, sin verificar"
            if match.spec.revision:
                extra += f"  ·  {match.spec.revision}"
            self._profile_text = "Coincide por " + "; ".join(match.reasons) + source + extra
            self._fill_rows([d.key for d in match.usable_dids])
        self._show_profile_info()
        self.attribution.setVisible(match is not None and any(d.source == "obdb" for d in match.spec.dids))
        self._fit_profile_card()
        self.read_button.setEnabled(match is not None and not self.read_spinner.active)
        self._render_readings(state.readings)
        self._update_calibrate_button()

    def _show_profile_info(self) -> None:
        """Una sola línea para el perfil y lo aprendido de este auto (el detalle por módulo va en el tooltip)."""
        text = self._profile_text + (f"\n{self._inventory}" if self._inventory else "")
        if text != self.profile_info.text():
            self.profile_info.setText(text)
            self._fit_profile_card()
        self.profile_info.setToolTip(self._inventory_detail)

    def _fill_rows(self, keys: list[str]) -> None:
        self.table.setUpdatesEnabled(False)
        try:
            self._fill_rows_now(keys)
        finally:
            self.table.resizeColumnsToContents()
            for col, width in ((3, 90), (6, 110)):
                self.table.setColumnWidth(col, max(self.table.columnWidth(col), width))
            self.table.setUpdatesEnabled(True)

    def _fill_rows_now(self, keys: list[str]) -> None:
        match = self._state.match
        self.table.setRowCount(len(keys))
        self._rows = {}
        self._rendered = {}
        specs = {d.key: d for d in match.spec.dids} if match else {}
        for row, key in enumerate(keys):
            spec = specs[key]
            module = match.spec.module(spec.target_module) if match else None
            verification = self._verifications.get(key)
            if verification:
                name = f"{spec.name}  · {tr(VERIFIED_LABEL)}"
            else:
                name = spec.name if spec.verified else f"{spec.name}  · {tr(UNVERIFIED_LABEL)}"
            values = [f"{module.name if module else spec.target_module}", f"{spec.mode} {spec.did}", name, "—",
                      spec.unit, self._range(spec.expected_min, spec.expected_max), "—", ""]
            for col, text in enumerate(values):
                item = QTableWidgetItem(text)
                if col == 2 and verification:
                    item.setForeground(QColor(COLORS.ok))
                    item.setToolTip(f"{tr(VERIFIED_LABEL).capitalize()}: {verification}"
                                    + (f"\n\n{spec.description}" if spec.description else ""))
                elif col == 2 and not spec.verified:
                    item.setForeground(QColor(COLORS.warn))
                    item.setToolTip(spec.description or tr(UNVERIFIED_LABEL))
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
        def fmt(v: float | None) -> str:
            if v is None:
                return ""
            return f"{v:,.0f}" if abs(v) >= 100_000 else f"{v:g}"
        return f"{fmt(lo)} … {fmt(hi)}"

    def _render_readings(self, readings: dict[str, ExtendedReading]) -> None:
        self.dids_ai_button.setEnabled(bool(readings))
        match = self._state.match
        specs = {d.key: d for d in match.spec.dids} if match else {}
        latest: datetime | None = None
        for key, reading in readings.items():
            row = self._rows.get(key)
            if row is None:
                continue
            signature = (reading.value, reading.status, reading.detail, reading.raw_hex, reading.uncorrected)
            if latest is None or reading.timestamp > latest:
                latest = reading.timestamp
            if self._rendered.get(key) == signature:
                continue
            self._rendered[key] = signature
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
            detail = reading.detail or reading.raw_hex
            if reading.calibrated and reading.uncorrected is not None:
                detail = f"corregido (sin corrección {reading.uncorrected:g}) · {detail}"
            detail_item.setText(detail)
        if latest is not None:
            self.updated_label.setText(f"última lectura {latest.astimezone():%H:%M:%S}")

    def update_live(self, latest: dict[str, PIDReading]) -> None:
        """Valores 'X:<key>' que llegan con el muestreo (más frecuentes que el estado por DID)."""
        for key, reading in latest.items():
            if not key.startswith("X:"):
                continue
            row = self._rows.get(key[2:])
            item = self.table.item(row, 3) if row is not None else None
            text = f"{reading.value:g}"
            if item is not None and item.text() != text:
                item.setText(text)
