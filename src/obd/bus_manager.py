"""Cambio entre el bus CAN normal (HS-CAN) y el CAN de velocidad media (MS-CAN) del vLinker FS.

* **HS-CAN** (500 kbps, pines 6 y 14 del conector OBD): el bus del OBD-II. Por ahí contestan el motor, la
  transmisión y, en la mayoría de las marcas, el resto de los módulos a través del gateway.
* **MS-CAN** (125 kbps, pines 3 y 11): un segundo bus que algunas marcas sacan al conector, sobre todo
  Ford, Lincoln, Mercury y Mazda, para carrocería, puertas, tablero y climatización.

El vLinker FS usa comandos tipo STN para elegirlo: ``STP 53`` = ISO 15765, 11 bits, 125 kbps en MS-CAN
(la numeración de protocolos de los chips STN/OBDLink). Si el adaptador contesta ``?``, no tiene MS-CAN y
el escaneo lo dice en vez de fallar. Al terminar se vuelve siempre al protocolo que se usaba (``ATSP<n>``).

Pendiente de comprobar en el auto: que el vLinker FS acepte ``STP 53``. En Hyundai/Kia el MS-CAN no suele
estar en el conector, por eso sólo se escanea si se pide (o por defecto en las marcas de ``MS_CAN_BRANDS``).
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
    select: tuple[str, ...]          # comandos del adaptador para elegir el bus (vacío: el de siempre)


HS_CAN = BusProfile("HS-CAN", "CAN de alta velocidad (500 kbps, pines 6 y 14): el bus del OBD-II", ())
MS_CAN = BusProfile("MS-CAN", "CAN de velocidad media (125 kbps, pines 3 y 11): carrocería en Ford, Lincoln y "
                    "Mazda", ("STP53",))
BUSES: dict[BusName, BusProfile] = {"HS-CAN": HS_CAN, "MS-CAN": MS_CAN}
# Marcas que suelen tener módulos en el MS-CAN del conector: ahí se escanea también por defecto.
MS_CAN_BRANDS = {"FORD", "LINCOLN", "MERCURY", "MAZDA"}


class BusUnavailableError(AdapterError):
    """El adaptador no acepta el comando del bus (por ejemplo, un ELM327 sin MS-CAN)."""


def default_buses(make: str | None, ms_can: bool | None = None) -> list[BusName]:
    """Buses a escanear: HS-CAN siempre; MS-CAN si se pide o, sin preferencia, si la marca lo suele usar."""
    use_ms = ms_can if ms_can is not None else (make or "").upper() in MS_CAN_BRANDS
    return ["HS-CAN", "MS-CAN"] if use_ms else ["HS-CAN"]


class BusManager:
    """Elige el bus del adaptador y vuelve al protocolo original al terminar."""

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
        """Vuelve al protocolo detectado al conectar. Nunca lanza."""
        if self.current == "HS-CAN":
            return
        command = f"ATSP{self._protocol_number()}"
        try:
            self.elm.send_at(command)
        except (AdapterError, TransportTimeoutError) as exc:
            log.warning("No se pudo volver al protocolo original (%s): %s", command, exc)
        self.current = "HS-CAN"

    @contextmanager
    def use(self, bus: BusName) -> Iterator[None]:
        """``with manager.use("MS-CAN"):`` cambia de bus y al salir vuelve siempre al de siempre."""
        if bus == "HS-CAN":
            yield
            return
        self.switch(bus)
        try:
            yield
        finally:
            self.restore()
