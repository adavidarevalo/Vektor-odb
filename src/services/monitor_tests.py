"""Self-monitoring tests (Mode 06): reading, classification and comparison with the previous reading.

Each test brings its measured value and the limits the ECU itself uses. If the value goes out, the ECU
sets a code; before that, a value approaching the limit is an **incipient fault**: a
degrading catalyst, an O2 sensor switching slower and slower, misfires the ECU counts
but that have not reached the DTC threshold yet. This class makes it visible:

- `pass`        within limits with enough margin;
- `near`        within limits but less than `NEAR_LIMIT_PCT` from the limit (or, for misfires,
                with recorded counts);
- `fail`        out of limits (normally there is or will be a DTC);
- `incomplete`  value and limits at 0: the ECU has not run the test yet (e.g. after clearing codes).

"Open" limits: a minimum of 0 on an unsigned scale or a maximum of 0xFFFF are not real limits
(the test only watches the other side), so they do not count for the margin.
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

NEAR_LIMIT_PCT = 10.0       # < 10 % of the range to the limit = "near the limit"
MODE06_TIMEOUT_S = 3.0


def evaluate(record: Mode06Record, ecu: str) -> MonitorTestResult:
    """Scale a record and classify it (pass / near / fail / incomplete)."""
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
                margin = 0.0          # exact limit (min = max): the value is right on it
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
        """ECU → supported MIDs, walking bitmaps 00, 20, 40… as long as they announce the next one."""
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
                    log.debug("Invalid Mode 06 bitmap %02X from %s: %s", base, msg.ecu, exc)
                    continue
                support.setdefault(msg.ecu, set()).update(mids)
        return support

    def read(self, vin: str | None, caps: ECUCapabilities | None = None, save: bool = True) -> MonitorReport:
        """Read every supported test. With `db` and VIN, add the previous value and store the reading."""
        del caps  # Mode 06 support is discovered with its own bitmaps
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
