"""Punto de entrada de la app de escritorio y ventana principal.

    vektor ui --mock                 simulador de auto (sin hardware)
    vektor ui --mock --mock-ai       + copiloto simulado (sin API key ni tokens)
    vektor ui                        vLinker FS real (autodetección del puerto)
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Callable
from pathlib import Path

import pyqtgraph as pg
from PySide6.QtCore import QEasingCurve, QProcess, Qt, QTimer, QUrl, QVariantAnimation
from PySide6.QtGui import QCloseEvent, QDesktopServices, QIcon
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from ..analytics.snapshot_builder import SnapshotError, snapshot_from_session, to_compact_json
from ..config import DESKTOP_APP_ID, ICON_SVG, AppConfig, provider_label
from ..i18n import LANGUAGE_SETTING, install_qt, language_from_env_or, tr
from ..models.diagnostics import TelemetrySnapshot
from ..models.extended import signal_id
from ..models.telemetry import PIDReading, SessionMode
from ..models.vehicle import VehicleProfile
from ..models.workshop_case import CASE_STATUS_LABELS, CaseCheckpoint, DiagnosticCase
from ..obd.module_scan import STATE_LABELS as MODULE_DTC_STATES
from ..services.battery_test import BatteryVerdict
from ..services.case_manager import CaseError, CaseManager, checkpoint_from
from ..services.diagnostics import ClearResult, DiagnosticReport
from ..services.knowledge_base import KnowledgeBase, VehicleKey
from ..services.media_service import MediaService, media_root
from ..services.obdb_service import DownloadResult, OBDbService, suggest_repo
from ..services.obdex_lookup import OBDexLookup
from ..services.session_comparator import compare_sessions
from ..services.settings_service import SettingsService
from ..services.workshop_report import ReportData, write_pdf
from ..services.workshop_report import collect as collect_report
from ..services.workshop_report import default_filename as default_report_name
from ..services.workshop_report import render_html as render_report_html
from ..storage.database import Database
from .connectivity import Connectivity, OnlineGate, show_offline_popup
from .state_bridge import (
    HISTORY_SECONDS,
    Alert,
    CanState,
    ConnectionInfo,
    ConnectionRequest,
    ExtendedState,
    ObdController,
    RecordingInfo,
    SnapshotExtras,
    StateBridge,
    TaskRunner,
    UiPreferences,
    VehicleInfo,
)
from .theme import COLORS, STATE_FG, apply_theme
from .views.assistant_view import AssistantView
from .views.can_view import CanView
from .views.car_view import CarView
from .views.compare_view import CompareView
from .views.driving_view import DrivingView
from .views.knowledge_view import KnowledgeView
from .views.modules_view import ModulesView
from .views.monitor_view import MonitorView
from .views.parked_view import ParkedView
from .views.sessions_view import SessionsView
from .views.settings_view import SettingsView
from .widgets.battery_dialog import BatteryDialog
from .widgets.calibration_dialog import REMOVE_RESULT, CalibrationDialog
from .widgets.case_dialog import CaseChoice, CaseDialog
from .widgets.claude_copilot_panel import QUICK_PROMPTS, CopilotPanel
from .widgets.common import ButtonSpinner, WrappingStatusLabel
from .widgets.header_bar import HeaderBar
from .widgets.obdb_dialog import OBDbDialog
from .widgets.odometer_dialog import ODOMETER_UNIT_SETTING, OdometerDialog, parse_unit

log = logging.getLogger(__name__)

COPILOT_VISIBLE_SETTING = "ui.copilot_visible"
COPILOT_WIDTH_SETTING = "ui.copilot_width"
OBDB_AUTO_SETTING = "obdb.auto_download"     # «1» (por defecto): bajar el perfil de OBDb al conectar o abrir un caso        # ancho de la barra lateral del copiloto (px), al arrastrar su borde

NAV_ITEMS = (
    ("parked", "◉  Parked / Diagnostics"),
    ("driving", "▶  Driving / Blackbox"),
    ("sessions", "≡  Sesiones"),
    ("compare", "⇄  Comparar"),
    ("modules", "⬡  Módulos / DIDs"),
    ("can", "≋  Monitor CAN"),
    ("knowledge", "✎  Conocimiento"),
    ("monitors", "✓  Automonitoreo"),
    ("car", "◆  Mi auto"),
    ("assistant", "✚  Asistente"),
    ("settings", "⚙  Configuración"),
)


TELEMETRY_SIGNALS_SETTING = "ui.telemetry_signals"
DRIVING_SIGNALS_SETTING = "ui.driving_signals"
NAV_COLLAPSED_SETTING = "ui.nav_collapsed"
NAV_WIDTH, NAV_RAIL_WIDTH = 210, 56


class MainWindow(QMainWindow):
    def __init__(self, db: Database, cfg: AppConfig, args: argparse.Namespace) -> None:
        super().__init__()
        self.setWindowTitle(f"Vektor OBD {__version__}")
        self.resize(1600, 960)
        self.db = db
        self.cfg = cfg
        self.args = args
        self.settings = SettingsService(db, cfg.keyring_service)
        self._obdb_tried: set[tuple[str, int]] = set()
        self.prefs = UiPreferences(self.settings, cfg)
        self.bridge = StateBridge(self)
        self.runner = TaskRunner(self.bridge)
        self.controller = ObdController(self.bridge, db, cfg, self.prefs)
        self.controller.profile_choice = getattr(args, "profile", "auto") or "auto"
        self.kb = KnowledgeBase(db, cfg.nhtsa_recalls_url, cfg.http_timeout_s)
        self.cases = CaseManager(db)
        self.media = MediaService(db, media_root(cfg.data_dir))

        # --- estructura ----------------------------------------------------------------
        root = QWidget()
        root.setObjectName("Root")
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.header = HeaderBar()
        outer.addWidget(self.header)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        outer.addWidget(self.splitter, 1)
        main = QWidget()
        main_layout = QHBoxLayout(main)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)
        main_layout.addWidget(self._build_nav())
        self.stack = QStackedWidget()
        main_layout.addWidget(self.stack, 1)
        self.splitter.addWidget(main)
        self.main_area = main

        self.parked = ParkedView(self.bridge)
        self.driving = DrivingView()
        self.sessions = SessionsView(db, self.runner, self.prefs.anonymize_vin)
        default_mock = args.mock if getattr(args, "mock", None) else None
        self.settings_view = SettingsView(db, self.settings, self.prefs, self.runner, default_mock,
                                          bench_dir=cfg.bench_dir)
        self.compare = CompareView(db, self.runner)
        self.modules = ModulesView(str(cfg.profiles_dir))
        self.can_view = CanView(db, self.runner)
        self.knowledge = KnowledgeView(db, self.kb, self.runner)
        self.monitors = MonitorView(db, self.runner)
        self.car = CarView(db, self.runner, offline=bool(getattr(args, "offline", False)))
        self.assistant = AssistantView()
        self.obdex = OBDexLookup(db)
        self.views: dict[str, QWidget] = {"parked": self.parked, "driving": self.driving, "sessions": self.sessions,
                                          "compare": self.compare, "modules": self.modules, "can": self.can_view,
                                          "knowledge": self.knowledge, "monitors": self.monitors,
                                          "car": self.car, "settings": self.settings_view,
                                          "assistant": self.assistant}
        # Cada vista va dentro de un área con scroll: así su ancho mínimo (tablas, tarjetas lado a
        # lado) nunca obliga a la ventana a crecer más que la pantalla al llegar datos del auto.
        self._pages: dict[str, QWidget] = {}
        for key, view in self.views.items():
            page = view if isinstance(view, QScrollArea) else _scrollable(view)
            self._pages[key] = page
            self.stack.addWidget(page)

        self.copilot = CopilotPanel(db, self.settings, cfg.ai, self.runner, mock_ai=args.mock_ai,
                                    simulate_offline=args.simulate_offline,
                                    provider_override=getattr(args, "provider", None))
        self.connectivity = Connectivity(self, force_offline=bool(getattr(args, "no_internet", False)))
        self.online_gate = OnlineGate(self.connectivity, self)
        self.internet_label = QLabel("")
        self.copilot.set_obd_access(self.controller.run_ai_requests, lambda: self.controller.connected)
        self.copilot.set_case_services(self.cases, self.media,
                                       lambda: self.controller.vehicle.vin if self.controller.vehicle else None)
        self.splitter.addWidget(self.copilot)
        self.splitter.setStretchFactor(0, 1)
        self._copilot_width = int(self.settings.get(COPILOT_WIDTH_SETTING, "440") or 440)
        self.splitter.setSizes([1160, self._copilot_width])
        self._width_timer = QTimer(self)
        self._width_timer.setSingleShot(True)
        self._width_timer.setInterval(600)
        self._width_timer.timeout.connect(self._save_copilot_width)
        self.splitter.splitterMoved.connect(lambda _pos, _index: self._width_timer.start())

        # Mensajes completos: si no caben en una línea la barra crece (con el ancho real, no el mínimo).
        self.status = WrappingStatusLabel("Listo. Conecta el vLinker FS o elige un perfil de simulador en Configuración.")
        self.statusBar().addWidget(self.status, 1)
        self.statusBar().addPermanentWidget(self.internet_label)
        self.statusBar().addPermanentWidget(QLabel(f"SQLite: {cfg.db_path}"))
        self._register_online_features()
        self.connectivity.changed.connect(self._on_internet)
        self._on_internet(self.connectivity.online, initial=True)

        self._wire()
        self._set_copilot_visible(self.settings.get(COPILOT_VISIBLE_SETTING, "1") != "0", persist=False)
        self.driving.set_thresholds(self.prefs.thresholds)
        self.assistant.set_atf_threshold(self.prefs.thresholds.atf_max_c)
        self._set_mode(args.mode)
        self.sessions.reload()
        active = self.cases.active_case()
        if active is not None:                       # seguir donde se quedó la última vez
            self.copilot.restore_case(self.cases.restore_case_state(active.id))
            self._auto_obdb_for_case(active.vin)
        self._refresh_cases()

    def _build_nav(self) -> QFrame:
        nav = QFrame()
        nav.setObjectName("NavRail")
        nav.setFixedWidth(NAV_WIDTH)
        self.nav = nav
        layout = QVBoxLayout(nav)
        layout.setContentsMargins(8, 10, 8, 14)
        layout.setSpacing(4)
        self.nav_toggle = QPushButton("☰")
        self.nav_toggle.setObjectName("NavToggle")
        self.nav_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.nav_toggle.setToolTip("Esconder / mostrar el menú (Ctrl+B)")
        self.nav_toggle.clicked.connect(lambda: self.set_nav_collapsed(not self._nav_collapsed))
        layout.addWidget(self.nav_toggle, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addSpacing(4)
        self._nav_collapsed: bool = False
        self._nav_anim: QVariantAnimation | None = None
        self.nav_group = QButtonGroup(self)
        self.nav_buttons: dict[str, QPushButton] = {}
        for key, text in NAV_ITEMS:
            button = QPushButton(text)
            button.setObjectName("Nav")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _=False, k=key: self.navigate(k))
            self.nav_group.addButton(button)
            self.nav_buttons[key] = button
            layout.addWidget(button)
        layout.addStretch(1)
        self.nav_hint = QLabel("Ctrl+1…9 y Ctrl+0 cambian de vista · Ctrl+B esconde el menú")
        self.nav_hint.setObjectName("Dim")
        self.nav_hint.setWordWrap(True)
        layout.addWidget(self.nav_hint)
        return nav

    def set_nav_collapsed(self, collapsed: bool, animate: bool = True) -> None:
        """Menú lateral tipo drawer: plegado queda un riel de íconos (con tooltip); desplegado, el texto completo."""
        self._nav_collapsed = collapsed
        for key, text in NAV_ITEMS:
            button = self.nav_buttons[key]
            icon, _, label = text.partition("  ")
            button.setText(icon if collapsed else text)
            button.setToolTip(label if collapsed else "")
            button.setProperty("rail", collapsed)
            button.style().unpolish(button)
            button.style().polish(button)
        self.nav_hint.setVisible(not collapsed)
        self.nav_toggle.setText("☰" if collapsed else "☰  " + tr("Menú"))
        target = NAV_RAIL_WIDTH if collapsed else NAV_WIDTH
        if self._nav_anim is not None:
            self._nav_anim.stop()
        if not animate:
            self.nav.setFixedWidth(target)
        else:
            anim = QVariantAnimation(self)
            anim.setStartValue(self.nav.width())
            anim.setEndValue(target)
            anim.setDuration(160)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.valueChanged.connect(lambda w: self.nav.setFixedWidth(int(w)))
            anim.start()
            self._nav_anim = anim
        self.settings.set(NAV_COLLAPSED_SETTING, "1" if collapsed else "0")

    # ------------------------------------------------------------------ cableado de señales
    def _wire(self) -> None:
        b, c = self.bridge, self.controller
        b.connection_changed.connect(self._on_connection)
        b.vehicle_changed.connect(self._on_vehicle)
        b.diagnostics_changed.connect(self._on_diagnostics)
        b.diagnostics_failed.connect(self.parked.show_diagnostics_error)
        b.dtcs_cleared.connect(self._show_clear_result)
        self.parked.clear_dtcs_requested.connect(self._confirm_clear_dtcs)
        b.readings_updated.connect(self._on_readings)
        b.recording_changed.connect(self._on_recording)
        b.alert_raised.connect(self._on_alert)
        b.marker_added.connect(self.driving.add_marker)
        b.status_message.connect(self._set_status)
        b.error_raised.connect(self._show_error)

        self.header.mode_changed.connect(lambda m: self._set_mode("driving" if m == "driving" else "parked"))
        self.header.capture_requested.connect(lambda: self.capture_and_ask(""))
        self.header.connect_requested.connect(lambda: c.connect_adapter(self.settings_view.connection_request()))
        self.header.disconnect_requested.connect(c.disconnect_adapter)
        self.header.odometer_edit_requested.connect(self._edit_odometer)
        self.header.case_switch_requested.connect(lambda: self._open_case_dialog(switching=True))
        self.header.case_details_requested.connect(lambda: self._open_case_dialog(switching=False))
        self.header.case_delete_requested.connect(self._delete_case)
        self.header.case_new_requested.connect(lambda: self._switch_case(CaseChoice("new")))
        self.header.case_open_requested.connect(lambda case_id: self._switch_case(CaseChoice("open", case_id=case_id)))
        self.copilot.case_changed.connect(self._refresh_cases)
        self.header.set_odometer_unit(parse_unit(self.settings.get(ODOMETER_UNIT_SETTING)))

        self.parked.refresh_diagnostics.connect(c.refresh_diagnostics)
        self.parked.explain_freeze_frame.connect(lambda: self.capture_and_ask(QUICK_PROMPTS["Explain Freeze Frame"]))
        self.parked.record_toggled.connect(c.set_recording)
        self.parked.modules_requested.connect(self._scan_other_modules)
        saved_signals = self.settings.get(TELEMETRY_SIGNALS_SETTING)
        if saved_signals is not None:
            self.parked.set_signals([k for k in saved_signals.split(",") if k])
        self.parked.signals_changed.connect(lambda keys: self.settings.set(TELEMETRY_SIGNALS_SETTING, ",".join(keys)))
        self.parked.report_requested.connect(self._generate_report)
        self.car.report_requested.connect(self._generate_report)
        self.car.battery_requested.connect(self._battery_test)
        self.car.status.connect(self._set_status)
        b.history_changed.connect(self.car.set_history)
        saved_driving = self.settings.get(DRIVING_SIGNALS_SETTING)
        if saved_driving:
            self.driving.set_signals([k for k in saved_driving.split(",") if k])
        self.driving.signals_changed.connect(
            lambda keys: self.settings.set(DRIVING_SIGNALS_SETTING, ",".join(keys)))
        self.driving.record_toggled.connect(c.set_recording)
        self.driving.marker_requested.connect(c.drop_marker)
        self.sessions.analyze_session.connect(self._analyze_session)
        self.sessions.sessions_deleted.connect(self._sessions_deleted)

        sv = self.settings_view
        sv.connect_requested.connect(c.connect_adapter)
        sv.disconnect_requested.connect(c.disconnect_adapter)
        sv.calibrate_requested.connect(c.calibrate_odometer)
        sv.odometer_unit_changed.connect(lambda unit: self.header.set_odometer_unit(parse_unit(unit)))
        sv.ai_settings_changed.connect(self.copilot.refresh_ai_state)
        sv.provider_selected.connect(self._provider_selected)
        self.copilot.provider_changed.connect(lambda _name: sv.refresh_ai_status())
        sv.preferences_changed.connect(self._on_preferences)
        sv.queue_flush_requested.connect(self.copilot.flush_queue)
        sv.restart_requested.connect(self._restart)

        # --- Fase 4 ----------------------------------------------------------------------
        b.extended_changed.connect(self._on_extended)
        b.can_changed.connect(self._on_can)
        m = self.modules
        m.profile_selected.connect(c.set_extended_profile)
        m.sampling_toggled.connect(c.set_extended_enabled)
        m.read_now.connect(lambda: self._read_dids_with_spinner(m.read_spinner))
        m.reload_profiles.connect(c.reload_profiles)
        m.obdb_requested.connect(self._download_obdb)
        m.calibrate_requested.connect(self._calibrate_did)
        m.forget_support_requested.connect(self._forget_did_support)
        m.obdb_auto_check.setChecked(self.settings.get(OBDB_AUTO_SETTING, "1") != "0")
        m.obdb_auto_check.toggled.connect(self._set_obdb_auto)
        m.raw_requested.connect(lambda tx, rx, req: c.raw_request(tx, rx, req, self.modules.show_raw_result,
                                                                        self.modules.show_raw_error))
        self.can_view.start_requested.connect(c.start_can)
        self.monitors.read_requested.connect(c.read_monitor_tests)
        self.monitors.ask_ai_requested.connect(self.capture_and_ask)
        b.monitor_report_changed.connect(self.monitors.set_report)
        b.monitor_failed.connect(self.monitors.show_error)
        m.scan_requested.connect(c.scan_modules)
        m.ai_requested.connect(self.capture_and_ask)
        b.module_scan_changed.connect(m.set_module_scan)
        b.module_scan_changed.connect(self.assistant.set_module_scan)
        a = self.assistant
        a.read_now.connect(lambda: self._read_dids_with_spinner(a.read_spinner))
        a.ai_requested.connect(self.capture_and_ask)
        a.fast_keys_changed.connect(c.set_fast_dids)
        b.module_scan_progress.connect(m.set_scan_progress)
        b.module_scan_failed.connect(m.set_scan_failed)
        m.module_reread.connect(lambda tx, bus: c.reread_module(tx, bus))
        m.module_clear.connect(lambda tx, bus: c.clear_module(tx, bus))
        b.module_busy.connect(m.set_module_busy)
        b.module_clear_done.connect(m.set_clear_result)
        self.can_view.stop_requested.connect(c.stop_can)
        self.can_view.save_requested.connect(lambda note: c.save_can_capture(note or None, self._can_saved))
        self.knowledge.status.connect(self._set_status)
        self.compare.status.connect(self._set_status)
        self.compare.analyze_requested.connect(self._analyze_comparison)

        self.copilot.open_settings.connect(lambda: self.navigate("settings"))
        self.copilot.hide_requested.connect(lambda: self._set_copilot_visible(False))
        self.header.copilot_toggled.connect(self._set_copilot_visible)
        toggle = self.addAction("toggle-copilot")
        toggle.setShortcut("Ctrl+Shift+A")
        toggle.triggered.connect(lambda: self._set_copilot_visible(not self.copilot.isVisible()))
        self.copilot.expand_requested.connect(self._set_copilot_expanded)
        expand = self.addAction("expand-copilot")
        expand.setShortcut("Ctrl+Shift+E")
        expand.triggered.connect(lambda: self._set_copilot_expanded(self.main_area.isVisible()))
        self.copilot.snapshot_requested.connect(self.capture_and_ask)
        self.copilot.queue_changed.connect(lambda _n: sv.refresh_queue())

        nav_action = self.addAction("toggle-nav")
        nav_action.setShortcut("Ctrl+B")
        nav_action.triggered.connect(lambda: self.set_nav_collapsed(not self._nav_collapsed))
        self.set_nav_collapsed(self.settings.get(NAV_COLLAPSED_SETTING) == "1", animate=False)
        for i, (key, _) in enumerate(NAV_ITEMS[:10], 1):       # Ctrl+1…9 y Ctrl+0; el resto, sin atajo
            action = self.addAction(f"view-{key}")
            action.setShortcut(f"Ctrl+{i % 10}")
            action.triggered.connect(lambda _=False, k=key: self.navigate(k))

    # ------------------------------------------------------------------ navegación / modo
    def navigate(self, key: str) -> None:
        if key in {"parked", "driving"}:
            self._set_mode("driving" if key == "driving" else "parked")
            return
        self._show_view(key)
        if key == "sessions":
            self.sessions.reload()
        elif key == "compare":
            self.compare.reload()
        elif key == "knowledge":
            self.knowledge.refresh_vehicles(self.controller.vehicle.vin if self.controller.vehicle else None)
        elif key == "can":
            self.can_view.reload_saved()
        elif key == "settings":
            self.settings_view.refresh_queue()
        elif key == "car":
            self.car.reload()

    def _show_view(self, key: str) -> None:
        self.stack.setCurrentWidget(self._pages[key])
        self.nav_buttons[key].setChecked(True)

    def _set_mode(self, mode: SessionMode) -> None:
        self.controller.set_mode(mode)
        self.header.set_mode(mode)
        self._show_view(mode)

    # ------------------------------------------------------------------ estado entrante
    def _on_diagnostics(self, report: DiagnosticReport | None) -> None:
        self.parked.set_report(report)
        self.assistant.set_report(report)
        if report is not None and report.all_dtcs:
            # SQLite local con índices: < 1 ms, no hace falta otro hilo.
            self.parked.dtc_panel.set_obdex(self.obdex.analyze_dtc_set(report.all_dtcs))

    def _on_connection(self, info: ConnectionInfo) -> None:
        self.header.set_connection(info)
        self.settings_view.set_connection(info)
        connected = info.state == "connected"
        self.modules.set_connected(connected)
        self.can_view.set_connected(connected)
        self.monitors.set_connected(connected)
        self.assistant.set_connected(connected)
        if info.state == "disconnected":
            self._on_vehicle(None)
            self.parked.set_report(None)
        if info.state in {"error", "disconnected"}:
            self._set_status(info.message)

    def _confirm_clear_dtcs(self) -> None:
        """Confirmación explícita antes del Mode 04: el borrado no se puede deshacer."""
        report = self.controller.report
        if not self.controller.connected or report is None:
            self.parked.show_diagnostics_error("Conecta el vLinker FS y lee los códigos antes de borrarlos.")
            return
        codes = [f"{d.code} ({d.kind})" for d in report.stored + report.pending]
        permanent = [d.code for d in report.permanent]
        listing = "\n".join(f"  • {c}" for c in codes) if codes else "  (no hay códigos almacenados ni pendientes)"
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Borrar códigos de falla")
        box.setText("¿Borrar los códigos de falla de la ECU?")
        box.setInformativeText(
            f"Se borrarán:\n{listing}\n\n"
            "Esto también:\n"
            "  • apaga la luz de check engine (MIL);\n"
            "  • borra el freeze frame (los datos de cuando apareció la falla);\n"
            "  • reinicia los monitores de emisiones: quedarán «Incomplete» y el auto no pasará una verificación "
            "hasta completar ciclos de manejo;\n"
            "  • reinicia la distancia desde el borrado (el odómetro estimado se ajusta solo).\n\n"
            + (f"Los permanentes ({', '.join(permanent)}) no se borran: la ECU los quita sola.\n\n" if permanent else "")
            + "Si la falla sigue presente, el código volverá. Hazlo con el motor APAGADO y el contacto en ON. "
            "No se puede deshacer; queda registrado como nota del vehículo.")
        clear = box.addButton("Borrar códigos", QMessageBox.ButtonRole.DestructiveRole)
        cancel = box.addButton("Cancelar", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(cancel)
        box.exec()
        if box.clickedButton() is not clear:
            return
        self.parked.dtc_panel.set_busy(True, clearing=True)
        self._set_status("Borrando códigos de falla (Mode 04)…")
        self.controller.clear_dtcs()

    def _show_clear_result(self, result: ClearResult) -> None:
        icon = QMessageBox.Icon.Warning if result.remaining else QMessageBox.Icon.Information
        title = "Códigos borrados" if not result.remaining else "Borrado hecho, pero hay códigos que volvieron"
        QMessageBox(icon, title, result.summary(), QMessageBox.StandardButton.Ok, self).exec()
        self.knowledge.refresh_vehicles(self.controller.vehicle.vin if self.controller.vehicle else None)

    def _edit_odometer(self) -> None:
        """«✎ Editar» de la cabecera: lectura del tablero → calibra la base de la estimación."""
        vehicle = self.controller.vehicle
        if vehicle is None or vehicle.vin is None or not self.controller.connected:
            QMessageBox.information(self, "Editar odómetro",
                                    "Conecta el vLinker FS con el contacto en ON: la app necesita leer la distancia "
                                    "que reporta la ECU (0131) para seguir el odómetro desde tu lectura.")
            return
        unit = parse_unit(self.settings.get(ODOMETER_UNIT_SETTING))
        dialog = OdometerDialog(vehicle.odometer, vehicle.vin, unit, self)
        if dialog.exec() != OdometerDialog.DialogCode.Accepted:
            return
        self.settings.set(ODOMETER_UNIT_SETTING, dialog.unit())
        self.header.set_odometer_unit(dialog.unit())
        self.controller.calibrate_odometer(dialog.value_km())

    # ------------------------------------------------------------------ casos de taller
    def _refresh_cases(self) -> None:
        self.header.set_cases(self.cases.active_case(), self.cases.list_recent_cases(12, include_resolved=False))

    def _delete_case(self, case_id: int) -> None:
        case = self.db.get_case(case_id)
        if case is None:
            self._refresh_cases()
            return
        usage = self.db.case_usage(case_id)
        text = tr("¿Eliminar el caso {0}?").format(case.label) + "\n\n" + tr(
            "Se borran sus datos (placa, cliente, notas y punto de control), {0} foto(s) y {1} consulta(s) "
            "pendiente(s) a la IA. No se puede deshacer.").format(usage["chat_attachments"], usage["ai_offline_queue"])
        text += "\n\n" + tr("Se conservan, ya sin caso, {0} sesión(es) grabada(s) y {1} conversación(es) con la IA."
                              ).format(usage["sessions"], usage["ai_conversations"])
        box = QMessageBox(QMessageBox.Icon.Warning, tr("Eliminar caso"), text, parent=self)
        delete = box.addButton(tr("Eliminar caso"), QMessageBox.ButtonRole.DestructiveRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        if box.clickedButton() is not delete:
            return
        try:
            paths = self.cases.delete_case(case_id)
        except CaseError as exc:
            self._show_error(tr("Eliminar caso"), str(exc))
            return
        self.media.purge(case_id, paths)
        self._refresh_cases()
        self._set_status(tr("Caso {0} eliminado").format(case.short_label))

    def _ask_resume_case(self, case: DiagnosticCase) -> bool:
        """Al conectar un auto que ya tiene un caso guardado: ¿volver a ese caso o empezar uno nuevo?"""
        when = case.updated_at.astimezone().strftime("%Y-%m-%d %H:%M")
        details = [tr(CASE_STATUS_LABELS[case.status]), tr("guardado el {0}").format(when)]
        details += [p for p in (case.plate, case.customer) if p and p not in case.label]
        if case.checkpoint is not None and case.checkpoint.dtcs:
            details.append(tr("{0} código(s)").format(len(case.checkpoint.dtcs)))
        text = tr("Este auto ya tiene un caso guardado: {0}.").format(case.label) + "\n" + " · ".join(details)
        text += "\n\n" + tr("¿Quieres volver a ese caso? Se recupera su chat con la IA, sus fotos, notas y "
                              "sesiones. Si empiezas uno nuevo, el anterior queda guardado.")
        box = QMessageBox(QMessageBox.Icon.Question, tr("Volver al caso anterior"), text, parent=self)
        resume = box.addButton(tr("Volver a {0}").format(case.short_label), QMessageBox.ButtonRole.AcceptRole)
        box.addButton(tr("Empezar un caso nuevo"), QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(resume)
        box.exec()
        return box.clickedButton() is resume

    def _open_case_dialog(self, switching: bool) -> None:
        dialog = CaseDialog(self.cases, switching, self)
        accepted = dialog.exec() == CaseDialog.DialogCode.Accepted
        self._refresh_cases()
        if switching and accepted and dialog.choice is not None:
            self._switch_case(dialog.choice)

    def _fresh_snapshot_json(self) -> str | None:
        """Snapshot NUEVO con todo lo que hay en memoria (hasta 15 min de lecturas, códigos, monitores, DIDs,
        módulos). Sin red: los recalls de NHTSA se agregan cuando se le pregunta a la IA."""
        try:
            extras = SnapshotExtras(auto_notes=False, attach_nhtsa=False)
            extras.attach_can = self.can_view.attach_check.isChecked()
            build = self.controller.snapshot_job(HISTORY_SECONDS, self.prefs.anonymize_vin, extras)
            return to_compact_json(build())
        except SnapshotError:
            return None                                  # sin auto conectado o sin lecturas todavía
        except Exception:
            log.exception("No se pudo construir el snapshot del punto de control")
            return None

    def _save_live_buffer(self) -> tuple[int | None, int]:
        """Si no se estaba grabando, guarda las lecturas en memoria (gráficas) como una sesión del caso, para
        verlas después en «Sesiones». Si se estaba grabando, esa sesión ya tiene todo."""
        c = self.controller
        if c.recording.active and c.recording.session_id:
            return c.recording.session_id, c.recording.samples
        samples = self.bridge.recent_samples(HISTORY_SECONDS)
        if not samples:
            return None, 0
        vin = c.vehicle.vin if c.vehicle is not None else None
        try:
            session_id = self.db.create_session(vin, c.mode, c.connection.protocol, None)
            count = self.db.insert_samples(session_id, samples)
            self.db.close_session(session_id, "checkpoint", count)
        except Exception:
            log.exception("No se pudieron guardar las lecturas en memoria")
            return None, 0
        self.cases.link_session(session_id)
        return session_id, count

    def _module_dtcs(self) -> list[str] | None:
        scan = self.controller.last_module_scan
        if scan is None:
            return None
        return [f"{m.name} ({m.tx}): {d.label} · {MODULE_DTC_STATES[d.state]}" + (" · testigo" if d.lamp else "")
                for m, d in scan.dtcs]

    def _checkpoint(self) -> CaseCheckpoint:
        """Todo lo del auto actual, en el momento de guardar: snapshot nuevo, lecturas, códigos y módulos."""
        c = self.controller
        report = c.report
        session_id, samples = self._save_live_buffer()
        return checkpoint_from(
            snapshot_json=self._fresh_snapshot_json() or self.copilot.snapshot_json,
            dtcs=[d.code for d in report.all_dtcs] if report is not None else (),
            mil_on=report.readiness.mil_on if report is not None and report.readiness else None,
            odometer_km=c.odometer_km,
            session_id=session_id,
            conversation_id=self.copilot.conversation_id,
            module_dtcs=self._module_dtcs(),
            sample_count=samples or None)

    def _clear_vehicle_views(self) -> None:
        """Nada del auto anterior queda a la vista: chat, gráficas, lecturas, códigos y módulos."""
        self.copilot.clear_for_switch()
        self.bridge.reset_history()
        self.parked.plot.clear()
        self.parked.set_capabilities(None)
        self.parked.set_report(None)
        self.driving.set_capabilities(None)
        self.controller.last_module_scan, self.controller.last_module_scan_at = None, None
        self.modules.clear_scan()

    def _switch_case(self, choice: CaseChoice) -> None:
        """Guardar y cambiar de carro: detiene vLinker y grabación, consolida el caso, limpia y abre el otro."""
        if self.copilot.busy:
            self._show_error("Espera a la IA", "El copiloto está respondiendo: espera a que termine antes de "
                                               "cambiar de carro.")
            return
        self._set_status("Guardando el caso: lecturas, códigos y snapshot…")
        checkpoint = self._checkpoint()
        vehicle = self.controller.vehicle
        current_vin = vehicle.vin if vehicle is not None and self.controller.connected else None
        try:
            self.controller.disconnect_adapter()          # detiene el muestreo y cierra la sesión grabada
            previous = self.cases.save_and_close_current(checkpoint, choice.leave_status, vin=current_vin)
            self._clear_vehicle_views()
            reused = False
            if choice.action == "new":
                case, created = self.cases.open_or_create(plate=choice.plate, customer=choice.customer)
                reused = not created
                state = self.cases.restore_case_state(case.id)
            else:
                assert choice.case_id is not None
                state = self.cases.switch_to_vehicle(str(choice.case_id))
        except CaseError as exc:
            self._show_error("No se pudo cambiar de caso", str(exc))
            self._refresh_cases()
            return
        self.copilot.restore_case(state)
        self._refresh_cases()
        self._auto_obdb_for_case(state.case.vin)
        saved = ""
        if previous is not None:
            kept = previous.checkpoint
            detail = []
            if kept is not None and kept.sample_count:
                detail.append(f"{kept.sample_count:,} lecturas")
            if kept is not None and kept.snapshot_json:
                detail.append("snapshot")
            saved = (f"Caso #{previous.id} guardado ({CASE_STATUS_LABELS[previous.status]}"
                     + (f"; {', '.join(detail)}" if detail else "") + "). ")
        again = " (ya existía para ese auto: se retomó, no se duplicó)" if reused else ""
        self._set_status(saved + f"Caso {state.case.short_label} activo{again}. Conecta el vLinker en "
                         f"{state.case.label}.")

    def _on_vehicle(self, vehicle: VehicleInfo | None) -> None:
        if vehicle is not None:
            before = self.cases.active_case_id
            try:
                candidate = self.cases.previous_case_for(vehicle.vin)
                resume = None if candidate is None else self._ask_resume_case(candidate)
                switch = self.cases.on_vehicle_identified(vehicle.vin, resume=resume)
            except CaseError:
                switch, candidate, resume = None, None, None
            if switch is not None and candidate is not None and switch.case.id == candidate.id \
                    and switch.merged_from is None and not switch.switched and before != candidate.id:
                # Sin caso activo (p. ej. tras «Guardar y cambiar carro»): se volvió al caso guardado de este auto.
                self.copilot.clear_for_switch()
                self.copilot.restore_case(self.cases.restore_case_state(switch.case.id))
                self._set_status(tr("Retomado el caso {0}.").format(switch.case.label))
            elif switch is not None and resume is False and switch.created:
                self.copilot.clear_for_switch()
                self._set_status(tr("Caso nuevo para este auto ({0} queda guardado).").format(
                    candidate.label if candidate else "?"))
            elif switch is not None and switch.merged_from is not None:
                # Se abrió un caso nuevo para un auto que ya tenía uno: se unieron en vez de duplicarse.
                self.copilot.clear_for_switch()
                self.copilot.restore_case(self.cases.restore_case_state(switch.case.id))
                self._set_status(f"Este auto ya tenía el caso #{switch.case.id}: se le unió el caso "
                                 f"#{switch.merged_from} (chat, fotos y notas) para no duplicarlo.")
            elif switch is not None and switch.switched:
                # Se conectó OTRO auto sin pasar por «cambiar carro»: el caso anterior quedó en pausa.
                self.copilot.clear_for_switch()
                self.copilot.restore_case(self.cases.restore_case_state(switch.case.id))
                self._set_status(f"Otro VIN conectado: caso #{switch.previous.id if switch.previous else '?'} en "
                                 f"pausa, caso #{switch.case.id} activo.")
            self._refresh_cases()
        self.header.set_vehicle(vehicle)
        caps = vehicle.caps if vehicle else None
        self.parked.set_capabilities(caps)
        self.driving.set_capabilities(caps)
        self.settings_view.set_vehicle(vehicle)
        self.modules.set_make(vehicle.profile.make if vehicle is not None and vehicle.profile else None)
        if vehicle is not None:
            self._auto_obdb(vehicle.profile, "auto conectado")
            self.knowledge.refresh_vehicles(vehicle.vin)
            self.car.nhtsa.simulated = self.controller.simulated
            self.car.nhtsa.offline = self._nhtsa_offline()
            self.car.set_vehicle(vehicle.vin, vehicle.profile,
                                 vehicle.odometer.value_km if vehicle.odometer else None)

    def _on_readings(self, latest: dict[str, PIDReading]) -> None:
        page = self.stack.currentWidget()
        current = next((view for key, view in self.views.items() if self._pages[key] is page), None)
        if current is self.parked:
            self.parked.update_readings(latest)
        elif current is self.driving:
            self.driving.update_readings(latest)
        elif current is self.modules:
            self.modules.update_live(latest)
        self.assistant.set_latest(latest)

    def _on_recording(self, rec: RecordingInfo) -> None:
        if rec.active and rec.session_id:
            self.cases.ensure_active(self.controller.vehicle.vin if self.controller.vehicle else None)
            self.cases.link_session(rec.session_id)
        self.header.set_recording(rec)
        self.parked.set_recording(rec)
        self.driving.set_recording(rec)
        if not rec.active and rec.session_id:
            self.sessions.reload()

    def _provider_selected(self, name: str) -> None:
        """Elegir proveedor en Configuración sustituye al `--provider` con que se abrió la app."""
        self.copilot.provider_override = None
        self.copilot.refresh_ai_state()
        self._set_status(f"Proveedor del copiloto: {provider_label(name)}")

    def _on_extended(self, state: ExtendedState) -> None:
        self.modules.set_state(state)
        self.modules.set_connected(self.controller.connected)
        self._refresh_did_knowledge()
        self.assistant.set_extended(state, self.controller.verifications())
        if self.assistant.fast_check.isChecked():         # otro perfil: otras claves para leer cada segundo
            self.controller.set_fast_dids(self.assistant.fast_keys())

    def _refresh_did_knowledge(self) -> None:
        """Calibraciones e inventario de soporte del auto conectado (lo aprendido de ese VIN)."""
        c = self.controller
        knowledge = c.knowledge if c.connected else None
        if knowledge is None:
            self.modules.set_knowledge({}, "")
            return
        names: dict[str, str] = {}
        for loaded in c.library.loaded:
            for module in loaded.spec.modules if loaded.spec else []:
                names.setdefault(module.tx_header.upper(), module.name)
        parts: list[str] = []
        missing_by: list[str] = []
        total_ok = 0
        for tx, (ok, missing) in knowledge.support_counts().items():
            name = names.get(tx, "módulo")
            label = name if tx in name else f"{name} ({tx})"
            parts.append(f"{label}: {ok} responden" + (f", {missing} no existen" if missing else ""))
            total_ok += ok
            if missing:
                missing_by.append(f"{missing} en {label}")
        text = detail = ""
        if parts:
            text = f"Aprendido de este auto: {total_ok} peticiones responden"
            text += f"; no existen {', '.join(missing_by)} (ya no se piden)." if missing_by else "."
            detail = "\n".join(parts)
        self.modules.set_knowledge(c.verifications(), text, detail, bool(missing_by))

    def _calibrate_did(self, key: str) -> None:
        c, view = self.controller, self.modules
        reading, located = c.extended.readings.get(key), c.did_location(key)
        if c.knowledge is None or located is None or reading is None or reading.value is None:
            view.set_calibrating(False)
            self._show_error("No se puede calibrar", "Conecta el auto y lee el DID primero (botón «Leer ahora»).")
            return
        module, did = located
        app_value = reading.uncorrected if reading.uncorrected is not None else reading.value
        existing = c.knowledge.calibration(signal_id(module, did))
        dialog = CalibrationDialog(did.name, f"{module.name} · {did.mode} {did.did}", did.unit, app_value,
                                   existing, self)
        QApplication.restoreOverrideCursor()          # el cursor de espera no debe seguir dentro del diálogo
        result = dialog.exec()
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)

        def failed(exc: BaseException) -> None:
            view.set_calibrating(False)
            self._show_error("No se pudo guardar la calibración", str(exc))

        def finished(message: str) -> None:
            view.set_calibrating(False)
            self._set_status(message)
            self._refresh_did_knowledge()

        if result == REMOVE_RESULT:
            view.set_calibrating(True, "⏳ Quitando…")
            c.remove_did_calibration(key, lambda: finished(f"Calibración quitada: {did.name}"), failed)
        elif result == QDialog.DialogCode.Accepted and dialog.reference_value is not None:
            view.set_calibrating(True, "⏳ Guardando…")
            c.calibrate_did(key, app_value, dialog.reference_value, dialog.mode, dialog.instrument, dialog.note,
                            lambda cal: finished(f"{did.name}: {cal.summary()}" if cal else "No se pudo calibrar"),
                            failed)
        else:
            view.set_calibrating(False)

    def _forget_did_support(self) -> None:
        removed = self.controller.forget_did_support()
        self._set_status(f"Se olvidaron {removed} peticiones aprendidas: la próxima lectura vuelve a probarlas.")
        self._refresh_did_knowledge()

    def _obdb_service(self) -> OBDbService:
        return OBDbService(self.cfg.obdb_profiles_dir, timeout_s=max(15.0, self.cfg.http_timeout_s),
                           offline=bool(getattr(self.args, "offline", False)))

    # ------------------------------------------------------------------ internet
    def _register_online_features(self) -> None:
        """Lo único que necesita internet. Todo lo demás funciona sin conexión."""
        gate = self.online_gate
        gate.register(self.car.nhtsa.card_header_button, "Actualizar desde NHTSA")
        gate.register(self.knowledge.recalls_button, "Recalls NHTSA")
        gate.register(self.modules.obdb_button, "Descargar perfil de OBDb")
        for row in self.settings_view._key_rows.values():
            gate.register(row.test_button, "Probar la API key")
        if not self.args.mock_ai:                          # el copiloto simulado no usa la red
            gate.register(self.copilot.sync_button, "Sincronizar la cola del copiloto")
            gate.register(self.settings_view.queue_flush_button, "Sincronizar la cola del copiloto")
            ai = "Análisis con IA"
            for button in (self.header.capture_button, self.copilot.send_button, *self.copilot.chip_buttons,
                           self.parked.dtc_panel.ff_explain, self.modules.ai_button, self.modules.dids_ai_button,
                           self.monitors.ai_button, self.sessions.ai_button, self.compare.ai_button,
                           self.assistant.ask_button):
                gate.register(button, ai)

    def _nhtsa_offline(self) -> bool:
        return bool(getattr(self.args, "offline", False)) or self.controller.offline

    def _on_internet(self, online: bool, initial: bool = False) -> None:
        self.internet_label.setText("" if online else "● " + tr("Sin internet"))
        self.internet_label.setStyleSheet(f"color:{COLORS.warn}; font-weight:700; padding:0 8px;")
        self.internet_label.setToolTip("" if online else tr(
            "Sin conexión a internet: la app funciona igual con el auto y lo guardado. Los análisis con IA, "
            "NHTSA, OBDb y probar API keys esperan a que vuelva la red."))
        self.car.nhtsa.offline = self._nhtsa_offline()
        self.car.nhtsa.no_internet = not online
        self.copilot.set_internet(online)
        if initial:
            return
        if not online:
            self._set_status(tr("Sin conexión a internet: las funciones en línea quedan en pausa"))
            return
        # Volvió la red: todo se rehabilita solo y se reanuda lo que había quedado en pausa.
        self._set_status(tr("Volvió la conexión a internet"))
        vehicle = self.controller.vehicle
        if vehicle is not None and vehicle.vin:
            self.car.nhtsa.load()                         # usa la copia si sigue vigente; si venció, consulta
            self._auto_obdb(vehicle.profile, "volvió internet")
        self.copilot.refresh_queue_count()

    def _auto_obdb(self, profile: VehicleProfile | None, origin: str) -> None:
        """Descarga en segundo plano el perfil de OBDb del auto (al conectarlo o al abrir su caso), una sola vez:
        si ya está guardado no hace nada. Silencioso si OBDb no tiene el modelo o no hay red."""
        if (self.settings.get(OBDB_AUTO_SETTING, "1") == "0" or getattr(self.args, "offline", False)
                or not self.connectivity.online
                or getattr(self.args, "mock", None) or self.controller.simulated):
            return
        if profile is None or not profile.make or not profile.model or profile.year is None:
            return
        repo, year = suggest_repo(profile.make, profile.model), profile.year
        if not repo or (repo, year) in self._obdb_tried:
            return
        self._obdb_tried.add((repo, year))
        service = self._obdb_service()
        if service.path_for(repo, year).exists():
            return
        make, model = profile.make, profile.model

        def done(result: DownloadResult | None) -> None:
            if result is None:
                return
            conv = result.conversion
            self._set_status(f"Perfil de OBDb descargado ({origin}): {conv.signal_count} señales de {repo} {year}, "
                             "comunitarias sin verificar. Ver «Módulos / DIDs».")
            self.controller.reload_profiles()

        def failed(exc: BaseException) -> None:
            log.info("OBDb automático %s %s: %s", repo, year, exc)
            self._set_status(f"OBDb: sin perfil automático para {repo} {year} ({exc})")

        self.runner.run(lambda: service.ensure(make, model, year), on_done=done, on_error=failed)

    def _set_obdb_auto(self, enabled: bool) -> None:
        self.settings.set(OBDB_AUTO_SETTING, "1" if enabled else "0")
        if enabled:
            self._obdb_tried.clear()
            vehicle = self.controller.vehicle
            if vehicle is not None:
                self._auto_obdb(vehicle.profile, "auto conectado")
            elif (case := self.cases.active_case()) is not None:
                self._auto_obdb_for_case(case.vin)

    def _auto_obdb_for_case(self, vin: str | None) -> None:
        if vin:
            self._auto_obdb(self.db.get_vehicle(vin), "caso abierto")

    def _download_obdb(self) -> None:
        """«Descargar perfil de OBDb»: elige repositorio y año, descarga, convierte y recarga los perfiles."""
        vehicle = self.controller.vehicle
        profile = vehicle.profile if vehicle is not None else None
        make, model = (profile.make, profile.model) if profile is not None else (None, None)
        dialog = OBDbDialog(suggest_repo(make, model), profile.year if profile is not None else None, self)
        if dialog.exec() != OBDbDialog.DialogCode.Accepted:
            return
        repo, year = dialog.repo, dialog.year
        service = self._obdb_service()
        self.modules.obdb_button.setEnabled(False)
        self._set_status(f"Descargando el perfil de OBDb {repo} ({year})…")

        def done(result: DownloadResult) -> None:
            self.modules.obdb_button.setEnabled(True)
            conv = result.conversion
            skipped = f" {len(conv.skipped)} señales no se pudieron convertir." if conv.skipped else ""
            self._set_status(f"Perfil OBDb «{conv.profile.name}»: {conv.signal_count} señales para {year}.")
            self.controller.reload_profiles()
            if result.unchanged:
                change = "\n\nNo cambió desde la descarga anterior (mismo checksum)."
            elif result.previous_sha256:
                before = result.previous_commit[:7] if result.previous_commit else "sin commit"
                change = f"\n\nCambió respecto de la descarga anterior ({before} → {(result.commit or 'main')[:7]})."
            else:
                change = ""
            warning = f"\n\n⚠ {result.warning}" if result.warning else ""
            QMessageBox.information(
                self, "Perfil de OBDb listo",
                (f"Se importaron {conv.signal_count} señales de {result.repo} para {year} "
                   f"({conv.excluded_by_year} excluidas por año).{skipped}\n\nVersión: {result.revision_text()}\n"
                   f"sha256 {result.sha256}{change}{warning}\n\nGuardado en {result.path}.\n\n"
                   "Son definiciones comunitarias sin verificar: algunas no existirán en tu motor (la app deja de "
                   "pedirlas tras «no existe», NRC 0x31) y conviene comprobar las importantes con una medición real. "
                   "Elige el perfil en la lista o deja «Automático»."))

        def failed(exc: BaseException) -> None:
            self.modules.obdb_button.setEnabled(True)
            self._show_error("No se pudo importar el perfil de OBDb", str(exc))

        self.runner.run(lambda: service.download(repo, year, make, model), on_done=done, on_error=failed)

    def _on_can(self, state: CanState) -> None:
        self.can_view.set_sniffer(self.controller.sniffer)
        self.can_view.set_state(state)
        self._set_status(state.message, COLORS.crit if state.error else None)

    def _can_saved(self, capture_id: int) -> None:
        self._set_status(f"Captura CAN #{capture_id} guardada en SQLite")
        self.can_view.reload_saved()

    def _scan_other_modules(self) -> None:
        self.navigate("modules")
        self.modules.sections.setCurrentIndex(0)
        self.modules.start_scan()

    # ------------------------------------------------------------------ reporte PDF y batería
    def _generate_report(self) -> None:
        c = self.controller
        vehicle = c.vehicle
        vin = vehicle.vin if vehicle else self.car._vin
        profile = vehicle.profile if vehicle else self.car._profile
        if vin is None:
            QMessageBox.information(self, "Reporte PDF", "Conecta el auto una vez para que la app lo conozca.")
            return
        report = c.report if c.connected else None
        scan = c.last_module_scan if c.connected else None
        scan_at = c.last_module_scan_at
        km = c.odometer_km if c.connected else self.car._km
        live = self.bridge.recent_samples(300) if c.connected else None
        db = self.db

        def build() -> ReportData:
            return collect_report(db, vin, profile, report=report, module_scan=scan, module_scan_at=scan_at,
                                  odometer_km=km, live_samples=live)

        def done(data: ReportData) -> None:
            folder = next((d for d in (Path.home() / "Documentos", Path.home() / "Documents") if d.is_dir()),
                          Path.home())
            path, _ = QFileDialog.getSaveFileName(self, "Guardar reporte para el taller",
                                                  str(folder / default_report_name(data)), "PDF (*.pdf)")
            if not path:
                return
            target = Path(path if path.lower().endswith(".pdf") else path + ".pdf")
            try:
                write_pdf(render_report_html(data, anonymize_vin=self.prefs.anonymize_vin), target)
            except Exception as exc:  # noqa: BLE001 - se muestra al usuario
                self._show_error("No se pudo crear el PDF", str(exc))
                return
            self._set_status(f"Reporte guardado en {target}")
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

        self._set_status("Preparando el reporte…")
        self.runner.run(build, on_done=done, on_error=lambda e: self._show_error("No se pudo preparar el reporte",
                                                                                   str(e)))

    def _battery_test(self) -> None:
        c = self.controller
        if not c.connected or c.vehicle is None:
            QMessageBox.information(self, "Prueba de batería",
                                    "Conecta el vLinker FS con el contacto en ON para hacer la prueba.")
            return
        vehicle = c.vehicle
        make = vehicle.profile.make if vehicle.profile else None

        def save(verdict: BatteryVerdict) -> None:
            self.db.save_battery_test(vehicle.vin, verdict.overall, verdict.to_dict())
            self._set_status(f"Prueba de batería guardada: {verdict.summary}")
            self.car.reload()

        BatteryDialog(c.run_battery_step, save, make, self).exec()

    def _sessions_deleted(self, ids: list[int]) -> None:
        self.compare.reload()
        self._set_status(f"Borradas {len(ids)} sesión(es)")

    def _set_status(self, text: str, color: str | None = None) -> None:
        self.status.setStyleSheet(f"color:{color}; font-weight:700;" if color else "")
        self.status.setText(text)

    def _on_alert(self, alert: Alert) -> None:
        self.driving.add_alert(alert)
        self._set_status(f"⚠ {alert.message}", STATE_FG[alert.level])

    def _on_preferences(self) -> None:
        thresholds = self.prefs.thresholds
        self.controller.alerts.thresholds = thresholds
        self.driving.set_thresholds(thresholds)
        self.assistant.set_atf_threshold(thresholds.atf_max_c)
        self.sessions.anonymize = self.prefs.anonymize_vin

    def _show_error(self, title: str, detail: str) -> None:
        self._set_status(f"{title}: {detail.splitlines()[0] if detail else ''}", COLORS.crit)
        box = QMessageBox(QMessageBox.Icon.Warning, title, detail, QMessageBox.StandardButton.Ok, self)
        box.setModal(False)
        box.show()

    # ------------------------------------------------------------------ snapshot → Claude
    def _set_copilot_visible(self, visible: bool, persist: bool = True) -> None:
        """El copiloto es una barra lateral: se oculta para ganar espacio y se abre al pedirle algo."""
        if visible and not self.copilot.isVisible():
            self.copilot.show()
            sizes = self.splitter.sizes()
            if len(sizes) == 2 and sizes[1] < 380:
                width = self._copilot_width
                self.splitter.setSizes([max(600, sum(sizes) - width), width])
        elif not visible:
            self._set_copilot_expanded(False)
            self.copilot.hide()
        self.header.set_copilot_visible(visible)
        if persist:
            self.settings.set(COPILOT_VISIBLE_SETTING, "1" if visible else "0")

    def _set_copilot_expanded(self, expanded: bool) -> None:
        """Expandido: el copiloto ocupa toda la ventana (se ocultan la navegación y la vista actual)."""
        if expanded and not self.copilot.isVisible():
            self._set_copilot_visible(True)
        self.main_area.setVisible(not expanded)
        self.copilot.set_expanded(expanded)
        if not expanded:
            total = sum(self.splitter.sizes())
            self.splitter.setSizes([max(600, total - self._copilot_width), self._copilot_width])

    def _save_copilot_width(self) -> None:
        sizes = self.splitter.sizes()
        if len(sizes) == 2 and self.main_area.isVisible() and self.copilot.isVisible() and sizes[1] >= 380:
            self._copilot_width = sizes[1]
            self.settings.set(COPILOT_WIDTH_SETTING, str(sizes[1]))

    def _focus_copilot(self) -> None:
        if not self.copilot.isVisible():
            self._set_copilot_visible(True)
        sizes = self.splitter.sizes()
        if len(sizes) == 2 and sizes[1] < 380 and self.main_area.isVisible():
            self.splitter.setSizes([sum(sizes) - self._copilot_width, self._copilot_width])
        self.copilot.input.setFocus()

    def _ai_off_message(self) -> str:
        label = self.copilot.provider_label
        return (f"El copiloto está desactivado: falta la API key de {label}. Configúrala en Configuración, "
                "elige otro proveedor o abre con --mock-ai.")

    def _read_dids_with_spinner(self, spinner: ButtonSpinner) -> None:
        """«Leer ahora» (DIDs o Asistente): animación de carga en el botón hasta que la ECU responde."""
        spinner.start()
        self.controller.read_dids_now(on_finished=spinner.stop)

    def _ai_needs_internet(self) -> bool:
        """Atajos de teclado y señales que no pasan por un botón: el mismo aviso que los botones bloqueados."""
        if self.connectivity.online or self.args.mock_ai:
            return False
        show_offline_popup(self, "Análisis con IA")
        return True

    def capture_and_ask(self, question: str) -> None:
        """Congela la telemetría reciente, la adjunta al panel del copiloto y enfoca el chat."""
        if self._ai_needs_internet():
            return
        self._focus_copilot()
        if not self.copilot.ai_available:
            self._set_status(self._ai_off_message())
            return
        try:
            extras = self.knowledge.extras()
            extras.attach_can = self.can_view.attach_check.isChecked()
            build = self.controller.snapshot_job(self.prefs.snapshot_window_s, self.prefs.anonymize_vin, extras)
        except SnapshotError as exc:
            self._show_error("No hay telemetría para capturar",
                             f"{exc}\n\nTambién puedes analizar una sesión grabada desde «Sesiones».")
            return
        self._set_status("Construyendo snapshot…")
        self.runner.run(build, on_done=lambda snap: self._attach(snap, question),
                        on_error=lambda exc: self._show_error("No se pudo construir el snapshot", str(exc)))

    def _attach(self, snapshot: TelemetrySnapshot, question: str) -> None:
        self._set_status(f"Snapshot capturado: {snapshot.capture.sample_count} muestras, "
                            f"ventana {snapshot.metrics.window_s:,.0f}s")
        self.copilot.attach_snapshot(snapshot, question)
        self._focus_copilot()

    def _analyze_session(self, session_id: int) -> None:
        if self._ai_needs_internet():
            return
        self._focus_copilot()
        if not self.copilot.ai_available:
            self._set_status(self._ai_off_message())
            return
        build = self._session_snapshot_job(session_id, None)
        self.runner.run(build, on_done=lambda snap: self._attach(snap, ""),
                        on_error=lambda exc: self._show_error("No se pudo construir el snapshot", str(exc)))

    def _session_snapshot_job(self, session_id: int, baseline: int | None) -> Callable[[], TelemetrySnapshot]:
        """Snapshot de una sesión grabada + notas del vehículo (+ comparación si hay baseline)."""
        anonymize = self.prefs.anonymize_vin
        extras: SnapshotExtras = self.knowledge.extras()
        specs = self.controller.did_specs()
        db, kb = self.db, self.kb

        def build() -> TelemetrySnapshot:
            snap = snapshot_from_session(db, session_id, None, anonymize, did_specs=specs)
            session = db.get_session(session_id)
            if session is not None and session.vin and (extras.auto_notes or extras.note_ids):
                vehicle = db.get_vehicle(session.vin)
                key = VehicleKey.from_vehicle(vehicle) if vehicle else VehicleKey(session.vin, None, None, None)
                notes = kb.relevant_context(
                    key, dtcs=sorted({d.code for d in snap.diagnostics.dtcs}) if extras.auto_notes else None,
                    fuel_pattern=snap.metrics.fuel.pattern if extras.auto_notes else None,
                    selected_ids=extras.note_ids, mask_vin=snap.vehicle.vin if anonymize else None)
                if not extras.auto_notes:
                    notes = [n for n in notes if n.reason in ("seleccionada por el técnico", "fijada")]
                snap.knowledge = notes
            if baseline is not None:
                snap.comparison = compare_sessions(db, baseline, session_id)
            return snap

        return build

    def _analyze_comparison(self, baseline: int, test: int, context: str) -> None:
        if self._ai_needs_internet():
            return
        self._focus_copilot()
        if not self.copilot.ai_available:
            self._set_status(self._ai_off_message())
            return
        question = ("Valida si la reparación hecha entre la sesión baseline y la de prueba corrigió el síntoma: "
                    "qué confirma la comparación, qué falta por verificar y qué prueba física cierra el caso."
                    + (f" Reparación realizada: {context}" if context else ""))
        self._set_status(f"Construyendo snapshot de la sesión #{test} con la comparación #{baseline}→#{test}…")
        self.runner.run(self._session_snapshot_job(test, baseline), on_done=lambda snap: self._attach(snap, question),
                        on_error=lambda exc: self._show_error("No se pudo construir el snapshot", str(exc)))

    # ------------------------------------------------------------------ arranque / cierre
    def autoconnect(self) -> None:
        if getattr(self.args, "bench", None):
            self.controller.connect_adapter(ConnectionRequest(bench_file=str(Path(self.args.bench).expanduser()),
                                                              offline=self.args.offline))
        elif self.args.mock:
            self.controller.connect_adapter(ConnectionRequest(
                mock_profile=self.args.mock, mock_fault=self.args.mock_fault,
                mock_fault_after_s=self.args.mock_fault_after, offline=self.args.offline))
        elif self.args.port:
            self.controller.connect_adapter(ConnectionRequest(port=self.args.port, baudrate=self.args.baud,
                                                              offline=self.args.offline))

    def _restart(self) -> None:
        """Reabre la app con los mismos argumentos (para aplicar el idioma nuevo)."""
        if self.controller.recording.active:
            QMessageBox.information(self, "Reiniciar", "Detén la grabación antes de reiniciar la app.")
            return
        if QProcess.startDetached(sys.executable, sys.argv):
            self.close()
        else:
            self._show_error("No se pudo reiniciar", "Cierra y vuelve a abrir la app para aplicar el idioma.")

    def closeEvent(self, event: QCloseEvent) -> None:
        self._set_status("Cerrando sesión y puerto…")
        self.controller.shutdown()
        self.runner.shutdown()
        event.accept()


def _scrollable(view: QWidget) -> QScrollArea:
    area = QScrollArea()
    area.setWidget(view)
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    area.setMinimumWidth(320)
    return area


def app_icon() -> QIcon:
    """Icono SVG de la app (escala a cualquier tamaño); si falta, el del tema instalado o uno genérico."""
    if ICON_SVG.exists():
        icon = QIcon(str(ICON_SVG))
        if not icon.isNull():
            return icon
    return QIcon.fromTheme(DESKTOP_APP_ID, QIcon.fromTheme("applications-engineering"))


def run_app(args: argparse.Namespace, cfg: AppConfig, db: Database) -> int:
    # El idioma se instala antes de crear cualquier widget: Qt traduce al vuelo lo que recibe.
    install_qt(language_from_env_or(SettingsService(db, cfg.keyring_service).get(LANGUAGE_SETTING)))
    app = QApplication.instance() or QApplication(sys.argv[:1])
    assert isinstance(app, QApplication)
    app.setApplicationName("Vektor OBD")
    app.setApplicationVersion(__version__)
    # app_id de Wayland / WM_CLASS = nombre del .desktop: GNOME agrupa la ventana con el lanzador y su icono.
    app.setDesktopFileName(DESKTOP_APP_ID)
    app.setWindowIcon(app_icon())
    apply_theme(app)
    pg.setConfigOptions(antialias=True, foreground=COLORS.text_muted, background=COLORS.surface)
    window = MainWindow(db, cfg, args)
    window.show()
    window.autoconnect()
    return int(app.exec())
