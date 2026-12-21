"""Fault codes from ALL modules (airbag, ABS, TPMS, body…), not just engine/emissions.

Generic OBD-II (modes 03/07/0A) only talks to the engine and transmission, so an airbag or tire
pressure warning light does not show up there: those codes live in their own module. This scanner
asks each physical CAN address with READ-ONLY services:

* UDS (ISO 14229) ``19 02 FF`` — reportDTCByStatusMask → ``59 02 <mask> [DTC(3) status]…``
  (if the mask is rejected: ``19 02 09`` / ``19 02 08``; if it says "no codes": ``19 0A``, the list of
  every supported DTC with its status, so one with an unusual status is not missed).
* KWP2000 over CAN (ISO 14230) ``18 02 FF 00`` — readDTCByStatus → ``58 <n> [DTC(2) status]…``
  (many 2010-2018 Hyundai/Kia body modules still speak KWP).
* If the module requires another session (the airbag usually does), it opens the EXTENDED session ``10 03``,
  repeats the reads and always returns to ``10 01``.

It never sends a clear (14), programming session (10 02), security access (27) or anything that writes:
``_assert_read_only`` blocks it even if someone asks for it. Clearing a module's codes is another class,
:class:`~vektor_obd.obd.module_clear.ModuleDTCClearer`, used only at the user's request.

With ``buses=["HS-CAN", "MS-CAN"]`` the scan is repeated on the connector's MS-CAN (Ford, Mazda…): see
:mod:`~vektor_obd.obd.bus_manager`. To avoid overlapping response IDs, on 11 bits
only 7x0–7x7 are asked (the response arrives at +8: 7x8–7xF).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Literal

from .bus_manager import BusManager, BusName, BusUnavailableError
from .decoders import dtc_from_bytes
from .protocol import ELM327, AdapterError, NoDataError, OBDError
from .transport import TransportTimeoutError
from .uds_client import UDSClient, nrc_text

log = logging.getLogger(__name__)

ModuleDTCState = Literal["active", "stored", "pending", "history"]
STATE_LABELS: dict[ModuleDTCState, str] = {
    "active": "Activo", "stored": "Guardado", "pending": "Pendiente", "history": "Historial",
}
SYSTEM_HINT = {"P": "tren motriz", "C": "chasis (ABS, TPMS, dirección…)",
               "B": "carrocería (airbag, luces, confort…)", "U": "red / comunicación entre módulos"}

# Known 11-bit addresses. Names without "OBD" are the manufacturer's usual ones and are shown
# as "probable": what counts is the address that answered.
KNOWN_11BIT: dict[str, str] = {
    "7E0": "Motor (ECM)", "7E1": "Transmisión (TCM)", "7E2": "Híbrido / motor eléctrico",
}
BRAND_11BIT: dict[str, dict[str, str]] = {
    "HYUNDAI": {"7D1": "ABS / ESC", "7D2": "Airbag (SRS)", "7D4": "Dirección (MDPS)", "7A0": "Carrocería (BCM)",
                "7C6": "Tablero (cluster)", "7B3": "Climatización", "7C4": "Llave inteligente / inmovilizador"},
    "FORD": {"760": "ABS", "737": "Airbag (RCM)", "726": "Carrocería (BCM)", "720": "Tablero (IPC)"},
    "TOYOTA": {"7B0": "ABS / VSC", "780": "Airbag", "7C0": "Tablero"},
    "NISSAN": {"740": "ABS", "772": "Airbag", "745": "Carrocería (BCM)", "743": "Tablero"},
    "MAZDA": {"760": "ABS", "737": "Airbag", "726": "Carrocería (BCM)", "720": "Tablero"},
}
BRAND_11BIT["KIA"] = BRAND_11BIT["HYUNDAI"]
BRAND_11BIT["GENESIS"] = BRAND_11BIT["HYUNDAI"]
BRAND_11BIT["LINCOLN"] = BRAND_11BIT["FORD"]
BRAND_11BIT["LEXUS"] = BRAND_11BIT["TOYOTA"]
BRAND_11BIT["INFINITI"] = BRAND_11BIT["NISSAN"]

KNOWN_29BIT: dict[str, str] = {"10": "Motor (ECM)", "18": "Transmisión (TCM)", "28": "ABS / VSA",
                               "53": "Airbag (SRS)", "40": "Carrocería (BCM)", "60": "Tablero",
                               "30": "Dirección (EPS)", "A0": "TPMS"}

# Quick scan: groups where nearly all safety/body modules live.
QUICK_11BIT = [f"{base + i:03X}" for base in (0x7E0, 0x7D0, 0x7A0, 0x7B0, 0x7C0) for i in range(8)] + \
    ["760", "737", "726", "720", "780", "740", "772", "745", "743", "750"]
FULL_11BIT = [f"{base + i:03X}" for base in range(0x700, 0x7F0, 0x10) for i in range(8)]
QUICK_29BIT = ["10", "11", "18", "28", "29", "30", "40", "53", "58", "60", "61", "A0", "A1", "B0", "C0", "D0"]
FULL_29BIT = [f"{i:02X}" for i in range(0x100) if i not in (0xF1, 0x33)]


@dataclass(frozen=True)
class ModuleDTC:
    code: str            # "B1620"
    ftb: int | None      # UDS failure type byte (None on KWP)
    status: int
    state: ModuleDTCState
    lamp: bool           # the module requests a warning light on
    description: str | None = None

    @property
    def label(self) -> str:
        return f"{self.code}-{self.ftb:02X}" if self.ftb else self.code

    @property
    def system(self) -> str:
        return SYSTEM_HINT[self.code[0]]


@dataclass
class ModuleScanEntry:
    tx: str
    rx: str
    name: str
    protocol: Literal["UDS", "KWP", "—"] = "—"
    dtcs: list[ModuleDTC] = field(default_factory=list)
    note: str | None = None                     # its codes could not be read: why
    trace: list[str] = field(default_factory=list)   # "19 02 FF → NRC 0x7F …" for debugging on real cars
    extended_session: bool = False              # read after opening the extended session (10 03)
    bus: BusName = "HS-CAN"                     # bus it answered on

    @property
    def read_ok(self) -> bool:
        return self.protocol != "—"

    @property
    def label(self) -> str:
        return self.name if self.protocol == "—" else f"{self.name} · {self.protocol}"


@dataclass
class ModuleScanResult:
    full: bool
    probed: int
    modules: list[ModuleScanEntry]
    seconds: float
    can_bits: int
    buses: list[BusName] = field(default_factory=lambda: ["HS-CAN"])
    notes: list[str] = field(default_factory=list)     # e.g. "MS-CAN no disponible en este adaptador"

    @property
    def dtcs(self) -> list[tuple[ModuleScanEntry, ModuleDTC]]:
        return [(m, d) for m in self.modules for d in m.dtcs]

    @property
    def lamp_on(self) -> bool:
        return any(d.lamp for _, d in self.dtcs)

    @property
    def unread(self) -> list[ModuleScanEntry]:
        """Modules that answer but whose codes could NOT be read: "no codes" would be a lie."""
        return [m for m in self.modules if not m.read_ok]

    def technical_detail(self) -> str:
        lines = [(f"Escaneo {'completo' if self.full else 'rápido'} · CAN {self.can_bits} bits · "
                  f"{' + '.join(self.buses)} · {self.probed} direcciones · {len(self.modules)} respondieron · "
                  f"{self.seconds:.0f} s")]
        lines.extend(f"Nota: {note}" for note in self.notes)
        for m in self.modules:
            bus = "" if m.bus == "HS-CAN" else f"{m.bus} "
            lines.append(f"[{bus}{m.tx}→{m.rx}] {m.name} · {m.protocol} · {len(m.dtcs)} DTC")
            lines.extend(f"    {t}" for t in m.trace)
        return "\n".join(lines)


def save_technical_detail(result: ModuleScanResult, directory: Path, keep: int = 30,
                          vehicle: str | None = None) -> Path:
    """Save the technical detail of the scan to ``<directory>/YYYYMMDD-HHMMSS.txt`` (keeps the ``keep``
    most recent): a scan done in the car can then be reviewed later without copying it by hand."""
    directory.mkdir(parents=True, exist_ok=True)
    now = datetime.now()
    path = directory / f"{now:%Y%m%d-%H%M%S}.txt"
    header = f"Vektor OBD · escaneo de módulos · {now:%Y-%m-%d %H:%M:%S}" + (f" · {vehicle}" if vehicle else "")
    path.write_text(header + "\n" + result.technical_detail() + "\n", encoding="utf-8")
    for old in sorted(directory.glob("*.txt"))[:-keep]:
        old.unlink(missing_ok=True)
    return path


# ---------------------------------------------------------------------------- decoding
def _uds_state(status: int) -> ModuleDTCState | None:
    # bit 0 testFailed, bit 1 testFailedThisOperationCycle, bit 7 warningIndicatorRequested: current fault.
    if status & 0x83:
        return "active"
    if status & 0x08:
        return "stored"
    if status & 0x04:
        return "pending"
    if status & 0x20:
        return "history"
    return None          # only "test not completed": not a fault


def decode_uds_dtcs(payload: bytes) -> list[ModuleDTC]:
    """``59 02|0A <mask> [H M L status]…`` → DTCs with a real fault (ignores "test not completed")."""
    if len(payload) < 3 or payload[0] != 0x59 or payload[1] not in (0x02, 0x0A):
        raise ValueError(f"Respuesta UDS 19 02 inválida: {payload.hex(' ')}")
    out: list[ModuleDTC] = []
    seen: set[str] = set()
    body = payload[3:]
    for i in range(0, len(body) - 3, 4):
        hi, mid, ftb, status = body[i:i + 4]
        state = _uds_state(status)
        if state is None or (hi == mid == 0):
            continue
        code = dtc_from_bytes(hi, mid)
        key = f"{code}-{ftb}"
        if key in seen:
            continue
        seen.add(key)
        out.append(ModuleDTC(code, ftb, status, state, bool(status & 0x80)))
    return out


def decode_kwp_dtcs(payload: bytes) -> list[ModuleDTC]:
    """``58 <n> [H L status]…``; status bits 5-6: 01 stored, 10 pending, 11 present; bit 7 warning light."""
    if len(payload) < 2 or payload[0] != 0x58:
        raise ValueError(f"Respuesta KWP 18 inválida: {payload.hex(' ')}")
    out: list[ModuleDTC] = []
    body = payload[2:2 + payload[1] * 3]
    for i in range(0, len(body) - 2, 3):
        hi, lo, status = body[i:i + 3]
        if hi == lo == 0:
            continue
        storage = (status >> 5) & 0x03
        state: ModuleDTCState = {3: "active", 2: "pending", 1: "stored"}.get(storage, "history")  # type: ignore[assignment]
        out.append(ModuleDTC(dtc_from_bytes(hi, lo), None, status, state, bool(status & 0x80)))
    return out


# NRCs meaning "the service exists, but not in this session / condition".
NEEDS_SESSION = {0x7E, 0x7F, 0x80, 0x22}
# Mask or sub-service rejected: try another mask.
BAD_MASK = {0x12, 0x31}

# Services the scanner NEVER sends: clear (14), reset (11), security (27), writes
# (2E/2F/3B), routines (31), downloads (34-37), communication/DTC control (28/85) and programming (10 02/85).
_FORBIDDEN_SERVICES = {"11", "14", "27", "28", "2E", "2F", "31", "34", "35", "36", "37", "3B", "3D", "85"}
# 10 01 UDS default · 10 03 UDS extended · 10 81 KWP2000 standard session (Hyundai/Kia body modules).
_ALLOWED_SESSIONS = {"1001", "1003", "1081"}
# Makes whose 2010-2018 body/safety modules usually speak KWP2000 over CAN.
KWP_BRANDS = {"HYUNDAI", "KIA", "GENESIS"}


def _assert_read_only(request: str) -> None:
    service = request[:2].upper()
    if service in _FORBIDDEN_SERVICES or (service == "10" and request.upper() not in _ALLOWED_SESSIONS):
        raise PermissionError(f"El escáner de módulos es de sólo lectura: {_spaced(request)} bloqueado")


def _spaced(request: str) -> str:
    return " ".join(request[i:i + 2] for i in range(0, len(request), 2))


def _describe(payloads: list[bytes]) -> str:
    if not payloads:
        return "sin respuesta"
    p = payloads[0]
    if len(p) >= 3 and p[0] == 0x7F:
        return nrc_text(p[2])
    text = p.hex(" ").upper()
    return text if len(text) <= 60 else text[:57] + "…"


def _single_masks(available: int) -> list[int]:
    """Masks for ``19 02`` when FF returns nothing: the module's availability mask (if not FF), confirmed or
    current fault (09) and each useful bit on its own, only those the module says it supports."""
    out: list[int] = []
    for mask in (available, 0x09, 0x08, 0x01, 0x80, 0x04, 0x20):
        mask &= available
        if mask and mask != 0xFF and mask not in out:
            out.append(mask)
    return out


def _nrc(payload: bytes, service: int) -> int | None:
    return payload[2] if len(payload) >= 3 and payload[0] == 0x7F and payload[1] == service else None


# ---------------------------------------------------------------------------- scanner
def addresses_for(can_bits: int, full: bool, make: str | None = None,
                  extra: Iterable[tuple[str, str, str]] = ()) -> list[tuple[str, str, str]]:
    """[(tx, rx, name)] to probe. ``extra`` adds the modules of a DID profile."""
    out: dict[str, tuple[str, str, str]] = {}
    if can_bits == 29:
        names = KNOWN_29BIT
        for xx in (FULL_29BIT if full else QUICK_29BIT):
            out[f"18DA{xx}F1"] = (f"18DA{xx}F1", f"18DAF1{xx}", names.get(xx, ""))
    else:
        names = {**KNOWN_11BIT, **BRAND_11BIT.get((make or "").upper(), {})}
        for tx in (FULL_11BIT if full else QUICK_11BIT):
            out[tx] = (tx, f"{int(tx, 16) + 8:03X}", names.get(tx, ""))
    for tx, rx, name in extra:
        if (len(tx) == 8) == (can_bits == 29):
            out[tx.upper()] = (tx.upper(), rx.upper(), name)
    return list(out.values())


class ModuleDTCScanner:
    """Walks physical addresses and asks each module that answers for its DTCs."""

    def __init__(self, elm: ELM327, describe: Callable[[str], str | None] | None = None) -> None:
        self.elm = elm
        self.client = UDSClient(elm, profile_name="module-scan", request_timeout_s=0.5)
        self.describe = describe
        self.make: str | None = None

    @property
    def can_bits(self) -> int:
        return 29 if self.client.is_29bit else 11

    def _ask(self, request: str, trace: list[str] | None = None) -> list[bytes]:
        _assert_read_only(request)
        try:
            response = self.elm.request(request, timeout=1.5)
            payloads = [m.payload for m in response.messages if m.payload]
            if payloads and all(_nrc(p, p[1] if len(p) > 1 else 0) == 0x78 for p in payloads):
                # "responsePending": the module asks for more time; a second round usually brings the response.
                time.sleep(0.3)
                payloads = [m.payload for m in self.elm.request(request, timeout=3.0).messages if m.payload]
        except NoDataError:
            payloads = []
        # A 0x78 followed by the real response arrives in the same read: the detail must show the real one.
        final = [p for p in payloads if _nrc(p, p[1] if len(p) > 1 else 0) != 0x78]
        payloads = final or payloads
        if trace is not None:
            trace.append(f"{_spaced(request)} → {_describe(payloads)}")
        return payloads

    @staticmethod
    def _positive(replies: list[bytes], prefix: bytes) -> bytes | None:
        return next((p for p in replies if p[:len(prefix)] == prefix), None)

    def _uds_dtcs(self, entry: ModuleScanEntry, first: list[bytes]) -> tuple[bytes | None, int | None]:
        """19 02 FF (already sent: ``first``) → other masks → 19 0A. Returns (positive response, NRC)."""
        positive = self._positive(first, b"\x59\x02")
        nrc = _nrc(first[0], 0x19) if first and positive is None else None
        if positive is None and nrc in BAD_MASK:
            for mask in ("190209", "190208"):
                replies = self._ask(mask, entry.trace)
                positive = self._positive(replies, b"\x59\x02")
                if positive is not None:
                    break
        if positive is not None and not decode_uds_dtcs(positive):
            # "No codes" with the requested mask: the full list with status lets none slip through.
            supported = self._positive(self._ask("190A", entry.trace), b"\x59\x0A")
            if supported is not None and decode_uds_dtcs(supported):
                positive = supported
            else:
                positive = self._uds_by_single_masks(entry, positive)
        return positive, nrc

    def _uds_by_single_masks(self, entry: ModuleScanEntry, empty: bytes) -> bytes:
        """Last resort when ``19 02 FF`` says "no codes" and ``19 0A`` does not exist (like Hyundai's
        airbag, which answers an empty ``59 02 89`` and ``19 0A`` → NRC 0x12): some modules only return a
        code if its status has ALL the bits of the requested mask, so FF never matches. It counts the
        codes with ``19 01`` (only for the detail) and asks with the availability mask and with each of
        its bits separately, gathering whatever appears. Returns ``empty`` if nothing does."""
        available = empty[2] if len(empty) > 2 else 0xFF
        self._ask(f"1901{available:02X}", entry.trace)
        bodies: list[bytes] = []
        for mask in _single_masks(available):
            found = self._positive(self._ask(f"1902{mask:02X}", entry.trace), b"\x59\x02")
            if found is not None and decode_uds_dtcs(found):
                bodies.append(found[3:])
        if not bodies:
            return empty
        return bytes([0x59, 0x02, available]) + b"".join(bodies)

    def _use_uds(self, entry: ModuleScanEntry, positive: bytes) -> None:
        entry.protocol = "UDS"
        entry.dtcs = decode_uds_dtcs(positive)

    def _read_in_extended_session(self, entry: ModuleScanEntry) -> bool:
        """Open the EXTENDED diagnostic session (10 03: only enables read services; never the 10 02
        programming one), repeat the UDS and KWP reads and ALWAYS return to the default session (10 01)."""
        if entry.extended_session:
            return False
        opened = self._ask("1003", entry.trace)
        if not any(p[:2] == b"\x50\x03" for p in opened):
            return False
        entry.extended_session = True
        try:
            positive, _ = self._uds_dtcs(entry, self._ask("1902FF", entry.trace))
            if positive is not None:
                self._use_uds(entry, positive)
                if not entry.dtcs:
                    self._kwp_if_it_finds_more(entry)
                return True
            return self._read_kwp(entry)
        finally:
            self._ask("1001", entry.trace)

    def _kwp_if_it_finds_more(self, entry: ModuleScanEntry) -> None:
        """UDS said "no codes": try KWP 18 in the same session and keep it only if it brings codes."""
        protocol, dtcs = entry.protocol, entry.dtcs
        if not (self._read_kwp(entry) and entry.dtcs):
            entry.protocol, entry.dtcs = protocol, dtcs

    def _read_kwp(self, entry: ModuleScanEntry) -> bool:
        # readDTCByStatus: type 02 (all identified) and 00 (stored), group FF00 (all systems).
        for request in ("1802FF00", "1800FF00"):
            replies = self._ask(request, entry.trace)
            positive = self._positive(replies, b"\x58")
            if positive is not None:
                entry.protocol = "KWP"
                entry.dtcs = decode_kwp_dtcs(positive)
                return True
            if not replies or _nrc(replies[0], 0x18) == 0x11:
                break                       # KWP 18 does not exist in this module: do not insist
        return False

    def _read_in_kwp_session(self, entry: ModuleScanEntry) -> bool:
        """Hyundai/Kia dialect: open the KWP2000 STANDARD session (10 81, read-only) and repeat the
        KWP and UDS reads. Returns with 10 01 to leave the module as it was."""
        opened = self._ask("1081", entry.trace)
        if not any(p[:2] == b"\x50\x81" for p in opened):
            return False
        try:
            if self._read_kwp(entry):
                return True
            positive, _ = self._uds_dtcs(entry, self._ask("1902FF", entry.trace))
            if positive is not None:
                self._use_uds(entry, positive)
                return True
            return False
        finally:
            self._ask("1001", entry.trace)

    def _probe(self, tx: str, rx: str, name: str, bus: BusName = "HS-CAN") -> ModuleScanEntry | None:
        self.client._set_headers(tx, rx)       # same ATSH/ATCP/ATCRA handling as the DIDs
        entry = ModuleScanEntry(tx, rx, name or f"Módulo {tx}", bus=bus)
        first = self._ask("1902FF", entry.trace)
        if not first:
            return None
        positive, nrc = self._uds_dtcs(entry, first)
        if positive is not None:
            self._use_uds(entry, positive)
        elif nrc in NEEDS_SESSION:
            self._read_in_extended_session(entry)
        if not entry.read_ok and not self._read_kwp(entry):
            # Last attempt: some modules answer "not supported" (0x11) instead of "not in this session".
            self._read_in_extended_session(entry)
        if not entry.read_ok and self.make in KWP_BRANDS:
            self._read_in_kwp_session(entry)
        if not entry.read_ok:
            entry.note = ("No se pudieron leer sus códigos (" + "; ".join(entry.trace) + "). Puede usar un "
                          "protocolo propio de la marca.")
        if self.describe is not None:
            entry.dtcs = [ModuleDTC(d.code, d.ftb, d.status, d.state, d.lamp, self.describe(d.code)) for d in entry.dtcs]
        return entry

    def read_module(self, tx: str, rx: str, name: str, bus: BusName = "HS-CAN",
                    make: str | None = None) -> ModuleScanEntry | None:
        """Read the codes of ONE module again (e.g. after clearing them). None if it does not answer."""
        self.make = (make or "").upper() or None
        with self.elm.transport.exclusive():
            try:
                with BusManager(self.elm).use(bus):
                    return self._probe(tx, rx, name, bus)
            finally:
                if self.elm.transport.is_open:
                    self.client.restore_defaults()

    def scan(self, full: bool = False, make: str | None = None, extra: Iterable[tuple[str, str, str]] = (),
             progress: Callable[[int, int, str], None] | None = None,
             cancelled: Callable[[], bool] | None = None,
             buses: Sequence[BusName] = ("HS-CAN",)) -> ModuleScanResult:
        if not self.client.is_can:
            raise AdapterError("El escaneo de módulos necesita un auto con bus CAN (2008 en adelante en EE. UU.)")
        self.make = (make or "").upper() or None
        notes: list[str] = []
        plan: list[tuple[BusName, list[tuple[str, str, str]]]] = []
        for bus in dict.fromkeys(buses):
            if bus == "MS-CAN" and self.can_bits == 29:
                notes.append("MS-CAN no se escaneó: este auto usa direcciones de 29 bits en el bus principal")
                continue
            plan.append((bus, addresses_for(11 if bus == "MS-CAN" else self.can_bits, full, make,
                                            extra if bus == "HS-CAN" else ())))
        total = sum(len(targets) for _, targets in plan)
        started = time.monotonic()
        found: list[ModuleScanEntry] = []
        probed = 0
        scanned: list[BusName] = []
        manager = BusManager(self.elm)
        with self.elm.transport.exclusive():
            try:
                for bus, targets in plan:
                    try:
                        with manager.use(bus):
                            scanned.append(bus)
                            for tx, rx, name in targets:
                                if cancelled is not None and cancelled():
                                    break
                                if progress is not None:
                                    progress(probed, total, tx if bus == "HS-CAN" else f"{tx} ({bus})")
                                probed += 1
                                try:
                                    entry = self._probe(tx, rx, name, bus)
                                except (OBDError, TransportTimeoutError, ValueError) as exc:
                                    log.debug("Module %s %s: %s", bus, tx, exc)
                                    continue
                                if entry is not None:
                                    found.append(entry)
                    except BusUnavailableError as exc:
                        notes.append(f"{bus} no se escaneó: {exc}")
            finally:
                if self.elm.transport.is_open:
                    self.client.restore_defaults()
        if progress is not None:
            progress(total, total, "")
        return ModuleScanResult(full, probed, found, time.monotonic() - started, self.can_bits, scanned, notes)
