"""Pruebas de automonitoreo (Mode 06): lectura, clasificación y comparación con la lectura anterior.

Cada prueba trae su valor medido y los límites que usa la propia ECU. Si el valor se sale, la ECU
registra un código; antes de eso, un valor que se acerca al límite es un **fallo incipiente**: el
catalizador que se degrada, un sensor O2 que conmuta cada vez más lento, fallas de encendido que la ECU
cuenta pero aún no alcanzan el umbral del DTC. Esta clase lo hace visible:

- `pass`        dentro de límites con margen suficiente;
- `near`        dentro de límites pero a menos de `NEAR_LIMIT_PCT` del límite (o, en fallas de
                encendido, con cuentas registradas);
- `fail`        fuera de límites (normalmente ya hay o habrá un DTC);
- `incomplete`  valor y límites en 0: la ECU todavía no corrió la prueba (p. ej. tras borrar códigos).

Límites «abiertos»: un mínimo de 0 en una escala sin signo o un máximo de 0xFFFF no son límites reales
(la prueba sólo vigila el otro lado), así que no cuentan para el margen.
"""

from __future__ import annotations

import logging
from datetime import datetime

from ..models.monitoring import MonitorReport, MonitorTestResult, TestStatus
from ..models.vehicle import ECUCapabilities, utcnow
from ..obd.decoders import DecodeError, decode_supported_bitmap
from ..obd.mode06 import (
    MISFIRE_MIDS,
    SUPPORT_MIDS,
    Mode06Record,
    decode_mode06_payload,
    mid_group,
    mid_name,
    scale_value,
    tid_name,
    unit_scale,
)
from ..obd.protocol import ELM327, AdapterError, ISOTPError, NoDataError
from ..storage.database import Database

log = logging.getLogger(__name__)

NEAR_LIMIT_PCT = 10.0       # < 10 % del rango hasta el límite = «cerca del límite»
MODE06_TIMEOUT_S = 3.0


def evaluate(record: Mode06Record, ecu: str) -> MonitorTestResult:
    """Escala un registro y lo clasifica (pass / near / fail / incomplete)."""
    value, unit, known = scale_value(record.uasid, record.value_raw)
    low, _, _ = scale_value(record.uasid, record.min_raw)
    high, _, _ = scale_value(record.uasid, record.max_raw)
    spec = unit_scale(record.uasid)
    signed = spec.signed if spec else record.uasid >= 0x80
    note = None if known else f"UASID 0x{record.uasid:02X} sin tabla de escala: se muestran valores crudos"

    status: TestStatus
    margin: float | None = None
    if record.value_raw == 0 and record.min_raw == 0 and record.max_raw == 0:
        status = "incomplete"
        note = "La ECU aún no completó esta prueba (vuelve a leer tras un ciclo de manejo)"
    else:
        has_low = signed or record.min_raw != 0
        has_high = record.max_raw != (0x7FFF if signed else 0xFFFF)
        if (has_low and value < low) or (has_high and value > high):
            status = "fail"
            margin = 0.0
        else:
            span = (high - low) if has_low and has_high else (high if has_high else abs(low))
            distances = ([value - low] if has_low else []) + ([high - value] if has_high else [])
            if distances and span > 0:
                margin = round(max(0.0, min(distances)) / span * 100.0, 1)
            elif distances:
                margin = 0.0          # límite exacto (mín = máx): el valor está justo en él
            status = "near" if margin is not None and margin < NEAR_LIMIT_PCT else "pass"
        if record.mid in MISFIRE_MIDS and status == "pass" and value > 0:
            status = "near"
            note = "La ECU contó fallas de encendido: aún bajo el umbral del DTC, conviene vigilarlo"
    return MonitorTestResult(
        ecu=ecu, mid=record.mid, mid_name=mid_name(record.mid), tid=record.tid,
        tid_name=tid_name(record.mid, record.tid), uasid=record.uasid, value=value,
        min_limit=low, max_limit=high, unit=unit, status=status, margin_pct=margin, note=note)


class MonitorTestService:
    def __init__(self, elm: ELM327, db: Database | None = None) -> None:
        self._elm = elm
        self._db = db

    @property
    def _is_can(self) -> bool:
        return self._elm.protocol is not None and self._elm.protocol.is_can

    def supported_mids(self) -> dict[str, set[int]]:
        """ECU → MIDs soportados, recorriendo los bitmaps 00, 20, 40… mientras anuncien el siguiente."""
        support: dict[str, set[int]] = {}
        for base in SUPPORT_MIDS:
            if base and not any(base in mids for mids in support.values()):
                break
            try:
                response = self._elm.query(0x06, base, timeout=MODE06_TIMEOUT_S)
            except NoDataError:
                break
            for msg in response.matching(0x06, base):
                try:
                    mids = decode_supported_bitmap(base, msg.payload[2:6])
                except DecodeError as exc:
                    log.debug("Bitmap Mode 06 %02X de %s inválido: %s", base, msg.ecu, exc)
                    continue
                support.setdefault(msg.ecu, set()).update(mids)
        return support

    def read(self, vin: str | None, caps: ECUCapabilities | None = None, save: bool = True) -> MonitorReport:
        """Lee todas las pruebas soportadas. Con `db` y VIN, añade el valor anterior y guarda la lectura."""
        del caps  # el soporte de Mode 06 se descubre con sus propios bitmaps
        report = MonitorReport(read_at=utcnow(), vin=vin)
        if not self._is_can:
            report.unsupported_reason = ("El Mode 06 sólo se decodifica en protocolos CAN (ISO 15765-4). En "
                                         "protocolos anteriores el formato lo define cada fabricante.")
            return report
        try:
            support = self.supported_mids()
        except (AdapterError, ISOTPError) as exc:
            report.unsupported_reason = f"No se pudo consultar el soporte de Mode 06: {exc}"
            return report
        test_mids = sorted({m for mids in support.values() for m in mids if m not in SUPPORT_MIDS})
        report.supported_mids = test_mids
        if not test_mids:
            report.unsupported_reason = "La ECU no anuncia pruebas Mode 06."
            return report

        previous = self._db.latest_monitor_values(vin) if self._db is not None and vin else {}
        for mid in test_mids:
            try:
                response = self._elm.query(0x06, mid, timeout=MODE06_TIMEOUT_S)
            except NoDataError:
                report.errors.append(f"{mid_name(mid)} (MID {mid:02X}): sin respuesta")
                continue
            except (AdapterError, ISOTPError) as exc:
                report.errors.append(f"{mid_name(mid)} (MID {mid:02X}): {exc}")
                continue
            for msg in response.matching(0x06):
                try:
                    records = decode_mode06_payload(msg.payload)
                except DecodeError as exc:
                    report.errors.append(f"{mid_name(mid)} de {msg.ecu}: {exc}")
                    continue
                for record in records:
                    result = evaluate(record, msg.ecu)
                    before = previous.get(result.key)
                    if before is not None:
                        result.previous_value, result.previous_at = before
                    report.tests.append(result)
        report.tests.sort(key=lambda t: (mid_group(t.mid), t.mid, t.tid, t.ecu))
        if save and self._db is not None and vin and report.tests:
            self._db.save_monitor_report(vin, report)
        return report


def previous_label(at: datetime | None) -> str:
    return at.astimezone().strftime("%Y-%m-%d %H:%M") if at else "—"
