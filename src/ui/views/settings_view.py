"""Configuración: vLinker FS, odómetro base, privacidad, alertas, proveedor/keys del copiloto IA y cola offline."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
)

from ...ai.offline_queue import OfflineQueue
from ...ai.provider_factory import create_provider
from ...config import (
    AI_PROVIDERS,
    DEFAULT_BAUDRATE,
    PROVIDER_DEFAULTS,
    SUPPORTED_BAUDRATES,
    AIConfig,
    AIProviderName,
    provider_label,
)
from ...i18n import LANGUAGE_SETTING, LANGUAGES, current_language, normalize
from ...models.diagnostics import OfflinePromptJob
from ...obd.bench import list_recordings
from ...obd.mock_transport import PROFILES
from ...obd.transport import PortCandidate, detect_ports
from ...services.settings_service import AIStatus, SettingsService, key_warning, validate_api_key
from ...storage.database import Database
from ..state_bridge import AlertThresholds, ConnectionInfo, ConnectionRequest, TaskRunner, UiPreferences, VehicleInfo
from ..theme import COLORS, State
from ..widgets.common import Badge, Card, muted
from ..widgets.odometer_dialog import ODOMETER_UNIT_SETTING

AUTO_PORT = "__auto__"
MILES_TO_KM = 1.609344


class SettingsView(QScrollArea):
    connect_requested = Signal(object)      # ConnectionRequest
    disconnect_requested = Signal()
    calibrate_requested = Signal(float)     # km del tablero
    odometer_unit_changed = Signal(str)     # "km" | "mi"
    ai_settings_changed = Signal()
    provider_selected = Signal(str)
    preferences_changed = Signal()
    restart_requested = Signal()             # aplicar el idioma nuevo reiniciando la app
    queue_flush_requested = Signal()

    def __init__(
        self,
        db: Database,
        settings: SettingsService,
        prefs: UiPreferences,
        runner: TaskRunner,
        default_mock: str | None,
        parent: QWidget | None = None,
        bench_dir: Path | None = None,
    ) -> None:
        super().__init__(parent)
        self._bench_dir = bench_dir or Path("/nonexistent")
        self._db = db
        self._settings = settings
        self._prefs = prefs
        self._runner = runner
        self._queue = OfflineQueue(db)
        self._connected = False
        self.setWidgetResizable(True)
        page = QWidget()
        page.setObjectName("Root")
        self.setWidget(page)
        grid = QGridLayout(page)
        grid.setContentsMargins(16, 14, 16, 14)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(12)
        grid.addWidget(self._build_language(), 0, 0, 1, 2)
        grid.addWidget(self._build_connection(default_mock), 1, 0)
        grid.addWidget(self._build_claude(), 1, 1)
        grid.addWidget(self._build_odometer(), 2, 0)
        grid.addWidget(self._build_privacy_alerts(), 2, 1)
        grid.addWidget(self._build_queue(), 3, 0, 1, 2)
        grid.setRowStretch(4, 1)
        self.refresh_ports()
        self.refresh_ai_status()
        self.refresh_queue()

    # ------------------------------------------------------------------ idioma
    def _build_language(self) -> Card:
        card = Card("Idioma · Language · Idioma")
        row = QHBoxLayout()
        row.addWidget(QLabel("Idioma de la app"))
        self.language_combo = QComboBox()
        saved = normalize(self._settings.get(LANGUAGE_SETTING, current_language()))
        for code, name in LANGUAGES.items():
            self.language_combo.addItem(name, code)
        self.language_combo.setCurrentIndex(list(LANGUAGES).index(saved))
        self.language_combo.currentIndexChanged.connect(self._language_selected)
        row.addWidget(self.language_combo)
        self.restart_button = QPushButton("Reiniciar ahora")
        self.restart_button.setObjectName("Primary")
        self.restart_button.clicked.connect(self.restart_requested)
        self.restart_button.setVisible(saved != current_language())
        row.addWidget(self.restart_button)
        row.addStretch(1)
        card.body.addLayout(row)
        card.body.addWidget(muted("Cambia la interfaz, el idioma en que responde el copiloto de IA y el del reporte PDF. "
                                  "Se aplica al reiniciar la app.", dim=True))
        return card

    def _language_selected(self, _index: int) -> None:
        code = str(self.language_combo.currentData())
        self._settings.set(LANGUAGE_SETTING, code)
        self.restart_button.setVisible(code != current_language())

    # ------------------------------------------------------------------ conexión
    def _build_connection(self, default_mock: str | None) -> Card:
        card = Card("Conexión vLinker FS")
        self.conn_badge = Badge("desconectado", "na")
        card.header.addWidget(self.conn_badge)
        form = QFormLayout()
        port_row = QHBoxLayout()
        self.port_combo = QComboBox()
        self.port_combo.setMinimumWidth(320)
        port_row.addWidget(self.port_combo, 1)
        detect = QPushButton("Detectar")
        detect.clicked.connect(self.refresh_ports)
        port_row.addWidget(detect)
        form.addRow("Puerto", port_row)
        self.baud_combo = QComboBox()
        for baud in SUPPORTED_BAUDRATES:
            self.baud_combo.addItem(f"{baud:,} bps", baud)
        self.baud_combo.setCurrentIndex(max(0, self.baud_combo.findData(DEFAULT_BAUDRATE)))
        form.addRow("Velocidad", self.baud_combo)
        self.offline_check = QCheckBox("No consultar NHTSA (sin internet)")
        form.addRow("", self.offline_check)
        self.record_bench_check = QCheckBox("Grabar las respuestas del auto para el modo banco")
        self.record_bench_check.setToolTip(
            "Guarda cada comando y su respuesta al desconectar, en la carpeta de datos local. Luego elige "
            "«Banco: …» en Puerto para usar la app con esos datos sin el auto. Contiene el VIN y los códigos: "
            "no se envía a ningún lado.")
        form.addRow("", self.record_bench_check)
        card.body.addLayout(form)
        self._default_mock = default_mock
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.connect_button = QPushButton("Conectar")
        self.connect_button.setObjectName("Primary")
        self.connect_button.clicked.connect(self._connect_clicked)
        buttons.addWidget(self.connect_button)
        card.body.addLayout(buttons)
        card.body.addWidget(muted(
            "Si el puerto no aparece: `sudo usermod -aG dialout $USER` (y volver a iniciar sesión) y desactivar "
            "ModemManager si captura /dev/ttyUSB0. Los perfiles «Simulador» funcionan sin el auto.", dim=True))
        return card

    def refresh_ports(self) -> None:
        self._runner.run(detect_ports, on_done=self._fill_ports,
                         on_error=lambda exc: self._fill_ports([]))

    def _fill_ports(self, ports: list[PortCandidate]) -> None:
        current = self.port_combo.currentData()
        self.port_combo.clear()
        self.port_combo.addItem("Automático (detectar vLinker FS)", AUTO_PORT)
        for p in ports:
            self.port_combo.addItem(f"{p.device} — {p.description}", p.device)
        for key, profile in PROFILES.items():
            self.port_combo.addItem(f"Simulador: {profile.label}", f"mock:{key}")
        for path, meta in list_recordings(self._bench_dir)[:20]:
            when = str(meta.get("created", ""))[:16].replace("T", " ")
            self.port_combo.addItem(f"Banco: {meta.get('vehicle') or 'auto sin identificar'} · {when}",
                                    f"bench:{path}")
        preferred = current or (f"mock:{self._default_mock}" if self._default_mock else self._prefs.port)
        index = self.port_combo.findData(preferred) if preferred else -1
        self.port_combo.setCurrentIndex(max(index, 0))

    def connection_request(self) -> ConnectionRequest:
        data = str(self.port_combo.currentData() or AUTO_PORT)
        offline = self.offline_check.isChecked()
        if data.startswith("mock:"):
            return ConnectionRequest(mock_profile=data[5:], offline=offline)
        if data.startswith("bench:"):
            return ConnectionRequest(bench_file=data[6:], offline=offline)
        port = None if data == AUTO_PORT else data
        return ConnectionRequest(port=port, baudrate=int(self.baud_combo.currentData()), offline=offline,
                                 record_bench=self.record_bench_check.isChecked())

    def _connect_clicked(self) -> None:
        if self._connected:
            self.disconnect_requested.emit()
            return
        request = self.connection_request()
        if request.mock_profile is None and request.bench_file is None:
            self._prefs.port = request.port
        self.connect_requested.emit(request)

    def set_connection(self, info: ConnectionInfo) -> None:
        self._connected = info.state == "connected"
        labels: dict[str, tuple[State, str]] = {
            "connected": ("ok", "conectado"), "connecting": ("warn", "conectando…"),
            "error": ("crit", "error"), "disconnected": ("na", "desconectado"),
        }
        state, text = labels[info.state]
        self.conn_badge.set_state(state, text)
        self.connect_button.setText("Desconectar" if self._connected else "Conectar")
        self.connect_button.setEnabled(info.state != "connecting")
        self.calibrate_button.setEnabled(self._connected)

    # ------------------------------------------------------------------ odómetro
    def _build_odometer(self) -> Card:
        card = Card("Odómetro base (estimación)")
        self.odo_status = muted("Conecta el vehículo para calibrar.")
        card.body.addWidget(self.odo_status)
        row = QHBoxLayout()
        self.odo_value = QDoubleSpinBox()
        self.odo_value.setRange(0, 2_000_000)
        self.odo_value.setDecimals(1)
        self.odo_value.setSingleStep(100)
        row.addWidget(self.odo_value, 1)
        self.odo_unit = QComboBox()
        self.odo_unit.addItem("km", 1.0)
        self.odo_unit.addItem("millas", MILES_TO_KM)
        self.odo_unit.setCurrentIndex(1 if self._settings.get(ODOMETER_UNIT_SETTING) == "mi" else 0)
        row.addWidget(self.odo_unit)
        self.calibrate_button = QPushButton("Calibrar con el tablero")
        self.calibrate_button.setEnabled(False)
        self.calibrate_button.clicked.connect(self._calibrate_clicked)
        row.addWidget(self.calibrate_button)
        card.body.addLayout(row)
        card.body.addWidget(muted(
            "Si la ECU no expone 01A6, Vektor estima: odómetro = base + distancia desde borrado (0131). Escribe la "
            "lectura actual del tablero; la base se recalcula sola si alguien borra los códigos.", dim=True))
        return card

    def _calibrate_clicked(self) -> None:
        miles = self.odo_unit.currentIndex() == 1
        self._settings.set(ODOMETER_UNIT_SETTING, "mi" if miles else "km")
        self.odometer_unit_changed.emit("mi" if miles else "km")
        self.calibrate_requested.emit(self.odo_value.value() * float(self.odo_unit.currentData()))

    def set_vehicle(self, vehicle: VehicleInfo | None) -> None:
        if vehicle is None:
            self.odo_status.setText("Conecta el vehículo para calibrar.")
            return
        odo = vehicle.odometer
        if odo is None or odo.value_km is None:
            self.odo_status.setText(f"VIN {vehicle.vin or '—'}: sin lectura de odómetro. {odo.note if odo else ''}")
        elif odo.source == "ecu":
            self.odo_status.setText(f"VIN {vehicle.vin}: la ECU reporta 01A6 = {odo.value_km:,.1f} km (lectura "
                                    "directa). Calibrar sólo afecta la estimación de respaldo.")
            self.odo_value.setValue(odo.value_km)
        else:
            self.odo_status.setText(f"VIN {vehicle.vin}: estimado {odo.value_km:,.1f} km "
                                    f"(base {odo.base_km or 0:,.1f} + 0131 {odo.distance_since_clear_km or 0:,.0f}).")
            self.odo_value.setValue(odo.value_km)

    # ------------------------------------------------------------------ privacidad y alertas
    def _build_privacy_alerts(self) -> Card:
        card = Card("Privacidad y alertas")
        self.anonymize_check = QCheckBox("Anonimizar VIN en snapshots enviados a la IA (oculta los 6 últimos)")
        self.anonymize_check.setChecked(self._prefs.anonymize_vin)
        self.anonymize_check.toggled.connect(self._save_prefs)
        card.body.addWidget(self.anonymize_check)
        form = QFormLayout()
        self.window_spin = QDoubleSpinBox()
        self.window_spin.setRange(15, 900)
        self.window_spin.setSuffix(" s")
        self.window_spin.setValue(self._prefs.snapshot_window_s)
        self.window_spin.valueChanged.connect(self._save_prefs)
        form.addRow("Ventana del snapshot en vivo", self.window_spin)
        t = self._prefs.thresholds
        self.ect_spin = self._spin(60, 130, t.ect_max_c, " °C")
        self.vmin_spin = self._spin(11, 14.5, t.volt_min_running_v, " V", 1)
        self.vmax_spin = self._spin(14, 17, t.volt_max_v, " V", 1)
        form.addRow("Alerta ECT por encima de", self.ect_spin)
        form.addRow("Alerta voltaje en marcha bajo", self.vmin_spin)
        form.addRow("Alerta voltaje por encima de", self.vmax_spin)
        self.atf_spin = self._spin(80, 140, t.atf_max_c, " °C")
        self.atf_spin.setToolTip("Temperatura de la transmisión (ATF), si el perfil de DIDs la lee")
        form.addRow("Alerta ATF por encima de", self.atf_spin)
        self.auto_markers_check = QCheckBox("Marcar la grabación automáticamente en cada alerta y DTC nuevo")
        self.auto_markers_check.setChecked(t.auto_markers)
        self.auto_markers_check.toggled.connect(self._save_prefs)
        form.addRow("", self.auto_markers_check)
        self.sound_check = QCheckBox("Aviso sonoro breve")
        self.sound_check.setChecked(t.sound)
        self.sound_check.toggled.connect(self._save_prefs)
        form.addRow("", self.sound_check)
        card.body.addLayout(form)
        return card

    def _spin(self, lo: float, hi: float, value: float, suffix: str, decimals: int = 0) -> QDoubleSpinBox:
        spin = QDoubleSpinBox()
        spin.setRange(lo, hi)
        spin.setDecimals(decimals)
        spin.setSingleStep(0.1 if decimals else 1)
        spin.setSuffix(suffix)
        spin.setValue(value)
        spin.valueChanged.connect(self._save_prefs)
        return spin

    def _save_prefs(self) -> None:
        self._prefs.anonymize_vin = self.anonymize_check.isChecked()
        self._prefs.snapshot_window_s = self.window_spin.value()
        self._prefs.thresholds = AlertThresholds(
            ect_max_c=self.ect_spin.value(), volt_min_running_v=self.vmin_spin.value(),
            volt_max_v=self.vmax_spin.value(), sound=self.sound_check.isChecked(),
            atf_max_c=self.atf_spin.value(), auto_markers=self.auto_markers_check.isChecked(),
        )
        self.preferences_changed.emit()

    # ------------------------------------------------------------------ copiloto IA (multi-proveedor)
    def _build_claude(self) -> Card:
        card = Card("Copiloto IA · proveedor y API keys")
        self.ai_badge = Badge("—", "na")
        card.header.addWidget(self.ai_badge)
        top = QHBoxLayout()
        top.addWidget(QLabel("Proveedor activo"))
        self.provider_combo = QComboBox()
        for name in AI_PROVIDERS:
            self.provider_combo.addItem(PROVIDER_DEFAULTS[name].label, name)
        self.provider_combo.currentIndexChanged.connect(self._provider_changed)
        top.addWidget(self.provider_combo, 1)
        card.body.addLayout(top)
        self.ai_detail = muted("")
        card.body.addWidget(self.ai_detail)

        self._key_rows: dict[str, _ProviderRow] = {}
        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)
        for col, text in enumerate(("", "API key", "", "", "Modelo", "Endpoint (base_url)", "")):
            if text:
                header = QLabel(text)
                header.setObjectName("Dim")
                grid.addWidget(header, 0, col)
        for row, name in enumerate(AI_PROVIDERS, start=1):
            widgets = _ProviderRow(name, self)
            self._key_rows[name] = widgets
            for col, widget in enumerate(widgets.widgets()):
                grid.addWidget(widget, row, col)
        grid.setColumnStretch(1, 3)
        grid.setColumnStretch(5, 2)
        card.body.addLayout(grid)
        self.key_error = QLabel("")
        self.key_error.setWordWrap(True)
        self.key_error.setStyleSheet(f"color:{COLORS.crit};")
        self.key_error.hide()
        card.body.addWidget(self.key_error)
        self.test_result = muted("", dim=False)
        card.body.addWidget(self.test_result)
        card.body.addWidget(muted(
            "Cada proveedor guarda su propia key en el keyring de Ubuntu (Secret Service) o, si no hay keyring, en "
            "SQLite con permisos 0600. Si el proveedor activo no tiene key, el copiloto queda desactivado y todo lo "
            "demás sigue funcionando. «Probar» consulta la lista de modelos: no gasta tokens. Modelo y endpoint "
            "vacíos = valores por defecto de config.py.", dim=True))
        return card

    def refresh_ai_status(self) -> None:
        self._runner.run(self._settings.all_statuses, on_done=self._show_ai_status)

    def _show_ai_status(self, statuses: list[AIStatus]) -> None:
        active = next(st for st in statuses if st.active)
        self.provider_combo.blockSignals(True)
        self.provider_combo.setCurrentIndex(max(0, self.provider_combo.findData(active.provider)))
        self.provider_combo.blockSignals(False)
        if active.enabled:
            self.ai_badge.set_state("ok", f"{active.label}: IA habilitada")
            self.ai_detail.setText(f"{active.label} · {active.model} · key {active.masked_key} en {active.backend} "
                                   f"(keyring: {active.keyring_backend}).")
        else:
            self.ai_badge.set_state("warn", f"{active.label}: sin API key")
            self.ai_detail.setText(active.reason)
        for st in statuses:
            self._key_rows[st.provider].show_status(st)

    def _provider_changed(self, _index: int) -> None:
        name = self.provider_combo.currentData()
        if not name:
            return

        def done(chosen: str) -> None:
            self.refresh_ai_status()
            self.provider_selected.emit(chosen)

        self._runner.run(lambda: self._settings.set_provider(str(name)), on_done=done)

    def _show_key_error(self, text: str) -> None:
        self.key_error.setText(text)
        self.key_error.setVisible(bool(text))

    def _save_key(self, provider: AIProviderName, raw: str) -> None:
        try:
            key = validate_api_key(raw)
        except ValueError as exc:
            self._show_key_error(f"{PROVIDER_DEFAULTS[provider].label}: {exc}")
            return
        warning = key_warning(provider, key)
        self._show_key_error("")
        self.test_result.setText(f"⚠ {warning}" if warning else "")

        def done(_: object) -> None:
            self.refresh_ai_status()
            self.ai_settings_changed.emit()

        def failed(exc: BaseException) -> None:
            self._show_key_error(f"No se pudo guardar la key: {exc}")

        self._runner.run(lambda: self._settings.set_api_key(provider, key), on_done=done, on_error=failed)

    def _clear_key(self, provider: AIProviderName) -> None:
        label = PROVIDER_DEFAULTS[provider].label
        answer = QMessageBox.question(self, "Borrar API key",
                                      f"¿Borrar la API key de {label} del keyring y de SQLite? Si es el proveedor "
                                      "activo, el copiloto quedará desactivado.")
        if answer != QMessageBox.StandardButton.Yes:
            return

        def done(_: object) -> None:
            self.refresh_ai_status()
            self.ai_settings_changed.emit()

        self._runner.run(lambda: self._settings.clear_api_key(provider), on_done=done)

    def _save_endpoint(self, provider: AIProviderName, model: str, base_url: str) -> None:
        def work() -> None:
            self._settings.set_model(provider, model or None)
            self._settings.set_base_url(provider, base_url or None)

        def done(_: object) -> None:
            self._show_key_error("")
            self.refresh_ai_status()
            self.ai_settings_changed.emit()

        self._runner.run(work, on_done=done, on_error=lambda exc: self._show_key_error(str(exc)))

    def _test_provider(self, provider: AIProviderName) -> None:
        label = PROVIDER_DEFAULTS[provider].label
        self.test_result.setText(f"Probando {label}…")

        def work() -> str:
            return create_provider(self._settings, self._db, AIConfig(), provider).check_connection()

        self._runner.run(work, on_done=lambda msg: self.test_result.setText(f"✓ {label}: {msg}"),
                         on_error=lambda exc: self.test_result.setText(f"✗ {label}: {exc}"))

    # ------------------------------------------------------------------ cola offline
    def _build_queue(self) -> Card:
        card = Card("Cola offline de consultas al copiloto")
        self.queue_badge = Badge("—", "na")
        card.header.addWidget(self.queue_badge)
        refresh = QPushButton("Actualizar")
        refresh.clicked.connect(self.refresh_queue)
        card.header.addWidget(refresh)
        flush = QPushButton("Sincronizar ahora")
        self.queue_flush_button = flush
        flush.setObjectName("Primary")
        flush.clicked.connect(self.queue_flush_requested)
        card.header.addWidget(flush)
        empty = QPushButton("Vaciar cola")
        empty.setObjectName("Danger")
        empty.clicked.connect(self._empty_queue)
        card.header.addWidget(empty)
        self.queue_table = QTableWidget(0, 9)
        self.queue_table.setHorizontalHeaderLabels(["#", "Tipo", "Proveedor", "Estado", "Sesión", "Conv.", "Pregunta",
                                                    "Intentos", "Último error"])
        self.queue_table.verticalHeader().hide()
        self.queue_table.setShowGrid(False)
        self.queue_table.setAlternatingRowColors(True)
        self.queue_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.queue_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.queue_table.horizontalHeader().setStretchLastSection(True)
        self.queue_table.setMinimumHeight(170)
        card.body.addWidget(self.queue_table)
        return card

    def refresh_queue(self) -> None:
        self._runner.run(lambda: self._queue.list(100), on_done=self._fill_queue)

    def _fill_queue(self, jobs: list[OfflinePromptJob]) -> None:
        self.queue_table.setRowCount(0)
        colors = {"pending": COLORS.warn, "processing": COLORS.info, "done": COLORS.ok, "failed": COLORS.crit}
        for job in jobs:
            r = self.queue_table.rowCount()
            self.queue_table.insertRow(r)
            values = [str(job.id), job.kind, provider_label(job.provider), job.status, str(job.session_id or "—"),
                      str(job.result_conversation_id or job.conversation_id or "—"), job.question or "—",
                      str(job.attempts), job.last_error or ""]
            for c, text in enumerate(values):
                item = QTableWidgetItem(text)
                if c == 3:
                    item.setForeground(QColor(colors[job.status]))
                self.queue_table.setItem(r, c, item)
        pending = sum(1 for j in jobs if j.status == "pending")
        self.queue_badge.set_state("warn" if pending else "ok", f"{pending} pendiente(s)")

    def _empty_queue(self) -> None:
        answer = QMessageBox.question(self, "Vaciar cola offline",
                                      "¿Eliminar todos los trabajos de la cola (pendientes, fallidos y procesados)? "
                                      "Las consultas pendientes no se enviarán. Las conversaciones ya guardadas "
                                      "no se borran.")
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._runner.run(lambda: self._db.delete_ai_jobs(["pending", "failed", "done"]),
                         on_done=lambda _: self.refresh_queue())


class _ProviderRow:
    """Fila de un proveedor en Configuración: estado, key, guardar/borrar, modelo, endpoint y prueba."""

    def __init__(self, provider: AIProviderName, view: SettingsView) -> None:
        spec = PROVIDER_DEFAULTS[provider]
        self.provider = provider
        self.name_label = QLabel(f"<b>{spec.label}</b>")
        self.status = Badge("—", "na")
        self.key_input = QLineEdit()
        self.key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_input.setPlaceholderText(f"{spec.key_prefix}…  ({spec.key_name})")
        self.key_input.setToolTip(f"Créala en {spec.console_url}")
        self.key_input.setMinimumWidth(190)
        self.key_input.returnPressed.connect(self._save)
        self.save_button = QPushButton("Guardar")
        self.save_button.clicked.connect(self._save)
        self.clear_button = QPushButton("Borrar")
        self.clear_button.setObjectName("Danger")
        self.clear_button.clicked.connect(lambda: view._clear_key(provider))
        self.model_input = QLineEdit()
        self.model_input.setPlaceholderText(spec.model)
        self.url_input = QLineEdit()
        self.url_input.setPlaceholderText(spec.base_url)
        self.model_input.setMinimumWidth(130)
        self.url_input.setMinimumWidth(170)
        self.url_input.setToolTip(f"Por defecto {spec.base_url}")
        for edit in (self.model_input, self.url_input):
            edit.editingFinished.connect(self._save_endpoint)
        self.test_button = QPushButton("Probar")
        self.test_button.setToolTip("Valida key y modelo con la lista de modelos (sin gastar tokens)")
        self.test_button.clicked.connect(lambda: view._test_provider(provider))
        self._view = view
        self._endpoint = ("", "")
        key_box = QWidget()
        key_layout = QHBoxLayout(key_box)
        key_layout.setContentsMargins(0, 0, 0, 0)
        key_layout.addWidget(self.status)
        key_layout.addWidget(self.key_input, 1)
        self.key_box = key_box

    def widgets(self) -> list[QWidget]:
        return [self.name_label, self.key_box, self.save_button, self.clear_button, self.model_input, self.url_input,
                self.test_button]

    def _save(self) -> None:
        raw = self.key_input.text().strip()
        if raw:
            self.key_input.clear()
            self._view._save_key(self.provider, raw)

    def _save_endpoint(self) -> None:
        endpoint = (self.model_input.text().strip(), self.url_input.text().strip())
        if endpoint != self._endpoint:
            self._endpoint = endpoint
            self._view._save_endpoint(self.provider, *endpoint)

    def show_status(self, status: AIStatus) -> None:
        spec = PROVIDER_DEFAULTS[self.provider]
        self.name_label.setText(f"<b>{spec.label}</b>" + (" ●" if status.active else ""))
        if status.enabled:
            self.status.set_state("ok", status.masked_key or "key")
            self.status.setToolTip(f"Guardada en {status.backend}")
        else:
            self.status.set_state("na", "sin key")
            self.status.setToolTip("")
        self.clear_button.setEnabled(status.enabled)
        self.test_button.setEnabled(status.enabled)
        model = "" if status.model == spec.model else status.model
        url = "" if status.base_url == spec.base_url.rstrip("/") else status.base_url
        self._endpoint = (model, url)
        self.model_input.setText(model)
        self.url_input.setText(url)
