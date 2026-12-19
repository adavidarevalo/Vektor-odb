"""Consumo de combustible por viaje (km/L) y su tendencia.

Con las muestras grabadas de una sesión se integra la distancia (velocidad 010D) y el combustible:

1. ``015E`` consumo en L/h, si la ECU lo da (el dato más directo);
2. si no, ``0110`` flujo de aire MAF: combustible = aire / (14.7 · λ) / densidad de la gasolina;
3. si no, se estima el aire con ``010B`` presión del múltiple (MAP), rpm, temperatura de admisión y la
   cilindrada (método «speed-density», eficiencia volumétrica 85 %). Es una ESTIMACIÓN (±15 %): sirve
   para comparar viajes del mismo auto, no como dato absoluto.

Las correcciones de combustible (STFT+LTFT) ajustan el resultado cuando existen. Una caída fuerte de
km/L frente a viajes parecidos suele anunciar una falla (termostato, sensor O2, frenos que arrastran,
llantas bajas…).
"""

from __future__ import annotations

import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from ..models.telemetry import PIDReading
from ..storage.database import Database
from .derived_metrics import IAT, LTFT, RPM, STFT, VSS, Series, build_series

FUEL_RATE, MAF, MAP, LAMBDA = "015E", "0110", "010B", "0144"
AFR_STOICH = 14.7
GASOLINE_G_PER_L = 745.0
VOLUMETRIC_EFFICIENCY = 0.85
R_AIR = 287.05
MAX_STEP_S = 5.0
MIN_TRIP_KM = 1.0
TREND_DROP = 0.15            # 15 % peor que viajes parecidos ⇒ aviso
TREND_MIN_TRIPS = 3

Method = Literal["fuel_rate", "maf", "map_estimate"]
DriveKind = Literal["ciudad", "carretera", "mixto"]
METHOD_LABELS: dict[str, str] = {"fuel_rate": "consumo de la ECU (015E)", "maf": "flujo de aire MAF",
                                 "map_estimate": "estimado por presión MAP"}


@dataclass(frozen=True)
class TripEconomy:
    session_id: int | None
    started_at: str | None
    distance_km: float
    fuel_l: float
    duration_min: float
    avg_speed_kmh: float
    idle_share: float           # fracción del tiempo detenido con el motor encendido
    kind: DriveKind
    method: Method

    @property
    def km_per_l(self) -> float | None:
        return round(self.distance_km / self.fuel_l, 1) if self.fuel_l > 0 else None

    @property
    def l_per_100km(self) -> float | None:
        return round(self.fuel_l * 100 / self.distance_km, 1) if self.distance_km > 0 else None


@dataclass(frozen=True)
class EconomyTrend:
    latest: TripEconomy
    baseline_km_per_l: float
    change: float               # -0.2 = 20 % peor
    alert: bool
    text: str


def _value(series: dict[str, Series], key: str, t: float) -> float | None:
    s = series.get(key)
    return s.value_at(t) if s is not None else None


def _fuel_lph(series: dict[str, Series], t: float, method: Method, displacement_l: float | None) -> float | None:
    if method == "fuel_rate":
        return _value(series, FUEL_RATE, t)
    if method == "maf":
        air_gps = _value(series, MAF, t)
    else:
        map_kpa, rpm, iat = _value(series, MAP, t), _value(series, RPM, t), _value(series, IAT, t)
        if map_kpa is None or rpm is None or displacement_l is None:
            return None
        temp_k = (iat if iat is not None else 30.0) + 273.15
        # aire (g/s) = P · V_cilindrada · (rpm/60/2) · VE / (R · T)
        air_gps = (map_kpa * 1000 * displacement_l / 1000 * rpm / 120 * VOLUMETRIC_EFFICIENCY) / (R_AIR * temp_k) * 1000
    if air_gps is None:
        return None
    lam = _value(series, LAMBDA, t) or 1.0
    trims = [v for v in (_value(series, STFT[1], t), _value(series, LTFT[1], t)) if v is not None]
    correction = 1 + sum(trims) / 100 if trims else 1.0
    return air_gps / (AFR_STOICH * lam) * correction / GASOLINE_G_PER_L * 3600


def pick_method(keys: set[str], displacement_l: float | None) -> Method | None:
    if FUEL_RATE in keys:
        return "fuel_rate"
    if MAF in keys:
        return "maf"
    if MAP in keys and RPM in keys and displacement_l:
        return "map_estimate"
    return None


def trip_economy(samples: Sequence[PIDReading], displacement_l: float | None, session_id: int | None = None,
                 started_at: str | None = None) -> TripEconomy | None:
    """km/L de una sesión, o None si no hay velocidad, combustible o recorrido suficiente."""
    series, duration = build_series([s for s in samples if not s.key.startswith("X:")])
    speed = series.get(VSS)
    method = pick_method(set(series), displacement_l)
    if speed is None or method is None or len(speed.t) < 2:
        return None
    distance = fuel = idle = running = 0.0
    for i in range(1, len(speed.t)):
        t0, t1 = speed.t[i - 1], speed.t[i]
        dt = t1 - t0
        if dt <= 0 or dt > MAX_STEP_S:
            continue
        v = (speed.v[i - 1] + speed.v[i]) / 2
        distance += v * dt / 3600
        rpm = _value(series, RPM, t1)
        if rpm is not None and rpm < 400:
            continue
        lph = _fuel_lph(series, t1, method, displacement_l)
        if lph is not None:
            fuel += lph * dt / 3600
        running += dt
        if v < 1:
            idle += dt
    if distance < MIN_TRIP_KM or fuel <= 0:
        return None
    avg = distance / (duration / 3600) if duration > 0 else 0.0
    idle_share = idle / running if running else 0.0
    kind: DriveKind = "carretera" if avg >= 60 and idle_share < 0.1 else (
        "ciudad" if avg < 35 or idle_share > 0.25 else "mixto")
    return TripEconomy(session_id, started_at, round(distance, 2), round(fuel, 3), round(duration / 60, 1),
                       round(avg, 1), round(idle_share, 2), kind, method)


def vehicle_trips(db: Database, vin: str, displacement_l: float | None, limit: int = 60) -> list[TripEconomy]:
    """Viajes grabados del auto con consumo calculable, del más viejo al más reciente."""
    sessions = [s for s in db.list_sessions(limit=limit) if s.vin == vin and s.ended_at is not None]
    trips = []
    for s in sorted(sessions, key=lambda r: r.started_at):
        trip = trip_economy(db.get_session_samples(s.id), displacement_l, s.id, s.started_at.isoformat())
        if trip is not None:
            trips.append(trip)
    return trips


def trend(trips: Sequence[TripEconomy]) -> EconomyTrend | None:
    """Compara el último viaje con la mediana de los anteriores del mismo tipo (o de todos si faltan)."""
    if len(trips) < 2 or trips[-1].km_per_l is None:
        return None
    latest = trips[-1]
    same = [t.km_per_l for t in trips[:-1] if t.kind == latest.kind and t.km_per_l]
    pool = same if len(same) >= TREND_MIN_TRIPS else [t.km_per_l for t in trips[:-1] if t.km_per_l]
    if len(pool) < TREND_MIN_TRIPS:
        return None
    baseline = statistics.median(pool)
    change = (latest.km_per_l or 0) / baseline - 1
    alert = change <= -TREND_DROP
    label = f"viajes de {latest.kind}" if pool is same else "tus viajes"
    if alert:
        text = (f"El último viaje rindió {latest.km_per_l} km/L, {abs(change):.0%} peor que la mediana de {label} "
                f"({baseline:.1f} km/L). Si se repite, revisa presión de llantas, termostato (temperatura del motor), "
                "sensores de oxígeno y que los frenos no se queden pegados.")
    else:
        text = f"Último viaje: {latest.km_per_l} km/L ({change:+.0%} frente a la mediana de {label}, {baseline:.1f} km/L)"
    return EconomyTrend(latest, round(baseline, 1), round(change, 3), alert, text)


__all__ = ["METHOD_LABELS", "EconomyTrend", "TripEconomy", "pick_method", "trend", "trip_economy",
           "vehicle_trips"]
