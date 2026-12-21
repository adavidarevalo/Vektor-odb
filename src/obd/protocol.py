"""ELM327 interpreter (vLinker FS): AT initialization, response parsing and ISO-TP assembly.

It always works with headers on (ATH1) and spaces (ATS1) to:
  * tell which ECU answered (7E8 engine, 7E9 transmission, 18DAF110...),
  * see the ISO-TP PCI and assemble multiframe deterministically (VIN, long DTC lists).
The parser also accepts the headerless format ("014 / 0: .. / 1: ..") for robustness.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from ..config import SerialConfig
from ..models.vehicle import ProtocolInfo
from .transport import Transport, TransportTimeoutError

log = logging.getLogger(__name__)


class OBDError(Exception):
    """OBD/ELM327-level error."""


class NoDataError(OBDError):
    """The ECU did not answer the request (PID not supported or engine off)."""


class UnableToConnectError(OBDError):
    """The ELM327 cannot talk to any ECU (ignition off / protocol not detected)."""


class AdapterError(OBDError):
    """The interpreter returned an error (?, CAN ERROR, BUFFER FULL, STOPPED...)."""


class ISOTPError(OBDError):
    pass


_NO_DATA = ("NO DATA",)
_UNABLE = ("UNABLE TO CONNECT", "BUS INIT: ...ERROR", "BUS INIT:...ERROR", "BUS ERROR")
_ADAPTER_ERRORS = ("CAN ERROR", "BUFFER FULL", "STOPPED", "FB ERROR", "DATA ERROR", "<DATA ERROR",
                   "RX ERROR", "<RX ERROR", "LV RESET", "ACT ALERT", "ERR")
_HEX_RE = re.compile(r"^[0-9A-F]+$")
_FRAME_INDEX_RE = re.compile(r"^([0-9A-F]):(.*)$")

# Priority for choosing the "main response": the engine ECU.
_PREFERRED_ECUS = ("7E8", "18DAF110", "10")

# ATDPN → standard description (in case ATDP is not available on some clone).
PROTOCOL_NAMES: dict[str, str] = {
    "1": "SAE J1850 PWM (41.6 kbaud)",
    "2": "SAE J1850 VPW (10.4 kbaud)",
    "3": "ISO 9141-2 (5 baud init)",
    "4": "ISO 14230-4 KWP (5 baud init)",
    "5": "ISO 14230-4 KWP (fast init)",
    "6": "ISO 15765-4 (CAN 11/500)",
    "7": "ISO 15765-4 (CAN 29/500)",
    "8": "ISO 15765-4 (CAN 11/250)",
    "9": "ISO 15765-4 (CAN 29/250)",
    "A": "SAE J1939 (CAN 29/250)",
}


@dataclass(frozen=True)
class ECUMessage:
    ecu: str
    payload: bytes

    @property
    def hex(self) -> str:
        return self.payload.hex(" ").upper()


@dataclass
class OBDResponse:
    command: str
    raw: str
    messages: list[ECUMessage] = field(default_factory=list)

    def matching(self, mode: int, pid: int | None = None) -> list[ECUMessage]:
        """Positive messages (mode + 0x40) for the given PID, discarding 7F negative responses."""
        response_mode = mode + 0x40
        out = []
        for msg in self.messages:
            p = msg.payload
            if not p or p[0] != response_mode:
                continue
            if pid is not None and (len(p) < 2 or p[1] != pid):
                continue
            out.append(msg)
        return out

    def primary(self, mode: int, pid: int | None = None) -> ECUMessage:
        candidates = self.matching(mode, pid)
        if not candidates:
            raise NoDataError(f"Sin respuesta positiva a {self.command} (raw={self.raw.strip()!r})")
        for preferred in _PREFERRED_ECUS:
            for msg in candidates:
                if msg.ecu == preferred:
                    return msg
        return min(candidates, key=lambda m: m.ecu)


# ---------------------------------------------------------------------------- parsing
def _clean_lines(raw: str) -> list[str]:
    lines: list[str] = []
    for line in re.split(r"[\r\n]+", raw):
        line = line.strip()
        if not line:
            continue
        if line.startswith("SEARCHING"):
            line = line.split("...", 1)[1].strip() if "..." in line else ""
        if line.startswith("BUS INIT:") and line.endswith("OK"):
            continue
        if line:
            lines.append(line)
    return lines


def check_errors(raw: str) -> None:
    upper = raw.upper()
    for line in _clean_lines(upper):
        if line in _NO_DATA:
            raise NoDataError("NO DATA")
        if any(line.startswith(token) for token in _UNABLE):
            raise UnableToConnectError(line)
        if line == "?":
            raise AdapterError("Comando no reconocido por el intérprete (?)")
        if any(line.startswith(token) or line.endswith(token) for token in _ADAPTER_ERRORS):
            raise AdapterError(line)


def isotp_assemble(frames: list[bytes]) -> list[bytes]:
    """Assemble ISO 15765-2 CAN frames (with PCI) from ONE ECU into one or more complete messages."""
    messages: list[bytes] = []
    i = 0
    while i < len(frames):
        frame = frames[i]
        if not frame:
            i += 1
            continue
        pci_type = frame[0] >> 4
        if pci_type == 0x0:  # Single Frame
            length = frame[0] & 0x0F
            if length == 0 or length > len(frame) - 1:
                raise ISOTPError(f"Single Frame con longitud inválida: {frame.hex(' ')}")
            messages.append(bytes(frame[1 : 1 + length]))
            i += 1
        elif pci_type == 0x1:  # First Frame
            if len(frame) < 2:
                raise ISOTPError("First Frame truncado")
            total = ((frame[0] & 0x0F) << 8) | frame[1]
            data = bytearray(frame[2:])
            expected_seq = 1
            i += 1
            while len(data) < total:
                if i >= len(frames):
                    raise ISOTPError(f"Mensaje multiframe incompleto: {len(data)}/{total} bytes")
                cf = frames[i]
                if not cf or cf[0] >> 4 != 0x2:
                    raise ISOTPError(f"Se esperaba Consecutive Frame, llegó {cf.hex(' ')}")
                seq = cf[0] & 0x0F
                if seq != expected_seq:
                    raise ISOTPError(f"Secuencia ISO-TP inválida: esperada {expected_seq}, recibida {seq}")
                data.extend(cf[1:])
                expected_seq = (expected_seq + 1) & 0x0F
                i += 1
            messages.append(bytes(data[:total]))
        elif pci_type == 0x3:  # Flow Control (should not be seen as a response): ignore
            i += 1
        else:
            raise ISOTPError(f"PCI desconocido o Consecutive Frame huérfano: {frame.hex(' ')}")
    return messages


def _assemble_legacy(frames: list[bytes]) -> bytes:
    """Join multi-line J1850/ISO9141/KWP responses (without ISO-TP)."""
    if len(frames) == 1:
        return frames[0]
    first = frames[0]
    if first and first[0] == 0x49 and all(len(f) >= 3 for f in frames):
        # Mode 09: [49, PID, message number, 4 data bytes]; sort by message number.
        ordered = sorted(frames, key=lambda f: f[2])
        return bytes([0x49, first[1]]) + b"".join(f[3:] for f in ordered)
    return first + b"".join(f[1:] for f in frames[1:])


def parse_response(command: str, raw: str, protocol_number: str, headers_on: bool) -> OBDResponse:
    """Turn the ELM327 text into already assembled messages per ECU."""
    check_errors(raw)
    lines = _clean_lines(raw.upper())
    number = protocol_number.upper()
    is_can = number in {"6", "7", "8", "9", "A", "B", "C"}
    header_hex_len = 8 if number in {"7", "9", "A"} else 3

    response = OBDResponse(command=command, raw=raw)

    if headers_on:
        per_ecu: dict[str, list[bytes]] = {}
        order: list[str] = []
        for line in lines:
            compact = line.replace(" ", "")
            if not _HEX_RE.match(compact):
                log.debug("Line ignored (not hex): %r", line)
                continue
            if is_can:
                if len(compact) <= header_hex_len:
                    continue
                ecu, data_hex = compact[:header_hex_len], compact[header_hex_len:]
            else:
                if len(compact) < 8:  # at least 3 header bytes + 1 checksum byte
                    continue
                ecu = compact[4:6]  # header byte 3 = source address (10 = engine)
                data_hex = compact[6:-2]  # strip header and checksum
            if len(data_hex) % 2:
                log.debug("Line with odd length ignored: %r", line)
                continue
            if ecu not in per_ecu:
                per_ecu[ecu] = []
                order.append(ecu)
            per_ecu[ecu].append(bytes.fromhex(data_hex))
        for ecu in order:
            frames = per_ecu[ecu]
            if is_can:
                for payload in isotp_assemble(frames):
                    response.messages.append(ECUMessage(ecu, payload))
            else:
                response.messages.append(ECUMessage(ecu, _assemble_legacy(frames)))
        return response

    # Headers off: "41 0C 1A F8" or "014 / 0: ... / 1: ...".
    expected_len: int | None = None
    indexed: list[bytes] = []
    for line in lines:
        compact = line.replace(" ", "")
        indexed_match = _FRAME_INDEX_RE.match(compact)
        if indexed_match and _HEX_RE.match(indexed_match.group(2) or "0"):
            indexed.append(bytes.fromhex(indexed_match.group(2)))
        elif len(compact) == 3 and _HEX_RE.match(compact):
            expected_len = int(compact, 16)
        elif _HEX_RE.match(compact) and len(compact) % 2 == 0:
            response.messages.append(ECUMessage("UNK", bytes.fromhex(compact)))
    if indexed:
        payload = b"".join(indexed)
        response.messages.append(ECUMessage("UNK", payload[:expected_len] if expected_len else payload))
    return response


# ---------------------------------------------------------------------------- interpreter
class ELM327:
    """High-level session with an ELM327 interpreter (vLinker FS)."""

    def __init__(self, transport: Transport, config: SerialConfig) -> None:
        self.transport = transport
        self.config = config
        self.protocol: ProtocolInfo | None = None
        self._headers_on = True

    # --- AT -----------------------------------------------------------------------------
    def send_at(self, command: str, timeout: float | None = None, expect_ok: bool = False) -> str:
        raw = self.transport.exchange(command, timeout or self.config.command_timeout_s)
        lines = [ln for ln in _clean_lines(raw) if ln.upper().replace(" ", "") != command.upper().replace(" ", "")]
        text = "\n".join(lines).strip()
        if text == "?":
            raise AdapterError(f"{command}: comando no soportado por el adaptador")
        if expect_ok and "OK" not in text.upper():
            raise AdapterError(f"{command}: respuesta inesperada {text!r}")
        return text

    def read_voltage(self) -> float | None:
        text = self.send_at("ATRV")
        match = re.search(r"(\d+(?:\.\d+)?)\s*V?", text)
        return float(match.group(1)) if match else None

    def initialize(self) -> ProtocolInfo:
        """ATZ, ATE0, ATL0, ATS1, ATH1, ATAT1, ATSP0, AT RV, protocol search and AT DP/DPN."""
        try:
            banner = self.send_at("ATZ", timeout=self.config.reset_timeout_s)
        except TransportTimeoutError:
            # Some firmwares do not resend the prompt after ATZ if there was garbage in the buffer.
            banner = self.send_at("ATZ", timeout=self.config.reset_timeout_s)
        self.send_at("ATE0", expect_ok=True)
        self.send_at("ATL0", expect_ok=True)
        self.send_at("ATS1", expect_ok=True)
        self.send_at("ATH1", expect_ok=True)
        self._headers_on = True
        try:
            self.send_at("ATAT1", expect_ok=True)  # adaptive timing
        except AdapterError:
            log.debug("ATAT1 not supported; continuing with fixed timing")
        self.send_at("ATSP0", expect_ok=True)

        version = self.send_at("ATI") or (banner.splitlines()[-1] if banner else "")
        try:
            description: str | None = self.send_at("AT@1")
        except AdapterError:
            description = None
        voltage = self.read_voltage()

        # Force the automatic protocol search with the first real request.
        raw = self.transport.exchange("0100", self.config.protocol_search_timeout_s)
        check_errors(raw)

        dp = self.send_at("ATDP")
        dpn = self.send_at("ATDPN").upper().strip()
        auto = dpn.startswith("A")
        number = dpn[1:] if auto else dpn
        number = number[:1] or "0"
        desc = dp.replace("AUTO,", "").strip() or PROTOCOL_NAMES.get(number, f"Protocolo {number}")

        self.protocol = ProtocolInfo(
            elm_version=version.strip(),
            adapter_description=description,
            protocol_number=number,
            description=desc,
            auto_detected=auto,
            voltage=voltage,
        )
        # Check that the parser understands this protocol's format.
        parse_response("0100", raw, number, self._headers_on)
        log.info("Protocol detected: %s (%s)", desc, number)
        return self.protocol

    # --- OBD ----------------------------------------------------------------------------
    def request(self, command: str, timeout: float | None = None) -> OBDResponse:
        if self.protocol is None:
            raise OBDError("ELM327 no inicializado: llama a initialize() primero")
        raw = self.transport.exchange(command, timeout or self.config.command_timeout_s)
        return parse_response(command, raw, self.protocol.protocol_number, self._headers_on)

    def query(self, mode: int, pid: int | None = None, extra: bytes = b"", timeout: float | None = None) -> OBDResponse:
        command = f"{mode:02X}" + ("" if pid is None else f"{pid:02X}") + extra.hex().upper()
        return self.request(command, timeout)

    def close(self) -> None:
        try:
            if self.transport.is_open:
                self.transport.exchange("ATPC", 1.0)  # close the protocol to release the bus
        except Exception:  # noqa: BLE001 - best-effort close, the port may no longer exist
            pass
        self.transport.close()
