"""Puente thread-safe entre el hardware/servicios (hilos Python) y la interfaz Qt (hilo GUI).

Reglas de concurrencia de la app:
    * Ningún acceso al vLinker FS, a SQLite pesado ni a la red ocurre en el hilo GUI.
    * Las operaciones de control OBD (conectar, cambiar modo, releer DTCs, calibrar) se
      serializan en un único hilo `vektor-obd-ctl`; el muestreo lo hace el hilo de
      `SessionLogger` y la escritura su hilo writer (Fase 1).
    * Los hilos nunca tocan widgets: entregan datos con `StateBridge.post()` (señal Qt en
      cola → se ejecuta en el hilo GUI) o depositan lecturas en un búfer con lock que un
      QTimer drena a 5 Hz. Así la UI nunca se bloquea ni recibe miles de señales por segundo.
"""

from __future__ import annotations

import functools
import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, TypeVar

from PySide6.QtCore import QObject, QTimer, Signal

from ..ai.obd_requests import CommandResult, ValidatedRequest
from ..analytics.derived_metrics import compute_derived_metrics
from ..analytics.snapshot_builder import (
    SnapshotError,
    attach_safety,
    build_snapshot,
    pid_means,
    summarize_extended,
)
from ..analytics.wheels_transmission import role_of, to_celsius
from ..config import AppConfig
from ..models.diagnostics import ModuleDTCInfo, TelemetrySnapshot
from ..models.extended import CanCaptureSummary, DIDDefinition, ExtendedReading, ModuleSpec, signal_id
from ..models.monitoring import MonitorReport
from ..models.telemetry import DTCCode, PIDReading, SessionMode
from ..models.vehicle import ECUCapabilities, OdometerReading, ProtocolInfo, VehicleProfile
from ..obd.bench import BenchRecorder, BenchTransport
from ..obd.brand_dtcs import lookup_brand_dtc
from ..obd.bus_manager import BusName, default_buses
from ..obd.can_sniffer import CanFilter, CANSniffer
from ..obd.mock_transport import MockFault, MockTransport
from ..obd.module_clear import ModuleClearResult, ModuleDTCClearer
from ..obd.module_scan import (
    STATE_LABELS,
    ModuleDTCScanner,
    ModuleScanEntry,
    ModuleScanResult,
    save_technical_detail,
)
from ..obd.protocol import ELM327, OBDError
from ..obd.transport import SerialTransport, Transport, TransportDisconnectedError, TransportError
from ..obd.uds_client import ExtendedPoller, UDSClient
from ..services.ai_obd_executor import AIOBDExecutor
from ..services.battery_test import BatteryTester, Step, StepResult
from ..services.diagnostics import ClearResult, DiagnosticReport, DiagnosticsService
from ..services.did_knowledge import CalibrationMode, DIDKnowledge, SignalCalibration, verification_texts
from ..services.dtc_history import (
    HistoryAlert,
    Source,
    clear_dtcs,
    history_alerts,
    record_check,
    report_dtcs,
    scan_dtcs,
)
from ..services.knowledge_base import KnowledgeBase, VehicleKey
from ..services.maintenance import MaintenanceService
from ..services.monitor_tests import MonitorTestService
from ..services.nhtsa_service import NHTSAService
from ..services.obdex_lookup import OBDexLookup
from ..services.odometer import OdometerService
from ..services.profile_loader import ProfileLibrary, ProfileMatch
from ..services.session_logger import VOLTAGE_KEY, SessionLogger
from ..services.settings_service import SettingsService
from ..services.vehicle_preload import VehiclePreloader, preload_enabled
from ..services.vehicle_session import identify_vehicle
from ..storage.database import Database
from .theme import State

log = logging.getLogger(__name__)
T = TypeVar("T")

HISTORY_SECONDS = 900.0   # 15 min de historial en memoria para gráficas y snapshots en vivo


# ============================================================================ modelos de estado
@dataclass
class ConnectionRequest:
    mock_profile: str | None = None        # None → adaptador real
    port: str | None = None                # None → autodetección del vLinker FS
    baudrate: int | None = None
    mock_fault: MockFault = "none"
    mock_fault_after_s: float = 60.0
    offline: bool = False                  # no consultar NHTSA
    bench_file: str | None = None          # modo banco: reproducir esta grabación en vez de un adaptador
    record_bench: bool = False             # grabar las respuestas del auto real para el modo banco


@dataclass
class ConnectionInfo:
    state: Literal["disconnected", "connecting", "connected", "error"] = "disconnected"
    port: str = ""
    adapter: str = ""
    protocol: str = ""
    voltage: float | None = None
    simulated: bool = False
    message: str = ""


@dataclass
class VehicleInfo:
    vin: str | None
    profile: VehicleProfile | None
    caps: ECUCapabilities
    odometer: OdometerReading | None


@dataclass
class RecordingInfo:
    active: bool = False                   # escribiendo en SQLite
    sampling: bool = False                 # el poller está activo (con o sin grabar)
    session_id: int | None = None
    mode: SessionMode = "parked"
    started_monotonic: float | None = None
    samples: int = 0
    end_reason: str | None = None


@dataclass
class Alert:
    level: State
    key: str
    message: str
    at: datetime = field(default_factory=lambda: datetime.now(UTC))


@dataclass
class Marker:
    session_id: int
    label: str
    at: datetime


# ============================================================================ preferencias
@dataclass
class ExtendedState:
    """Fase 4: perfiles de DIDs aplicables al vehículo conectado y última lectura de cada DID."""

    matches: list[ProfileMatch] = field(default_factory=list)
    active: str | None = None
    enabled: bool = True
    readings: dict[str, ExtendedReading] = field(default_factory=dict)
    profile_errors: list[str] = field(default_factory=list)

    @property
    def match(self) -> ProfileMatch | None:
        return next((m for m in self.matches if m.spec.name == self.active), None)


@dataclass
class CanState:
    running: bool = False
    message: str = ""
    summary: CanCaptureSummary | None = None
    error: bool = False


@dataclass
class SnapshotExtras:
    """Qué contexto de Fase 4 se adjunta a un snapshot en vivo."""

    note_ids: list[int] = field(default_factory=list)
    auto_notes: bool = True
    attach_can: bool = False
    attach_nhtsa: bool = True


@dataclass
class AlertThresholds:
    ect_max_c: float = 105.0
    volt_min_running_v: float = 13.2
    volt_max_v: float = 15.0
    sound: bool = True
    atf_max_c: float = 110.0          # temperatura de la transmisión (DIDs con rol «atf_temp»)
    auto_markers: bool = True         # cada alerta y cada DTC nuevo deja un marcador en la grabación


class UiPreferences:
    """Preferencias persistidas en la tabla `settings` (SQLite) mediante SettingsService."""

    def __init__(self, settings: SettingsService, cfg: AppConfig) -> None:
        self._s = settings
        self._cfg = cfg

    def _float(self, key: str, default: float) -> float:
        raw = self._s.get(key)
        try:
            return float(raw) if raw is not None else default
        except ValueError:
            return default

    @property
    def anonymize_vin(self) -> bool:
        raw = self._s.get("ai.anonymize_vin")
        return self._cfg.ai.anonymize_vin if raw is None else raw == "1"

    @anonymize_vin.setter
    def anonymize_vin(self, value: bool) -> None:
        self._s.set("ai.anonymize_vin", "1" if value else "0")

    @property
    def port(self) -> str | None:
        return self._s.get("ui.port") or None

    @port.setter
    def port(self, value: str | None) -> None:
        self._s.set("ui.port", value or "")

    @property
    def snapshot_window_s(self) -> float:
        return self._float("ui.snapshot_window_s", 60.0)

    @snapshot_window_s.setter
    def snapshot_window_s(self, value: float) -> None:
        self._s.set("ui.snapshot_window_s", f"{value:g}")

    @property
    def thresholds(self) -> AlertThresholds:
        d = AlertThresholds()
        return AlertThresholds(
            ect_max_c=self._float("alerts.ect_max_c", d.ect_max_c),
            volt_min_running_v=self._float("alerts.volt_min_running_v", d.volt_min_running_v),
            volt_max_v=self._float("alerts.volt_max_v", d.volt_max_v),
            sound=(self._s.get("alerts.sound") or "1") == "1",
            atf_max_c=self._float("alerts.atf_max_c", d.atf_max_c),
            auto_markers=(self._s.get("alerts.auto_markers") or "1") == "1",
        )

    @thresholds.setter
    def thresholds(self, t: AlertThresholds) -> None:
        self._s.set("alerts.ect_max_c", f"{t.ect_max_c:g}")
        self._s.set("alerts.volt_min_running_v", f"{t.volt_min_running_v:g}")
        self._s.set("alerts.volt_max_v", f"{t.volt_max_v:g}")
        self._s.set("alerts.sound", "1" if t.sound else "0")
        self._s.set("alerts.atf_max_c", f"{t.atf_max_c:g}")
        self._s.set("alerts.auto_markers", "1" if t.auto_markers else "0")


# ============================================================================ alertas por umbral
class AlertEngine:
    """Evalúa umbrales con histéresis: avisa una vez al cruzar y se rearma al normalizarse."""

    ECT_HYSTERESIS_C = 3.0
    VOLT_HYSTERESIS_V = 0.2

    def __init__(self, thresholds: AlertThresholds) -> None:
        self.thresholds = thresholds
        self._active: set[str] = set()
        self.atf_keys: list[tuple[str, str]] = []   # ("X:<key>", unidad) de los DIDs con rol «atf_temp»

    def reset(self) -> None:
        self._active.clear()

    def _edge(self, key: str, triggered: bool, cleared: bool, alert: Alert, out: list[Alert]) -> None:
        if triggered and key not in self._active:
            self._active.add(key)
            out.append(alert)
        elif cleared and key in self._active:
            self._active.discard(key)

    def evaluate(self, latest: dict[str, PIDReading]) -> list[Alert]:
        t = self.thresholds
        out: list[Alert] = []
        ect = latest.get("0105")
        if ect is not None:
            self._edge("ect_high", ect.value > t.ect_max_c, ect.value < t.ect_max_c - self.ECT_HYSTERESIS_C,
                       Alert("crit", "ect_high", f"Refrigerante {ect.value:.0f} °C > {t.ect_max_c:.0f} °C: "
                                                 "riesgo de sobrecalentamiento"), out)
        volt = latest.get(VOLTAGE_KEY) or latest.get("0142")
        rpm = latest.get("010C")
        if volt is not None:
            running = rpm is not None and rpm.value > 400
            self._edge("volt_low", running and volt.value < t.volt_min_running_v,
                       not running or volt.value > t.volt_min_running_v + self.VOLT_HYSTERESIS_V,
                       Alert("warn", "volt_low", f"Voltaje {volt.value:.2f} V con motor encendido "
                                                 f"(< {t.volt_min_running_v:.1f} V): el alternador no carga"), out)
            self._edge("volt_high", volt.value > t.volt_max_v, volt.value < t.volt_max_v - self.VOLT_HYSTERESIS_V,
                       Alert("crit", "volt_high", f"Voltaje {volt.value:.2f} V > {t.volt_max_v:.1f} V: "
                                                  "sobrecarga del regulador"), out)
        atf_values = [c for key, unit in self.atf_keys if (r := latest.get(key)) is not None
                      and (c := to_celsius(r.value, unit)) is not None]
        if atf_values:
            atf = max(atf_values)
            self._edge("atf_high", atf > t.atf_max_c, atf < t.atf_max_c - self.ECT_HYSTERESIS_C,
                       Alert("warn", "atf_high", f"Transmisión: ATF {atf:.0f} °C > {t.atf_max_c:.0f} °C "
                                                 "(subida, remolque o convertidor patinando)"), out)
        return out


# ============================================================================ puente Qt
class StateBridge(QObject):
    """Único punto por el que los hilos de trabajo entregan estado a la UI."""

    readings_updated = Signal(object)        # dict[str, PIDReading] con las lecturas más recientes
    connection_changed = Signal(object)      # ConnectionInfo
    vehicle_changed = Signal(object)         # VehicleInfo
    diagnostics_changed = Signal(object)     # DiagnosticReport
    diagnostics_failed = Signal(str)         # «Releer» o «Borrar códigos» falló (sin conexión, error de la ECU)
    dtcs_cleared = Signal(object)            # ClearResult (Mode 04 aceptado)
    recording_changed = Signal(object)       # RecordingInfo
    alert_raised = Signal(object)            # Alert
    marker_added = Signal(object)            # Marker
    status_message = Signal(str)
    error_raised = Signal(str, str)          # título, detalle
    extended_changed = Signal(object)        # ExtendedState (Fase 4)
    can_changed = Signal(object)             # CanState (Fase 4)
    monitor_report_changed = Signal(object)  # MonitorReport (Mode 06)
    monitor_failed = Signal(str)
    module_scan_changed = Signal(object)     # ModuleScanResult (códigos de airbag, ABS, TPMS…)
    module_scan_progress = Signal(int, int, str)
    module_scan_failed = Signal(str)
    module_clear_done = Signal(object)       # ModuleClearResult (códigos de UN módulo borrados con 0x14)
    module_busy = Signal(str)                # «Borrando…» / «Releyendo…» mientras trabaja sobre un módulo
    history_changed = Signal(object)         # list[HistoryAlert] tras guardar una revisión
    _invoke = Signal(object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._lock = threading.Lock()
        self._pending: list[PIDReading] = []
        self.latest: dict[str, PIDReading] = {}
        self.history: dict[str, deque[tuple[float, float]]] = {}
        self.recent: deque[PIDReading] = deque()
        self.t0: float | None = None
        self._invoke.connect(self._run_invoke)
        self._timer = QTimer(self)
        self._timer.setInterval(200)
        self._timer.timeout.connect(self._drain)
        self._timer.start()

    # --- llamado desde cualquier hilo ------------------------------------------------
    def post(self, fn: Callable[[], None]) -> None:
        """Ejecuta `fn` en el hilo GUI (conexión en cola)."""
        self._invoke.emit(fn)

    def push_reading(self, reading: PIDReading) -> None:
        with self._lock:
            self._pending.append(reading)

    # --- hilo GUI -------------------------------------------------------------------
    @staticmethod
    def _run_invoke(fn: object) -> None:
        if callable(fn):
            try:
                fn()
            except Exception:
                log.exception("Error en callback de UI")

    def reset_history(self) -> None:
        with self._lock:
            self._pending.clear()
        self.latest.clear()
        self.history.clear()
        self.recent.clear()
        self.t0 = None

    def _drain(self) -> None:
        with self._lock:
            batch, self._pending = self._pending, []
        if not batch:
            return
        for r in batch:
            ts = r.timestamp.timestamp()
            if self.t0 is None:
                self.t0 = ts
            self.latest[r.key] = r
            self.history.setdefault(r.key, deque()).append((ts - self.t0, r.value))
            self.recent.append(r)
        horizon = batch[-1].timestamp.timestamp() - HISTORY_SECONDS
        while self.recent and self.recent[0].timestamp.timestamp() < horizon:
            self.recent.popleft()
        assert self.t0 is not None
        rel_horizon = horizon - self.t0
        for series in self.history.values():
            while series and series[0][0] < rel_horizon:
                series.popleft()
        self.readings_updated.emit(dict(self.latest))

    def recent_samples(self, window_s: float) -> list[PIDReading]:
        if not self.recent:
            return []
        cutoff = self.recent[-1].timestamp.timestamp() - window_s
        return [r for r in self.recent if r.timestamp.timestamp() >= cutoff]


class TaskRunner:
    """Ejecuta trabajo bloqueante (SQLite pesado, red, Claude) fuera del hilo GUI."""

    def __init__(self, bridge: StateBridge, workers: int = 4, name: str = "vektor-task") -> None:
        self._bridge = bridge
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix=name)

    def run(
        self,
        fn: Callable[[], T],
        on_done: Callable[[T], None] | None = None,
        on_error: Callable[[BaseException], None] | None = None,
    ) -> Future[None]:
        def wrapper() -> None:
            try:
                result = fn()
            except BaseException as exc:
                log.debug("Tarea falló", exc_info=True)
                if on_error is not None:
                    self._bridge.post(functools.partial(on_error, exc))
                else:
                    self._bridge.post(functools.partial(self._bridge.error_raised.emit, "Error", str(exc)))
                return
            if on_done is not None:
                self._bridge.post(functools.partial(on_done, result))

        return self._pool.submit(wrapper)

    def shutdown(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)


# ============================================================================ controlador OBD
class ObdController(QObject):
    """Dueño de la conexión al vLinker FS y del `SessionLogger`. Métodos públicos: hilo GUI."""

    DTC_WATCH_INTERVAL_MS = 30_000

    def __init__(self, bridge: StateBridge, db: Database, cfg: AppConfig, prefs: UiPreferences) -> None:
        super().__init__(bridge)
        self.bridge = bridge
        self.db = db
        self.cfg = cfg
        self.prefs = prefs
        self._ctl = TaskRunner(bridge, workers=1, name="vektor-obd-ctl")
        self._ctl_free = TaskRunner(bridge, workers=1, name="vektor-did-knowledge")   # sin esperar al bus OBD
        self._transport: Transport | None = None
        self._elm: ELM327 | None = None
        self._logger: SessionLogger | None = None
        self.connection = ConnectionInfo()
        self.vehicle: VehicleInfo | None = None
        self.report: DiagnosticReport | None = None
        self.recording = RecordingInfo()
        self.mode: SessionMode = "parked"
        self.record_requested = False
        self.alerts = AlertEngine(prefs.thresholds)
        self._known_dtcs: set[str] = set()
        # --- Fase 4 ----------------------------------------------------------------------
        self.library = ProfileLibrary(cfg.profiles_dir, cfg.bundled_profiles_dir, obdb_dir=cfg.obdb_profiles_dir)
        self.extended = ExtendedState()
        self.last_module_scan: ModuleScanResult | None = None
        self.last_module_scan_at: datetime | None = None
        self.profile_choice = "auto"
        self.fast_did_keys: list[str] = []
        self._bench_recorder: BenchRecorder | None = None
        self._uds: UDSClient | None = None
        self.knowledge: DIDKnowledge | None = None   # soporte y calibraciones de DIDs del VIN conectado
        self._poller: ExtendedPoller | None = None
        self.sniffer: CANSniffer | None = None
        self.can = CanState()
        self.last_can_summary: CanCaptureSummary | None = None
        self.last_monitor_report: MonitorReport | None = None
        self.offline = False                 # --offline: sin consultas a NHTSA (sólo caché)
        self.simulated = False
        self._preload_thread: threading.Thread | None = None
        self._dtc_timer = QTimer(self)
        self._dtc_timer.setInterval(self.DTC_WATCH_INTERVAL_MS)
        self._dtc_timer.timeout.connect(self._watch_dtcs)
        self._stats_timer = QTimer(self)
        self._stats_timer.setInterval(1000)
        self._stats_timer.timeout.connect(self._refresh_recording_stats)
        self._stats_timer.start()
        bridge.readings_updated.connect(self._evaluate_alerts)
        bridge.alert_raised.connect(self._auto_marker)

    # ------------------------------------------------------------------ helpers
    @property
    def connected(self) -> bool:
        return self.connection.state == "connected" and self._elm is not None

    def _set_connection(self, info: ConnectionInfo) -> None:
        self.connection = info
        self.bridge.connection_changed.emit(info)

    def _publish_recording(self) -> None:
        self.bridge.recording_changed.emit(self.recording)

    def _evaluate_alerts(self, latest: object) -> None:
        if isinstance(latest, dict) and self.connected:
            for alert in self.alerts.evaluate(latest):
                self.bridge.alert_raised.emit(alert)

    def _refresh_recording_stats(self) -> None:
        logger = self._logger
        if logger is not None and logger.persist and self.recording.active:
            self.recording.samples = logger.samples_written
            self._publish_recording()
        poller = self._poller
        if poller is not None:
            try:
                readings = dict(poller.last)
            except RuntimeError:  # el hilo de muestreo modificó el dict durante la copia
                readings = {}
            if readings and readings != self.extended.readings:
                self.extended.readings = readings
                self.bridge.extended_changed.emit(self.extended)
        reading = self.bridge.latest.get(VOLTAGE_KEY)
        if reading is not None and self.connected and reading.value != self.connection.voltage:
            self.connection.voltage = reading.value
            self.bridge.connection_changed.emit(self.connection)

    # ------------------------------------------------------------------ conexión
    def connect_adapter(self, request: ConnectionRequest) -> None:
        if self.connection.state in {"connecting", "connected"}:
            return
        self._set_connection(ConnectionInfo(state="connecting", simulated=self._is_simulated(request),
                                            message="Abriendo puerto e inicializando ELM327…"))
        self.bridge.reset_history()
        self.alerts.reset()
        self._ctl.run(lambda: self._connect_worker(request), on_error=self._on_connect_error)

    @staticmethod
    def _is_simulated(request: ConnectionRequest) -> bool:
        return request.mock_profile is not None or request.bench_file is not None

    def _connect_worker(self, request: ConnectionRequest) -> None:
        transport: Transport
        self._bench_recorder = None
        if request.bench_file:
            transport = BenchTransport(Path(request.bench_file))
        elif request.mock_profile:
            transport = MockTransport(profile=request.mock_profile, fault=request.mock_fault,
                                      fault_after_s=request.mock_fault_after_s)
        else:
            serial_cfg = self.cfg.serial
            if request.baudrate:
                serial_cfg = type(serial_cfg)(**{**serial_cfg.__dict__, "baudrate": request.baudrate})
            transport = SerialTransport(request.port, serial_cfg)
            if request.record_bench:
                self._bench_recorder = BenchRecorder()
                transport.recorder = self._bench_recorder
        transport.open()
        elm = ELM327(transport, self.cfg.serial)
        try:
            protocol = elm.initialize()
            self.bridge.post(lambda: self.bridge.status_message.emit(f"Protocolo {protocol.description}; "
                                                                      "identificando vehículo…"))
            self.offline = request.offline
            self.simulated = self._is_simulated(request)
            resolved = identify_vehicle(elm, protocol, self.db, self.cfg, allow_network=not request.offline)
            report = DiagnosticsService(elm).full_report(resolved.caps, include_freeze_frame=True)
            odometer = OdometerService(elm, self.db).read(resolved.vin, resolved.caps)
        except BaseException:
            elm.close()
            raise
        port = getattr(transport, "port", None) or transport.name
        info = ConnectionInfo(state="connected", port=str(port), adapter=self._adapter_label(protocol, transport),
                              protocol=protocol.description, voltage=protocol.voltage,
                              simulated=self._is_simulated(request), message="Conectado")
        vehicle = VehicleInfo(resolved.vin, resolved.profile, resolved.caps, odometer)
        # Se asignan aquí (antes de arrancar el logger en este mismo hilo); la UI se entera vía post().
        self._transport, self._elm = transport, elm
        self.vehicle, self.report = vehicle, report
        self.knowledge = DIDKnowledge(self.db, vehicle.vin) if vehicle.vin else None
        self._select_profile_worker()
        self.bridge.post(lambda: self._on_connected(info, vehicle, report))
        self._restart_logger_worker(self.mode, self.record_requested)

    @staticmethod
    def _adapter_label(protocol: ProtocolInfo, transport: Transport) -> str:
        label = protocol.adapter_description or ("simulador" if isinstance(transport, MockTransport) else
                                                 "banco (grabación)" if isinstance(transport, BenchTransport) else
                                                 "vLinker FS")
        label = f"{label} · {protocol.elm_version}" if protocol.elm_version else label
        return f"Banco (grabación) · {label}" if isinstance(transport, BenchTransport) else label

    def _on_connected(self, info: ConnectionInfo, vehicle: VehicleInfo, report: DiagnosticReport) -> None:
        self.last_module_scan, self.last_module_scan_at = None, None   # otro auto u otra conexión: escanear de nuevo
        self._set_connection(info)
        self._known_dtcs = {d.code for d in report.stored + report.pending}
        self.bridge.vehicle_changed.emit(vehicle)
        self.bridge.diagnostics_changed.emit(report)
        self._dtc_timer.start()
        name = vehicle.profile.display_name() if vehicle.profile else "vehículo sin VIN"
        self.bridge.status_message.emit(f"Conectado a {name} por {info.protocol}")
        self._start_preload(vehicle)
        alerts = self._record_check("connect", report_dtcs(report), report)
        for alert in alerts:
            if alert.kind in ("returned", "monitor"):
                self.bridge.alert_raised.emit(Alert("crit" if alert.level == "crit" else "warn",
                                                    f"history:{alert.kind}", alert.text))
        self._maintenance_reminders()

    @property
    def odometer_km(self) -> float | None:
        odo = self.vehicle.odometer if self.vehicle is not None else None
        return odo.value_km if odo is not None else None

    def _record_check(self, source: Source, dtcs: list[dict[str, object]], report: DiagnosticReport | None = None,
                      unread: list[str] | None = None) -> list[HistoryAlert]:
        """Guarda la revisión para el seguimiento de códigos y publica las alertas resultantes."""
        vin = self.vehicle.vin if self.vehicle is not None else None
        if not vin:
            return []
        try:
            record_check(self.db, vin, source, dtcs, report, self.odometer_km, unread_modules=unread or [])
            alerts = history_alerts(self.db, vin)
        except Exception:
            log.exception("No se pudo guardar la revisión (%s)", source)
            return []
        self.bridge.history_changed.emit(alerts)
        return alerts

    def _maintenance_reminders(self) -> None:
        vin = self.vehicle.vin if self.vehicle is not None else None
        if not vin:
            return
        try:
            due = MaintenanceService(self.db).reminders(vin, self.odometer_km)
        except Exception:
            log.exception("Recordatorios de mantenimiento")
            return
        if due:
            text = "; ".join(f"{d.label}: {d.text}" for d in due[:3])
            level: State = "crit" if any(d.state == "vencido" for d in due) else "warn"
            self.bridge.alert_raised.emit(Alert(level, "maintenance", f"Mantenimiento · {text}"))

    def run_battery_step(self, step: Step, on_done: Callable[[StepResult], None],
                         on_error: Callable[[BaseException], None],
                         on_progress: Callable[[float], None] | None = None) -> None:
        """Mide un paso de la prueba de batería en el hilo de control (reserva el adaptador mientras mide)."""
        if not self.connected or self._elm is None:
            on_error(RuntimeError("conecta el vLinker FS para medir."))
            return
        if self.can.running:
            on_error(RuntimeError("el monitor CAN está usando el adaptador; detén la captura primero."))
            return
        elm, bridge = self._elm, self.bridge

        def progress(fraction: float) -> None:
            if on_progress is not None:
                bridge.post(functools.partial(on_progress, fraction))

        self._ctl.run(lambda: BatteryTester(elm).measure(step, progress=progress), on_done=on_done,
                      on_error=on_error)

    def _start_preload(self, vehicle: VehicleInfo) -> None:
        """Auto nuevo → OBDex completo, recalls, quejas y TSBs de su marca, en un hilo aparte.

        No usa el hilo de control (los TSBs tardan ~30 s y bloquearían las lecturas OBD). La base es segura entre
        hilos; los mensajes llegan a la barra de estado vía post().
        """
        if not preload_enabled(self.simulated) or (self._preload_thread and self._preload_thread.is_alive()):
            return
        preloader = VehiclePreloader(self.db, self.cfg, offline=self.offline)
        if not preloader.pending(vehicle.profile):
            return

        def status(message: str) -> None:
            self.bridge.post(lambda: self.bridge.status_message.emit(message))

        def work() -> None:
            try:
                report = preloader.preload(vehicle.profile, progress=status)
            except Exception as exc:  # noqa: BLE001 — la precarga nunca debe tumbar la app
                log.warning("Precarga de datos falló: %s", exc)
                status(f"No se pudieron precargar los datos de referencia: {exc}")
                return
            status(report.summary())
            if report.obdex_loaded and self.report is not None:
                current = self.report    # refrescar descripciones/tooltips OBDex del panel de DTCs
                self.bridge.post(lambda: self.bridge.diagnostics_changed.emit(current))

        status("Auto nuevo: precargando OBDex, recalls, quejas y TSBs en segundo plano…")
        self._preload_thread = threading.Thread(target=work, name="vektor-preload", daemon=True)
        self._preload_thread.start()

    def _on_connect_error(self, exc: BaseException) -> None:
        message = str(exc) or exc.__class__.__name__
        self._set_connection(ConnectionInfo(state="error", message=message))
        self.bridge.error_raised.emit("No se pudo conectar con el vLinker FS", message)

    def disconnect_adapter(self) -> None:
        if self.connection.state == "disconnected":
            return
        self._dtc_timer.stop()
        self._ctl.run(self._disconnect_worker, on_done=lambda _: self._set_connection(
            ConnectionInfo(state="disconnected", message="Desconectado")))

    def _disconnect_worker(self) -> None:
        if self.sniffer is not None:
            self.sniffer.stop()
        self._stop_logger_worker("user")
        self._uds, self._poller = None, None
        if self._elm is not None:
            self._elm.close()
        self._elm, self._transport = None, None
        self._save_bench()

    def _save_bench(self) -> None:
        """Al desconectar: guarda la grabación del modo banco (si se pidió) en la carpeta de datos local."""
        recorder, self._bench_recorder = self._bench_recorder, None
        if recorder is None:
            return
        vehicle = self.vehicle
        profile = vehicle.profile if vehicle is not None else None
        try:
            path = recorder.save(self.cfg.bench_dir, vin=vehicle.vin if vehicle else None,
                                 vehicle=profile.display_name() if profile else None)
        except OSError as exc:
            log.warning("No se pudo guardar la grabación de banco: %s", exc)
            message = f"No se pudo guardar la grabación de banco: {exc}"
            self.bridge.post(lambda: self.bridge.status_message.emit(message))
            return
        if path is not None:
            self.bridge.post(lambda: self.bridge.status_message.emit(
                f"Grabación de banco guardada: {path.name} ({recorder.exchanges} intercambios)"))

    def shutdown(self) -> None:
        """Cierre síncrono al salir: garantiza que la sesión activa quede cerrada en SQLite."""
        self._dtc_timer.stop()
        if self.sniffer is not None:
            self.sniffer.stop()
        self._stop_logger_worker("user")
        if self._elm is not None:
            self._elm.close()
        self._save_bench()
        self._ctl.shutdown()

    # ------------------------------------------------------------------ muestreo / grabación
    def set_mode(self, mode: SessionMode) -> None:
        if mode == self.mode:
            return
        self.mode = mode
        # Cambiar de modo NUNCA empieza a grabar: la grabación sólo la decide el usuario con el botón
        # ● Grabar. Si ya estaba grabando, sigue grabando en el modo nuevo (nueva sesión con ese modo).
        if self.connected:
            self._ctl.run(lambda: self._restart_logger_worker(mode, self.record_requested))
        else:
            self.recording.mode = mode
            self._publish_recording()

    def set_recording(self, active: bool) -> None:
        self.record_requested = active
        if self.connected:
            self._ctl.run(lambda: self._restart_logger_worker(self.mode, active))

    def resume_sampling(self) -> None:
        if self.connected and (self._logger is None or not self._logger.running):
            self._ctl.run(lambda: self._restart_logger_worker(self.mode, self.record_requested))

    def _stop_logger_worker(self, reason: str) -> None:
        logger, self._logger = self._logger, None
        if logger is not None and logger.running:
            logger.stop(reason)

    def _restart_logger_worker(self, mode: SessionMode, persist: bool) -> None:
        self._stop_logger_worker("mode_change" if persist else "user")
        vehicle, report = self.vehicle, self.report
        if self._elm is None or vehicle is None:
            return
        self._poller = self._make_poller(mode)
        logger = SessionLogger(self._elm, self.db, vehicle.caps, vehicle.vin, mode, self.cfg.logger,
                               on_reading=self.bridge.push_reading, persist=persist, extended=self._poller)
        mil = report.readiness.mil_on if report and report.readiness else None
        logger.start(report.all_dtcs if report else None, mil, report.to_json() if report else None)
        self._logger = logger
        state = RecordingInfo(active=persist, sampling=True, session_id=logger.session_id, mode=mode,
                              started_monotonic=time.monotonic(), samples=0)
        self.bridge.post(lambda: self._on_recording(state))
        threading.Thread(target=self._supervise, args=(logger,), name="vektor-supervisor", daemon=True).start()

    def _on_recording(self, state: RecordingInfo) -> None:
        self.recording = state
        self._publish_recording()
        if state.active:
            self.bridge.status_message.emit(f"Grabando sesión #{state.session_id} en SQLite ({state.mode})")

    def _supervise(self, logger: SessionLogger) -> None:
        """Detecta el fin espontáneo del muestreo (motor apagado, USB desconectado)."""
        logger.wait()
        reason = logger.end_reason or "user"
        if reason in {"user", "mode_change", "can_monitor", "profile_change"}:
            return
        self.bridge.post(lambda: self._on_sampling_ended(logger, reason))

    def _on_sampling_ended(self, logger: SessionLogger, reason: str) -> None:
        if self._logger is logger:
            self._logger = None
        self.recording = RecordingInfo(active=False, sampling=False, session_id=logger.session_id, mode=self.mode,
                                       samples=logger.samples_written, end_reason=reason)
        self._publish_recording()
        texts = {
            "engine_off": "La ECU dejó de responder (¿motor/encendido apagado?). Sesión cerrada.",
            "usb_disconnected": "Se desconectó el vLinker FS. La sesión quedó cerrada en SQLite.",
            "ecu_unreachable": "Sin comunicación con la ECU. Sesión cerrada.",
        }
        level: State = "crit" if reason == "usb_disconnected" else "warn"
        self.bridge.alert_raised.emit(Alert(level, f"end_{reason}", texts.get(reason, f"Muestreo detenido: {reason}")))
        if reason in {"usb_disconnected", "transport_error"}:
            self._dtc_timer.stop()
            if self._elm is not None:
                self._ctl.run(self._elm.close)
            self._elm, self._transport = None, None
            self._set_connection(ConnectionInfo(state="error", message=texts.get(reason, reason)))

    # ------------------------------------------------------------------ diagnóstico
    def refresh_diagnostics(self) -> None:
        if not self.connected or self._elm is None or self.vehicle is None:
            self.bridge.diagnostics_failed.emit("Conecta el vLinker FS con el contacto en ON para leer los códigos.")
            return
        if self.can.running:
            self.bridge.diagnostics_failed.emit("El monitor CAN está usando el adaptador: detén la captura y relee.")
            return
        elm, caps = self._elm, self.vehicle.caps

        def failed(exc: BaseException) -> None:
            self.bridge.diagnostics_failed.emit(str(exc) or type(exc).__name__)
            self.bridge.status_message.emit(f"No se pudieron releer los códigos: {exc}")

        def done(report: DiagnosticReport) -> None:
            self._on_report(report)
            self._record_check("refresh", report_dtcs(report), report)

        self._ctl.run(lambda: DiagnosticsService(elm).full_report(caps, include_freeze_frame=True),
                      on_done=done, on_error=failed)

    def run_ai_requests(self, requests: list[ValidatedRequest], on_done: Callable[[list[CommandResult]], None],
                        on_error: Callable[[BaseException], None]) -> None:
        """Lecturas pedidas por la IA y AUTORIZADAS por el usuario, en el hilo de control (ver ai/obd_requests.py)."""
        if not self.connected or self._elm is None:
            on_error(RuntimeError("el adaptador no está conectado"))
            return
        if self.can.running:
            on_error(RuntimeError("el monitor CAN está usando el adaptador; detén la captura primero"))
            return
        elm, db = self._elm, self.db
        allowed = [r for r in requests if r.allowed]          # la validación vuelve a mandar aquí
        self._ctl.run(lambda: AIOBDExecutor(elm, OBDexLookup(db)).run(allowed), on_done=on_done, on_error=on_error)

    def read_monitor_tests(self) -> None:
        """Mode 06 en el hilo de control; guarda la lectura para comparar la tendencia."""
        if not self.connected or self._elm is None or self.vehicle is None:
            self.bridge.monitor_failed.emit("conecta el vLinker FS con el contacto en ON.")
            return
        if self.can.running:
            self.bridge.monitor_failed.emit("el monitor CAN está usando el adaptador; detén la captura primero.")
            return
        elm, vehicle, db = self._elm, self.vehicle, self.db

        def done(report: MonitorReport) -> None:
            self.last_monitor_report = report
            self.bridge.monitor_report_changed.emit(report)

        self._ctl.run(lambda: MonitorTestService(elm, db).read(vehicle.vin, vehicle.caps), on_done=done,
                      on_error=lambda exc: self.bridge.monitor_failed.emit(str(exc) or type(exc).__name__))

    def _dtc_describer(self, make: str | None) -> Callable[[str], str | None]:
        db = self.db

        def describe(code: str) -> str | None:
            brand = lookup_brand_dtc(make, code)
            if brand is not None:
                return brand.text
            info = OBDexLookup(db, seed=False).lookup_dtc(code)
            if info is not None:
                return info.title
            return None if code[1] in "02" else "Código del fabricante: consulta el manual de servicio"

        return describe

    @property
    def vehicle_make(self) -> str | None:
        return self.vehicle.profile.make if self.vehicle is not None and self.vehicle.profile else None

    def scan_modules(self, full: bool = False, ms_can: bool | None = None) -> None:
        """Pide los DTCs a cada módulo (servicios 19/18, sólo lectura) en el hilo de control. ``ms_can``:
        escanear también el MS-CAN del conector (None = según la marca)."""
        if not self.connected or self._elm is None or self.vehicle is None:
            self.module_scan_failed_msg("conecta el vLinker FS con el contacto en ON.")
            return
        if self.can.running:
            self.module_scan_failed_msg("el monitor CAN está usando el adaptador; detén la captura primero.")
            return
        elm, vehicle = self._elm, self.vehicle
        make = self.vehicle_make
        match = self.extended.match
        extra = [(m.tx_header, m.rx_header, m.name) for m in match.spec.modules] if match else []
        bridge = self.bridge
        describe = self._dtc_describer(make)
        buses = default_buses(make, ms_can)

        scans_dir = self.cfg.data_dir / "module-scans"
        label = vehicle.profile.display_name() if vehicle.profile else None

        def work() -> ModuleScanResult:
            result = ModuleDTCScanner(elm, describe).scan(
                full=full, make=make, extra=extra, buses=buses,
                progress=lambda i, n, tx: bridge.post(functools.partial(bridge.module_scan_progress.emit, i, n, tx)))
            try:
                log.info("Detalle del escaneo de módulos: %s", save_technical_detail(result, scans_dir, vehicle=label))
            except OSError as exc:
                log.warning("No se pudo guardar el detalle del escaneo: %s", exc)
            return result

        def done(result: ModuleScanResult) -> None:
            self.last_module_scan = result
            self.last_module_scan_at = datetime.now()
            bridge.module_scan_changed.emit(result)
            self._record_check("module_scan", scan_dtcs(result), unread=[f"{m.name} ({m.tx})" for m in result.unread])
            n = len(result.dtcs)
            bridge.status_message.emit(f"Módulos: {len(result.modules)} respondieron, {n} código(s) "
                                       f"en {result.seconds:.0f} s")

        self._ctl.run(work, on_done=done, on_error=lambda exc: self.module_scan_failed_msg(str(exc) or type(exc).__name__))

    def module_scan_failed_msg(self, text: str) -> None:
        self.bridge.module_scan_failed.emit(text)

    def _scanned_module(self, tx: str, bus: str) -> ModuleScanEntry | None:
        scan = self.last_module_scan
        return next((m for m in scan.modules if m.tx == tx and m.bus == bus), None) if scan is not None else None

    def _replace_module(self, old: ModuleScanEntry, new: ModuleScanEntry | None) -> None:
        """Pone la relectura de un módulo en el último escaneo (para la tabla, la topología, la IA y el PDF)."""
        scan = self.last_module_scan
        if scan is None or new is None:
            return
        scan.modules = [new if m is old else m for m in scan.modules]
        self.bridge.module_scan_changed.emit(scan)

    def _module_ready(self, tx: str, bus: str) -> ModuleScanEntry | None:
        if not self.connected or self._elm is None or self.vehicle is None:
            self.module_scan_failed_msg("conecta el vLinker FS con el contacto en ON.")
            return None
        if self.can.running:
            self.module_scan_failed_msg("el monitor CAN está usando el adaptador; detén la captura primero.")
            return None
        entry = self._scanned_module(tx, bus)
        if entry is None:
            self.module_scan_failed_msg(f"el módulo {tx} ({bus}) no está en el último escaneo; vuelve a escanear.")
        return entry

    def reread_module(self, tx: str, bus: BusName = "HS-CAN") -> None:
        """Vuelve a leer los códigos de un solo módulo (sólo lectura)."""
        entry = self._module_ready(tx, bus)
        if entry is None or self._elm is None:
            return
        elm, make = self._elm, self.vehicle_make
        scanner = ModuleDTCScanner(elm, self._dtc_describer(make))
        self.bridge.module_busy.emit(f"Releyendo {entry.name}…")

        def done(after: ModuleScanEntry | None) -> None:
            if after is None:
                self.module_scan_failed_msg(f"{entry.name} ({tx}) no contestó a la relectura.")
                return
            self._replace_module(entry, after)
            self.bridge.status_message.emit(f"{after.name}: {len(after.dtcs)} código(s)")

        self._ctl.run(lambda: scanner.read_module(entry.tx, entry.rx, entry.name, entry.bus, make), on_done=done,
                      on_error=lambda exc: self.module_scan_failed_msg(str(exc) or type(exc).__name__))

    def clear_module(self, tx: str, bus: BusName = "HS-CAN") -> None:
        """Borra los códigos de UN módulo (0x14) a pedido del usuario y los vuelve a leer.

        La vista ya pidió confirmación. Queda una revisión «module_clear» (para avisar si un código vuelve) y
        una nota en el conocimiento del vehículo, como el borrado de los códigos del motor."""
        entry = self._module_ready(tx, bus)
        if entry is None or self._elm is None or self.vehicle is None:
            return
        elm, vehicle, make = self._elm, self.vehicle, self.vehicle_make
        db, recalls_url, timeout = self.db, self.cfg.nhtsa_recalls_url, self.cfg.http_timeout_s
        self.bridge.module_busy.emit(f"Borrando los códigos de {entry.name}…")

        def work() -> ModuleClearResult:
            result = ModuleDTCClearer(elm, self._dtc_describer(make)).clear(entry, make)
            if vehicle.vin and result.accepted:
                key = VehicleKey.from_vehicle(vehicle.profile) if vehicle.profile else VehicleKey(
                    vehicle.vin, None, None, None)
                codes = [d.label for d in result.before]
                title = f"Códigos borrados en {entry.name} ({entry.tx})" + (f": {', '.join(codes)}" if codes else "")
                try:
                    KnowledgeBase(db, recalls_url, timeout).add(
                        key, title[:200], result.message + "\n\n" + "\n".join(result.trace), category="note",
                        tags=["borrado-dtc", "modulo", *codes])
                except Exception as exc:  # noqa: BLE001 - la nota es un extra; el borrado ya ocurrió
                    log.warning("No se pudo guardar la nota del borrado: %s", exc)
            return result

        def done(result: ModuleClearResult) -> None:
            if result.accepted:
                self._record_check("module_clear", clear_dtcs(entry.name, entry.tx, [d.label for d in result.before]))
                self._replace_module(entry, result.after)
            self.bridge.module_clear_done.emit(result)
            self.bridge.status_message.emit(result.message)

        def failed(exc: BaseException) -> None:
            self.module_scan_failed_msg(str(exc) or type(exc).__name__)
            self.bridge.error_raised.emit(f"No se borraron los códigos de {entry.name}", str(exc) or type(exc).__name__)

        self._ctl.run(work, on_done=done, on_error=failed)

    def clear_dtcs(self) -> None:
        """Mode 04 en el hilo de control; al terminar publica la lectura posterior y guarda una nota."""
        if not self.connected or self._elm is None or self.vehicle is None:
            self.bridge.diagnostics_failed.emit("Conecta el vLinker FS con el contacto en ON para borrar los códigos.")
            return
        if self.can.running:
            self.bridge.diagnostics_failed.emit("El monitor CAN está usando el adaptador: detén la captura primero.")
            return
        elm, vehicle = self._elm, self.vehicle
        db, recalls_url, timeout = self.db, self.cfg.nhtsa_recalls_url, self.cfg.http_timeout_s

        def work() -> ClearResult:
            result = DiagnosticsService(elm).clear_dtcs(vehicle.caps)
            if vehicle.vin:
                key = VehicleKey.from_vehicle(vehicle.profile) if vehicle.profile else VehicleKey(
                    vehicle.vin, None, None, None)
                title = "Códigos borrados (Mode 04)" + (f": {', '.join(result.cleared)}" if result.cleared else "")
                try:
                    KnowledgeBase(db, recalls_url, timeout).add(key, title[:200], result.summary(), category="note",
                                                                tags=["borrado-dtc", *result.cleared])
                except Exception as exc:  # noqa: BLE001 - la nota es un extra; el borrado ya ocurrió
                    log.warning("No se pudo guardar la nota del borrado: %s", exc)
            return result

        def done(result: ClearResult) -> None:
            self.report = result.after
            self._known_dtcs = {d.code for d in result.after.stored + result.after.pending}
            self.bridge.diagnostics_changed.emit(result.after)
            self.bridge.dtcs_cleared.emit(result)
            self._record_check("clear", [], result.after)
            self.bridge.status_message.emit(
                f"Códigos borrados: {', '.join(result.cleared) or 'ninguno había'}"
                + (f" · siguen {', '.join(result.remaining)}" if result.remaining else ""))

        def failed(exc: BaseException) -> None:
            self.bridge.diagnostics_failed.emit(str(exc) or type(exc).__name__)
            self.bridge.error_raised.emit("No se borraron los códigos", str(exc) or type(exc).__name__)

        self._ctl.run(work, on_done=done, on_error=failed)

    def _on_report(self, report: DiagnosticReport) -> None:
        self.report = report
        self.bridge.diagnostics_changed.emit(report)
        current = {d.code for d in report.stored + report.pending}
        new = sorted(current - self._known_dtcs)
        if new:
            self.bridge.alert_raised.emit(Alert("crit", "new_dtc:" + ",".join(new),
                                                f"Nuevo DTC detectado: {', '.join(new)}"))
        self._known_dtcs |= current

    def _watch_dtcs(self) -> None:
        if not self.connected or self._elm is None:
            return
        elm = self._elm

        def read() -> tuple[list[DTCCode], list[DTCCode]]:
            service = DiagnosticsService(elm)
            return service.read_dtcs(0x03), service.read_dtcs(0x07)

        def done(result: tuple[list[DTCCode], list[DTCCode]]) -> None:
            stored, pending = result
            if self.report is not None:
                self.report.stored, self.report.pending = stored, pending
                self._on_report(self.report)

        self._ctl.run(read, on_done=done, on_error=lambda exc: log.debug("Vigilancia de DTCs: %s", exc))

    # ------------------------------------------------------------------ marcadores
    def _auto_marker(self, alert: Alert) -> None:
        """Cada alerta por umbral y cada DTC nuevo deja un marcador en la grabación, para encontrarlo al revisar."""
        if not self.prefs.thresholds.auto_markers or not self.recording.active or self.recording.session_id is None:
            return
        session_id, at = self.recording.session_id, alert.at
        text = f"⚑ auto · {alert.message}"[:200]
        self._ctl_free.run(lambda: self.db.add_marker(session_id, text, at),
                           on_done=lambda _: self.bridge.marker_added.emit(Marker(session_id, text, at)),
                           on_error=lambda exc: log.warning("No se pudo guardar el marcador automático: %s", exc))

    def drop_marker(self, label: str) -> None:
        session_id = self.recording.session_id if self.recording.active else None
        if session_id is None:
            self.bridge.error_raised.emit("Sin grabación activa", "Inicia la grabación para guardar marcadores.")
            return
        at = datetime.now(UTC)
        text = label.strip() or "marcador"
        self._ctl.run(lambda: self.db.add_marker(session_id, text, at),
                      on_done=lambda _: self.bridge.marker_added.emit(Marker(session_id, text, at)))

    # ------------------------------------------------------------------ odómetro
    def calibrate_odometer(self, dashboard_km: float) -> None:
        if not self.connected or self._elm is None or self.vehicle is None or self.vehicle.vin is None:
            self.bridge.error_raised.emit("Sin vehículo", "Conecta el vLinker FS para leer 0131 y calibrar.")
            return
        elm, vehicle = self._elm, self.vehicle
        vin = vehicle.vin
        assert vin is not None

        def done(reading: OdometerReading) -> None:
            vehicle.odometer = reading
            self.bridge.vehicle_changed.emit(vehicle)
            self.bridge.status_message.emit(f"Odómetro calibrado: base {reading.base_km:,.1f} km")

        self._ctl.run(lambda: OdometerService(elm, self.db).calibrate(vin, dashboard_km, vehicle.caps), on_done=done,
                      on_error=lambda exc: self.bridge.error_raised.emit("No se pudo calibrar", str(exc)))

    # ------------------------------------------------------------------ Fase 4: DIDs extendidos
    def _select_profile_worker(self) -> None:
        """Hilo de control: empareja perfiles con el vehículo y prepara el cliente UDS."""
        vehicle, elm = self.vehicle, self._elm
        if vehicle is None or elm is None or elm.protocol is None:
            return
        loaded = self.library.reload()
        matches = self.library.best_for(vehicle.profile, vehicle.caps, elm.protocol.protocol_number)
        choice = self.profile_choice
        active: str | None = None
        if choice == "auto":
            active = matches[0].spec.name if matches else None
        elif choice != "none":
            active = next((m.spec.name for m in matches if m.spec.name.lower() == choice.lower()), None)
        state = ExtendedState(matches=matches, active=active, enabled=self.extended.enabled,
                              profile_errors=[p.error or "" for p in loaded if p.error])
        self.extended = state
        self._uds = UDSClient(elm, active, knowledge=self.knowledge) if active else None
        match = state.match
        self.alerts.atf_keys = [(f"X:{d.key}", d.unit) for d in (match.usable_dids if match else [])
                                if role_of(d) == "atf_temp"]
        self.bridge.post(lambda: self.bridge.extended_changed.emit(state))

    def _make_poller(self, mode: SessionMode) -> ExtendedPoller | None:
        match, uds = self.extended.match, self._uds
        if not self.extended.enabled or match is None or uds is None:
            return None
        uds.profile_name = match.spec.name
        fast = self.cfg.logger.driving_fast_interval_s if mode == "driving" else self.cfg.logger.parked_fast_interval_s
        return ExtendedPoller(uds, match.spec, match.usable_dids, fast_interval_s=max(1.0, fast),
                              fast_keys=self.fast_did_keys)

    def set_extended_profile(self, name: str) -> None:
        """'auto', 'none' o el nombre de un perfil compatible. Reinicia el muestreo para aplicarlo."""
        self.profile_choice = name
        if not self.connected:
            return

        def work() -> None:
            self._select_profile_worker()
            if self._logger is not None:
                self._restart_logger_worker(self.mode, self.record_requested)

        self._ctl.run(work)

    def set_fast_dids(self, keys: list[str]) -> None:
        """DIDs que se leen cada segundo aunque el perfil diga «slow» (vacío = como dice el perfil)."""
        if set(keys) == set(self.fast_did_keys):
            return
        self.fast_did_keys = list(keys)
        if self.connected and self._logger is not None:
            self._ctl.run(lambda: self._restart_logger_worker(self.mode, self.record_requested))

    def set_extended_enabled(self, enabled: bool) -> None:
        self.extended.enabled = enabled
        self.bridge.extended_changed.emit(self.extended)
        if self.connected and self._logger is not None:
            self._ctl.run(lambda: self._restart_logger_worker(self.mode, self.record_requested))

    def reload_profiles(self) -> None:
        if self.connected:
            self.set_extended_profile(self.profile_choice)
        else:
            loaded = self.library.reload()
            self.extended.profile_errors = [p.error or "" for p in loaded if p.error]
            self.bridge.extended_changed.emit(self.extended)

    def read_dids_now(self, keys: list[str] | None = None, on_finished: Callable[[], None] | None = None) -> None:
        """``on_finished`` se llama al terminar, bien o mal (p. ej. para quitar la animación del botón)."""
        finished = on_finished or (lambda: None)
        match, uds, vehicle = self.extended.match, self._uds, self.vehicle
        if not self.connected or match is None or uds is None:
            self.bridge.error_raised.emit("Sin perfil de DIDs", "Conecta el vehículo y elige un perfil compatible.")
            finished()
            return
        dids = [d for d in match.usable_dids if keys is None or d.key in keys]
        vin = vehicle.vin if vehicle else None

        def work() -> list[ExtendedReading]:
            readings = uds.read_dids(match.spec, dids, include_skipped=True)
            self.db.insert_extended_readings(None, vin, readings)
            return readings

        def done(readings: list[ExtendedReading]) -> None:
            finished()
            self.extended.readings.update({r.key: r for r in readings})
            self.bridge.extended_changed.emit(self.extended)
            ok = sum(1 for r in readings if r.status == "ok")
            self.bridge.status_message.emit(f"DIDs leídos: {ok}/{len(readings)} con respuesta")

        def failed(exc: BaseException) -> None:
            finished()
            self.bridge.error_raised.emit("Lectura de DIDs fallida", str(exc))

        self._ctl.run(work, on_done=done, on_error=failed)

    def raw_request(self, tx: str, rx: str, request: str, on_done: Callable[[list[tuple[str, str]]], None],
                    on_error: Callable[[str], None]) -> None:
        if not self.connected or self._elm is None:
            on_error("Sin conexión: conecta el vLinker FS para enviar peticiones.")
            return
        client = UDSClient(self._elm, "manual")
        self._ctl.run(lambda: client.read_raw(tx, rx, request), on_done=on_done,
                      on_error=lambda exc: on_error(str(exc)))

    # ------------------------------------------------------------------ soporte y calibración por VIN
    def knowledge_for(self, vin: str | None) -> DIDKnowledge | None:
        if not vin:
            return None
        if self.knowledge is not None and self.knowledge.vin == vin:
            return self.knowledge
        return DIDKnowledge(self.db, vin)

    def verifications(self, vin: str | None = None) -> dict[str, str]:
        knowledge = self.knowledge_for(vin) if vin else self.knowledge
        profiles = [p.spec for p in self.library.loaded if p.spec]
        return verification_texts(knowledge, profiles)

    def did_location(self, key: str) -> tuple[ModuleSpec, DIDDefinition] | None:
        """Módulo y definición del DID `key` en el perfil activo."""
        match = self.extended.match
        if match is None:
            return None
        did = next((d for d in match.spec.dids if d.key == key), None)
        return (match.spec.module(did.target_module), did) if did else None

    def calibrate_did(self, key: str, app_value: float, reference_value: float, mode: CalibrationMode,
                      instrument: str | None, note: str | None, on_done: Callable[[SignalCalibration | None], None],
                      on_error: Callable[[BaseException], None]) -> None:
        """Guarda la medición del técnico en segundo plano (la base de datos puede estar ocupada con el muestreo) y
        después, en el hilo de la GUI, recalcula la última lectura. `app_value` es el valor SIN corregir."""
        knowledge, located = self.knowledge, self.did_location(key)
        if knowledge is None or located is None:
            on_done(None)
            return
        module, did = located
        sid = signal_id(module, did)

        def done(cal: SignalCalibration) -> None:
            self._recorrect(key, sid)
            on_done(cal)

        self._ctl_free.run(lambda: knowledge.add_calibration(sid, did.name, did.unit, app_value, reference_value,
                                                             mode, instrument, note), on_done=done, on_error=on_error)

    def remove_did_calibration(self, key: str, on_done: Callable[[], None],
                               on_error: Callable[[BaseException], None]) -> None:
        knowledge, located = self.knowledge, self.did_location(key)
        if knowledge is None or located is None:
            on_done()
            return
        sid = signal_id(*located)

        def done(_result: None) -> None:
            self._recorrect(key, sid)
            on_done()

        self._ctl_free.run(lambda: knowledge.remove_calibration(sid), on_done=done, on_error=on_error)

    def _recorrect(self, key: str, sid: str) -> None:
        """Vuelve a aplicar la corrección vigente a la última lectura mostrada (sin pedirla de nuevo al auto)."""
        reading, knowledge = self.extended.readings.get(key), self.knowledge
        if reading is not None and reading.status == "ok" and reading.value is not None and knowledge is not None:
            raw = reading.uncorrected if reading.uncorrected is not None else reading.value
            value, calibrated = knowledge.correct(sid, raw)
            updated = reading.model_copy(update={
                "value": round(value, 4), "uncorrected": raw if calibrated else None, "calibrated": calibrated})
            self.extended.readings[key] = updated
            poller = self._poller
            if poller is not None and key in poller.last:   # si no, el muestreo la pisaría con la vieja
                poller.last[key] = updated
        self.bridge.extended_changed.emit(self.extended)

    def forget_did_support(self) -> int:
        """Olvida qué DIDs «no existen» en este auto: la próxima lectura vuelve a probarlos todos."""
        if self.knowledge is None:
            return 0
        removed = self.knowledge.forget_support()
        if self._uds is not None:
            self._uds.status.clear()
        self.bridge.extended_changed.emit(self.extended)
        return removed

    def did_specs(self) -> dict[str, DIDDefinition]:
        specs: dict[str, DIDDefinition] = {}
        for loaded in self.library.loaded:
            for did in loaded.spec.dids if loaded.spec else []:
                specs.setdefault(did.key, did)
        match = self.extended.match
        if match is not None:
            specs.update({d.key: d for d in match.spec.dids})
        return specs

    # ------------------------------------------------------------------ Fase 4: monitor CAN
    def start_can(self, filter_text: str, duration_s: float, max_frames: int) -> None:
        if not self.connected or self._elm is None:
            self.bridge.error_raised.emit("Sin conexión", "Conecta el vLinker FS para monitorear el bus CAN.")
            return
        if self.can.running:
            return
        elm = self._elm
        sniffer = CANSniffer(elm, max_frames=max_frames, max_duration_s=120.0)
        try:
            can_filter = CanFilter.parse(filter_text, sniffer.extended)
        except ValueError as exc:
            self.bridge.error_raised.emit("Filtro CAN inválido", str(exc))
            return
        self.sniffer = sniffer
        self.can = CanState(running=True, message=f"Capturando · {can_filter.describe()} · muestreo OBD en pausa")
        self.bridge.can_changed.emit(self.can)

        def work() -> CanCaptureSummary:
            self._stop_logger_worker("can_monitor")
            try:
                return sniffer.run(can_filter, duration_s)
            finally:
                if self._elm is not None and self._elm.transport.is_open:
                    self._restart_logger_worker(self.mode, self.record_requested)

        def done(summary: CanCaptureSummary) -> None:
            self.last_can_summary = summary
            text = sniffer.message or "Captura detenida"
            self.can = CanState(running=False, message=f"{text} · {summary.frames:,} tramas, {summary.fps:.0f} fps",
                                summary=summary)
            self.bridge.can_changed.emit(self.can)

        def failed(exc: BaseException) -> None:
            self.can = CanState(running=False, message=f"Error: {exc}", error=True)
            self.bridge.can_changed.emit(self.can)
            if isinstance(exc, TransportDisconnectedError):
                self._on_sampling_ended_external("usb_disconnected")
            else:
                self.bridge.error_raised.emit("Monitor CAN", str(exc))

        self._ctl.run(work, on_done=done, on_error=failed)

    def stop_can(self) -> None:
        if self.sniffer is not None:
            self.sniffer.stop()

    def _on_sampling_ended_external(self, reason: str) -> None:
        self._dtc_timer.stop()
        self._elm, self._transport = None, None
        self._set_connection(ConnectionInfo(state="error", message="Se desconectó el vLinker FS."))

    def save_can_capture(self, note: str | None, on_done: Callable[[int], None]) -> None:
        sniffer, summary = self.sniffer, self.last_can_summary
        if sniffer is None or summary is None or sniffer.running:
            self.bridge.error_raised.emit("Nada que guardar", "Termina una captura antes de guardarla.")
            return
        vin = self.vehicle.vin if self.vehicle else None
        protocol = self.connection.protocol
        session_id = self.recording.session_id if self.recording.active else None
        frames = sniffer.frames()

        def work() -> int:
            return self.db.save_can_capture(vin, session_id, sniffer.started_at, sniffer.ended_at or sniffer.started_at,
                                            protocol, summary, frames, note)

        self._ctl.run(work, on_done=on_done,
                      on_error=lambda exc: self.bridge.error_raised.emit("No se pudo guardar", str(exc)))

    # ------------------------------------------------------------------ snapshot en vivo
    def snapshot_job(self, window_s: float, anonymize: bool,
                     extras: SnapshotExtras | None = None) -> Callable[[], TelemetrySnapshot]:
        """Congela (copia en el hilo GUI) los últimos `window_s` s del búfer en vivo y devuelve la
        función que construye el snapshot, para ejecutarla en un TaskRunner."""
        if self.vehicle is None:
            raise SnapshotError("Conecta el vLinker FS (o el simulador) para capturar telemetría en vivo.")
        samples = self.bridge.recent_samples(window_s)
        if not samples:
            raise SnapshotError("Todavía no hay lecturas en vivo; espera unos segundos tras conectar.")
        vehicle, report, mode = self.vehicle, self.report, self.mode
        session_id = self.recording.session_id if self.recording.active else None
        protocol = self.connection.protocol
        extras = extras or SnapshotExtras()
        scan = self.last_module_scan
        scanned_at = f"{self.last_module_scan_at:%Y-%m-%d %H:%M}" if self.last_module_scan_at else ""
        ext_readings = dict(self.extended.readings)
        specs = self.did_specs()
        verifications = self.verifications()
        can = self.last_can_summary if extras.attach_can else None
        db, recalls_url, timeout = self.db, self.cfg.nhtsa_recalls_url, self.cfg.http_timeout_s
        offline = self.offline

        def build() -> TelemetrySnapshot:
            metrics = compute_derived_metrics(samples, mode, window_s)
            duration = (samples[-1].timestamp - samples[0].timestamp).total_seconds()
            meta = {k: (r.module, r.did) for k, r in ext_readings.items()}
            unavailable = [f"{r.module} {r.mode}{r.did} {r.name}: {r.detail or r.status}"
                           for r in ext_readings.values() if r.status != "ok"]
            dtcs = report.all_dtcs if report else []
            knowledge = []
            if vehicle.vin and (extras.auto_notes or extras.note_ids):
                key = VehicleKey.from_vehicle(vehicle.profile) if vehicle.profile else VehicleKey(
                    vehicle.vin, None, None, None)
                kb = KnowledgeBase(db, recalls_url, timeout)
                knowledge = kb.relevant_context(
                    key, dtcs=sorted({d.code for d in dtcs}) if extras.auto_notes else None,
                    fuel_pattern=metrics.fuel.pattern if extras.auto_notes else None,
                    selected_ids=extras.note_ids,
                    mask_vin=(vehicle.vin[:11] + "******") if anonymize and len(vehicle.vin) == 17 else None)
                if not extras.auto_notes:
                    knowledge = [k for k in knowledge if k.reason in ("seleccionada por el técnico", "fijada")]
            snapshot = build_snapshot(
                extended=summarize_extended(samples, specs, meta, window_s, verifications),
                extended_unavailable=unavailable,
                can=can, knowledge=knowledge,
                profile=vehicle.profile, vin=vehicle.vin, caps=vehicle.caps, metrics=metrics, source="live",
                session_id=session_id, duration_s=duration, protocol=protocol,
                dtcs=report.all_dtcs if report else [], mil_on=report.readiness.mil_on if report and report.readiness
                else None, readiness=report.readiness if report else None,
                freeze_frame=report.freeze_frame if report else None, odometer=vehicle.odometer, anonymize=anonymize,
                obdex=OBDexLookup(db), pid_values=pid_means(samples, window_s),
            )
            if scan is not None:
                snapshot.module_dtcs = [
                    ModuleDTCInfo(module=m.name, address=m.tx, code=d.label, state=STATE_LABELS[d.state],
                                  warning_lamp=d.lamp, description=d.description, scanned_at=scanned_at)
                    for m, d in scan.dtcs]
                snapshot.module_scan = [f"Escaneo {scanned_at}: {len(scan.modules)} módulos respondieron"] + [
                    f"{m.name} ({m.tx}): " + (f"leído, {len(m.dtcs)} código(s)" if m.read_ok
                                              else "NO SE PUDO LEER — " + "; ".join(m.trace))
                    for m in scan.modules]
            if extras.attach_nhtsa:
                # Caché primero; si falta, una consulta con timeout corto (corre en el TaskRunner, no en la GUI).
                attach_safety(snapshot, NHTSAService(db, recalls_url=recalls_url, timeout_s=timeout,
                                                     offline=offline), vehicle.profile)
            return snapshot

        return build


__all__ = [
    "Alert",
    "AlertEngine",
    "AlertThresholds",
    "CanState",
    "ConnectionInfo",
    "ConnectionRequest",
    "ExtendedState",
    "Marker",
    "OBDError",
    "ObdController",
    "RecordingInfo",
    "SnapshotExtras",
    "StateBridge",
    "TaskRunner",
    "TransportError",
    "UiPreferences",
    "VehicleInfo",
]
