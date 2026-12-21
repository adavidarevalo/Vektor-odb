"""Guided battery and charging system test, using the voltage measured by the adapter (ATRV, pin 16).

Steps (each one started by the user):

1. **Rest**: engine off (ideally over 1 h without using the car) → state of charge.
2. **Cranking**: the app measures very fast while the user starts the engine → minimum drop.
3. **Idle**: engine running without accelerating → the alternator must charge.
4. **2000 rpm**: smooth, sustained throttle → charging at higher speed (better with lights and A/C on).

The adapter's ATRV reads the voltage at the OBD connector; because of the drop in the wires it may show a few
tenths less than a multimeter at the terminals. Modern Hyundai/Kia have a smart alternator
(AMS) that sometimes charges at only 12.8–13.2 V on purpose: the app takes it into account in the verdict.
"""

from __future__ import annotations

import statistics
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from ..obd.decoders import DecodeError, decode_mode01_payload
from ..obd.protocol import ELM327, AdapterError, NoDataError
from ..obd.transport import TransportTimeoutError

Step = Literal["rest", "crank", "idle", "rev"]
Grade = Literal["bien", "atención", "mal", "sin_dato"]

STEP_SECONDS: dict[Step, float] = {"rest": 5.0, "crank": 12.0, "idle": 8.0, "rev": 8.0}
STEP_LABELS: dict[Step, str] = {
    "rest": "Reposo (motor apagado)",
    "crank": "Arranque",
    "idle": "Ralentí",
    "rev": "2000 rpm",
}
STEP_HELP: dict[Step, str] = {
    "rest": "Motor APAGADO y contacto en ON, sin luces ni A/C. Ideal: el auto lleva más de 1 hora sin usarse.",
    "crank": "Pulsa «Medir» y ENCIENDE el motor en los siguientes 10 segundos.",
    "idle": "Motor encendido en ralentí, sin acelerar. Enciende luces y A/C para exigir al alternador.",
    "rev": "Mantén el motor a unas 2000 rpm de forma constante durante la medición (estacionado).",
}
HYUNDAI_KIA = {"HYUNDAI", "KIA", "GENESIS"}


@dataclass
class StepResult:
    step: Step
    voltages: list[float] = field(default_factory=list)
    rpm: list[float] = field(default_factory=list)

    @property
    def value(self) -> float | None:
        if not self.voltages:
            return None
        if self.step == "crank":
            return min(self.voltages)
        return round(statistics.median(self.voltages), 2)

    @property
    def avg_rpm(self) -> float | None:
        return round(statistics.fmean(self.rpm)) if self.rpm else None


@dataclass(frozen=True)
class GradeItem:
    step: Step
    value: float | None
    grade: Grade
    text: str


@dataclass(frozen=True)
class BatteryVerdict:
    overall: Grade
    summary: str
    items: list[GradeItem]

    def to_dict(self) -> dict[str, Any]:
        return {"overall": self.overall, "summary": self.summary, "items": [asdict(i) for i in self.items]}


def grade_rest(v: float | None) -> GradeItem:
    if v is None:
        return GradeItem("rest", v, "sin_dato", "No medido")
    if v >= 12.6:
        return GradeItem("rest", v, "bien", f"{v:.2f} V: batería con carga completa")
    if v >= 12.4:
        return GradeItem("rest", v, "bien", f"{v:.2f} V: carga aceptable (≈75 %)")
    if v >= 12.2:
        return GradeItem("rest", v, "atención", f"{v:.2f} V: carga media (≈50 %). Maneja un rato o cárgala")
    return GradeItem("rest", v, "mal", f"{v:.2f} V: batería descargada. Cárgala y repite; si sigue baja, cámbiala")


def grade_crank(v: float | None) -> GradeItem:
    if v is None:
        return GradeItem("crank", v, "sin_dato", "No medido")
    if v >= 10.0:
        return GradeItem("crank", v, "bien", f"Mínimo {v:.2f} V al arrancar: buen arranque")
    if v >= 9.6:
        return GradeItem("crank", v, "atención", f"Mínimo {v:.2f} V: arranque justo; la batería empieza a cansarse")
    return GradeItem("crank", v, "mal", f"Mínimo {v:.2f} V: caída fuerte. Batería débil o bornes sulfatados/flojos")


def grade_charging(step: Step, v: float | None, smart_alternator: bool) -> GradeItem:
    if v is None:
        return GradeItem(step, v, "sin_dato", "No medido")
    where = "en ralentí" if step == "idle" else "a 2000 rpm"
    if v > 15.0:
        return GradeItem(step, v, "mal", f"{v:.2f} V {where}: SOBRECARGA. Revisa el regulador del alternador")
    if v >= 13.4:
        return GradeItem(step, v, "bien", f"{v:.2f} V {where}: el alternador carga bien")
    if v >= 12.8 and smart_alternator:
        return GradeItem(step, v, "atención",
                         f"{v:.2f} V {where}: bajo, pero puede ser normal con el alternador inteligente (AMS) de "
                         "Hyundai/Kia. Repite con luces y A/C encendidos: debería subir a 13.5 V o más")
    if v >= 13.0:
        return GradeItem(step, v, "atención", f"{v:.2f} V {where}: carga baja. Revisa banda y alternador")
    return GradeItem(step, v, "mal", f"{v:.2f} V {where}: NO está cargando. Revisa alternador, banda y fusibles")


ENGINE_ON_RPM = 400
REV_MIN_RPM = 1500


def condition_problem(result: StepResult) -> str | None:
    """The step was measured under the wrong conditions (e.g. "rest" with the engine running)."""
    rpm = result.avg_rpm
    if rpm is None:
        return None
    if result.step == "rest" and rpm >= ENGINE_ON_RPM:
        return f"Se midió con el motor ENCENDIDO ({rpm} rpm): apágalo y repite este paso"
    if result.step in ("idle", "rev") and rpm < ENGINE_ON_RPM:
        return "El motor estaba apagado: enciéndelo y repite este paso"
    if result.step == "rev" and rpm < REV_MIN_RPM:
        return f"Sólo {rpm} rpm: mantén el motor cerca de 2000 rpm y repite"
    return None


def evaluate(results: dict[Step, StepResult], make: str | None = None) -> BatteryVerdict:
    smart = (make or "").upper() in HYUNDAI_KIA

    def value(step: Step) -> float | None:
        r = results.get(step)
        return r.value if r is not None and condition_problem(r) is None else None

    items = [grade_rest(value("rest")), grade_crank(value("crank")), grade_charging("idle", value("idle"), smart),
             grade_charging("rev", value("rev"), smart)]
    items = [GradeItem(i.step, None, "sin_dato", problem)
             if (r := results.get(i.step)) is not None and (problem := condition_problem(r)) else i for i in items]
    measured = [i for i in items if i.grade != "sin_dato"]
    if not measured:
        return BatteryVerdict("sin_dato", "No se midió ningún paso", items)
    overall: Grade = "mal" if any(i.grade == "mal" for i in measured) else (
        "atención" if any(i.grade == "atención" for i in measured) else "bien")
    battery = [i for i in measured if i.step in ("rest", "crank")]
    charging = [i for i in measured if i.step in ("idle", "rev")]
    parts = []
    if battery:
        worst = "mal" if any(i.grade == "mal" for i in battery) else (
            "atención" if any(i.grade == "atención" for i in battery) else "bien")
        parts.append({"bien": "Batería en buen estado", "atención": "Batería a vigilar",
                      "mal": "Batería débil o descargada"}[worst])
    if charging:
        worst = "mal" if any(i.grade == "mal" for i in charging) else (
            "atención" if any(i.grade == "atención" for i in charging) else "bien")
        parts.append({"bien": "el alternador carga bien", "atención": "carga a revisar",
                      "mal": "falla en el sistema de carga"}[worst])
    if len(measured) < 4:
        parts.append(f"({len(measured)} de 4 pasos medidos)")
    return BatteryVerdict(overall, "; ".join(parts), items)


class BatteryTester:
    """Measures each step with the adapter. Reserves the port while measuring (normal sampling waits)."""

    def __init__(self, elm: ELM327) -> None:
        self.elm = elm

    def _rpm(self) -> float | None:
        try:
            msg = self.elm.query(0x01, 0x0C).primary(0x01, 0x0C)
            return decode_mode01_payload(msg.payload, msg.ecu).value
        except (NoDataError, AdapterError, DecodeError, TransportTimeoutError):
            return None

    def measure(self, step: Step, seconds: float | None = None,
                progress: Callable[[float], None] | None = None) -> StepResult:
        duration = seconds if seconds is not None else STEP_SECONDS[step]
        result = StepResult(step)
        start = time.monotonic()
        with self.elm.transport.exclusive():
            while (elapsed := time.monotonic() - start) < duration:
                try:
                    volts = self.elm.read_voltage()
                except (AdapterError, TransportTimeoutError):
                    volts = None
                if volts is not None and 6.0 <= volts <= 18.0:
                    result.voltages.append(volts)
                # While cranking, sampling speed is what counts: voltage only.
                if step != "crank":
                    rpm = self._rpm()
                    if rpm is not None:
                        result.rpm.append(rpm)
                    time.sleep(0.2)
                if progress is not None:
                    progress(min(1.0, elapsed / duration))
        return result
