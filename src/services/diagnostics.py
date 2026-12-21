"""Diagnóstico: readiness (0101), DTCs (03/07/0A), freeze frame (Mode 02) y borrado de DTCs (Mode 04).

El borrado (Mode 04) apaga la MIL y borra los códigos almacenados y pendientes, el freeze frame y
los resultados de los monitores de emisiones (readiness vuelve a «Incomplete» hasta completar ciclos
de manejo). También reinicia 0131 (distancia desde el borrado): el odómetro estimado se re-ancla
solo. Los códigos PERMANENTES (0A) no se pueden borrar con Mode 04: la ECU los quita sola cuando el
monitor que los generó vuelve a pasar.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field

from ..models.telemetry import DTCCode, FreezeFrame, ReadinessStatus
from ..models.vehicle import ECUCapabilities
from ..obd.decoders import (
    PID_TABLE,
    DecodeError,
    decode_dtc_payload,
    decode_freeze_frame_dtc,
    decode_mode01_payload,
    decode_mode02_payload,
    decode_readiness,
    decode_supported_bitmap,
)
from ..obd.protocol import ELM327, AdapterError, ISOTPError, NoDataError, OBDError

log = logging.getLogger(__name__)


@dataclass
class DiagnosticReport:
    readiness: ReadinessStatus | None
    stored: list[DTCCode] = field(default_factory=list)
    pending: list[DTCCode] = field(default_factory=list)
    permanent: list[DTCCode] = field(default_factory=list)
    freeze_frame: FreezeFrame | None = None
    errors: list[str] = field(default_factory=list)
    # Desde el último borrado de códigos o corte de batería (PID → valor): 0x30 calentamientos,
    # 0x31 km, 0x4E minutos de motor encendido. Explican por qué los monitores están «Incomplete».
    since_cleared: dict[int, float] = field(default_factory=dict)

    @property
    def all_dtcs(self) -> list[DTCCode]:
        return [*self.stored, *self.pending, *self.permanent]

    def to_json(self) -> str:
        """Readiness + freeze frame serializados (se guardan en sessions.diagnostic_json)."""
        payload = {
            "readiness": self.readiness.model_dump(mode="json") if self.readiness else None,
            "freeze_frame": self.freeze_frame.model_dump(mode="json") if self.freeze_frame else None,
            "since_cleared": {f"01{pid:02X}": value for pid, value in self.since_cleared.items()},
        }
        return json.dumps(payload, ensure_ascii=False)


SINCE_CLEARED_PIDS = (0x30, 0x31, 0x4E)

# Códigos de respuesta negativa (7F 04 xx) que una ECU puede dar al Mode 04.
CLEAR_NRC: dict[int, str] = {
    0x11: "la ECU no soporta el borrado por OBD-II",
    0x12: "subfunción no soportada",
    0x13: "longitud de mensaje incorrecta",
    0x21: "la ECU está ocupada; repite en unos segundos",
    0x22: "condiciones incorrectas: apaga el motor y deja el contacto en ON",
    0x31: "petición fuera de rango",
    0x33: "acceso denegado por la ECU",
    0x72: "fallo al escribir la memoria de la ECU",
}

CLEAR_TIMEOUT_S = 8.0          # algunas ECUs tardan varios segundos en confirmar el borrado
SETTLE_S = 1.5                 # espera antes de releer para que la ECU actualice sus tablas


class ClearDTCError(OBDError):
    """Ninguna ECU confirmó el borrado (sin respuesta o todas lo rechazaron)."""


@dataclass
class ClearResult:
    before: DiagnosticReport
    after: DiagnosticReport
    acknowledged: list[str]                  # ECUs que respondieron 44 (borrado aceptado)
    rejected: dict[str, str]                 # ECU → motivo (respuesta negativa 7F 04 xx)

    @staticmethod
    def _codes(dtcs: list[DTCCode]) -> set[str]:
        return {d.code for d in dtcs}

    @property
    def cleared(self) -> list[str]:
        """Códigos almacenados/pendientes que estaban antes y ya no aparecen."""
        before = self._codes(self.before.stored + self.before.pending)
        after = self._codes(self.after.stored + self.after.pending)
        return sorted(before - after)

    @property
    def remaining(self) -> list[str]:
        """Almacenados/pendientes que siguen tras el borrado (la falla sigue activa o la ECU no borró)."""
        return sorted(self._codes(self.after.stored + self.after.pending))

    @property
    def permanent(self) -> list[str]:
        return sorted(self._codes(self.after.permanent))

    @property
    def mil_before(self) -> bool | None:
        return self.before.readiness.mil_on if self.before.readiness else None

    @property
    def mil_after(self) -> bool | None:
        return self.after.readiness.mil_on if self.after.readiness else None

    def summary(self) -> str:
        """Texto corto en español para la UI, la CLI y la nota del vehículo."""
        lines = [f"ECU que confirmaron el borrado: {', '.join(self.acknowledged)}"]
        if self.rejected:
            lines.append("Rechazado por: " + "; ".join(f"{ecu} ({why})" for ecu, why in self.rejected.items()))
        lines.append("Borrados: " + (", ".join(self.cleared) if self.cleared else "ninguno (no había códigos almacenados "
                                                                                     "ni pendientes)"))
        if self.remaining:
            lines.append(f"Siguen presentes: {', '.join(self.remaining)} — la falla probablemente sigue activa; "
                         "revisa la causa antes de volver a borrar.")
        if self.permanent:
            lines.append(f"Permanentes (no se borran con Mode 04): {', '.join(self.permanent)}. La ECU los quita "
                         "sola cuando el monitor vuelve a pasar.")
        if self.mil_before is not None or self.mil_after is not None:
            def word(v: bool | None) -> str:
                return "?" if v is None else ("encendida" if v else "apagada")
            lines.append(f"MIL: {word(self.mil_before)} → {word(self.mil_after)}")
        lines.append("Los monitores de emisiones quedaron en «Incomplete» hasta completar ciclos de manejo.")
        return "\n".join(lines)


class DiagnosticsService:
    def __init__(self, elm: ELM327) -> None:
        self._elm = elm

    @property
    def _is_can(self) -> bool:
        return self._elm.protocol is not None and self._elm.protocol.is_can

    def read_readiness(self) -> ReadinessStatus:
        msg = self._elm.query(0x01, 0x01).primary(0x01, 0x01)
        return decode_readiness(msg.payload[2:])

    def read_since_cleared(self, caps: ECUCapabilities | None) -> dict[int, float]:
        """Calentamientos (0130), km (0131) y minutos (014E) desde el último borrado de códigos. Sólo los PIDs
        que la ECU anuncia; los que no responde se omiten."""
        values: dict[int, float] = {}
        for pid in SINCE_CLEARED_PIDS:
            if caps is not None and caps.mode01 and not caps.supports(pid):
                continue
            try:
                values[pid] = decode_mode01_payload(self._elm.query(0x01, pid).primary(0x01, pid).payload).value
            except (NoDataError, DecodeError, AdapterError, ISOTPError):
                continue
        return values

    def read_dtcs(self, mode: int) -> list[DTCCode]:
        """mode: 0x03 almacenados, 0x07 pendientes, 0x0A permanentes. Combina todas las ECUs."""
        try:
            response = self._elm.query(mode)
        except NoDataError:
            return []
        codes: list[DTCCode] = []
        seen: set[tuple[str, str]] = set()
        for msg in response.matching(mode):
            for dtc in decode_dtc_payload(msg.payload, has_count_byte=self._is_can, ecu=msg.ecu):
                if (dtc.code, msg.ecu) not in seen:
                    seen.add((dtc.code, msg.ecu))
                    codes.append(dtc)
        return codes

    def read_freeze_frame(self, caps: ECUCapabilities | None) -> FreezeFrame | None:
        try:
            trigger = decode_freeze_frame_dtc(self._elm.query(0x02, 0x02, b"\x00").primary(0x02, 0x02).payload)
        except (NoDataError, DecodeError):
            return None
        if trigger is None:
            return None

        # PIDs disponibles en el freeze frame: bitmap 0200 si existe, si no los de Mode 01.
        candidates: set[int]
        try:
            msg = self._elm.query(0x02, 0x00, b"\x00").primary(0x02, 0x00)
            candidates = decode_supported_bitmap(0x00, msg.payload[3:7])
        except (NoDataError, DecodeError):
            candidates = set(caps.mode01) if caps else set(PID_TABLE)

        frame = FreezeFrame(frame=0, trigger_dtc=trigger)
        for pid in sorted(p for p in candidates if p in PID_TABLE):
            try:
                msg = self._elm.query(0x02, pid, b"\x00").primary(0x02, pid)
                frame.readings.append(decode_mode02_payload(msg.payload, msg.ecu))
            except (NoDataError, DecodeError, AdapterError):
                continue
        return frame

    def full_report(self, caps: ECUCapabilities | None, include_freeze_frame: bool = True) -> DiagnosticReport:
        report = DiagnosticReport(readiness=None)
        try:
            report.readiness = self.read_readiness()
        except (NoDataError, DecodeError, AdapterError) as exc:
            report.errors.append(f"Readiness (0101): {exc}")
        for mode, attr in ((0x03, "stored"), (0x07, "pending"), (0x0A, "permanent")):
            try:
                setattr(report, attr, self.read_dtcs(mode))
            except (DecodeError, AdapterError, ISOTPError) as exc:
                report.errors.append(f"Mode {mode:02X}: {exc}")
        report.since_cleared = self.read_since_cleared(caps)
        if include_freeze_frame and (report.stored or (report.readiness and report.readiness.mil_on)):
            try:
                report.freeze_frame = self.read_freeze_frame(caps)
            except (AdapterError, ISOTPError) as exc:
                report.errors.append(f"Freeze frame: {exc}")
        return report

    def clear_dtcs(self, caps: ECUCapabilities | None) -> ClearResult:
        """Mode 04: lee antes, borra, espera y relee para informar qué se borró de verdad.

        Lanza `ClearDTCError` si ninguna ECU confirma (NO DATA o todas responden 7F 04 xx).
        """
        before = self.full_report(caps, include_freeze_frame=False)
        try:
            response = self._elm.query(0x04, timeout=CLEAR_TIMEOUT_S)
        except NoDataError as exc:
            raise ClearDTCError("Ninguna ECU respondió al borrado (NO DATA). Gira la llave a ON con el motor "
                                "apagado y vuelve a intentarlo.") from exc
        acknowledged = sorted({msg.ecu for msg in response.matching(0x04)})
        rejected: dict[str, str] = {}
        for msg in response.messages:
            p = msg.payload
            if len(p) >= 3 and p[0] == 0x7F and p[1] == 0x04 and msg.ecu not in acknowledged:
                rejected[msg.ecu] = CLEAR_NRC.get(p[2], f"respuesta negativa 0x{p[2]:02X}")
        if not acknowledged:
            reasons = "; ".join(f"{ecu}: {why}" for ecu, why in rejected.items()) or f"respuesta {response.raw.strip()!r}"
            raise ClearDTCError(f"La ECU no aceptó el borrado ({reasons}).")
        log.info("Mode 04 aceptado por %s; rechazado por %s", acknowledged, rejected or "ninguna")
        time.sleep(SETTLE_S)
        after = self.full_report(caps, include_freeze_frame=False)
        return ClearResult(before=before, after=after, acknowledged=acknowledged, rejected=rejected)

