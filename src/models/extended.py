"""Modelos de la Fase 4: perfiles declarativos de DIDs (UDS/KWP), tramas CAN, notas técnicas
por vehículo y comparación de sesiones."""

from __future__ import annotations

import ast
import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from .vehicle import utcnow

# ============================================================================ fórmulas seguras
FORMULA_VARIABLES = frozenset("ABCDEFGH") | {"N", "X"}
FORMULA_FUNCTIONS = frozenset({"s8", "s16", "u16", "u24", "u32", "bit", "min", "max", "abs", "round"})
_ALLOWED_NODES: tuple[type[ast.AST], ...] = (
    ast.Expression, ast.BinOp, ast.UnaryOp, ast.Constant, ast.Name, ast.Load, ast.Call, ast.IfExp,
    ast.Compare, ast.BoolOp, ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow,
    ast.BitAnd, ast.BitOr, ast.BitXor, ast.LShift, ast.RShift, ast.USub, ast.UAdd, ast.Invert, ast.Not,
    ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.And, ast.Or,
)


def check_formula(formula: str) -> ast.Expression:
    """Valida que la fórmula sólo use aritmética, bytes A..H, N, X y funciones permitidas.
    Nunca se ejecuta código arbitrario: el AST se inspecciona nodo por nodo."""
    try:
        tree = ast.parse(formula.strip(), mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"Fórmula inválida {formula!r}: {exc.msg}") from exc
    for node in ast.walk(tree):
        if not isinstance(node, _ALLOWED_NODES):
            raise ValueError(f"Fórmula {formula!r}: construcción no permitida ({type(node).__name__})")  # noqa: TRY004
        if isinstance(node, ast.Constant) and not isinstance(node.value, int | float):
            raise ValueError(f"Fórmula {formula!r}: sólo se permiten constantes numéricas")  # noqa: TRY004
        if isinstance(node, ast.Name) and node.id not in FORMULA_VARIABLES | FORMULA_FUNCTIONS:
            raise ValueError(f"Fórmula {formula!r}: nombre desconocido {node.id!r} "
                             f"(usa A..H, N, X o {', '.join(sorted(FORMULA_FUNCTIONS))})")
        if isinstance(node, ast.Call) and (not isinstance(node.func, ast.Name)
                                           or node.func.id not in FORMULA_FUNCTIONS or node.keywords):
            raise ValueError(f"Fórmula {formula!r}: sólo se permiten llamadas a {sorted(FORMULA_FUNCTIONS)}")
    return tree


_HEX = re.compile(r"^[0-9A-F]+$")


def _norm_header(value: str) -> str:
    cleaned = value.replace(" ", "").upper()
    if not _HEX.match(cleaned) or len(cleaned) not in (3, 8):
        raise ValueError(f"Header CAN inválido {value!r}: usa 3 dígitos hex (11 bits) u 8 (29 bits)")
    return cleaned


# ============================================================================ perfiles de DIDs
class VehicleMatch(BaseModel):
    """Criterio para aplicar un perfil. Campos vacíos = no restringen."""

    vin_prefixes: list[str] = Field(default_factory=list, description="WMI/VDS: '5FNYF6H5'")
    makes: list[str] = Field(default_factory=list)
    models: list[str] = Field(default_factory=list)
    year_min: int | None = None
    year_max: int | None = None
    engine_contains: str | None = Field(default=None, description="Subcadena del resumen de motor, p.ej. '3.5 L'")
    cylinders: int | None = None
    can_bits: Literal[11, 29] | None = Field(default=None, description="Ancho de ID CAN del bus de diagnóstico")

    @field_validator("vin_prefixes", "makes", "models")
    @classmethod
    def _upper(cls, values: list[str]) -> list[str]:
        return [v.strip().upper() for v in values if v.strip()]


class ModuleSpec(BaseModel):
    id: str = Field(pattern=r"^[A-Z0-9_]{2,12}$", description="ECM, TCM, IPC, BCM, ABS…")
    name: str
    tx_header: str = Field(description="Header de petición (ATSH): '7E1' o '18DA18F1'")
    rx_header: str = Field(description="Header de respuesta (ATCRA): '7E9' o '18DAF118'")
    notes: str | None = None

    @field_validator("tx_header", "rx_header")
    @classmethod
    def _headers(cls, value: str) -> str:
        return _norm_header(value)

    @model_validator(mode="after")
    def _same_width(self) -> ModuleSpec:
        if len(self.tx_header) != len(self.rx_header):
            raise ValueError(f"Módulo {self.id}: tx y rx deben ser ambos de 11 o ambos de 29 bits")
        return self

    @property
    def is_29bit(self) -> bool:
        return len(self.tx_header) == 8


class DIDDefinition(BaseModel):
    key: str = Field(pattern=r"^[a-z0-9_]{2,40}$")
    name: str
    mode: Literal["22", "21"] = "22"          # 22 = UDS ReadDataByIdentifier, 21 = KWP ReadDataByLocalId
    did: str = Field(description="Identificador hex: 4 dígitos en modo 22, 2 en modo 21")
    target_module: str
    tx_header: str | None = Field(default=None, description="Override del header del módulo")
    rx_header: str | None = None
    start_byte: int = Field(default=0, ge=0, le=250, description="Offset dentro de los datos tras el DID")
    length: int = Field(default=1, ge=1, le=8)
    formula: str = Field(default="A", description="Variables A..H (bytes desde start_byte), N (entero) y X")
    unit: str = ""
    expected_min: float | None = None
    expected_max: float | None = None
    rate: Literal["fast", "slow"] = "slow"
    mode01_pid: str | None = Field(default=None, description="PID Mode 01 equivalente ('05'): si la ECU lo "
                                                             "soporta, el DID es redundante")
    category: str = "general"
    description: str | None = None
    source: str | None = Field(default=None, description="Origen de la definición: None = perfil propio, 'obdb'…")
    verified: bool = Field(default=True, description="False = definición comunitaria sin verificar en este auto")
    metric: str | None = Field(default=None, max_length=60,
                               description="Etiqueta estándar de la magnitud (OBDb suggestedMetric: "
                                           "'frontLeftTirePressure', 'transmissionFluidTemperature', 'gear'…)")

    @field_validator("did")
    @classmethod
    def _did_hex(cls, value: str) -> str:
        cleaned = value.replace(" ", "").upper()
        if not _HEX.match(cleaned) or len(cleaned) not in (2, 4):
            raise ValueError(f"DID inválido {value!r}")
        return cleaned

    @field_validator("tx_header", "rx_header")
    @classmethod
    def _headers(cls, value: str | None) -> str | None:
        return _norm_header(value) if value else None

    @field_validator("formula")
    @classmethod
    def _formula(cls, value: str) -> str:
        check_formula(value)
        return value.strip()

    @model_validator(mode="after")
    def _mode_did(self) -> DIDDefinition:
        if self.mode == "22" and len(self.did) != 4:
            raise ValueError(f"{self.key}: en modo 22 el DID ocupa 2 bytes (4 dígitos hex)")
        if self.mode == "21" and len(self.did) != 2:
            raise ValueError(f"{self.key}: en modo 21 el identificador ocupa 1 byte (2 dígitos hex)")
        return self

    @property
    def request_hex(self) -> str:
        return f"{self.mode}{self.did}"


def signal_id(module: ModuleSpec, did: DIDDefinition) -> str:
    """Identidad estable de una señal en un auto: header + petición + key (no cambia al recargar el perfil)."""
    tx = (did.tx_header or module.tx_header).upper()
    return f"{tx}:{did.request_hex}:{did.key}"


class VehicleProfileSpec(BaseModel):
    """Archivo de perfil (YAML/JSON) con módulos y DIDs para un vehículo o familia."""

    schema_version: Literal[1] = 1
    name: str
    description: str | None = None
    author: str | None = None
    source: str | None = Field(default=None, description="Origen de los DIDs (documentación propia, medición…)")
    revision: str | None = Field(default=None, max_length=200,
                                 description="Versión exacta de los datos, p. ej. «OBDb commit 1a2b3c4 · 2026-10-02»")
    vehicle_match: VehicleMatch = Field(default_factory=VehicleMatch)
    modules: list[ModuleSpec]
    dids: list[DIDDefinition]

    @model_validator(mode="after")
    def _references(self) -> VehicleProfileSpec:
        modules = {m.id for m in self.modules}
        if len(modules) != len(self.modules):
            raise ValueError("Hay módulos con id repetido")
        keys = [d.key for d in self.dids]
        duplicated = {k for k in keys if keys.count(k) > 1}
        if duplicated:
            raise ValueError(f"DIDs con key repetida: {', '.join(sorted(duplicated))}")
        for did in self.dids:
            if did.target_module not in modules:
                raise ValueError(f"{did.key}: target_module {did.target_module!r} no está en modules")
        return self

    def module(self, module_id: str) -> ModuleSpec:
        return next(m for m in self.modules if m.id == module_id)


DIDStatusKind = Literal["ok", "nrc", "no_data", "error", "disabled"]


class ExtendedReading(BaseModel):
    profile: str
    key: str
    name: str
    module: str
    did: str
    mode: str = "22"
    value: float | None = None
    unit: str = ""
    raw_hex: str = ""
    status: DIDStatusKind = "ok"
    detail: str | None = None
    timestamp: datetime = Field(default_factory=utcnow)
    uncorrected: float | None = None          # valor antes de la calibración local de este VIN
    calibrated: bool = False                  # se aplicó una corrección medida por el técnico en este auto

    @property
    def sample_key(self) -> str:
        """Clave con la que la lectura viaja junto a los PIDs en vivo ('X:atf_temp')."""
        return f"X:{self.key}"


class ExtendedSummary(BaseModel):
    """Resumen por DID para el snapshot (compacto)."""

    key: str
    name: str
    module: str
    did: str
    unit: str
    n: int
    min: float
    max: float
    avg: float
    last: float
    expected_min: float | None = None
    expected_max: float | None = None
    out_of_range: bool = False
    source: str | None = None                 # 'obdb' = definición comunitaria
    verified: bool = True                     # False: la escala no está confirmada en este auto
    verification: str | None = None           # «verificada el … con manómetro: leía 30, real 32 → × 1.067»


# ============================================================================ CAN
class CANFrame(BaseModel):
    t: float = Field(description="Segundos desde el inicio de la captura")
    can_id: int
    extended: bool = False
    dlc: int
    data: str = Field(description="Payload hex sin espacios")
    delta_ms: float | None = Field(default=None, description="Tiempo desde la trama anterior con el mismo ID")

    @property
    def id_hex(self) -> str:
        return f"{self.can_id:08X}" if self.extended else f"{self.can_id:03X}"

    @property
    def data_spaced(self) -> str:
        return " ".join(self.data[i : i + 2] for i in range(0, len(self.data), 2))


class CanIdStats(BaseModel):
    can_id: str
    count: int
    period_ms: float | None
    jitter_ms: float | None
    max_gap_ms: float | None
    changing_bytes: list[int] = Field(default_factory=list)
    last_data: str = ""


class CanCaptureSummary(BaseModel):
    capture_id: int | None = None
    duration_s: float
    frames: int
    fps: float
    unique_ids: int
    filter: str
    dropped: int = 0
    buffer_full_events: int = 0
    bus_errors: int = 0
    top_ids: list[CanIdStats] = Field(default_factory=list)
    anomalies: list[str] = Field(default_factory=list)


# ============================================================================ notas por vehículo
NoteCategory = Literal["note", "measurement", "procedure", "repair", "pinout", "file", "bulletin"]


class VehicleNote(BaseModel):
    id: int | None = None
    vin: str | None = None
    year: int | None = None
    make: str | None = None
    model: str | None = None
    engine: str | None = None
    category: NoteCategory = "note"
    title: str = Field(min_length=1)
    body: str = ""
    value: float | None = None
    unit: str | None = None
    file_path: str | None = None
    source: Literal["user", "nhtsa"] = "user"
    source_ref: str | None = None
    tags: list[str] = Field(default_factory=list)
    pinned: bool = False
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    @model_validator(mode="after")
    def _scope(self) -> VehicleNote:
        if not self.vin and not (self.make and self.model):
            raise ValueError("La nota debe asociarse a un VIN o a marca + modelo (año/motor opcionales)")
        return self


class NoteContext(BaseModel):
    """Nota resumida que viaja en el snapshot hacia Claude."""

    id: int
    category: NoteCategory
    title: str
    body: str = ""
    value: float | None = None
    unit: str | None = None
    date: str
    source: str
    reason: str = Field(description="Por qué se adjuntó: fijada, seleccionada, relevante a P0171…")


# ============================================================================ comparación
Assessment = Literal["better", "worse", "same", "n/a"]


class MetricDelta(BaseModel):
    metric: str
    label: str
    unit: str
    a: float | None
    b: float | None
    delta: float | None
    assessment: Assessment
    note: str | None = None


class SessionSide(BaseModel):
    session_id: int
    vin: str | None
    mode: str
    started_at: datetime
    duration_s: float
    samples: int
    fuel_pattern: str
    idle_samples: int
    load_samples: int


class SessionComparison(BaseModel):
    baseline: SessionSide
    test: SessionSide
    deltas: list[MetricDelta]
    dtcs_resolved: list[str] = Field(default_factory=list)
    dtcs_new: list[str] = Field(default_factory=list)
    dtcs_persisting: list[str] = Field(default_factory=list)
    verdict: Literal["improved", "worse", "mixed", "unchanged", "inconclusive"]
    summary: str
    warnings: list[str] = Field(default_factory=list)
