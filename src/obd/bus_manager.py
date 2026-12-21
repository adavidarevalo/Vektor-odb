"""Switching between the normal CAN bus (HS-CAN) and the vLinker FS's medium-speed CAN (MS-CAN).

* **HS-CAN** (500 kbps, pins 6 and 14 of the OBD connector): the OBD-II bus. The engine, the transmission
  and, on most makes, the rest of the modules answer there through the gateway.
* **MS-CAN** (125 kbps, pins 3 and 11): a second bus some makes bring out to the connector, mainly
  Ford, Lincoln, Mercury and Mazda, for body, doors, instrument cluster and climate control.

The vLinker FS uses STN-style commands to select it: ``STP 53`` = ISO 15765, 11 bits, 125 kbps on MS-CAN
(the protocol numbering of STN/OBDLink chips). If the adapter answers ``?`` it has no MS-CAN and the
scan says so instead of failing. At the end it always returns to the protocol in use (``ATSP<n>``).

Still to be checked on a car: that the vLinker FS accepts ``STP 53``. On Hyundai/Kia the MS-CAN is usually not
on the connector, so it is only scanned on request (or by default for the makes in ``MS_CAN_BRANDS``).
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Literal

from .protocol import ELM327, AdapterError
from .transport import TransportTimeoutError

log = logging.getLogger(__name__)

BusName = Literal["HS-CAN", "MS-CAN"]


@dataclass(frozen=True)
class BusProfile:
    name: BusName
    description: str
    select: tuple[str, ...]          # adapter commands to select the bus (empty: the usual one)


HS_CAN = BusProfile("HS-CAN", "CAN de alta velocidad (500 kbps, pines 6 y 14): el bus del OBD-II", ())
MS_CAN = BusProfile("MS-CAN", "CAN de velocidad media (125 kbps, pines 3 y 11): carrocería en Ford, Lincoln y "
                    "Mazda", ("STP53",))
BUSES: dict[BusName, BusProfile] = {"HS-CAN": HS_CAN, "MS-CAN": MS_CAN}
# Makes that usually have modules on the connector's MS-CAN: scanned there by default too.
MS_CAN_BRANDS = {"FORD", "LINCOLN", "MERCURY", "MAZDA"}


class BusUnavailableError(AdapterError):
    """The adapter does not accept the bus command (for example, an ELM327 without MS-CAN)."""


def default_buses(make: str | None, ms_can: bool | None = None) -> list[BusName]:
    """Buses to scan: HS-CAN always; MS-CAN if requested or, with no preference, if the make usually uses it."""
    use_ms = ms_can if ms_can is not None else (make or "").upper() in MS_CAN_BRANDS
    return ["HS-CAN", "MS-CAN"] if use_ms else ["HS-CAN"]


class BusManager:
    """Selects the adapter's bus and returns to the original protocol when done."""

    def __init__(self, elm: ELM327) -> None:
        self.elm = elm
        self.current: BusName = "HS-CAN"

    def _protocol_number(self) -> str:
        return self.elm.protocol.protocol_number if self.elm.protocol else "6"

    def switch(self, bus: BusName) -> None:
        profile = BUSES[bus]
        for command in profile.select:
            try:
                reply = self.elm.send_at(command)
            except (AdapterError, TransportTimeoutError) as exc:
                raise BusUnavailableError(f"El adaptador no acepta {bus}: {exc}") from exc
            if "ERROR" in reply.upper():
                raise BusUnavailableError(f"El adaptador no acepta {bus} ({command} → {reply})")
        self.current = bus

    def restore(self) -> None:
        """Return to the protocol detected on connection. Never raises."""
        if self.current == "HS-CAN":
            return
        command = f"ATSP{self._protocol_number()}"
        try:
            self.elm.send_at(command)
        except (AdapterError, TransportTimeoutError) as exc:
            log.warning("Could not return to the original protocol (%s): %s", command, exc)
        self.current = "HS-CAN"

    @contextmanager
    def use(self, bus: BusName) -> Iterator[None]:
        """``with manager.use("MS-CAN"):`` switches bus and always returns to the usual one on exit."""
        if bus == "HS-CAN":
            yield
            return
        self.switch(bus)
        try:
            yield
        finally:
            self.restore()
