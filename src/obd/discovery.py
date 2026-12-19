"""Interrogación dinámica de capacidades de la ECU y lectura de VIN.

Recorre la cadena de bitmaps Mode 01 (0100 → 0120 → 0140 → 0160 → 0180 → 01A0 → 01C0):
el bit menos significativo de cada bloque indica si existe el siguiente. 01A0 es necesario
para descubrir el odómetro (PID A6). Luego consulta 0900 para los PIDs de información (VIN...).
Las respuestas de todas las ECUs (motor, transmisión...) se combinan por unión.
"""

from __future__ import annotations

import logging

from ..models.vehicle import BITMAP_PIDS, ECUCapabilities
from .decoders import DecodeError, decode_supported_bitmap, decode_vin_payload
from .protocol import ELM327, AdapterError, ISOTPError, NoDataError

log = logging.getLogger(__name__)

MODE01_BITMAP_BASES: tuple[int, ...] = (0x00, 0x20, 0x40, 0x60, 0x80, 0xA0, 0xC0)


def discover_capabilities(elm: ELM327) -> ECUCapabilities:
    supported: set[int] = set()
    bitmaps: dict[str, str] = {}
    ecus: set[str] = set()

    for base in MODE01_BITMAP_BASES:
        if base != 0x00 and base not in supported:
            break  # el bloque anterior no anunció este bitmap
        try:
            response = elm.query(0x01, base)
        except NoDataError:
            log.debug("Bitmap 01%02X sin respuesta; fin de la cadena", base)
            break
        found_any = False
        for msg in response.matching(0x01, base):
            if len(msg.payload) < 6:
                continue
            bits = decode_supported_bitmap(base, msg.payload[2:6])
            supported |= bits
            ecus.add(msg.ecu)
            bitmaps[f"01{base:02X}@{msg.ecu}"] = msg.payload[2:6].hex().upper()
            found_any = True
        if not found_any:
            break

    mode09: set[int] = set()
    try:
        response = elm.query(0x09, 0x00)
        for msg in response.matching(0x09, 0x00):
            if len(msg.payload) >= 6:
                mode09 |= decode_supported_bitmap(0x00, msg.payload[2:6])
                bitmaps[f"0900@{msg.ecu}"] = msg.payload[2:6].hex().upper()
                ecus.add(msg.ecu)
    except (NoDataError, AdapterError):
        log.debug("Mode 09 no soportado (0900 sin respuesta)")

    return ECUCapabilities(
        mode01={p for p in supported if p not in BITMAP_PIDS},
        mode09={p for p in mode09 if p != 0x00 and p != 0x20},
        ecu_ids=sorted(ecus),
        bitmaps=bitmaps,
    )


def read_vin(elm: ELM327, caps: ECUCapabilities | None) -> str | None:
    """Lee el VIN por 0902 (ISO-TP multiframe en CAN). Si 0902 no aparece soportado se intenta igual."""
    if caps is not None and caps.mode09 and not caps.has_vin:
        log.debug("0902 no anunciado en 0900; se intenta como fallback")
    try:
        response = elm.query(0x09, 0x02, timeout=elm.config.vin_timeout_s)
        msg = response.primary(0x09, 0x02)
        return decode_vin_payload(msg.payload)
    except (NoDataError, AdapterError, ISOTPError, DecodeError) as exc:
        log.warning("No se pudo leer el VIN: %s", exc)
        return None
