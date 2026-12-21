"""Lo que la app aprende de CADA auto (por VIN) sobre sus DIDs, encima de los perfiles y sin modificarlos.

1. **Soporte**: qué petición (header + servicio + DID) responde cada módulo. Un «no existe» definitivo
   (NRC 0x11, 0x12 o 0x31) se guarda y en la próxima conexión ya no se pide; un NO DATA no se guarda (el
   módulo puede estar dormido). De ahí sale el inventario por módulo.
2. **Calibración**: el técnico mide la magnitud con un instrumento (manómetro, termómetro IR…) y la app
   guarda el par (lo que leyó, lo que marcó el instrumento). Con eso calcula una corrección local
   `real = ganancia · leído + desplazamiento` para ESE VIN y marca la señal como «verificada en este auto».

Una señal sigue siendo «comunitaria, sin verificar» mientras nadie la haya comparado con una medición real.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from ..models.extended import VehicleProfileSpec, signal_id
from ..storage.database import Database

__all__ = ["DIDKnowledge", "fit_correction", "inventory", "sanity_warning", "signal_id"]

CalibrationMode = Literal["auto", "offset", "factor"]
UNSUPPORTED_NRC = frozenset({0x11, 0x12, 0x31})   # el servicio o el DID no existen en ese módulo
_OFFSET_UNITS = {"°C", "°F", "°"}                  # temperaturas y ángulos: el error típico es un desplazamiento
MODE_LABELS: dict[str, str] = {"auto": "automático", "offset": "desplazamiento (±)", "factor": "factor (×)"}


def default_mode(unit: str) -> CalibrationMode:
    return "offset" if unit in _OFFSET_UNITS else "factor"


@dataclass(frozen=True)
class CalibrationPoint:
    app_value: float
    reference_value: float
    mode: CalibrationMode
    instrument: str | None
    note: str | None
    created_at: datetime


@dataclass(frozen=True)
class Correction:
    gain: float
    offset: float
    method: str            # 'desplazamiento', 'factor' o 'recta (N puntos)'

    def apply(self, value: float) -> float:
        return self.gain * value + self.offset

    @property
    def is_identity(self) -> bool:
        return abs(self.gain - 1) < 1e-9 and abs(self.offset) < 1e-9

    def describe(self, unit: str = "") -> str:
        if self.is_identity:
            return "sin corrección (coincidía con la medición)"
        parts = []
        if abs(self.gain - 1) >= 1e-9:
            parts.append(f"× {self.gain:.4g}")
        if abs(self.offset) >= 1e-9:
            parts.append(f"{'+' if self.offset >= 0 else '−'} {abs(self.offset):.4g}{(' ' + unit) if unit else ''}")
        return f"{' '.join(parts)} ({self.method})"


def fit_correction(points: list[CalibrationPoint], mode: CalibrationMode = "auto",
                   unit: str = "") -> Correction:
    """Corrección a partir de pares (leído, real).

    * 1 punto: desplazamiento (real − leído) o factor (real / leído); en «auto» según la unidad.
    * 2 o más puntos con lecturas distintas en «auto»: recta por mínimos cuadrados (ganancia y desplazamiento).
    * 2 o más puntos en «offset»/«factor»: el promedio de cada punto."""
    if not points:
        return Correction(1.0, 0.0, "sin puntos")
    xs = [p.app_value for p in points]
    ys = [p.reference_value for p in points]
    distinct = max(xs) - min(xs) > 1e-9
    if mode == "auto" and len(points) >= 2 and distinct:
        n = len(points)
        mx, my = sum(xs) / n, sum(ys) / n
        sxx = sum((x - mx) ** 2 for x in xs)
        gain = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / sxx
        return Correction(gain, my - gain * mx, f"recta con {n} puntos")
    chosen = default_mode(unit) if mode == "auto" else mode
    if chosen == "factor":
        ratios = [y / x for x, y in zip(xs, ys, strict=True) if abs(x) > 1e-9]
        if ratios:
            return Correction(sum(ratios) / len(ratios), 0.0, "factor")
        chosen = "offset"       # leído = 0: un factor no tiene sentido
    return Correction(1.0, sum(y - x for x, y in zip(xs, ys, strict=True)) / len(points), "desplazamiento")


def sanity_warning(app_value: float, reference_value: float, unit: str) -> str | None:
    """Avisos antes de guardar: una diferencia enorme suele ser otra unidad (psi↔kPa↔bar) o el DID equivocado."""
    if abs(app_value) > 1e-9:
        ratio = reference_value / app_value
        for factor, units in ((6.895, "psi ↔ kPa"), (14.5, "bar ↔ psi"), (100.0, "bar ↔ kPa"),
                              (1.609, "mph ↔ km/h")):
            for value in (factor, 1 / factor):
                if abs(ratio - value) / value < 0.04:
                    return (f"La medición es ~{value:.3g} veces la lectura: parece otra unidad ({units}). "
                            "Revisa la unidad del instrumento antes de guardar.")
        if ratio < 0.5 or ratio > 2.0:
            return ("La medición difiere más del doble de la lectura: puede ser otro sensor (otra llanta, otro "
                    "cilindro) o un DID que no es lo que dice el perfil. Mejor no calibrarlo así.")
    elif abs(reference_value) > 1e-9 and unit not in _OFFSET_UNITS:
        return "La app lee 0: con un solo punto sólo se puede aplicar un desplazamiento."
    return None


@dataclass
class SignalCalibration:
    signal_id: str
    name: str
    unit: str
    points: list[CalibrationPoint] = field(default_factory=list)

    @property
    def mode(self) -> CalibrationMode:
        return self.points[-1].mode if self.points else "auto"

    @property
    def correction(self) -> Correction:
        return fit_correction(self.points, self.mode, self.unit)

    def summary(self) -> str:
        """«verificada el 2026-12-20 con manómetro: leía 30 psi, real 32 psi → × 1.067 (factor)»."""
        last = self.points[-1]
        tool = f" con {last.instrument}" if last.instrument else ""
        unit = f" {self.unit}" if self.unit else ""
        more = f" ({len(self.points)} mediciones)" if len(self.points) > 1 else ""
        return (f"verificada el {last.created_at.astimezone():%Y-%m-%d}{tool}: leía {last.app_value:g}{unit}, "
                f"real {last.reference_value:g}{unit}{more} → {self.correction.describe(self.unit)}")


@dataclass
class SupportEntry:
    tx_header: str
    request: str
    supported: bool
    nrc: int | None
    detail: str | None
    profile: str | None
    first_seen: str
    last_seen: str


class DIDKnowledge:
    """Soporte y calibraciones de UN VIN. Seguro entre hilos: lo usan el muestreo y la GUI a la vez."""

    def __init__(self, db: Database, vin: str) -> None:
        self.db = db
        self.vin = vin
        self._lock = threading.Lock()
        self._support: dict[tuple[str, str], bool] = {}
        self._unsupported_detail: dict[tuple[str, str], str] = {}
        self._calibrations: dict[str, SignalCalibration] = {}
        self.reload()

    # ------------------------------------------------------------------ carga
    def reload(self) -> None:
        support: dict[tuple[str, str], bool] = {}
        details: dict[tuple[str, str], str] = {}
        for row in self.db.did_support(self.vin):
            key = (row["tx_header"], row["request"])
            support[key] = bool(row["supported"])
            if not row["supported"]:
                details[key] = f"{row['detail'] or 'no existe'} (aprendido el {row['last_seen'][:10]})"
        calibrations: dict[str, SignalCalibration] = {}
        for row in self.db.did_calibrations(self.vin):
            cal = calibrations.setdefault(row["signal_id"], SignalCalibration(row["signal_id"], row["name"],
                                                                              row["unit"]))
            cal.points.append(CalibrationPoint(row["app_value"], row["reference_value"], row["mode"],
                                               row["instrument"], row["note"],
                                               datetime.fromisoformat(row["created_at"])))
        with self._lock:
            self._support, self._unsupported_detail, self._calibrations = support, details, calibrations

    # ------------------------------------------------------------------ soporte
    def unsupported_detail(self, tx: str, request: str) -> str | None:
        with self._lock:
            return self._unsupported_detail.get((tx.upper(), request.upper()))

    def record(self, tx: str, request: str, ok: bool, nrc: int | None = None, detail: str | None = None,
               profile: str | None = None) -> None:
        """Guarda lo aprendido sólo cuando cambia: una respuesta buena, o un «no existe» definitivo."""
        if not ok and nrc not in UNSUPPORTED_NRC:
            return                          # NO DATA, timeouts, condiciones no correctas: pasajero, no se guarda
        key = (tx.upper(), request.upper())
        with self._lock:
            if self._support.get(key) is ok:
                return
            self._support[key] = ok
            if ok:
                self._unsupported_detail.pop(key, None)
            else:
                self._unsupported_detail[key] = f"{detail or 'no existe'} (aprendido hoy)"
        self.db.upsert_did_support(self.vin, key[0], key[1], ok, nrc, detail, profile)

    def support_counts(self) -> dict[str, tuple[int, int]]:
        """Por header: (peticiones que responden, que no existen). En memoria: la GUI lo pide a cada refresco."""
        result: dict[str, list[int]] = {}
        with self._lock:
            items = list(self._support.items())
        for (tx, _request), ok in items:
            counts = result.setdefault(tx, [0, 0])
            counts[0 if ok else 1] += 1
        return {tx: (c[0], c[1]) for tx, c in sorted(result.items())}

    def support_entries(self) -> list[SupportEntry]:
        return [SupportEntry(r["tx_header"], r["request"], bool(r["supported"]), r["nrc"], r["detail"],
                             r["profile"], r["first_seen"], r["last_seen"]) for r in self.db.did_support(self.vin)]

    def forget_support(self) -> int:
        removed = self.db.forget_did_support(self.vin)
        self.reload()
        return removed

    # ------------------------------------------------------------------ calibración
    def calibration(self, sid: str) -> SignalCalibration | None:
        with self._lock:
            return self._calibrations.get(sid)

    def calibrations(self) -> dict[str, SignalCalibration]:
        with self._lock:
            return dict(self._calibrations)

    def correct(self, sid: str, value: float) -> tuple[float, bool]:
        """(valor corregido, hay calibración)."""
        cal = self.calibration(sid)
        if cal is None:
            return value, False
        return cal.correction.apply(value), True

    def add_calibration(self, sid: str, name: str, unit: str, app_value: float, reference_value: float,
                        mode: CalibrationMode = "auto", instrument: str | None = None,
                        note: str | None = None) -> SignalCalibration:
        self.db.add_did_calibration(self.vin, sid, name, unit, app_value, reference_value, mode,
                                    (instrument or "").strip() or None, (note or "").strip() or None)
        self.reload()
        cal = self.calibration(sid)
        assert cal is not None
        return cal

    def remove_calibration(self, sid: str) -> None:
        self.db.delete_did_calibrations(self.vin, sid)
        self.reload()


def inventory(entries: Iterable[SupportEntry]) -> dict[str, tuple[int, int]]:
    """Por header de módulo: (peticiones que responden, peticiones que no existen)."""
    result: dict[str, list[int]] = {}
    for e in entries:
        counts = result.setdefault(e.tx_header, [0, 0])
        counts[0 if e.supported else 1] += 1
    return {tx: (c[0], c[1]) for tx, c in sorted(result.items())}


def verification_texts(knowledge: DIDKnowledge | None, profiles: Iterable[VehicleProfileSpec]) -> dict[str, str]:
    """key del DID → resumen de su calibración en este auto (para el snapshot y la tabla)."""
    if knowledge is None:
        return {}
    calibrations = knowledge.calibrations()
    out: dict[str, str] = {}
    for spec in profiles:
        modules = {m.id: m for m in spec.modules}
        for did in spec.dids:
            module = modules.get(did.target_module)
            cal = calibrations.get(signal_id(module, did)) if module else None
            if cal is not None and did.key not in out:
                out[did.key] = cal.summary()
    return out
