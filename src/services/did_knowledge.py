"""What the app learns about EACH car (by VIN) and its DIDs, on top of the profiles and without modifying them.

1. **Support**: which request (header + service + DID) each module answers. A final "does not exist"
   (NRC 0x11, 0x12 or 0x31) is stored and no longer requested on the next connection; a NO DATA is not stored
   (the module may be asleep). The inventory per module comes from here.
2. **Calibration**: the technician measures the magnitude with an instrument (pressure gauge, IR thermometer…) and
   the app stores the pair (what it read, what the instrument showed). From that it computes a local correction
   `actual = gain · read + offset` for THAT VIN and marks the signal as "verified on this car".

A signal remains "community, unverified" until someone compares it with a real measurement.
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
UNSUPPORTED_NRC = frozenset({0x11, 0x12, 0x31})   # the service or the DID do not exist in that module
_OFFSET_UNITS = {"°C", "°F", "°"}                  # temperatures and angles: the typical error is an offset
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
    method: str            # 'desplazamiento', 'factor' or 'recta (N puntos)'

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
    """Correction from (read, actual) pairs.

    * 1 point: offset (actual − read) or factor (actual / read); in "auto", depending on the unit.
    * 2 or more points with different readings in "auto": least-squares line (gain and offset).
    * 2 or more points in "offset"/"factor": the average over the points."""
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
        chosen = "offset"       # read = 0: a factor makes no sense
    return Correction(1.0, sum(y - x for x, y in zip(xs, ys, strict=True)) / len(points), "desplazamiento")


def sanity_warning(app_value: float, reference_value: float, unit: str) -> str | None:
    """Warnings before saving: a huge difference is usually another unit (psi↔kPa↔bar) or the wrong DID."""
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
        """"verificada el 2026-12-20 con manómetro: leía 30 psi, real 32 psi → × 1.067 (factor)"."""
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
    """Support and calibrations of ONE VIN. Thread-safe: used by sampling and the GUI at the same time."""

    def __init__(self, db: Database, vin: str) -> None:
        self.db = db
        self.vin = vin
        self._lock = threading.Lock()
        self._support: dict[tuple[str, str], bool] = {}
        self._unsupported_detail: dict[tuple[str, str], str] = {}
        self._calibrations: dict[str, SignalCalibration] = {}
        self.reload()

    # ------------------------------------------------------------------ loading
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

    # ------------------------------------------------------------------ support
    def unsupported_detail(self, tx: str, request: str) -> str | None:
        with self._lock:
            return self._unsupported_detail.get((tx.upper(), request.upper()))

    def record(self, tx: str, request: str, ok: bool, nrc: int | None = None, detail: str | None = None,
               profile: str | None = None) -> None:
        """Store what was learned only when it changes: a good response, or a final "does not exist"."""
        if not ok and nrc not in UNSUPPORTED_NRC:
            return                          # NO DATA, timeouts, conditions not correct: transient, not stored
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
        """By header: (requests that answer, that do not exist). In memory: the GUI asks for it on every refresh."""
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

    # ------------------------------------------------------------------ calibration
    def calibration(self, sid: str) -> SignalCalibration | None:
        with self._lock:
            return self._calibrations.get(sid)

    def calibrations(self) -> dict[str, SignalCalibration]:
        with self._lock:
            return dict(self._calibrations)

    def correct(self, sid: str, value: float) -> tuple[float, bool]:
        """(corrected value, there is a calibration)."""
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
    """By module header: (requests that answer, requests that do not exist)."""
    result: dict[str, list[int]] = {}
    for e in entries:
        counts = result.setdefault(e.tx_header, [0, 0])
        counts[0 if e.supported else 1] += 1
    return {tx: (c[0], c[1]) for tx, c in sorted(result.items())}


def verification_texts(knowledge: DIDKnowledge | None, profiles: Iterable[VehicleProfileSpec]) -> dict[str, str]:
    """DID key → summary of its calibration on this car (for the snapshot and the table)."""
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
