"""Sesión UDS (ISO 14229) con un módulo concreto, sobre el ELM/STN del vLinker FS.

El adaptador ya se encarga del transporte ISO 15765-2 (ISO-TP): segmenta y arma los mensajes largos y
contesta el control de flujo. Esta clase agrega lo que falta encima:

* **Política de servicios.** Cada sesión se crea con una lista cerrada de servicios permitidos
  (``READ_POLICY`` o ``CLEAR_POLICY``). Cualquier otra petición lanza ``PermissionError`` antes de salir
  al bus: ni el escaneo ni la IA pueden escribir, abrir la sesión de programación o pedir acceso de
  seguridad.
* **NRC 0x78 «respuesta pendiente».** El módulo avisa que necesita más tiempo. La mayoría de los
  firmwares ELM/STN siguen esperando solos y devuelven también la respuesta final; si sólo llegó el
  0x78, se espera y se repite la petición con más tiempo (sólo se usa con servicios que se pueden repetir
  sin efecto: lecturas, cambio de sesión y borrado de códigos).
* **TesterPresent (0x3E).** Fuera de la sesión por defecto, el módulo vuelve solo a ella si pasa el
  tiempo S3 (unos 5 s) sin peticiones. Antes de cada petición, si pasaron más de ``s3_s`` segundos, se
  envía ``3E 00`` para mantener la sesión abierta.
* **Cierre.** ``close()`` (o salir del ``with``) devuelve siempre el módulo a la sesión por defecto
  (``10 01``).

Los NRC se describen en español con :func:`~vektor_obd.obd.uds_client.nrc_text`.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

from .protocol import ELM327, NoDataError
from .uds_client import NRC_PENDING, nrc_text

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ServicePolicy:
    """Peticiones permitidas, como prefijos hexadecimales sin espacios («19», «1003»…)."""

    name: str
    allowed: frozenset[str]

    def check(self, request: str) -> None:
        if not any(request.startswith(prefix) for prefix in self.allowed):
            raise PermissionError(f"Petición {spaced(request)} bloqueada: la sesión «{self.name}» sólo permite "
                                  f"{', '.join(sorted(spaced(p) for p in self.allowed))}")

    def extended(self, name: str, extra: Iterable[str]) -> ServicePolicy:
        return ServicePolicy(name, self.allowed | frozenset(extra))


# Sesión por defecto (10 01), extendida UDS (10 03) y estándar KWP2000 (10 81); lecturas de códigos (18/19) y
# de datos (22), y TesterPresent (3E). Nunca la sesión de programación (10 02) ni la 10 85.
READ_POLICY = ServicePolicy("sólo lectura", frozenset({"1001", "1003", "1081", "18", "19", "22", "3E"}))
# Lo mismo más ClearDiagnosticInformation (14): borrar los códigos de UN módulo, a pedido del usuario.
CLEAR_POLICY = READ_POLICY.extended("borrar códigos", {"14"})


def spaced(request: str) -> str:
    return " ".join(request[i:i + 2] for i in range(0, len(request), 2))


@dataclass
class UDSReply:
    """Respuesta de un módulo a una petición: la positiva (si llegó) o el NRC final."""

    request: str
    payloads: list[bytes]
    positive: bytes | None
    nrc: int | None
    pending: int = 0                     # cuántos 0x78 mandó el módulo antes de contestar

    @property
    def ok(self) -> bool:
        return self.positive is not None

    def describe(self) -> str:
        if self.positive is not None:
            text = self.positive.hex(" ").upper()
            return text if len(text) <= 60 else text[:57] + "…"
        if self.nrc is not None:
            return nrc_text(self.nrc)
        return "sin respuesta"


@dataclass
class UDSSession:
    """Peticiones físicas a UN módulo cuyo header (ATSH/ATCRA) ya está puesto."""

    elm: ELM327
    policy: ServicePolicy = READ_POLICY
    timeout_s: float = 1.5
    pending_timeout_s: float = 5.0
    max_pending: int = 5
    s3_s: float = 2.0
    trace: list[str] = field(default_factory=list)
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    session: int = 0x01
    _last: float = field(default=0.0, init=False)

    # ------------------------------------------------------------------ peticiones
    def _send(self, request: str, timeout: float) -> list[bytes]:
        try:
            return [m.payload for m in self.elm.request(request, timeout=timeout).messages if m.payload]
        except NoDataError:
            return []

    def request(self, request: str) -> UDSReply:
        cleaned = request.replace(" ", "").upper()
        self.policy.check(cleaned)
        if not cleaned.startswith("3E"):
            self.keep_alive()
        sid = int(cleaned[:2], 16)
        pending = 0
        timeout = self.timeout_s
        while True:
            payloads = self._send(cleaned, timeout)
            positive = next((p for p in payloads if p[0] == sid + 0x40), None)
            negatives = [p[2] for p in payloads if len(p) >= 3 and p[0] == 0x7F and p[1] == sid]
            final = [code for code in negatives if code != NRC_PENDING]
            waiting = negatives.count(NRC_PENDING)
            pending += waiting
            if positive is not None or final or not waiting or pending > self.max_pending:
                break
            # Sólo llegó «respuesta pendiente»: el ELM no puede escuchar sin enviar, así que se repite.
            self.sleep(0.3)
            timeout = self.pending_timeout_s
        self._last = self.clock()
        reply = UDSReply(cleaned, payloads, positive, None if positive is not None else
                         (final[0] if final else NRC_PENDING if waiting else None), pending)
        self.trace.append(f"{spaced(cleaned)} → {reply.describe()}"
                          + (f" (tras {pending} × 0x78)" if pending and reply.ok else ""))
        return reply

    # ------------------------------------------------------------------ sesiones
    def keep_alive(self) -> None:
        """TesterPresent si la sesión no es la por defecto y pasó el tiempo ``s3_s`` sin peticiones."""
        if self.session != 0x01 and self.clock() - self._last >= self.s3_s:
            self.request("3E00")

    def open(self, sub: int) -> bool:
        reply = self.request(f"10{sub:02X}")
        if reply.positive is not None and reply.positive[:2] == bytes([0x50, sub]):
            self.session = sub
            return True
        return False

    def close(self) -> None:
        """Vuelve a la sesión por defecto. Nunca lanza: es lo último que se hace con el módulo."""
        if self.session == 0x01:
            return
        try:
            self.request("1001")
        except Exception as exc:  # noqa: BLE001 - el módulo vuelve solo a 10 01 al vencer S3
            log.warning("No se pudo volver a la sesión por defecto: %s", exc)
        self.session = 0x01

    @contextmanager
    def in_session(self, sub: int) -> Iterator[bool]:
        """``with session.in_session(0x03) as opened:`` abre la sesión y al salir vuelve siempre a 10 01."""
        opened = self.open(sub)
        try:
            yield opened
        finally:
            if opened:
                self.close()
