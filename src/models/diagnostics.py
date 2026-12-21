"""Phase 2 models: derived metrics, snapshot for Claude, diagnostic cards,
chat messages and offline queue jobs."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from .extended import CanCaptureSummary, ExtendedSummary, NoteContext, SessionComparison
from .knowledge_context import VehicleSafetyContext
from .obdex import DTCContext
from .telemetry import SessionMode
from .vehicle import utcnow

# ============================================================================ derived metrics
TrimPattern = Literal[
    "within_spec",             # |total| <= 10 % at idle and under load
    "vacuum_leak_suspected",   # lean at idle, improves under load
    "fuel_delivery_suspected", # lean and gets worse under load (fuel pressure/flow)
    "lean_overall",            # lean across the range (under-reporting MAF, low pressure)
    "rich_overall",            # rich across the range (leaking injector, high pressure, EVAP)
    "insufficient_data",
]
ChargingStatus = Literal["ok", "undercharging", "overcharging", "engine_off", "unknown"]


class PIDStats(BaseModel):
    key: str
    name: str
    unit: str
    n: int
    min: float
    max: float
    avg: float
    p95: float


class BankFuelTrim(BaseModel):
    bank: int
    stft_avg: float | None = None
    ltft_avg: float | None = None
    total_avg: float | None = Field(default=None, description="STFT + LTFT promedio en toda la ventana")
    total_idle: float | None = Field(default=None, description="Total trim con RPM < 1000 y VSS == 0")
    total_load: float | None = Field(default=None, description="Total trim con carga > 40 % o RPM > 2000")
    idle_samples: int = 0
    load_samples: int = 0


class FuelMetrics(BaseModel):
    banks: list[BankFuelTrim] = Field(default_factory=list)
    bank_delta: float | None = Field(default=None, description="|Total_B1 - Total_B2| promedio")
    pattern: TrimPattern = "insufficient_data"
    note: str | None = None


class ElectricalMetrics(BaseModel):
    source: list[str] = Field(default_factory=list, description="Claves usadas: ATRV, 0142")
    rest_voltage: float | None = Field(default=None, description="Promedio con motor apagado (RPM < 400)")
    running_voltage: float | None = Field(default=None, description="Promedio con motor encendido")
    min_voltage: float | None = None
    min_voltage_at_s: float | None = Field(default=None, description="Segundos desde el inicio de la ventana")
    cranking_dip_detected: bool = False
    charging_status: ChargingStatus = "unknown"


class ThermalMetrics(BaseModel):
    ect_start: float | None = None
    ect_max: float | None = None
    ect_sustained: float | None = Field(default=None, description="Mediana del último 25 % de la ventana")
    operating_temp_reached: bool = False
    time_to_operating_s: float | None = Field(default=None, description="Desde arranque en frío hasta ECT >= 80 °C")
    oil_temp_max: float | None = None
    iat_avg: float | None = None


class FuelLoopMetrics(BaseModel):
    source: Literal["pid_0103", "inferred", "unavailable"] = "unavailable"
    closed_loop_pct: float | None = None
    open_loop_pct: float | None = None
    time_to_closed_loop_s: float | None = None
    fault_flag_seen: bool = Field(default=False, description="0103 reportó lazo abierto/cerrado por falla")


class DerivedMetrics(BaseModel):
    window_s: float
    sample_count: int
    mode: SessionMode
    fuel: FuelMetrics
    electrical: ElectricalMetrics
    thermal: ThermalMetrics
    fuel_loop: FuelLoopMetrics
    pid_stats: list[PIDStats] = Field(default_factory=list)
    findings: list[str] = Field(default_factory=list, description="Hallazgos objetivos en lenguaje natural")


# ============================================================================ snapshot
class VehicleIdentity(BaseModel):
    vin: str | None = None
    vin_anonymized: bool = True
    year: int | None = None
    make: str | None = None
    model: str | None = None
    trim: str | None = None
    engine: str | None = None
    fuel_type: str | None = None
    transmission: str | None = None          # NHTSA vPIC data sheet (if looked up in "Mi auto")
    drive_type: str | None = None
    odometer_km: float | None = None
    odometer_source: Literal["ecu", "estimated", "unavailable"] = "unavailable"


class CaptureInfo(BaseModel):
    source: Literal["session", "live"]
    session_id: int | None = None
    mode: SessionMode
    duration_s: float
    analyzed_window_s: float
    protocol: str | None = None
    sample_count: int


class CapabilityInfo(BaseModel):
    air_metering: str
    has_bank2: bool
    supported_pids: dict[str, str] = Field(description="'010C' -> nombre; sólo PIDs que el auto anunció")
    missing_key_sensors: list[str] = Field(description="Sensores relevantes que este auto NO soporta: no pedirlos")


class DTCEntry(BaseModel):
    code: str
    kind: Literal["stored", "pending", "permanent"]
    description: str | None = None
    obdex: DTCContext | None = Field(default=None, description="Resumen OBDex local (título, top 3 causas, vínculos)")


class DiagnosticsInfo(BaseModel):
    mil_on: bool | None = None
    dtcs: list[DTCEntry] = Field(default_factory=list)
    freeze_frame: dict[str, str] | None = Field(default=None, description="'trigger' y 'RPM del motor' -> '2140 rpm'")
    monitors_ready: list[str] = Field(default_factory=list)
    monitors_incomplete: list[str] = Field(default_factory=list)
    pid_alerts: list[str] = Field(default_factory=list,
                                  description="PIDs con promedio fuera del rango normal de referencia (OBDex)")


class ModuleDTCInfo(BaseModel):
    """Code from a module outside generic OBD-II (UDS service 19 / KWP 18)."""

    module: str
    address: str
    code: str
    state: str = Field(description="Activo, Guardado, Pendiente o Historial")
    warning_lamp: bool
    description: str | None = None
    scanned_at: str


class TelemetrySnapshot(BaseModel):
    schema_version: int = 2
    generated_at: datetime = Field(default_factory=utcnow)
    vehicle: VehicleIdentity
    capture: CaptureInfo
    capabilities: CapabilityInfo
    diagnostics: DiagnosticsInfo
    metrics: DerivedMetrics
    # --- Phase 4 (optional: omitted from the JSON when empty) ------------------------------
    extended: list[ExtendedSummary] = Field(default_factory=list,
                                            description="DIDs de módulos (Mode 22) leídos con perfiles")
    extended_unavailable: list[str] = Field(default_factory=list, description="DIDs sin respuesta / NRC")
    can: CanCaptureSummary | None = None
    knowledge: list[NoteContext] = Field(default_factory=list, description="Notas del técnico sobre el auto")
    comparison: SessionComparison | None = None
    safety: VehicleSafetyContext | None = Field(
        default=None, description="Antecedentes NHTSA (recalls/quejas/TSBs): pistas, no causa confirmada")
    module_dtcs: list[ModuleDTCInfo] = Field(
        default_factory=list, description="DTCs de módulos no OBD (airbag, ABS, TPMS…) del último escaneo")
    module_scan: list[str] = Field(
        default_factory=list,
        description="Resumen del último escaneo: qué módulos contestaron y cuáles NO se pudieron leer, con su NRC")


# ============================================================================ Claude output
class ProbableCause(BaseModel):
    title: str
    probability_pct: int
    technical_justification: str
    supporting_evidence: list[str] = Field(default_factory=list)


class EvidenceItem(BaseModel):
    pid: str
    observation: str
    interpretation: str


class MissingData(BaseModel):
    sensor: str
    why_it_matters: str
    how_to_obtain: str


class PhysicalTest(BaseModel):
    name: str
    procedure: str
    expected_result: str
    tools: list[str] = Field(default_factory=list)


class OBDCommandRequest(BaseModel):
    """Reading the AI requests from the car; only executed if the user authorizes it (see ai/obd_requests.py)."""

    command: str = Field(description="Hex sin espacios: 0106, 03, 0601, 221101, o ATRV para el voltaje")
    reason: str = Field(description="Qué duda resuelve y qué valor esperarías")
    module: str | None = Field(default=None, description="Header del módulo para 19/21/22 (p. ej. 7E1 o 18DA18F1)")


class DiagnosticCard(BaseModel):
    summary: str
    severity: Literal["low", "medium", "high", "critical"]
    safe_to_drive: Literal["yes", "with_caution", "no"]
    probable_causes: list[ProbableCause]
    measured_evidence: list[EvidenceItem]
    missing_data: list[MissingData]
    physical_tests: list[PhysicalTest]
    obd_requests: list[OBDCommandRequest] = Field(default_factory=list)


# ============================================================================ conversation and queue
class ChatMessage(BaseModel):
    id: int | None = None
    conversation_id: int
    role: Literal["user", "assistant"]
    kind: Literal["analysis_request", "analysis", "question", "answer"]
    text: str
    created_at: datetime = Field(default_factory=utcnow)
    input_tokens: int | None = None
    output_tokens: int | None = None


class ConversationRecord(BaseModel):
    id: int
    session_id: int | None
    vin: str | None
    model: str
    title: str
    created_at: datetime
    updated_at: datetime
    provider: str = "claude"
    case_id: int | None = None


class OfflinePromptJob(BaseModel):
    id: int
    kind: Literal["analyze", "chat"]
    status: Literal["pending", "processing", "done", "failed"]
    session_id: int | None = None
    conversation_id: int | None = None
    question: str | None = None
    snapshot_json: str | None = None
    attempts: int = 0
    last_error: str | None = None
    created_at: datetime
    processed_at: datetime | None = None
    result_conversation_id: int | None = None
    provider: str = "claude"            # AI provider the query is retried with
    case_id: int | None = None
    attachment_ids: list[int] = Field(default_factory=list)   # photos that go with the query
