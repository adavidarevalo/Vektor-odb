"""Cascading odometer.

1) PID 01A6 (official odometer, OBD-II 2019+ / some 2017+), if it appears in ECUCapabilities.
2) If not supported or it returns NO DATA → `source="estimated"`:
       odometer ≈ odometer_base_km + distance since codes cleared (PID 0131)
   `odometer_base_km` is calibrated with `calibrate(vin, dashboard_km)`. If 0131 is found to have
   gone back (someone cleared the codes), the base is re-anchored automatically by adding the
   last distance seen, so the estimate does not "jump backwards".
"""

from __future__ import annotations

import logging

from ..models.vehicle import ECUCapabilities, OdometerReading
from ..obd.decoders import DecodeError, decode_mode01_payload
from ..obd.protocol import ELM327, AdapterError, NoDataError
from ..storage.database import Database

log = logging.getLogger(__name__)

# Tolerance for considering that 0131 went back because codes were cleared.
_RESET_TOLERANCE_KM = 2.0


class OdometerService:
    def __init__(self, elm: ELM327, db: Database) -> None:
        self._elm = elm
        self._db = db

    def _read_pid(self, pid: int) -> float | None:
        try:
            response = self._elm.query(0x01, pid)
            msg = response.primary(0x01, pid)
            return decode_mode01_payload(msg.payload, msg.ecu).value
        except (NoDataError, AdapterError, DecodeError) as exc:
            log.debug("PID 01%02X not available: %s", pid, exc)
            return None

    def read(self, vin: str | None, caps: ECUCapabilities) -> OdometerReading:
        fallback_note: str | None = None
        if caps.has_odometer:
            value = self._read_pid(0xA6)
            if value is not None and value > 0:
                return OdometerReading(value_km=value, source="ecu")
            fallback_note = "01A6 anunciado pero respondió NO DATA; se usa estimación"

        if not caps.has_distance_since_clear:
            return OdometerReading(
                value_km=None, source="unavailable",
                note="La ECU no soporta 01A6 ni 0131: no es posible leer ni estimar el odómetro",
            )

        distance = self._read_pid(0x31)
        if distance is None:
            return OdometerReading(value_km=None, source="unavailable", note="0131 no respondió")

        vehicle = self._db.get_vehicle(vin) if vin else None
        base = vehicle.odometer_base_km if vehicle else None
        last = vehicle.last_distance_since_clear_km if vehicle else None

        if base is not None and last is not None and distance + _RESET_TOLERANCE_KM < last:
            log.info("0131 went back (%.0f → %.0f km): codes cleared, re-anchoring base", last, distance)
            base += last
        if vin and base is not None:
            self._db.update_odometer_calibration(vin, base, distance)

        if base is None:
            note = "Sin base calibrada: ejecuta `vektor-obd odometer --calibrate <km del tablero>`"
            if fallback_note:
                note = f"{fallback_note}. {note}"
            return OdometerReading(value_km=None, source="estimated", distance_since_clear_km=distance, note=note)

        return OdometerReading(
            value_km=round(base + distance, 1), source="estimated", base_km=base,
            distance_since_clear_km=distance, note=fallback_note,
        )

    def calibrate(self, vin: str, dashboard_km: float, caps: ECUCapabilities) -> OdometerReading:
        """Set the base so that base + 0131 == current dashboard reading."""
        if dashboard_km < 0:
            raise ValueError("El odómetro no puede ser negativo")
        if not caps.has_distance_since_clear:
            raise ValueError("La ECU no soporta 0131; la estimación no es posible en este vehículo")
        distance = self._read_pid(0x31)
        if distance is None:
            raise ValueError("No se pudo leer 0131 para calibrar")
        base = dashboard_km - distance
        self._db.update_odometer_calibration(vin, base, distance)
        return OdometerReading(
            value_km=dashboard_km, source="estimated", base_km=base, distance_since_clear_km=distance,
            note="Base calibrada" + (" (la ECU además reporta 01A6)" if caps.has_odometer else ""),
        )
