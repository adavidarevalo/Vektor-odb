"""Ejecuta en el adaptador las lecturas que la IA pidió y el usuario autorizó (ver `ai/obd_requests.py`).

Sólo recibe `ValidatedRequest` con ``allowed=True`` (la validación es la lista blanca de lecturas). Todo corre
dentro de ``transport.exclusive()``, así el registrador de la sesión no intercala sus PIDs con estas peticiones.
Cada resultado se devuelve decodificado cuando hay decodificador (PIDs, DTCs, Mode 06, voltaje); si no, en hex.
"""

from __future__ import annotations

import logging

from ..ai.obd_requests import CommandResult, ValidatedRequest
from ..obd.decoders import decode_dtc_payload, decode_mode01_payload, decode_mode02_payload
from ..obd.mode06 import decode_mode06_payload, mid_name, scale_value, tid_name
from ..obd.protocol import ELM327, NoDataError, OBDError
from ..obd.transport import TransportTimeoutError
from ..obd.uds_client import UDSClient, nrc_text
from .obdex_lookup import OBDexLookup

log = logging.getLogger(__name__)


def _fmt(value: float) -> str:
    return f"{value:.3f}".rstrip("0").rstrip(".") if value != int(value) else str(int(value))


class AIOBDExecutor:
    def __init__(self, elm: ELM327, obdex: OBDexLookup | None = None) -> None:
        self._elm = elm
        self._obdex = obdex

    @property
    def _is_can(self) -> bool:
        number = self._elm.protocol.protocol_number if self._elm.protocol else "6"
        return number.upper() in {"6", "7", "8", "9", "A", "B", "C"}

    def run(self, requests: list[ValidatedRequest]) -> list[CommandResult]:
        results: list[CommandResult] = []
        with self._elm.transport.exclusive():
            for req in requests:
                if not req.allowed:
                    continue
                try:
                    results.append(self._one(req))
                except NoDataError:
                    results.append(CommandResult(req.command, req.module, False, error="NO DATA (no responde)"))
                except (OBDError, TransportTimeoutError, ValueError) as exc:
                    results.append(CommandResult(req.command, req.module, False, error=str(exc) or type(exc).__name__))
        return results

    def _one(self, req: ValidatedRequest) -> CommandResult:
        cmd = req.command
        if cmd == "ATRV":
            volts = self._elm.read_voltage()
            return CommandResult(cmd, None, volts is not None, [f"{volts:.2f} V"] if volts is not None else [],
                                 None if volts is not None else "el adaptador no informó el voltaje")
        if req.module is not None:
            return self._module(req)
        service = int(cmd[:2], 16)
        response = self._elm.request(cmd)
        messages = response.matching(service, int(cmd[2:4], 16) if len(cmd) >= 4 and service in (1, 2, 6, 9)
                                     else None)
        if not messages:
            negative = [m.hex for m in response.messages if m.payload[:1] == b"\x7f"]
            raise NoDataError(f"respuesta negativa {negative[0]}" if negative else "sin respuesta positiva")
        lines: list[str] = []
        for msg in messages:
            ecu = f"[{msg.ecu}] " if len(messages) > 1 else ""
            lines += [ecu + text for text in self._decode(service, cmd, msg.payload)]
        return CommandResult(cmd, None, True, lines)

    def _decode(self, service: int, cmd: str, payload: bytes) -> list[str]:
        try:
            if service == 0x01:
                reading = decode_mode01_payload(payload)
                text = f"{reading.name} = {_fmt(reading.value)} {reading.unit}".rstrip()
                if self._obdex is not None:
                    health = self._obdex.evaluate_pid_health(cmd, reading.value)
                    if health in ("low", "high"):
                        text += f" (fuera del rango normal: {'bajo' if health == 'low' else 'alto'})"
                return [text]
            if service == 0x02:
                reading = decode_mode02_payload(payload)
                return [f"freeze frame: {reading.name} = {_fmt(reading.value)} {reading.unit}".rstrip()]
            if service in (0x03, 0x07, 0x0A):
                codes = [d.code for d in decode_dtc_payload(payload, has_count_byte=self._is_can)]
                return [", ".join(codes) if codes else "sin códigos"]
            if service == 0x06:
                out = []
                for rec in decode_mode06_payload(payload):
                    value, unit, _ = scale_value(rec.uasid, rec.value_raw)
                    low, _, _ = scale_value(rec.uasid, rec.min_raw)
                    high, _, _ = scale_value(rec.uasid, rec.max_raw)
                    verdict = "OK" if low <= value <= high else "FUERA DE LÍMITE"
                    out.append(f"{mid_name(rec.mid)} / {tid_name(rec.mid, rec.tid)}: {_fmt(value)} {unit} "
                               f"(mín {_fmt(low)}, máx {_fmt(high)}) {verdict}")
                return out or ["sin pruebas en ese MID"]
        except Exception as exc:  # noqa: BLE001 — si no se puede decodificar, se manda el hex
            log.debug("No se pudo decodificar %s: %s", cmd, exc)
        return [f"hex {payload.hex(' ').upper()}"]

    def _module(self, req: ValidatedRequest) -> CommandResult:
        assert req.module is not None and req.response_header is not None
        # read_raw toma el transporte en exclusiva otra vez: es reentrante (mismo hilo).
        answers = UDSClient(self._elm).read_raw(req.module, req.response_header, req.command)
        if not answers:
            return CommandResult(req.command, req.module, False, error="NO DATA (el módulo no respondió)")
        lines = []
        for ecu, payload_hex in answers:
            data = bytes.fromhex(payload_hex.replace(" ", ""))
            if data[:1] == b"\x7f" and len(data) >= 3:
                nrc = data[2]
                lines.append(f"[{ecu}] respuesta negativa {nrc_text(nrc)}")
            else:
                lines.append(f"[{ecu}] hex {payload_hex} (sin escala conocida: interpreta según el fabricante)")
        ok = any("respuesta negativa" not in line for line in lines)
        return CommandResult(req.command, req.module, ok, lines, None if ok else "respuesta negativa")
