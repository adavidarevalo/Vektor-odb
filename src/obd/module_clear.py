"""Borrar los códigos de UN módulo (airbag, ABS, carrocería…) con ClearDiagnosticInformation (0x14).

Es la única escritura que hace la app en los módulos, y sólo a pedido del usuario con confirmación. Lo que
NO hace: abrir la sesión de programación (10 02), pedir acceso de seguridad (27), escribir datos (2E),
accionar componentes (2F) ni correr rutinas (31). La política de la sesión (:data:`CLEAR_POLICY`) los
bloquea aunque alguien los pida.

Flujo para un módulo ya leído por el escaneo:

1. Header físico del módulo (ATSH/ATCRA) y, si contestó por MS-CAN, cambio de bus.
2. UDS ``14 FF FF FF`` (todos los grupos) o KWP2000 ``14 FF 00``. Respuesta positiva: ``54``.
3. Si el módulo pide otra sesión (NRC 0x7E/0x7F/0x80), abre la extendida ``10 03`` (UDS) o la estándar
   ``10 81`` (KWP de Hyundai/Kia), repite el borrado y vuelve a ``10 01``.
4. Vuelve a leer los códigos del módulo. Si alguno aparece de nuevo enseguida, la falla sigue presente:
   el resultado lo dice en vez de dar el borrado por bueno.

Un módulo cuyos códigos no se pudieron leer («NO LEÍDO») no se borra: no se borra a ciegas.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field

from .bus_manager import BusManager
from .module_scan import KNOWN_11BIT, ModuleDTC, ModuleDTCScanner, ModuleScanEntry
from .protocol import ELM327, AdapterError
from .uds_client import UDSClient, nrc_text
from .uds_session import CLEAR_POLICY, UDSReply, UDSSession

log = logging.getLogger(__name__)

# NRC que significan «el servicio existe, pero no en esta sesión».
_NEEDS_SESSION = {0x7E, 0x7F, 0x80}
UDS_CLEAR_ALL = "14FFFFFF"
KWP_CLEAR_ALL = "14FF00"


def _is_airbag(entry: ModuleScanEntry) -> bool:
    name = entry.name.upper()
    return "AIRBAG" in name or "SRS" in name or "RCM" in name


def clear_warnings(entry: ModuleScanEntry) -> list[str]:
    """Avisos para mostrar ANTES de confirmar el borrado (también los usa la línea de comandos)."""
    warnings: list[str] = []
    active = [d.label for d in entry.dtcs if d.state == "active"]
    if active:
        warnings.append(f"Falla presente ahora: {', '.join(active)}. Si no se reparó, el código vuelve enseguida y el "
                        "testigo se enciende de nuevo.")
    if _is_airbag(entry):
        warnings.append("Airbag: borra sólo después de reparar. Con el código borrado y la falla presente, el "
                        "airbag podría no funcionar en un choque. Llave en ON, motor apagado y nadie en los asientos.")
    if entry.tx.upper() in KNOWN_11BIT or entry.tx.upper()[4:6] in {"10", "18"}:
        warnings.append("Es el motor o la transmisión: además se reinician los monitores de emisiones (no pasaría "
                        "una verificación hasta completar un ciclo de manejo).")
    warnings.append("Haz el borrado con el motor apagado y la llave en ON (muchos módulos lo rechazan en marcha).")
    return warnings


@dataclass
class ModuleClearResult:
    module: str
    tx: str
    bus: str
    accepted: bool                         # el módulo confirmó el borrado (0x54)
    before: list[ModuleDTC]
    after: ModuleScanEntry | None          # relectura posterior (None si ya no contestó)
    message: str
    trace: list[str] = field(default_factory=list)

    @property
    def remaining(self) -> list[ModuleDTC]:
        return list(self.after.dtcs) if self.after is not None else []

    @property
    def cleared(self) -> list[str]:
        """Códigos que estaban antes y ya no aparecen."""
        left = {d.label for d in self.remaining}
        return [d.label for d in self.before if d.label not in left]

    @property
    def returned(self) -> list[str]:
        """Códigos que siguen (o volvieron enseguida) después del borrado: la falla está presente."""
        before = {d.label for d in self.before}
        return [d.label for d in self.remaining if d.label in before] if self.accepted else []


class ModuleDTCClearer:
    """Borra los códigos de un módulo del escaneo y los vuelve a leer."""

    def __init__(self, elm: ELM327, describe: Callable[[str], str | None] | None = None) -> None:
        self.elm = elm
        self.describe = describe
        self.client = UDSClient(elm, profile_name="module-clear", request_timeout_s=0.5)

    def _clear(self, entry: ModuleScanEntry, session: UDSSession) -> UDSReply:
        request = KWP_CLEAR_ALL if entry.protocol == "KWP" else UDS_CLEAR_ALL
        reply = session.request(request)
        if reply.ok or reply.nrc not in _NEEDS_SESSION:
            return reply
        with session.in_session(0x81 if entry.protocol == "KWP" else 0x03) as opened:
            if opened:
                reply = session.request(request)
        return reply

    def clear(self, entry: ModuleScanEntry, make: str | None = None) -> ModuleClearResult:
        if not entry.read_ok:
            raise AdapterError(f"{entry.name}: sus códigos no se pudieron leer; no se borra a ciegas")
        if not self.client.is_can:
            raise AdapterError("Borrar códigos de módulos necesita un auto con bus CAN")
        session = UDSSession(self.elm, CLEAR_POLICY, timeout_s=2.0)
        scanner = ModuleDTCScanner(self.elm, self.describe)
        scanner.make = (make or "").upper() or None
        after: ModuleScanEntry | None = None
        with self.elm.transport.exclusive():
            try:
                with BusManager(self.elm).use(entry.bus):
                    self.client._set_headers(entry.tx, entry.rx)
                    reply = self._clear(entry, session)
                    if reply.ok:
                        after = scanner._probe(entry.tx, entry.rx, entry.name, entry.bus)
            finally:
                if self.elm.transport.is_open:
                    self.client.restore_defaults()
        trace = session.trace + ([f"Relectura: {t}" for t in after.trace] if after is not None else [])
        result = ModuleClearResult(entry.name, entry.tx, entry.bus, reply.ok, list(entry.dtcs), after, "", trace)
        result.message = self._message(result, reply)
        log.info("Borrado de %s (%s %s): %s", entry.name, entry.bus, entry.tx, result.message)
        return result

    @staticmethod
    def _message(result: ModuleClearResult, reply: UDSReply) -> str:
        if not result.accepted:
            if reply.nrc == 0x22:
                return (f"{result.module} rechazó el borrado: {nrc_text(0x22)}. Apaga el motor, deja la llave en ON "
                        "y vuelve a intentarlo.")
            if reply.nrc is not None:
                return f"{result.module} rechazó el borrado: {nrc_text(reply.nrc)}."
            return f"{result.module} no contestó al borrado."
        if result.after is None:
            return f"{result.module} confirmó el borrado, pero no contestó a la relectura: vuelve a escanear."
        if result.returned:
            return (f"{result.module} borró los códigos, pero {', '.join(result.returned)} volvió enseguida: la falla "
                    "sigue presente. Repárala antes de volver a borrar.")
        if result.remaining:
            return (f"{result.module} borró los códigos; ahora reporta {', '.join(d.label for d in result.remaining)}.")
        cleared = result.cleared
        return (f"{result.module}: códigos borrados ({', '.join(cleared)}) y la relectura no muestra ninguno."
                if cleared else f"{result.module}: no tenía códigos; la relectura sigue sin ninguno.")
