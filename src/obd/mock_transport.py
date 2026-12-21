"""Simulador de vLinker FS + ECUs para desarrollar sin vehículo (`--mock`).

Emula el intérprete ELM327 a nivel de texto (eco, ATL, ATS, ATH, búsqueda de protocolo,
SEARCHING..., NO DATA) y las ECUs a nivel ISO-TP (Single/First/Consecutive Frames con
cabeceras CAN de 11 o 29 bits y relleno). Así, todo el stack real (protocol → discovery →
decoders → servicios) se ejercita exactamente igual que con el carro.

Perfiles:
  sedan-i4-map  2.0 L I4, CAN 11/500, sensor MAP (sin MAF), un solo banco, sin PID A6
                → odómetro estimado con 0131 + base; sin DTCs.
  suv-v6-reparado  el mismo SUV tras reparar la fuga (trims normales, sólo P0171 permanente).
  suv-v6-maf    3.5 L V6, CAN 29/500, MAF, Banco 1/2, temp. de aceite, odómetro 01A6,
                MIL encendida con P0171/P0174 (almacenados), P0442 (pendiente),
                P0171 (permanente), freeze frame y una TCM que también responde.

Fase 4 (ver mock_bus.py): módulos ficticios ECM/TCM/IPC con DIDs Mode 22 (respuestas 62,
NRC 7F y NO DATA), ATSH/ATCP/ATCRA/ATCF/ATCM/ATAR, y tráfico CAN para ATMA con el límite de
ancho de banda real (BUFFER FULL si no se filtra).

Fallas simulables (para probar el cierre limpio de sesiones):
  usb         a los N segundos el "USB" desaparece (TransportDisconnectedError)
  engine-off  a los N segundos las ECUs dejan de responder (NO DATA)
"""

from __future__ import annotations

import math
import random
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Literal

from .decoders import dtc_to_bytes, vin_check_digit
from .mock_bus import BUS, BusMonitor, MockModule, module_for_rx, module_for_tx
from .mode06 import SUPPORT_MIDS, encode_mode06_record
from .transport import Transport, TransportDisconnectedError

MockFault = Literal["none", "usb", "engine-off"]


# ---------------------------------------------------------------------------- simulación física
@dataclass
class SimState:
    t: float
    speed: float
    rpm: float
    tps: float
    load: float
    map_kpa: float
    maf: float
    ect: float
    iat: float
    oil: float
    fuel_level: float
    voltage: float
    stft_b1: float
    stft_b2: float
    o2_phase: float
    distance_km: float


def _simulate(t: float, displacement_l: float, rng: random.Random) -> SimState:
    # Ciclo de manejo de 90 s: paradas en semáforo, aceleración y crucero.
    raw_speed = 55.0 + 55.0 * math.sin(2 * math.pi * t / 90.0)
    speed = 0.0 if raw_speed < 6 else raw_speed + rng.uniform(-0.8, 0.8)
    accel = 55.0 * (2 * math.pi / 90.0) * math.cos(2 * math.pi * t / 90.0)
    if speed == 0.0:
        rpm = 720.0 + rng.uniform(-25, 25)
    else:
        gear = min(6, 1 + int(speed / 24))
        rpm = 1100.0 + (speed - (gear - 1) * 24) * 75.0 / gear ** 0.3 + rng.uniform(-30, 30)
    tps = max(0.0, min(100.0, 11.0 + max(0.0, accel) * 9.0 + speed * 0.12 + rng.uniform(-0.5, 0.5)))
    load = max(15.0, min(100.0, 18.0 + tps * 0.75))
    map_kpa = max(25.0, min(101.0, 28.0 + load * 0.7))
    maf = rpm * displacement_l * 0.85 * (map_kpa / 101.3) * 1.184 / 120.0
    ect = min(90.0, 38.0 + t * 0.9) + rng.uniform(-0.3, 0.3)
    return SimState(
        t=t, speed=speed, rpm=rpm, tps=tps, load=load, map_kpa=map_kpa, maf=maf, ect=ect,
        iat=29.0 + rng.uniform(-0.5, 0.5), oil=max(30.0, ect - 6.0), fuel_level=max(5.0, 63.0 - t * 0.003),
        voltage=14.15 + rng.uniform(-0.08, 0.08), stft_b1=rng.uniform(-3.5, 3.5), stft_b2=rng.uniform(-3.5, 3.5),
        o2_phase=math.sin(t * 7.0), distance_km=t * 0.012,
    )


# ---------------------------------------------------------------------------- codificación inversa
def _u8(v: float) -> bytes:
    return bytes([max(0, min(255, round(v)))])


def _u16(v: float) -> bytes:
    return max(0, min(0xFFFF, round(v))).to_bytes(2, "big")


_STATUS = {0x03}
_PCT = {0x04, 0x11, 0x2F, 0x45, 0x49, 0x4C}
_TEMP = {0x05, 0x0F, 0x46, 0x5C}
_TRIM = {0x06, 0x07, 0x08, 0x09}
_RAW8 = {0x0B, 0x0D, 0x33}
_RAW16 = {0x1F, 0x21, 0x31}
_O2 = set(range(0x14, 0x1C))


def encode_pid(pid: int, value: float) -> bytes:
    if pid in _STATUS:
        return bytes([max(0, min(255, int(value))), 0x00])
    if pid in _PCT:
        return _u8(value * 255.0 / 100.0)
    if pid in _TEMP:
        return _u8(value + 40)
    if pid in _TRIM:
        return _u8(value * 128.0 / 100.0 + 128)
    if pid in _RAW8:
        return _u8(value)
    if pid in _RAW16:
        return _u16(value)
    if pid in _O2:
        return _u8(value * 200.0) + b"\x80"
    if pid == 0x0C:
        return _u16(value * 4)
    if pid == 0x0E:
        return _u8((value + 64.0) * 2)
    if pid == 0x10:
        return _u16(value * 100)
    if pid == 0x42:
        return _u16(value * 1000)
    if pid == 0x43:
        return _u16(value * 255.0 / 100.0)
    if pid == 0x44:
        return _u16(value * 32768.0)
    if pid == 0x5E:
        return _u16(value * 20)
    if pid == 0xA6:
        return max(0, round(value * 10)).to_bytes(4, "big")
    raise ValueError(f"El simulador no sabe codificar el PID {pid:02X}")


# ---------------------------------------------------------------------------- perfiles
ValueFn = Callable[[SimState], float]


def _make_vin(template: str) -> str:
    """Inserta el dígito verificador correcto en la posición 9 de una plantilla de VIN."""
    return template[:8] + vin_check_digit(template[:8] + "0" + template[9:]) + template[9:]


@dataclass
class MockProfile:
    key: str
    label: str
    vin: str
    protocol_number: str
    protocol_description: str
    ecm_header: str
    tcm_header: str | None
    pad_byte: int | None
    displacement_l: float
    pids: dict[int, ValueFn]
    readiness: tuple[int, int, int]  # bytes B, C, D de 0101 (A se calcula con los DTCs)
    ecu_name: str
    tcm_pids: dict[int, ValueFn] = field(default_factory=dict)
    stored: list[str] = field(default_factory=list)
    pending: list[str] = field(default_factory=list)
    permanent: list[str] = field(default_factory=list)
    freeze_frame: dict[int, float] = field(default_factory=dict)
    # Mode 06: (MID, TID, UASID, valor, mínimo, máximo) en crudo de 16 bits.
    mode06: list[tuple[int, int, int, int, int, int]] = field(default_factory=list)

    @property
    def can_bits(self) -> int:
        return 29 if self.protocol_number in {"7", "9"} else 11


def _loop_status(s: SimState) -> float:
    if s.ect < 70.0:
        return 0x01
    return 0x04 if s.tps > 70.0 else 0x02


_COMMON_PIDS: dict[int, ValueFn] = {
    0x03: _loop_status,
    0x04: lambda s: s.load,
    0x05: lambda s: s.ect,
    0x06: lambda s: s.stft_b1,
    0x0C: lambda s: s.rpm,
    0x0D: lambda s: s.speed,
    0x0E: lambda s: 8.0 + s.rpm / 320.0,
    0x0F: lambda s: s.iat,
    0x11: lambda s: s.tps,
    0x14: lambda s: 0.45 + 0.4 * s.o2_phase,
    0x15: lambda s: 0.68,
    0x1F: lambda s: s.t,
    0x21: lambda s: 0.0,
    0x2F: lambda s: s.fuel_level,
    0x33: lambda s: 101.0,
    0x42: lambda s: s.voltage,
    0x43: lambda s: s.load * 0.9,
    0x44: lambda s: 1.0,
    0x45: lambda s: max(0.0, s.tps - 8.0),
    0x46: lambda s: 24.0,
    0x49: lambda s: s.tps * 0.9,
    0x4C: lambda s: s.tps,
}

PROFILES: dict[str, MockProfile] = {
    "sedan-i4-map": MockProfile(
        key="sedan-i4-map",
        label="Sedán 2.0 L I4 con sensor MAP (CAN 11-bit)",
        vin=_make_vin("1HGCV2F30LA012345"),
        protocol_number="6",
        protocol_description="ISO 15765-4 (CAN 11/500)",
        ecm_header="7E8",
        tcm_header=None,
        pad_byte=None,
        displacement_l=2.0,
        pids={
            **_COMMON_PIDS,
            0x07: lambda s: 2.3,
            0x0B: lambda s: s.map_kpa,
            0x31: lambda s: 4821.0 + s.distance_km,
        },
        readiness=(0x07, 0xE5, 0x04),
        ecu_name="ECM-EngineControl",
    ),
    "suv-v6-maf": MockProfile(
        key="suv-v6-maf",
        label="SUV 3.5 L V6 con MAF, Banco 1/2 y DTCs activos (CAN 29-bit)",
        vin=_make_vin("5FNYF6H50KB054321"),
        protocol_number="7",
        protocol_description="ISO 15765-4 (CAN 29/500)",
        ecm_header="18DAF110",
        tcm_header="18DAF118",
        pad_byte=0x55,
        displacement_l=3.5,
        pids={
            **_COMMON_PIDS,
            # Fuga de vacío post-MAF: muy pobre en ralentí (aire no medido pesa más con poco flujo),
            # mejora bajo carga. Ambos bancos → P0171 + P0174.
            0x06: lambda s: s.stft_b1 + (7.5 if s.speed == 0.0 else 0.5),
            0x07: lambda s: 10.9,
            0x08: lambda s: s.stft_b2 + (6.5 if s.speed == 0.0 else 0.0),
            0x09: lambda s: 9.8,
            0x10: lambda s: s.maf,
            0x18: lambda s: 0.45 - 0.38 * s.o2_phase,
            0x19: lambda s: 0.71,
            0x31: lambda s: 312.0 + s.distance_km,
            0x5C: lambda s: s.oil,
            0x5E: lambda s: s.maf / 14.7 / 745.0 * 3600.0,
            0xA6: lambda s: 84213.4 + s.distance_km,
        },
        tcm_pids={0x05: lambda s: s.ect - 12.0, 0x0D: lambda s: s.speed},
        readiness=(0x07, 0xE5, 0x05),
        ecu_name="ECM-EngineControl",
        stored=["P0171", "P0174"],
        pending=["P0442"],
        permanent=["P0171"],
        freeze_frame={0x04: 38.0, 0x05: 88.0, 0x06: 9.4, 0x07: 14.8, 0x0C: 2140.0, 0x0D: 72.0, 0x0F: 31.0,
                      0x10: 21.5, 0x11: 18.0},
    ),
}

# El mismo SUV después de reparar la fuga de vacío: trims normales, DTCs almacenados borrados y el
# P0171 permanente todavía presente (se borra solo cuando el monitor corre y pasa). Sirve para
# probar el comparador de sesiones "antes vs. después".
_SUV = PROFILES["suv-v6-maf"]
PROFILES["suv-v6-reparado"] = replace(
    _SUV,
    key="suv-v6-reparado",
    label="SUV 3.5 L V6 después de reparar la fuga de vacío (CAN 29-bit)",
    pids={**_SUV.pids,
          0x06: lambda s: s.stft_b1 + 0.8, 0x07: lambda s: 2.3,
          0x08: lambda s: s.stft_b2 + 0.5, 0x09: lambda s: 1.6},
    stored=[], pending=[], permanent=["P0171"], freeze_frame={},
)

def _s16(value: int) -> int:
    """Entero con signo → crudo de 16 bits (complemento a 2) para UASIDs con signo."""
    return value & 0xFFFF


# Mode 06 del SUV con la fuga de vacío: fallos incipientes que todavía no encienden un DTC propio.
_SUV_MODE06 = [
    (0x01, 0x05, 0x10, 72, 0, 160),             # O2 B1S1: conmutación rico→pobre 72 ms (límite 160)
    (0x01, 0x06, 0x10, 98, 0, 160),
    (0x05, 0x05, 0x10, 148, 0, 160),            # O2 B2S1: 148 ms, a 7.5 % del límite → sensor lento
    (0x05, 0x06, 0x10, 121, 0, 160),
    (0x21, 0x80, 0x20, 120, 0, 160),            # catalizador B1: índice 0.469 (máx 0.625)
    (0x22, 0x80, 0x20, 151, 0, 160),            # catalizador B2: 0.590, a 5.6 % del límite
    (0x35, 0x80, 0x9C, _s16(120), _s16(-500), _s16(500)),   # VVT B1: 1.2° (±5°)
    (0x3B, 0x80, 0x29, 1800, 0, 1400),          # EVAP 0.040": 450 Pa/s > 350 → fuera (P0442)
    (0x3C, 0x80, 0x29, 0, 0, 0),                # EVAP 0.020": no completada
    (0x41, 0x81, 0x14, 7, 2, 12),               # calentador O2 B1S1: 7 Ω (2-12)
    (0x81, 0x80, 0xAF, _s16(2300), _s16(-2500), _s16(2500)),  # combustible B1: +23 % (±25 %)
    (0xA2, 0x0B, 0x24, 0, 0, 0xFFFF),           # fallas de encendido cil. 1: 0
    (0xA4, 0x0B, 0x24, 12, 0, 0xFFFF),          # cil. 3: 12 cuentas (EWMA) sin DTC todavía
    (0xA4, 0x0C, 0x24, 3, 0, 0xFFFF),
]
PROFILES["suv-v6-maf"].mode06 = list(_SUV_MODE06)
PROFILES["suv-v6-reparado"].mode06 = [
    (0x01, 0x05, 0x10, 70, 0, 160), (0x01, 0x06, 0x10, 95, 0, 160),
    (0x05, 0x05, 0x10, 101, 0, 160), (0x05, 0x06, 0x10, 99, 0, 160),
    (0x21, 0x80, 0x20, 118, 0, 160), (0x22, 0x80, 0x20, 149, 0, 160),   # el catalizador B2 sigue cerca
    (0x35, 0x80, 0x9C, _s16(90), _s16(-500), _s16(500)),
    (0x3B, 0x80, 0x29, 640, 0, 1400), (0x3C, 0x80, 0x29, 0, 0, 0),
    (0x41, 0x81, 0x14, 7, 2, 12),
    (0x81, 0x80, 0xAF, _s16(250), _s16(-2500), _s16(2500)),
    (0xA2, 0x0B, 0x24, 0, 0, 0xFFFF), (0xA4, 0x0B, 0x24, 0, 0, 0xFFFF), (0xA4, 0x0C, 0x24, 0, 0, 0xFFFF),
]
PROFILES["sedan-i4-map"].mode06 = [
    (0x01, 0x05, 0x10, 64, 0, 160), (0x01, 0x06, 0x10, 77, 0, 160),
    (0x21, 0x80, 0x20, 64, 0, 160),
    (0x3B, 0x80, 0x29, 510, 0, 1400),
    (0x41, 0x81, 0x14, 6, 2, 12),
    (0xA2, 0x0B, 0x24, 0, 0, 0xFFFF), (0xA3, 0x0B, 0x24, 0, 0, 0xFFFF),
]

DEFAULT_PROFILE = "sedan-i4-map"


def _bitmap(supported: set[int], base: int) -> bytes:
    value = 0
    for i in range(32):
        pid = base + i + 1
        if pid == base + 0x20:
            if any(p > base + 0x20 for p in supported):
                value |= 1
        elif pid in supported:
            value |= 1 << (31 - i)
    return value.to_bytes(4, "big")


def _bitmap_chain_available(supported: set[int], base: int) -> bool:
    return base == 0 or any(p > base for p in supported)


# ---------------------------------------------------------------------------- transporte simulado
class MockTransport(Transport):
    def __init__(
        self,
        profile: str = DEFAULT_PROFILE,
        fault: MockFault = "none",
        fault_after_s: float = 30.0,
        latency_s: float = 0.008,
        seed: int = 1979,
    ) -> None:
        super().__init__()
        if profile not in PROFILES:
            raise ValueError(f"Perfil simulado desconocido: {profile}. Opciones: {', '.join(PROFILES)}")
        self.profile = PROFILES[profile]
        self._sessions: dict[str, int] = {}       # sesión de diagnóstico por módulo (10 01 / 10 03)
        self._cleared: set[str] = set()           # módulos cuyos códigos se borraron (14) en esta conexión
        self.fault = fault
        self.fault_after_s = fault_after_s
        self.latency_s = latency_s
        self._rng = random.Random(seed)
        self._open = False
        self._pending = b""
        self._t0 = time.monotonic()
        self._reset_state()

    def _reset_state(self) -> None:
        self.echo = True
        self.linefeeds = False
        self.spaces = True
        self.headers = False
        self.connected = False
        self.show_dlc = False
        self.sh: str | None = None  # header de petición fijado con ATSH (None = funcional por defecto)
        self.cp = "18"              # prioridad 29-bit (ATCP)
        self.cra: str | None = None
        self.cf: int | None = None
        self.cm: int | None = None
        self.bus = "HS-CAN"         # STP 53 → "MS-CAN"; ATSP vuelve al HS-CAN
        self._monitor: BusMonitor | None = None
        self._next_frame: tuple[float, int, bytes] | None = None
        self._lines: deque[bytes] = deque()

    @property
    def name(self) -> str:
        return f"simulador vLinker FS [{self.profile.key}]"

    @property
    def is_open(self) -> bool:
        return self._open

    def open(self) -> None:
        self._open = True
        self._t0 = time.monotonic()

    def close(self) -> None:
        self._open = False

    def _discard_input(self) -> None:
        self._pending = b""
        self._lines.clear()

    def _elapsed(self) -> float:
        return time.monotonic() - self._t0

    def _fault_active(self, kind: MockFault) -> bool:
        return self.fault == kind and self._elapsed() >= self.fault_after_s

    def _write(self, data: bytes) -> None:
        if self._fault_active("usb"):
            self._open = False
            raise TransportDisconnectedError("[Errno 5] Input/output error (USB desconectado - simulado)")
        command = data.decode("ascii").strip().upper().replace(" ", "")
        if self._monitor is not None:
            # Cualquier byte detiene ATMA; el adaptador vuelve al prompt.
            self._monitor = None
            self._next_frame = None
            self._pending = b"\r>"
            return
        if command == "ATMA":
            extended = self.profile.can_bits == 29
            self._monitor = BusMonitor(
                BUS.get(self.profile.key, []), lambda t: _simulate(t, self.profile.displacement_l, self._rng),
                extended, self.cra, self.cf, self.cm, self._elapsed(), self._rng)
            self._lines.clear()
            if self.echo:
                self._lines.append(data.strip())
            return
        body = self._handle(command)
        eol = "\r\n" if self.linefeeds else "\r"
        prefix = f"{data.decode('ascii').strip()}{eol}" if self.echo else ""
        text = prefix + eol.join(body) + eol + eol + ">"
        self._pending = text.encode("ascii")

    def _read_line(self, timeout: float) -> bytes | None:
        if self._lines:
            return self._lines.popleft()
        monitor = self._monitor
        if monitor is None:
            if self._pending:
                text, self._pending = self._pending, b""
                for chunk in text.replace(b"\n", b"").split(b"\r"):
                    if chunk.strip():
                        self._lines.append(b">" if chunk.strip() == b">" else chunk.strip())
                return self._lines.popleft() if self._lines else None
            time.sleep(timeout)
            return None
        if self._next_frame is None:
            self._next_frame = monitor.next_frame(self._elapsed())
            if self._next_frame is None:  # el filtro no deja pasar nada
                time.sleep(timeout)
                return None
        emit, can_id, payload = self._next_frame
        wait = emit - self._elapsed()
        if wait > timeout:
            time.sleep(timeout)
            return None
        if wait > 0:
            time.sleep(wait)
        self._next_frame = None
        if monitor.buffer_full:
            self._monitor = None
            self._lines.extend([b"BUFFER FULL", b">"])
        return self._monitor_line(can_id, payload, monitor.extended).encode("ascii")

    def _monitor_line(self, can_id: int, payload: bytes, extended: bool) -> str:
        sep = " " if self.spaces else ""
        if extended:
            raw = f"{can_id:08X}"
            header = sep.join(raw[i : i + 2] for i in range(0, 8, 2)) if self.headers else ""
        else:
            header = f"{can_id:03X}" if self.headers else ""
        parts = [p for p in (header, f"{len(payload):X}" if self.show_dlc else "",
                             sep.join(f"{b:02X}" for b in payload)) if p]
        return sep.join(parts)

    def _read_until_prompt(self, timeout: float) -> bytes:
        time.sleep(self.latency_s)
        if self._lines:
            joined = b"\r".join(self._lines)
            self._lines.clear()
            self._pending = joined + b"\r" + self._pending

        out = self._pending
        self._pending = b""
        return out[: out.rindex(b">")] if b">" in out else out

    # --- intérprete ----------------------------------------------------------------------
    def _handle(self, cmd: str) -> list[str]:
        if cmd.startswith("AT"):
            return self._handle_at(cmd[2:])
        if cmd.startswith("ST"):
            # Comandos STN del vLinker FS: STP 53 = MS-CAN 11 bits 125 kbps; otro STP vuelve al HS-CAN.
            if cmd.startswith("STP"):
                self.bus = "MS-CAN" if cmd[3:] == "53" else "HS-CAN"
            return ["OK"]
        if not cmd or any(c not in "0123456789ABCDEF" for c in cmd) or len(cmd) % 2:
            return ["?"]
        lines: list[str] = []
        if not self.connected:
            lines.append("SEARCHING...")
            self.connected = True
        lines.extend(self._handle_obd(bytes.fromhex(cmd)))
        return lines

    def _handle_at(self, at: str) -> list[str]:
        running = not self._fault_active("engine-off")
        if at == "Z":
            self._reset_state()
            return ["", "ELM327 v2.3"]
        if at == "I":
            return ["ELM327 v2.3"]
        if at == "@1":
            return ["vLinker FS USB (Vektor simulator)"]
        if at == "RV":
            return [f"{(self._simulate().voltage if running else 12.4):.1f}V"]
        if at == "DP":
            return [f"AUTO, {self.profile.protocol_description}" if self.connected else "AUTO"]
        if at == "DPN":
            return [f"A{self.profile.protocol_number}" if self.connected else "A0"]
        flags = {"E0": ("echo", False), "E1": ("echo", True), "L0": ("linefeeds", False), "L1": ("linefeeds", True),
                 "S0": ("spaces", False), "S1": ("spaces", True), "H0": ("headers", False), "H1": ("headers", True)}
        if at in flags:
            attr, value = flags[at]
            setattr(self, attr, value)
            return ["OK"]
        if at.startswith(("SP", "TP")):
            self.connected = False
            self.bus = "HS-CAN"
            return ["OK"]
        if at in ("D0", "D1"):
            self.show_dlc = at == "D1"
            return ["OK"]
        if at.startswith("SH") and len(at) in (5, 8, 10):
            self.sh = at[2:]
            return ["OK"]
        if at.startswith("CP") and len(at) == 4:
            self.cp = at[2:]
            return ["OK"]
        if at == "CRA" or at == "AR":
            self.cra = None
            if at == "AR":
                self.cf = self.cm = None
            return ["OK"]
        if at.startswith("CRA"):
            self.cra = at[3:]
            return ["OK"]
        if at.startswith(("CF", "CM")):
            number = int(at[2:], 16)
            if at.startswith("CF"):
                self.cf = number
            else:
                self.cm = number
            return ["OK"]
        if at in {"D", "PC", "AT0", "AT1", "AT2", "CAF0", "CAF1", "M0", "M1"} or at.startswith(("ST", "FC")):
            return ["OK"]
        return ["?"]

    def _simulate(self) -> SimState:
        return _simulate(self._elapsed(), self.profile.displacement_l, self._rng)

    def _handle_obd(self, request: bytes) -> list[str]:
        if self._fault_active("engine-off"):
            return ["NO DATA"]
        mode = request[0]
        pid = request[1] if len(request) > 1 else None
        profile = self.profile
        replies: list[tuple[str, bytes]] = []
        state = self._simulate()

        if mode == 0x01 and pid is not None:
            ecm = self._mode01(profile.pids, pid, state, readiness=True)
            if ecm is not None:
                replies.append((profile.ecm_header, ecm))
            if profile.tcm_header and profile.tcm_pids:
                tcm = self._mode01(profile.tcm_pids, pid, state, readiness=False)
                if tcm is not None:
                    replies.append((profile.tcm_header, tcm))
        elif mode == 0x02 and pid is not None and profile.stored and profile.freeze_frame:
            frame_no = request[2] if len(request) > 2 else 0
            if frame_no == 0:
                if pid == 0x00:
                    supported = set(profile.freeze_frame) | {0x02}
                    replies.append((profile.ecm_header, bytes([0x42, 0x00, 0x00]) + _bitmap(supported, 0x00)))
                elif pid == 0x02:
                    replies.append((profile.ecm_header, bytes([0x42, 0x02, 0x00]) + dtc_to_bytes(profile.stored[0])))
                elif pid in profile.freeze_frame:
                    data = encode_pid(pid, profile.freeze_frame[pid])
                    replies.append((profile.ecm_header, bytes([0x42, pid, 0x00]) + data))
        elif mode in (0x03, 0x07, 0x0A):
            codes = {0x03: profile.stored, 0x07: profile.pending, 0x0A: profile.permanent}[mode]
            payload = bytes([mode + 0x40, len(codes)]) + b"".join(dtc_to_bytes(c) for c in codes)
            replies.append((profile.ecm_header, payload))
        elif mode == 0x04:
            profile.stored.clear()
            profile.pending.clear()
            profile.freeze_frame.clear()
            # Como en una ECU real, borrar códigos reinicia los resultados del Mode 06 (pruebas sin completar).
            profile.mode06 = [(mid, tid, uas, 0, 0, 0) for mid, tid, uas, *_ in profile.mode06]
            replies.append((profile.ecm_header, b"\x44"))
        elif mode == 0x06 and pid is not None and profile.mode06:
            if pid in SUPPORT_MIDS:
                supported = {r[0] for r in profile.mode06}
                if any(m > pid for m in supported) or pid == 0x00:
                    replies.append((profile.ecm_header, bytes([0x46, pid]) + _bitmap(supported, pid)))
            else:
                records = [r for r in profile.mode06 if r[0] == pid]
                if records:
                    replies.append((profile.ecm_header,
                                    b"\x46" + b"".join(encode_mode06_record(*r) for r in records)))
        elif mode == 0x09 and pid is not None:
            if pid == 0x00:
                replies.append((profile.ecm_header, bytes([0x49, 0x00]) + _bitmap({0x02, 0x0A}, 0x00)))
            elif pid == 0x02:
                replies.append((profile.ecm_header, bytes([0x49, 0x02, 0x01]) + profile.vin.encode("ascii")))
            elif pid == 0x0A:
                name = profile.ecu_name.encode("ascii").ljust(20, b"\x00")
                replies.append((profile.ecm_header, bytes([0x49, 0x0A, 0x01]) + name))

        elif mode == 0x22 and len(request) >= 3:
            module = self._target_module()
            did = int.from_bytes(request[1:3], "big")
            if module is not None:
                if did in module.dids:
                    replies.append((module.rx, bytes([0x62]) + request[1:3] + module.dids[did](state)))
                else:
                    replies.append((module.rx, bytes([0x7F, 0x22, module.nrc.get(did, 0x31)])))

        elif mode == 0x10 and self._physical_header() is not None and len(request) >= 2:
            module = self._target_module()
            if module is not None:
                if request[1] in (0x01, 0x03) or (request[1] == 0x81 and module.needs_kwp_session):
                    self._sessions[module.tx] = request[1]
                    replies.append((module.rx, bytes([0x50, request[1], 0x00, 0x32, 0x01, 0xF4])))
                else:
                    replies.append((module.rx, bytes([0x7F, 0x10, 0x12])))
        elif mode in (0x18, 0x19) and self._physical_header() is not None:
            # Códigos de cada módulo (airbag, ABS, TPMS…): sólo con header físico, como en un auto real.
            module = self._target_module()
            if module is not None:
                if module.needs_kwp_session and self._sessions.get(module.tx, 1) != 0x81:
                    replies.append((module.rx, bytes([0x7F, mode, 0x80])))
                elif mode == 0x19 and module.needs_session and self._sessions.get(module.tx, 1) != 0x03:
                    replies.append((module.rx, bytes([0x7F, 0x19, 0x7F])))
                elif mode == 0x19 and module.uds_dtcs is not None and request[1:2] in (b"\x01", b"\x02") \
                        and len(request) >= 3:
                    mask = request[2]
                    hits = [(code, ftb, status) for code, ftb, status in self._uds_left(module)
                            if ((status & mask) == mask if module.mask_needs_all_bits else status & mask)]
                    avail = module.availability_mask
                    if request[1] == 0x01:          # 19 01: sólo cuántos (formato 01 = ISO 14229-1)
                        replies.append((module.rx, bytes([0x59, 0x01, avail, 0x01]) + len(hits).to_bytes(2, "big")))
                    else:
                        body = b"".join(dtc_to_bytes(code) + bytes([ftb, status]) for code, ftb, status in hits)
                        if mask in module.pending_19_masks:
                            replies.append((module.rx, bytes([0x7F, 0x19, 0x78])))
                        replies.append((module.rx, bytes([0x59, 0x02, avail]) + body))
                elif mode == 0x19 and module.uds_dtcs is not None and request[1:2] == b"\x0a" \
                        and not module.has_19_0a:
                    replies.append((module.rx, bytes([0x7F, 0x19, 0x12])))
                elif mode == 0x19 and module.uds_dtcs is not None and request[1:2] == b"\x0a":
                    body = b"".join(dtc_to_bytes(code) + bytes([ftb, status])
                                    for code, ftb, status in self._uds_left(module, module.supported_dtcs))
                    replies.append((module.rx, bytes([0x59, 0x0A, 0xFF]) + body))
                elif mode == 0x18 and module.kwp_dtcs is not None:
                    left = [(code, status) for code, status in module.kwp_dtcs
                            if module.tx not in self._cleared or (status >> 5) & 0x03 == 0x03]
                    body = b"".join(dtc_to_bytes(code) + bytes([status]) for code, status in left)
                    replies.append((module.rx, bytes([0x58, len(left)]) + body))
                else:
                    replies.append((module.rx, bytes([0x7F, mode, 0x11])))
        elif mode == 0x14 and self._physical_header() is not None:
            # Borrar los códigos de un módulo: tras el borrado sólo vuelven los de falla presente.
            module = self._target_module()
            if module is not None:
                session = self._sessions.get(module.tx, 1)
                if module.uds_dtcs is None and module.kwp_dtcs is None:
                    replies.append((module.rx, bytes([0x7F, 0x14, 0x11])))
                elif (module.needs_session and session != 0x03) or (module.needs_kwp_session and session != 0x81):
                    replies.append((module.rx, bytes([0x7F, 0x14, 0x7F])))
                else:
                    if module.clear_pending:
                        replies.append((module.rx, bytes([0x7F, 0x14, 0x78])))
                    self._cleared.add(module.tx)
                    replies.append((module.rx, bytes([0x54]) + (request[1:3] if module.kwp_dtcs is not None else b"")))
        elif mode == 0x3E and self._physical_header() is not None:
            module = self._target_module()
            if module is not None and request[1:2] != b"\x80":      # 3E 80: sin respuesta positiva
                replies.append((module.rx, bytes([0x7E, 0x00])))

        if self._physical_header() is not None and mode not in (0x10, 0x18, 0x19, 0x22):
            target = self._target_module()
            replies = [r for r in replies if target is not None and r[0] == target.rx]
        if self.cra:
            replies = [r for r in replies if len(r[0]) == len(self.cra)
                       and all(c in ("X", h) for c, h in zip(self.cra, r[0], strict=True))]
        if not replies:
            return ["NO DATA"]
        lines: list[str] = []
        for header, payload in replies:
            lines.extend(self._format(header, payload))
        time.sleep(self.latency_s * len(lines))
        return lines

    def _physical_header(self) -> str | None:
        """Header completo fijado con ATSH, o None si es el funcional (7DF / 18DB33F1)."""
        if self.sh is None:
            return None
        full = self.cp + self.sh if len(self.sh) == 6 else self.sh
        return None if full in ("7DF", "18DB33F1") else full

    def _target_module(self) -> MockModule | None:
        header = self._physical_header()
        if header is None:
            return module_for_rx(self.profile.key, self.profile.ecm_header, self.bus)
        return module_for_tx(self.profile.key, header, self.bus)

    def _uds_left(self, module: MockModule,
                  extra: list[tuple[str, int, int]] | None = None) -> list[tuple[str, int, int]]:
        """Códigos UDS del módulo; si se borraron, sólo los de falla presente (bit 0 testFailed)."""
        codes = (module.uds_dtcs or []) + (extra or [])
        return [c for c in codes if module.tx not in self._cleared or c[2] & 0x01]

    def _mode01(self, table: dict[int, ValueFn], pid: int, state: SimState, readiness: bool) -> bytes | None:
        supported = set(table) | ({0x01} if readiness else set())
        if pid % 0x20 == 0:
            if not _bitmap_chain_available(supported, pid):
                return None
            return bytes([0x41, pid]) + _bitmap(supported, pid)
        if pid == 0x01 and readiness:
            b, c, d = self.profile.readiness
            a = (0x80 if self.profile.stored else 0x00) | len(self.profile.stored)
            return bytes([0x41, 0x01, a, b, c, d])
        fn = table.get(pid)
        if fn is None:
            return None
        return bytes([0x41, pid]) + encode_pid(pid, fn(state))

    def _format(self, header: str, payload: bytes) -> list[str]:
        sep = " " if self.spaces else ""

        def hexs(data: bytes) -> str:
            return sep.join(f"{b:02X}" for b in data)

        if len(payload) <= 7:
            frames = [bytes([len(payload)]) + payload]
        else:
            total = len(payload)
            frames = [bytes([0x10 | ((total >> 8) & 0x0F), total & 0xFF]) + payload[:6]]
            rest, seq = payload[6:], 1
            while rest:
                frames.append(bytes([0x20 | (seq & 0x0F)]) + rest[:7])
                rest, seq = rest[7:], seq + 1

        if not self.headers:
            if len(frames) == 1:
                return [hexs(payload)]
            lines = [f"{len(payload):03X}"]
            for i, frame in enumerate(frames):
                data = frame[2:] if i == 0 else frame[1:]
                lines.append(f"{i % 16:X}:{sep}{hexs(data)}")
            return lines

        if self.profile.pad_byte is not None:
            frames = [f + bytes([self.profile.pad_byte]) * (8 - len(f)) for f in frames]
        if self.profile.can_bits == 29:
            hdr = sep.join(header[i : i + 2] for i in range(0, 8, 2))
        else:
            hdr = header
        return [f"{hdr}{sep}{hexs(frame)}" for frame in frames]
