"""Dynamic interrogation of ECU capabilities and VIN reading.

Walks the Mode 01 bitmap chain (0100 → 0120 → 0140 → 0160 → 0180 → 01A0 → 01C0):
the least significant bit of each block says whether the next one exists. 01A0 is needed
to discover the odometer (PID A6). It then queries 0900 for the information PIDs (VIN...).
The responses of all ECUs (engine, transmission...) are combined by union.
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
            break  # the previous block did not announce this bitmap
        try:
            response = elm.query(0x01, base)
        except NoDataError:
            log.debug("Bitmap 01%02X without response; end of the chain", base)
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
        log.debug("Mode 09 not supported (0900 without response)")

    return ECUCapabilities(
        mode01={p for p in supported if p not in BITMAP_PIDS},
        mode09={p for p in mode09 if p != 0x00 and p != 0x20},
        ecu_ids=sorted(ecus),
        bitmaps=bitmaps,
    )


def read_vin(elm: ELM327, caps: ECUCapabilities | None) -> str | None:
    """Read the VIN with 0902 (multiframe ISO-TP on CAN). Tried even if 0902 is not listed as supported."""
    if caps is not None and caps.mode09 and not caps.has_vin:
        log.debug("0902 not announced in 0900; trying it as a fallback")
    try:
        response = elm.query(0x09, 0x02, timeout=elm.config.vin_timeout_s)
        msg = response.primary(0x09, 0x02)
        return decode_vin_payload(msg.payload)
    except (NoDataError, AdapterError, ISOTPError, DecodeError) as exc:
        log.warning("Could not read the VIN: %s", exc)
        return None
