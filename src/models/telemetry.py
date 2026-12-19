"""Modelos de telemetría y diagnóstico."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from .vehicle import utcnow

DTCKind = Literal["stored", "pending", "permanent"]
SessionMode = Literal["parked", "driving"]
SampleRate = Literal["fast", "slow"]


class PIDReading(BaseModel):
    key: str = Field(description="Identificador del muestreo: '010C', '015C' o 'ATRV'")
    pid: int | None = None
    name: str
    value: float
    unit: str
    raw: str = ""
    ecu: str | None = None
    timestamp: datetime = Field(default_factory=utcnow)


class DTCCode(BaseModel):
    code: str = Field(pattern=r"^[PCBU][0-3][0-9A-F]{3}$")
    kind: DTCKind
    description: str | None = None
    ecu: str | None = None

    @property
    def system(self) -> str:
        return {"P": "Tren motriz", "C": "Chasis", "B": "Carrocería", "U": "Red/comunicación"}[self.code[0]]


class FreezeFrame(BaseModel):
    frame: int = 0
    trigger_dtc: str | None = None
    readings: list[PIDReading] = Field(default_factory=list)


class MonitorStatus(BaseModel):
    name: str
    available: bool
    complete: bool

    @property
    def label(self) -> str:
        if not self.available:
            return "N/A"
        return "Ready" if self.complete else "Incomplete"


class ReadinessStatus(BaseModel):
    mil_on: bool
    dtc_count: int
    ignition: Literal["spark", "compression"]
    monitors: list[MonitorStatus] = Field(default_factory=list)

    @property
    def incomplete(self) -> list[MonitorStatus]:
        return [m for m in self.monitors if m.available and not m.complete]

    @property
    def ready(self) -> list[MonitorStatus]:
        return [m for m in self.monitors if m.available and m.complete]


class SessionRecord(BaseModel):
    id: int
    vin: str | None
    mode: SessionMode
    started_at: datetime
    ended_at: datetime | None = None
    end_reason: str | None = None
    sample_count: int = 0
    protocol: str | None = None
