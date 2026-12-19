"""Modelos del vehículo: protocolo, capacidades de la ECU, perfil y odómetro."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field

# PIDs Mode 01 que son mapas de bits "PIDs soportados", no métricas.
BITMAP_PIDS: frozenset[int] = frozenset({0x00, 0x20, 0x40, 0x60, 0x80, 0xA0, 0xC0, 0xE0})

_BANK2_PIDS: frozenset[int] = frozenset({0x08, 0x09, 0x18, 0x19, 0x1A, 0x1B})


def utcnow() -> datetime:
    return datetime.now(UTC)


class ProtocolInfo(BaseModel):
    """Estado del adaptador y del protocolo OBD negociado."""

    elm_version: str = ""
    adapter_description: str | None = None
    protocol_number: str = Field(description="Número de protocolo ELM327 (ATDPN sin la 'A' de auto): '1'..'C'")
    description: str = Field(description="Descripción de ATDP, p.ej. 'ISO 15765-4 (CAN 11/500)'")
    auto_detected: bool = True
    voltage: float | None = Field(default=None, description="Voltaje en pin 16 del conector (AT RV)")

    @property
    def is_can(self) -> bool:
        return self.protocol_number.upper() in {"6", "7", "8", "9", "A", "B", "C"}

    @property
    def can_id_bits(self) -> int | None:
        number = self.protocol_number.upper()
        if number in {"6", "8"}:
            return 11
        if number in {"7", "9"}:
            return 29
        return None


class ECUCapabilities(BaseModel):
    """PIDs realmente soportados por el vehículo, obtenidos de los bitmaps 0100..01C0 y 0900."""

    mode01: set[int] = Field(default_factory=set)
    mode09: set[int] = Field(default_factory=set)
    ecu_ids: list[str] = Field(default_factory=list)
    bitmaps: dict[str, str] = Field(default_factory=dict, description="'0100@7E8' -> 'BE3FA813'")
    discovered_at: datetime = Field(default_factory=utcnow)

    def supports(self, pid: int) -> bool:
        return pid in self.mode01

    @property
    def has_maf(self) -> bool:
        return 0x10 in self.mode01

    @property
    def has_map(self) -> bool:
        return 0x0B in self.mode01

    @property
    def air_metering(self) -> Literal["MAF", "MAP", "MAF+MAP", "desconocido"]:
        if self.has_maf and self.has_map:
            return "MAF+MAP"
        if self.has_maf:
            return "MAF"
        if self.has_map:
            return "MAP"
        return "desconocido"

    @property
    def has_bank2(self) -> bool:
        return bool(self.mode01 & _BANK2_PIDS)

    @property
    def has_oil_temp(self) -> bool:
        return 0x5C in self.mode01

    @property
    def has_odometer(self) -> bool:
        return 0xA6 in self.mode01

    @property
    def has_distance_since_clear(self) -> bool:
        return 0x31 in self.mode01

    @property
    def has_vin(self) -> bool:
        return 0x02 in self.mode09


class VehicleProfile(BaseModel):
    """Vehículo identificado por VIN, con datos de NHTSA vPIC y calibración de odómetro."""

    vin: str
    year: int | None = None
    make: str | None = None
    model: str | None = None
    trim: str | None = None
    displacement_l: float | None = None
    cylinders: int | None = None
    fuel_type: str | None = None
    decoded: bool = False
    source: Literal["nhtsa", "cache", "offline", "database"] = "offline"
    protocol: str | None = None
    odometer_base_km: float | None = Field(
        default=None, description="Odómetro real en el momento del último borrado de códigos (base para 0131)"
    )
    last_distance_since_clear_km: float | None = None
    capabilities: ECUCapabilities | None = None

    def display_name(self) -> str:
        parts = [str(self.year) if self.year else None, self.make, self.model, self.trim]
        name = " ".join(p for p in parts if p)
        return name or f"Vehículo {self.vin}"

    def engine_summary(self) -> str:
        bits: list[str] = []
        if self.displacement_l:
            bits.append(f"{self.displacement_l:.1f} L")
        if self.cylinders:
            bits.append(f"{self.cylinders} cil.")
        if self.fuel_type:
            bits.append(self.fuel_type)
        return ", ".join(bits) or "—"


class OdometerReading(BaseModel):
    value_km: float | None
    source: Literal["ecu", "estimated", "unavailable"]
    base_km: float | None = None
    distance_since_clear_km: float | None = None
    read_at: datetime = Field(default_factory=utcnow)
    note: str | None = None

    @property
    def value_miles(self) -> float | None:
        return None if self.value_km is None else self.value_km * 0.621371
