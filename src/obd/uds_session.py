"""UDS session (ISO 14229) with a specific module, over the vLinker FS's ELM/STN.

The adapter already handles the ISO 15765-2 transport (ISO-TP): it segments and assembles long messages and
answers flow control. This class adds what is missing on top:

* **Service policy.** Each session is created with a closed list of allowed services
  (``READ_POLICY`` or ``CLEAR_POLICY``). Any other request raises ``PermissionError`` before reaching
  the bus: neither the scan nor the AI can write, open the programming session or request security
  access.
* **NRC 0x78 "response pending".** The module says it needs more time. Most ELM/STN
  firmwares keep waiting on their own and also return the final response; if only the 0x78
  arrived, it waits and repeats the request with more time (only used with services that can be repeated
  without effect: reads, session change and clearing codes).
* **TesterPresent (0x3E).** Outside the default session, the module falls back to it on its own after the
  S3 time (about 5 s) without requests. Before each request, if more than ``s3_s`` seconds went by,
  ``3E 00`` is sent to keep the session open.
* **Closing.** ``close()`` (or leaving the ``with``) always returns the module to the default session
  (``10 01``).

NRCs are described in Spanish with :func:`~vektor_obd.obd.uds_client.nrc_text`.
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
    """Allowed requests, as hexadecimal prefixes without spaces ("19", "1003"…)."""

    name: str
    allowed: frozenset[str]

    def check(self, request: str) -> None:
        if not any(request.startswith(prefix) for prefix in self.allowed):
            raise PermissionError(f"Petición {spaced(request)} bloqueada: la sesión «{self.name}» sólo permite "
                                  f"{', '.join(sorted(spaced(p) for p in self.allowed))}")

    def extended(self, name: str, extra: Iterable[str]) -> ServicePolicy:
        return ServicePolicy(name, self.allowed | frozenset(extra))


# Default session (10 01), UDS extended (10 03) and KWP2000 standard (10 81); code reads (18/19) and
# data reads (22), and TesterPresent (3E). Never the programming session (10 02) or 10 85.
READ_POLICY = ServicePolicy("sólo lectura", frozenset({"1001", "1003", "1081", "18", "19", "22", "3E"}))
# The same plus ClearDiagnosticInformation (14): clear ONE module's codes, at the user's request.
CLEAR_POLICY = READ_POLICY.extended("borrar códigos", {"14"})


def spaced(request: str) -> str:
    return " ".join(request[i:i + 2] for i in range(0, len(request), 2))


@dataclass
class UDSReply:
    """A module's response to a request: the positive one (if it arrived) or the final NRC."""

    request: str
    payloads: list[bytes]
    positive: bytes | None
    nrc: int | None
    pending: int = 0                     # how many 0x78 the module sent before answering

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
    """Physical requests to ONE module whose header (ATSH/ATCRA) is already set."""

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

    # ------------------------------------------------------------------ requests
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
            # Only "response pending" arrived: the ELM cannot listen without sending, so it is repeated.
            self.sleep(0.3)
            timeout = self.pending_timeout_s
        self._last = self.clock()
        reply = UDSReply(cleaned, payloads, positive, None if positive is not None else
                         (final[0] if final else NRC_PENDING if waiting else None), pending)
        self.trace.append(f"{spaced(cleaned)} → {reply.describe()}"
                          + (f" (tras {pending} × 0x78)" if pending and reply.ok else ""))
        return reply

    # ------------------------------------------------------------------ sessions
    def keep_alive(self) -> None:
        """TesterPresent if the session is not the default one and ``s3_s`` went by without requests."""
        if self.session != 0x01 and self.clock() - self._last >= self.s3_s:
            self.request("3E00")

    def open(self, sub: int) -> bool:
        reply = self.request(f"10{sub:02X}")
        if reply.positive is not None and reply.positive[:2] == bytes([0x50, sub]):
            self.session = sub
            return True
        return False

    def close(self) -> None:
        """Return to the default session. Never raises: it is the last thing done with the module."""
        if self.session == 0x01:
            return
        try:
            self.request("1001")
        except Exception as exc:  # noqa: BLE001 - the module returns to 10 01 on its own when S3 expires
            log.warning("Could not return to the default session: %s", exc)
        self.session = 0x01

    @contextmanager
    def in_session(self, sub: int) -> Iterator[bool]:
        """``with session.in_session(0x03) as opened:`` opens the session and always returns to 10 01 on exit."""
        opened = self.open(sub)
        try:
            yield opened
        finally:
            if opened:
                self.close()
