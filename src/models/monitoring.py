"""Self-monitoring test results (OBD-II Mode 06)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

# pass: within limits with margin · near: within but close to the limit (incipient fault)
# fail: out of limits · incomplete: the ECU has not run the test yet (value and limits at 0)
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
        """Change of the measured value versus the previous stored reading (None if there is none)."""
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
        """Tests out of limits or near the limit, most critical first."""
        order = {"fail": 0, "near": 1}
        flagged = [t for t in self.tests if t.status in order]
        return sorted(flagged, key=lambda t: (order[t.status], t.margin_pct if t.margin_pct is not None else 0.0))


def fmt(value: float) -> str:
    """Decimals according to the magnitude: 0.469, 23.0, 450."""
    magnitude = abs(value)
    if magnitude >= 100 or value == int(value):
        return f"{value:,.0f}" if magnitude >= 100 else f"{value:g}"
    if magnitude >= 10:
        return f"{value:.1f}"
    if magnitude >= 1:
        return f"{value:.2f}"
    return f"{value:.3f}"
