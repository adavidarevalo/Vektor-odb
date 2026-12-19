"""Resultados de pruebas de automonitoreo (OBD-II Mode 06)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

# pass: dentro de límites con margen · near: dentro pero cerca del límite (fallo incipiente)
# fail: fuera de límites · incomplete: la ECU aún no corrió la prueba (valor y límites en 0)
TestStatus = Literal["pass", "near", "fail", "incomplete"]


class MonitorTestResult(BaseModel):
    ecu: str = Field(description="ECU que respondió (p. ej. 7E8)")
    mid: int = Field(description="OBDMID: monitor (catalizador, sensor O2, EVAP, fallas de encendido…)")
    mid_name: str
    tid: int = Field(description="Test ID dentro del monitor (0x80+ = definido por el fabricante)")
    tid_name: str
    uasid: int = Field(description="Unidad y escala (SAE J1979, apéndice E)")
    value: float
    min_limit: float
    max_limit: float
    unit: str
    status: TestStatus
    margin_pct: float | None = Field(
        default=None, description="Distancia al límite más cercano en % del rango permitido (0 = en el límite)")
    note: str | None = None
    previous_value: float | None = Field(default=None, description="Valor de la lectura guardada anterior")
    previous_at: datetime | None = None

    @property
    def key(self) -> tuple[str, int, int]:
        return self.ecu, self.mid, self.tid

    @property
    def trend(self) -> float | None:
        """Cambio del valor medido respecto a la lectura guardada anterior (None si no hay anterior)."""
        if self.previous_value is None:
            return None
        return self.value - self.previous_value


class MonitorReport(BaseModel):
    read_at: datetime
    vin: str | None = None
    supported_mids: list[int] = Field(default_factory=list)
    tests: list[MonitorTestResult] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    unsupported_reason: str | None = Field(
        default=None, description="Por qué no hay resultados (protocolo no CAN, la ECU no soporta Mode 06…)")

    def count(self, status: TestStatus) -> int:
        return sum(1 for t in self.tests if t.status == status)

    @property
    def alerts(self) -> list[MonitorTestResult]:
        """Pruebas fuera de límites o cerca del límite, las más críticas primero."""
        order = {"fail": 0, "near": 1}
        flagged = [t for t in self.tests if t.status in order]
        return sorted(flagged, key=lambda t: (order[t.status], t.margin_pct if t.margin_pct is not None else 0.0))


def fmt(value: float) -> str:
    """Decimales según la magnitud: 0.469, 23.0, 450."""
    magnitude = abs(value)
    if magnitude >= 100 or value == int(value):
        return f"{value:,.0f}" if magnitude >= 100 else f"{value:g}"
    if magnitude >= 10:
        return f"{value:.1f}"
    if magnitude >= 1:
        return f"{value:.2f}"
    return f"{value:.3f}"
