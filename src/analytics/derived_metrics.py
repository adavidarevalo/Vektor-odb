"""Motor de métricas derivadas.

Convierte muestras crudas (`PIDReading`) — de una sesión grabada o de una ventana en vivo —
en evidencia automotriz estructurada (`DerivedMetrics`). Sólo calcula lo que las muestras
permiten: si el auto no soporta un PID, la métrica correspondiente queda en None y no se inventa.

Convenciones:
  * Ralentí: RPM < 1000 y VSS == 0 (si no hay VSS, sólo RPM).
  * Bajo carga: carga calculada > 40 % o RPM > 2000.
  * Motor encendido: RPM >= 400.
"""

from __future__ import annotations

import bisect
import statistics
from collections.abc import Sequence
from dataclasses import dataclass, field

from ..models.diagnostics import (
    BankFuelTrim,
    ChargingStatus,
    DerivedMetrics,
    ElectricalMetrics,
    FuelLoopMetrics,
    FuelMetrics,
    PIDStats,
    ThermalMetrics,
    TrimPattern,
)
from ..models.telemetry import PIDReading, SessionMode

RPM, VSS, LOAD, ECT, IAT, OIL = "010C", "010D", "0104", "0105", "010F", "015C"
FUEL_STATUS = "0103"
STFT = {1: "0106", 2: "0108"}
LTFT = {1: "0107", 2: "0109"}
VOLTAGE_KEYS = ("ATRV", "0142")

IDLE_RPM_MAX = 1000.0
LOAD_PCT_MIN = 40.0
LOAD_RPM_MIN = 2000.0
ENGINE_RUNNING_RPM = 400.0
OPERATING_ECT_C = 80.0
CHARGING_MIN_V = 13.2
CHARGING_MAX_V = 15.0
CRANKING_DIP_V = 10.5
TRIM_LIMIT_PCT = 10.0
MIN_CONDITION_SAMPLES = 5
# Una muestra de RPM/VSS/carga se considera vigente durante este tiempo para clasificar otra muestra.
MAX_CONTEXT_AGE_S = 3.0


@dataclass
class Series:
    """Serie temporal de una clave (tiempos en segundos relativos al inicio de la ventana)."""

    key: str
    name: str
    unit: str
    t: list[float] = field(default_factory=list)
    v: list[float] = field(default_factory=list)

    def value_at(self, when: float, max_age: float = MAX_CONTEXT_AGE_S) -> float | None:
        idx = bisect.bisect_right(self.t, when) - 1
        if idx < 0 or when - self.t[idx] > max_age:
            return None
        return self.v[idx]


def _r(value: float | None, digits: int = 2) -> float | None:
    return None if value is None else round(value, digits)


def _mean(values: Sequence[float]) -> float | None:
    return statistics.fmean(values) if values else None


def _p95(values: Sequence[float]) -> float:
    if len(values) < 2:
        return values[0]
    return statistics.quantiles(values, n=20, method="inclusive")[18]


def build_series(samples: Sequence[PIDReading], window_s: float | None = None) -> tuple[dict[str, Series], float]:
    """Agrupa por clave, ordena por tiempo y recorta a los últimos `window_s` segundos."""
    if not samples:
        return {}, 0.0
    ordered = sorted(samples, key=lambda s: s.timestamp)
    end = ordered[-1].timestamp
    if window_s is not None and window_s > 0:
        ordered = [s for s in ordered if (end - s.timestamp).total_seconds() <= window_s]
    start = ordered[0].timestamp
    series: dict[str, Series] = {}
    for s in ordered:
        item = series.setdefault(s.key, Series(s.key, s.name, s.unit))
        item.t.append((s.timestamp - start).total_seconds())
        item.v.append(s.value)
    return series, (end - start).total_seconds()


# ---------------------------------------------------------------------------- condiciones de operación
def _is_idle(series: dict[str, Series], t: float) -> bool | None:
    rpm = series[RPM].value_at(t) if RPM in series else None
    if rpm is None:
        return None
    if rpm >= IDLE_RPM_MAX:
        return False
    if VSS in series:
        speed = series[VSS].value_at(t)
        if speed is None:
            return None
        return speed == 0.0
    return True


def _is_loaded(series: dict[str, Series], t: float) -> bool | None:
    rpm = series[RPM].value_at(t) if RPM in series else None
    load = series[LOAD].value_at(t) if LOAD in series else None
    if rpm is None and load is None:
        return None
    return (load is not None and load > LOAD_PCT_MIN) or (rpm is not None and rpm > LOAD_RPM_MIN)


def _engine_running(series: dict[str, Series], t: float) -> bool | None:
    rpm = series[RPM].value_at(t, max_age=10.0) if RPM in series else None
    return None if rpm is None else rpm >= ENGINE_RUNNING_RPM


# ---------------------------------------------------------------------------- combustible
def _bank_trim(series: dict[str, Series], bank: int) -> BankFuelTrim | None:
    stft = series.get(STFT[bank])
    ltft = series.get(LTFT[bank])
    if stft is None and ltft is None:
        return None
    result = BankFuelTrim(bank=bank)
    result.stft_avg = _r(_mean(stft.v)) if stft else None
    result.ltft_avg = _r(_mean(ltft.v)) if ltft else None

    # El total se evalúa en los instantes de STFT (más frecuente) sumando el LTFT vigente.
    base = stft or ltft
    assert base is not None
    totals: list[float] = []
    idle: list[float] = []
    loaded: list[float] = []
    for t, value in zip(base.t, base.v):
        if stft is not None and ltft is not None:
            other = ltft.value_at(t, max_age=30.0)
            if other is None:
                continue
            total = value + other
        else:
            total = value
        totals.append(total)
        if _is_idle(series, t):
            idle.append(total)
        elif _is_loaded(series, t):
            loaded.append(total)
    result.total_avg = _r(_mean(totals))
    result.total_idle = _r(_mean(idle))
    result.total_load = _r(_mean(loaded))
    result.idle_samples = len(idle)
    result.load_samples = len(loaded)
    return result


def _classify_trims(banks: list[BankFuelTrim]) -> tuple[TrimPattern, str | None]:
    usable = [b for b in banks if b.idle_samples >= MIN_CONDITION_SAMPLES and b.load_samples >= MIN_CONDITION_SAMPLES]
    if not usable:
        avg = [b.total_avg for b in banks if b.total_avg is not None]
        if avg and all(abs(a) <= TRIM_LIMIT_PCT for a in avg):
            return "within_spec", "Sin suficientes muestras en ralentí y carga para comparar condiciones"
        return "insufficient_data", "Faltan muestras en ralentí y/o bajo carga para comparar condiciones"
    # Se clasifica con el banco más desviado.
    worst = max(usable, key=lambda b: max(abs(b.total_idle or 0.0), abs(b.total_load or 0.0)))
    idle, load = worst.total_idle or 0.0, worst.total_load or 0.0
    label = f"Banco {worst.bank}: total {idle:+.1f} % en ralentí vs {load:+.1f} % bajo carga"
    if abs(idle) <= TRIM_LIMIT_PCT and abs(load) <= TRIM_LIMIT_PCT:
        return "within_spec", label
    if idle > TRIM_LIMIT_PCT and idle - load >= 5.0:
        return "vacuum_leak_suspected", label
    if load > TRIM_LIMIT_PCT and load - idle >= 3.0:
        return "fuel_delivery_suspected", label
    if idle > TRIM_LIMIT_PCT or load > TRIM_LIMIT_PCT:
        return "lean_overall", label
    return "rich_overall", label


def compute_fuel(series: dict[str, Series]) -> FuelMetrics:
    banks = [b for b in (_bank_trim(series, 1), _bank_trim(series, 2)) if b is not None]
    metrics = FuelMetrics(banks=banks)
    if len(banks) == 2 and banks[0].total_avg is not None and banks[1].total_avg is not None:
        metrics.bank_delta = _r(abs(banks[0].total_avg - banks[1].total_avg))
    if banks:
        metrics.pattern, metrics.note = _classify_trims(banks)
    return metrics


# ---------------------------------------------------------------------------- eléctrico
def compute_electrical(series: dict[str, Series]) -> ElectricalMetrics:
    metrics = ElectricalMetrics()
    rest: list[float] = []
    running: list[float] = []
    all_values: list[tuple[float, float]] = []
    for key in VOLTAGE_KEYS:
        s = series.get(key)
        if s is None:
            continue
        metrics.source.append(key)
        for t, v in zip(s.t, s.v):
            all_values.append((t, v))
            state = _engine_running(series, t)
            if state is True:
                running.append(v)
            elif state is False:
                rest.append(v)
    if not all_values:
        return metrics
    t_min, v_min = min(all_values, key=lambda tv: tv[1])
    metrics.min_voltage = _r(v_min)
    metrics.min_voltage_at_s = _r(t_min, 1)
    metrics.cranking_dip_detected = v_min < CRANKING_DIP_V
    metrics.rest_voltage = _r(_mean(rest))
    metrics.running_voltage = _r(_mean(running))

    status: ChargingStatus
    if metrics.running_voltage is not None:
        if metrics.running_voltage < CHARGING_MIN_V:
            status = "undercharging"
        elif metrics.running_voltage > CHARGING_MAX_V:
            status = "overcharging"
        else:
            status = "ok"
    elif rest:
        status = "engine_off"
    else:
        status = "unknown"
    metrics.charging_status = status
    return metrics


# ---------------------------------------------------------------------------- térmico y lazo
def compute_thermal(series: dict[str, Series]) -> ThermalMetrics:
    metrics = ThermalMetrics()
    ect = series.get(ECT)
    if ect is not None and ect.v:
        metrics.ect_start = _r(ect.v[0], 1)
        metrics.ect_max = _r(max(ect.v), 1)
        tail = ect.v[int(len(ect.v) * 0.75):] or ect.v
        metrics.ect_sustained = _r(statistics.median(tail), 1)
        metrics.operating_temp_reached = metrics.ect_max is not None and metrics.ect_max >= OPERATING_ECT_C
        if ect.v[0] < OPERATING_ECT_C - 10:
            reached = next((t for t, v in zip(ect.t, ect.v) if v >= OPERATING_ECT_C), None)
            metrics.time_to_operating_s = _r(reached, 1)
    if OIL in series:
        metrics.oil_temp_max = _r(max(series[OIL].v), 1)
    if IAT in series:
        metrics.iat_avg = _r(_mean(series[IAT].v), 1)
    return metrics


def compute_fuel_loop(series: dict[str, Series]) -> FuelLoopMetrics:
    status = series.get(FUEL_STATUS)
    if status is not None and status.v:
        codes = [int(v) for v in status.v]
        closed = sum(1 for c in codes if c & 0x02 or c & 0x10)
        total = len(codes)
        first_closed = next((t for t, c in zip(status.t, codes) if c & 0x02), None)
        return FuelLoopMetrics(
            source="pid_0103",
            closed_loop_pct=_r(100.0 * closed / total, 1),
            open_loop_pct=_r(100.0 * (total - closed) / total, 1),
            time_to_closed_loop_s=_r(first_closed, 1) if codes[0] & 0x01 else None,
            fault_flag_seen=any(c & 0x08 or c & 0x10 for c in codes),
        )
    # Inferencia: en lazo cerrado el STFT oscila; en abierto queda fijo (normalmente en 0).
    stft = series.get(STFT[1])
    if stft is not None and len(stft.v) >= 10:
        chunk = 5
        windows = [stft.v[i : i + chunk] for i in range(0, len(stft.v) - chunk + 1, chunk)]
        active = sum(1 for w in windows if statistics.pstdev(w) > 0.4)
        pct = 100.0 * active / len(windows)
        return FuelLoopMetrics(source="inferred", closed_loop_pct=_r(pct, 1), open_loop_pct=_r(100.0 - pct, 1))
    return FuelLoopMetrics()


# ---------------------------------------------------------------------------- estadísticas y hallazgos
def compute_pid_stats(series: dict[str, Series]) -> list[PIDStats]:
    out: list[PIDStats] = []
    for key in sorted(series):
        if key == FUEL_STATUS:
            continue  # es un código de estado, no una magnitud
        s = series[key]
        out.append(PIDStats(
            key=key, name=s.name, unit=s.unit, n=len(s.v), min=round(min(s.v), 3), max=round(max(s.v), 3),
            avg=round(statistics.fmean(s.v), 3), p95=round(_p95(s.v), 3),
        ))
    return out


def _findings(m: DerivedMetrics) -> list[str]:
    notes: list[str] = []
    for b in m.fuel.banks:
        if b.total_avg is not None and abs(b.total_avg) > TRIM_LIMIT_PCT:
            sense = "pobre (ECU agrega combustible)" if b.total_avg > 0 else "rica (ECU quita combustible)"
            notes.append(f"Total fuel trim banco {b.bank} {b.total_avg:+.1f} %: mezcla {sense}")
        if b.ltft_avg is not None and abs(b.ltft_avg) > TRIM_LIMIT_PCT:
            notes.append(f"LTFT banco {b.bank} {b.ltft_avg:+.1f} % fuera de ±10 %: corrección aprendida sostenida")
    if m.fuel.bank_delta is not None and m.fuel.bank_delta > 5.0:
        notes.append(f"Diferencia entre bancos {m.fuel.bank_delta:.1f} %: problema localizado en un banco")
    elif m.fuel.bank_delta is not None and len(m.fuel.banks) == 2 and m.fuel.pattern != "within_spec":
        notes.append(f"Ambos bancos desviados de forma similar (Δ {m.fuel.bank_delta:.1f} %): causa común a la admisión")
    pattern_text = {
        "vacuum_leak_suspected": "Patrón de fuga de vacío: el trim es mucho mayor en ralentí que bajo carga",
        "fuel_delivery_suspected": "Patrón de suministro de combustible: el trim empeora bajo carga",
        "lean_overall": "Mezcla pobre en todo el rango de operación",
        "rich_overall": "Mezcla rica en todo el rango de operación",
    }
    if m.fuel.pattern in pattern_text:
        notes.append(pattern_text[m.fuel.pattern])
    e = m.electrical
    if e.charging_status == "undercharging":
        notes.append(f"Voltaje de carga {e.running_voltage} V < {CHARGING_MIN_V} V con motor encendido: subcarga")
    elif e.charging_status == "overcharging":
        notes.append(f"Voltaje de carga {e.running_voltage} V > {CHARGING_MAX_V} V: sobrecarga del regulador")
    if e.cranking_dip_detected:
        notes.append(f"Caída de tensión a {e.min_voltage} V (< {CRANKING_DIP_V} V): batería o cableado débil al arranque")
    if e.rest_voltage is not None and e.rest_voltage < 12.2:
        notes.append(f"Voltaje en reposo {e.rest_voltage} V: batería descargada (< 12.2 V)")
    t = m.thermal
    if t.ect_max is not None and t.ect_max >= 108:
        notes.append(f"ECT máxima {t.ect_max} °C: posible sobrecalentamiento")
    if t.ect_sustained is not None and t.ect_sustained < 75 and m.window_s > 600:
        notes.append(f"ECT sostenida {t.ect_sustained} °C tras {m.window_s / 60:.0f} min: posible termostato abierto")
    if m.fuel_loop.fault_flag_seen:
        notes.append("0103 reportó lazo de combustible por falla")
    return notes


def compute_derived_metrics(
    samples: Sequence[PIDReading], mode: SessionMode, window_s: float | None = None
) -> DerivedMetrics:
    # Las lecturas de DIDs extendidos ("X:<key>") se resumen aparte en el snapshot.
    samples = [s for s in samples if not s.key.startswith("X:")]
    series, duration = build_series(samples, window_s)
    metrics = DerivedMetrics(
        window_s=round(duration, 1),
        sample_count=sum(len(s.v) for s in series.values()),
        mode=mode,
        fuel=compute_fuel(series),
        electrical=compute_electrical(series),
        thermal=compute_thermal(series),
        fuel_loop=compute_fuel_loop(series),
        pid_stats=compute_pid_stats(series),
    )
    metrics.findings = _findings(metrics)
    return metrics
