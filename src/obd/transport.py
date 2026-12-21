"""Serial transport layer to the vLinker FS (ELM327 interpreter over USB).

Responsibilities:
  * Port detection with priority for Ubuntu: /dev/vlinker (udev rule), /dev/serial/by-id,
    /dev/ttyUSB*, /dev/ttyACM*; on other platforms it uses serial.tools.list_ports.
  * Thread-safe command→response exchange (RLock), reading up to the '>' prompt.
  * Translation of system errors into exceptions with actionable messages
    (dialout group, brltty, busy port, USB disconnection).
"""

from __future__ import annotations

import errno
import glob
import logging
import os
import re
import sys
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

import serial
from serial.tools import list_ports

from ..config import LINUX_PORT_GLOBS, SERIAL_BY_ID_DIR, VLINKER_SYMLINK, SerialConfig

log = logging.getLogger(__name__)

PROMPT = b">"
LATE_REPLY_S = 0.05        # margin for a response that arrived right after the timeout
RESYNC_TIMEOUT_S = 1.0     # wait for the prompt after interrupting a hung command
MonitorEnd = Literal["stopped", "max_duration", "adapter_prompt"]

# VID:PID of USB-serial bridges used by ELM327/vLinker adapters.
_KNOWN_USB_BRIDGES: dict[tuple[int, int], str] = {
    (0x0403, 0x6001): "FTDI FT232R",
    (0x0403, 0x6015): "FTDI FT230X",
    (0x1A86, 0x7523): "QinHeng CH340",
    (0x1A86, 0x55D4): "QinHeng CH9102",
    (0x10C4, 0xEA60): "Silicon Labs CP210x",
    (0x067B, 0x2303): "Prolific PL2303",
}


class TransportError(Exception):
    """Generic transport error."""


class AdapterNotFoundError(TransportError):
    pass


class PortPermissionError(TransportError):
    pass


class PortBusyError(TransportError):
    pass


class TransportDisconnectedError(TransportError):
    """The USB device disappeared or stopped responding at operating system level."""


class TransportTimeoutError(TransportError):
    def __init__(self, message: str, partial: str = "") -> None:
        super().__init__(message)
        self.partial = partial


def _brltty_installed() -> bool:
    return any(Path(p).exists() for p in ("/usr/bin/brltty", "/usr/sbin/brltty", "/lib/udev/rules.d/85-brltty.rules"))


def permission_hint(port: str) -> str:
    user = os.environ.get("USER", "$USER")
    return (
        f"Sin permisos para abrir {port}.\n"
        f"  1) Agrega tu usuario al grupo dialout:  sudo usermod -aG dialout {user}\n"
        "  2) Cierra sesión y vuelve a entrar (o ejecuta: newgrp dialout) y verifica con: groups\n"
        "  3) Si el puerto aparece y desaparece, brltty lo está capturando:\n"
        "       sudo systemctl stop brltty-udev.service && sudo systemctl mask brltty-udev.service\n"
        "     (o desinstálalo si no usas lector braille: sudo apt remove brltty)"
    )


def not_found_hint() -> str:
    if sys.platform == "win32":
        return (
            "No se encontró ningún adaptador serie (puertos COM).\n"
            "  • Verifica el cable USB y abre el Administrador de dispositivos → Puertos (COM y LPT).\n"
            "  • Si el vLinker aparece con un signo de advertencia, instala el driver del chip USB-serie (FTDI o CH340).\n"
            "  • Usa --port COM3 (el número que muestre Windows) para indicar el puerto manualmente."
        )
    if sys.platform == "darwin":
        return (
            "No se encontró ningún adaptador serie (/dev/cu.usbserial*, /dev/cu.usbmodem*).\n"
            "  • Verifica el cable USB y revisa:  ls /dev/cu.*\n"
            "  • Si no aparece, instala el driver del chip USB-serie (FTDI o CH340) y vuelve a conectar.\n"
            "  • Usa --port /dev/cu.usbserial-XXXX para indicar el puerto manualmente."
        )
    lines = [
        "No se encontró ningún adaptador serie (/dev/vlinker, /dev/ttyUSB*, /dev/ttyACM*).",
        "  • Verifica el cable USB y revisa:  dmesg | tail -n 20",
        "  • Usa --port /dev/ttyUSB0 para indicar el puerto manualmente.",
    ]
    if sys.platform.startswith("linux") and _brltty_installed():
        lines.append(
            "  • brltty está instalado: en Ubuntu suele 'robar' adaptadores CH340/FTDI. "
            "Desactívalo con: sudo systemctl mask brltty-udev.service && sudo apt remove brltty"
        )
    return "\n".join(lines)


@dataclass(frozen=True)
class PortCandidate:
    device: str
    description: str
    score: int

    def __str__(self) -> str:
        return f"{self.device} ({self.description})"


def detect_ports() -> list[PortCandidate]:
    """List candidate ports sorted by likelihood of being the vLinker FS."""
    found: dict[str, PortCandidate] = {}

    def add(device: str, description: str, score: int) -> None:
        key = os.path.realpath(device)
        current = found.get(key)
        # Keep the "nicest" name (symlink) but with the best score.
        if current is None or score > current.score:
            found[key] = PortCandidate(device, description, score)

    if sys.platform.startswith("linux"):
        if os.path.exists(VLINKER_SYMLINK):
            add(VLINKER_SYMLINK, "symlink udev vLinker", 100)
        if os.path.isdir(SERIAL_BY_ID_DIR):
            for entry in sorted(os.listdir(SERIAL_BY_ID_DIR)):
                lower = entry.lower()
                if "vlinker" in lower or "vgate" in lower:
                    add(os.path.join(SERIAL_BY_ID_DIR, entry), entry, 90)

    for info in list_ports.comports():
        device = info.device
        if device.startswith("/dev/ttyS"):  # internal UARTs, never the adapter
            continue
        # macOS publishes each port twice: /dev/tty.* waits for the DCD signal on open (it may hang)
        # and /dev/cu.* does not. Only cu.* is used; the Mac's internal Bluetooth/debug ports are not the adapter.
        if device.startswith(("/dev/tty.", "/dev/cu.Bluetooth", "/dev/cu.debug")):
            continue
        text = f"{info.description or ''} {info.manufacturer or ''} {info.product or ''}".strip()
        score = 20
        if info.vid is not None and info.pid is not None and (info.vid, info.pid) in _KNOWN_USB_BRIDGES:
            score = 70
            text = text or _KNOWN_USB_BRIDGES[(info.vid, info.pid)]
        if "vlinker" in text.lower() or "vgate" in text.lower():
            score = 85
        elif "ttyUSB" in device:
            score = max(score, 50)
        elif "ttyACM" in device:
            score = max(score, 40)
        elif device.startswith(("/dev/cu.usbserial", "/dev/cu.wchusbserial")):
            score = max(score, 50)
        elif device.startswith("/dev/cu.usbmodem"):
            score = max(score, 40)
        add(device, text or "puerto serie", score)

    if sys.platform.startswith("linux"):
        for pattern in LINUX_PORT_GLOBS:
            for device in sorted(glob.glob(pattern)):
                add(device, "puerto USB-serie", 30)

    return sorted(found.values(), key=lambda c: (-c.score, c.device))


def auto_select_port() -> str:
    candidates = detect_ports()
    if not candidates:
        raise AdapterNotFoundError(not_found_hint())
    log.debug("Candidate ports: %s", ", ".join(map(str, candidates)))
    return candidates[0].device


class Recorder(Protocol):
    def record(self, command: str, response: str) -> None: ...


class Transport(ABC):
    """Common interface for the real and the simulated transport."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.recorder: Recorder | None = None     # bench mode: records each command and its response
        self._desynced = False                    # the last command timed out without the prompt arriving

    @property
    @abstractmethod
    def name(self) -> str: ...

    @abstractmethod
    def open(self) -> None: ...

    @abstractmethod
    def close(self) -> None: ...

    @property
    @abstractmethod
    def is_open(self) -> bool: ...

    @abstractmethod
    def _discard_input(self) -> None: ...

    @abstractmethod
    def _write(self, data: bytes) -> None: ...

    @abstractmethod
    def _read_until_prompt(self, timeout: float) -> bytes: ...

    @abstractmethod
    def _read_line(self, timeout: float) -> bytes | None:
        """A line without CR; b">" if the prompt arrived; None if `timeout` expired without a complete line."""

    @contextmanager
    def exclusive(self) -> Iterator[None]:
        """Reserve the port for a sequence of commands (e.g. ATSH…22xxxx…restore).

        The lock is reentrant: `exchange()` inside the block does not deadlock, but the SessionLogger
        thread waits until the sequence ends, so it never sees someone else's header."""
        with self._lock:
            yield

    def _resync(self) -> None:
        """Recover the prompt if the previous command timed out.

        The adapter may still be busy with that command. In that state, the next thing it receives only
        interrupts it (STOPPED) and is lost: if it was an ATSH, the header would keep pointing at another module.
        It is interrupted with a space and not a CR, because a CR with the adapter already idle repeats the last
        command; the space, on the other hand, is ignored."""
        if not self._desynced:
            return
        self._desynced = False
        try:
            self._read_until_prompt(LATE_REPLY_S)     # did the response arrive late and is it already free?
            return
        except TransportTimeoutError:
            pass
        self._write(b" ")
        try:
            self._read_until_prompt(RESYNC_TIMEOUT_S)
        except TransportTimeoutError:
            log.warning("The adapter did not return the prompt after interrupting the previous command")

    def monitor(
        self,
        command: str,
        on_line: Callable[[str], None],
        stop: threading.Event,
        max_duration_s: float,
        poll_s: float = 0.1,
    ) -> MonitorEnd:
        """Run a continuous monitoring command (ATMA, ATMR…) and pass each line to `on_line`.

        Ends when `stop` is set, when `max_duration_s` expires or when the adapter returns the
        prompt on its own (BUFFER FULL). To interrupt, it sends a CR —any byte stops the
        ELM327 monitor— and consumes everything up to the prompt, leaving the port in sync."""
        with self._lock:
            if not self.is_open:
                raise TransportDisconnectedError("El transporte está cerrado")
            self._resync()
            self._discard_input()
            self._write(command.encode("ascii") + b"\r")
            started = time.monotonic()
            reason: MonitorEnd = "stopped"
            while True:
                if stop.is_set():
                    break
                if time.monotonic() - started >= max_duration_s:
                    reason = "max_duration"
                    break
                line = self._read_line(poll_s)
                if line is None:
                    continue
                if line == PROMPT:
                    return "adapter_prompt"
                text = line.replace(b"\x00", b"").decode("ascii", errors="replace").strip()
                if text and text.upper().replace(" ", "") != command.upper().replace(" ", ""):
                    on_line(text)
            # Any byte stops the monitor. Careful: a CR with the adapter already at the prompt repeats the
            # last command, so it is only sent if the monitor is still active.
            self._write(b"\r")
            try:
                tail = self._read_until_prompt(2.0).decode("ascii", errors="replace")
            except TransportTimeoutError:
                self._desynced = True
                tail = ""
            for text in re.split(r"[\r\n]+", tail):
                text = text.strip()
                if text and text.upper() not in {"STOPPED", command.upper()}:
                    on_line(text)
            return reason

    def exchange(self, command: str, timeout: float) -> str:
        """Send `command` + CR and return the text received up to the '>' prompt (not included)."""
        with self._lock:
            if not self.is_open:
                raise TransportDisconnectedError("El transporte está cerrado")
            self._resync()
            self._discard_input()
            started = time.monotonic()
            try:
                self._write(command.encode("ascii") + b"\r")
                raw = self._read_until_prompt(timeout)
            except TransportTimeoutError:
                self._desynced = True
                raise
            text = raw.replace(b"\x00", b"").decode("ascii", errors="replace")
            log.debug("TX %-8s RX %r (%.0f ms)", command, text, (time.monotonic() - started) * 1000)
            if self.recorder is not None:
                self.recorder.record(command, text)
            return text

    def __enter__(self) -> Transport:
        self.open()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class SerialTransport(Transport):
    """pyserial transport to the vLinker FS USB."""

    def __init__(self, port: str | None, config: SerialConfig) -> None:
        super().__init__()
        self._requested_port = port
        self._config = config
        self._serial: serial.Serial | None = None
        self.port: str | None = port
        self._rx = bytearray()

    @property
    def name(self) -> str:
        return f"{self.port or '?'} @ {self._config.baudrate} bps"

    @property
    def is_open(self) -> bool:
        return self._serial is not None and self._serial.is_open

    def open(self) -> None:
        self._desynced = False
        port = self._requested_port or auto_select_port()
        self.port = port
        try:
            self._serial = serial.Serial(
                port=port,
                baudrate=self._config.baudrate,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
                timeout=self._config.read_timeout_s,
                write_timeout=self._config.write_timeout_s,
                exclusive=True if sys.platform.startswith("linux") else None,
            )
        except PermissionError as exc:
            raise PortPermissionError(permission_hint(port)) from exc
        except serial.SerialException as exc:
            code = getattr(exc, "errno", None)
            message = str(exc)
            if code == errno.EACCES or "Permission denied" in message:
                raise PortPermissionError(permission_hint(port)) from exc
            if code == errno.ENOENT or "No such file" in message:
                raise AdapterNotFoundError(f"El puerto {port} no existe.\n{not_found_hint()}") from exc
            if code == errno.EBUSY or "busy" in message.lower() or "exclusively lock" in message:
                raise PortBusyError(
                    f"El puerto {port} está ocupado por otro proceso (¿ModemManager, screen, otra instancia?).\n"
                    f"  Revisa con: sudo lsof {port}"
                ) from exc
            raise TransportError(f"No se pudo abrir {port}: {message}") from exc
        # The vLinker's FTDI may emit garbage when enumerating: flush both buffers.
        time.sleep(0.1)
        self._serial.reset_input_buffer()
        self._serial.reset_output_buffer()
        log.info("Port opened: %s", self.name)

    def close(self) -> None:
        if self._serial is not None:
            try:
                self._serial.close()
            except (OSError, serial.SerialException):
                pass
            self._serial = None

    def _require(self) -> serial.Serial:
        if self._serial is None or not self._serial.is_open:
            raise TransportDisconnectedError("Puerto serie cerrado")
        return self._serial

    def _discard_input(self) -> None:
        self._rx.clear()
        try:
            self._require().reset_input_buffer()
        except (OSError, serial.SerialException) as exc:
            raise TransportDisconnectedError(f"Adaptador desconectado: {exc}") from exc

    def _write(self, data: bytes) -> None:
        try:
            port = self._require()
            port.write(data)
            port.flush()
        except serial.SerialTimeoutException as exc:
            raise TransportTimeoutError("Timeout escribiendo en el puerto serie") from exc
        except (OSError, serial.SerialException) as exc:
            raise TransportDisconnectedError(f"Adaptador desconectado al escribir: {exc}") from exc

    def _read_line(self, timeout: float) -> bytes | None:
        port = self._require()
        deadline = time.monotonic() + timeout
        try:
            while True:
                cr = self._rx.find(b"\r")
                gt = self._rx.find(PROMPT)
                if gt != -1 and (cr == -1 or gt < cr):
                    del self._rx[: gt + 1]
                    return PROMPT
                if cr != -1:
                    line = bytes(self._rx[:cr]).strip(b"\n")
                    del self._rx[: cr + 1]
                    if line:
                        return line
                    continue
                if time.monotonic() >= deadline:
                    return None
                chunk = port.read(port.in_waiting or 1)
                if chunk:
                    self._rx.extend(chunk)
                    if len(self._rx) > 65536:  # safeguard: a line is never this long
                        self._rx.clear()
        except (OSError, serial.SerialException) as exc:
            raise TransportDisconnectedError(f"Adaptador desconectado al leer: {exc}") from exc

    def _read_until_prompt(self, timeout: float) -> bytes:
        port = self._require()
        buffer = bytearray(self._rx)
        self._rx.clear()
        deadline = time.monotonic() + timeout
        if PROMPT in buffer:
            return bytes(buffer[: buffer.rindex(PROMPT)])
        try:
            while time.monotonic() < deadline:
                chunk = port.read(port.in_waiting or 1)
                if chunk:
                    buffer.extend(chunk)
                    if PROMPT in chunk:
                        return bytes(buffer[: buffer.rindex(PROMPT)])
        except (OSError, serial.SerialException) as exc:
            raise TransportDisconnectedError(f"Adaptador desconectado al leer: {exc}") from exc
        raise TransportTimeoutError(
            f"Sin prompt '>' tras {timeout:.1f}s", partial=buffer.decode("ascii", errors="replace")
        )
