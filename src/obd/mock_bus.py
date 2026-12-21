"""Simulación de la Fase 4 para `--mock`: módulos con DIDs Mode 22 (UDS) y tráfico CAN para ATMA.

Los módulos, DIDs e IDs CAN de este archivo son **ficticios**: existen para ejercitar el stack
(ATSH/ATCP/ATCRA, ISO-TP, NRC 7F, NO DATA, BUFFER FULL) sin un auto delante. No describen la
red real de ningún fabricante; los perfiles de `profiles/` que los usan lo dicen explícitamente.
"""

from __future__ import annotations

import heapq
import random
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol


class _State(Protocol):
    t: float
    speed: float
    rpm: float
    tps: float
    ect: float
    voltage: float
    distance_km: float


DIDFn = Callable[[_State], bytes]


def _u8(v: float) -> bytes:
    return bytes([max(0, min(255, round(v)))])


def _u16(v: float) -> bytes:
    return max(0, min(0xFFFF, round(v))).to_bytes(2, "big")


def _s16(v: float) -> bytes:
    return max(-0x8000, min(0x7FFF, round(v))).to_bytes(2, "big", signed=True)


def _u24(v: float) -> bytes:
    return max(0, min(0xFFFFFF, round(v))).to_bytes(3, "big")


def _gear(s: _State) -> int:
    return 0 if s.speed == 0.0 else min(6, 1 + int(s.speed / 24))


def _atf(s: _State) -> float:
    # El ATF sigue al refrigerante con retardo y sube con la carga en marcha.
    return min(96.0, 30.0 + s.t * 0.55 + (4.0 if s.speed > 60 else 0.0))


def _wheel(s: _State, factor: float) -> bytes:
    # Velocidad de rueda en km/h × 100; la trasera izquierda (baja de presión) gira un poco más rápido.
    return _u16(s.speed * factor * 100)


def _tires() -> bytes:
    # 4 × (presión psi × 4, temperatura °C + 50): DI, DD, TI, TD. La trasera izquierda está baja (27 psi).
    return bytes([33 * 4, 30 + 50, 33 * 4 + 1, 30 + 50, 27 * 4, 29 + 50, 33 * 4, 30 + 50])


@dataclass
class MockModule:
    name: str
    tx: str  # header de petición completo ("7E1" o "18DA18F1")
    rx: str  # header de respuesta
    dids: dict[int, DIDFn] = field(default_factory=dict)
    nrc: dict[int, int] = field(default_factory=dict)  # DID → código NRC (0x31 requestOutOfRange…)
    # Códigos propios del módulo: UDS 19 02 → [(DTC, FTB, estado)]; KWP 18 → [(DTC, estado)].
    # None = el servicio no existe en ese módulo (responde NRC 0x11).
    uds_dtcs: list[tuple[str, int, int]] | None = None
    kwp_dtcs: list[tuple[str, int]] | None = None
    # Como el airbag de Hyundai: 19 sólo responde tras abrir la sesión extendida (10 03); si no, NRC 0x7F.
    needs_session: bool = False
    # Sólo aparecen con 19 0A (todos los DTC soportados con su estado), como un módulo cuyo 19 02 no los
    # reporta por su máscara de disponibilidad.
    supported_dtcs: list[tuple[str, int, int]] = field(default_factory=list)
    # Como algunos módulos de carrocería Hyundai/Kia: 18/19 sólo tras la sesión estándar KWP (10 81).
    needs_kwp_session: bool = False
    # Bus por el que contesta: "MS-CAN" sólo es alcanzable tras STP 53 (como un módulo Ford de carrocería).
    bus: str = "HS-CAN"
    # Al borrar (14) contesta primero «respuesta pendiente» (7F 14 78) y después 54, como un airbag real.
    clear_pending: bool = False
    # Como el airbag del Elantra 2016: contesta «59 02 89», sólo entrega un código si su estado tiene TODOS
    # los bits de la máscara (así 19 02 FF sale vacío) y no tiene 19 0A (NRC 0x12).
    availability_mask: int = 0xFF
    mask_needs_all_bits: bool = False
    # Máscaras de 19 02 a las que contesta «7F 19 78» y la respuesta real en la misma lectura.
    pending_19_masks: tuple[int, ...] = ()
    has_19_0a: bool = True


def _misfires(cylinders: int, weak: int | None) -> dict[int, DIDFn]:
    table: dict[int, DIDFn] = {}
    for cyl in range(1, cylinders + 1):
        if cyl == weak:
            # Fallo leve que se acumula sobre todo en ralentí (mezcla pobre por fuga de vacío).
            table[0x1200 + cyl] = lambda s: _u16(s.t * 0.22)
        else:
            table[0x1200 + cyl] = lambda s: _u16(0)
    return table


MODULES: dict[str, list[MockModule]] = {
    "sedan-i4-map": [
        MockModule("ECM", "7E0", "7E8",
                   dids={**_misfires(4, None), 0x1220: lambda s: _u8(s.ect + 40 + 1.5)},
                   nrc={0x1230: 0x31}),
        MockModule("TCM", "7E1", "7E9",
                   dids={0x1101: lambda s: _u8(_atf(s) + 40), 0x1102: lambda s: _u8(_gear(s)),
                         0x1103: lambda s: _s16(25 if s.speed else 0), 0x1104: lambda s: _u8(_gear(s))}),
        MockModule("IPC", "720", "728",
                   dids={0x0110: lambda s: _u24(4821 + s.distance_km), 0x0111: lambda s: _u8(63)}),
        # Módulos sin DIDs en el perfil: sólo para el escaneo de códigos de todos los módulos.
        MockModule("ABS", "7D1", "7D9", uds_dtcs=[], supported_dtcs=[("C1290", 0x00, 0x50), ("C1611", 0x00, 0x82)],
                   dids={0xC101: lambda s: _wheel(s, 1.0) + _wheel(s, 1.0) + _wheel(s, 1.025) + _wheel(s, 1.0)}),
        MockModule("SRS", "7D2", "7DA", uds_dtcs=[("B1620", 0x00, 0x89), ("B1404", 0x13, 0x28)],
                   needs_session=True, clear_pending=True),
        MockModule("MDPS", "7D4", "7DC"),     # contesta, pero no entrega códigos con servicios estándar
        MockModule("TPMS", "7A5", "7AD", kwp_dtcs=[("C1611", 0xE0)], dids={0xC00B: lambda s: _tires()}),
        MockModule("BCM", "7A0", "7A8", kwp_dtcs=[("B1690", 0x60)], needs_kwp_session=True),
        # Sólo en el MS-CAN del simulador (escaneo con «Incluir MS-CAN»): puerta del conductor, ficticia.
        MockModule("DDM", "740", "748", uds_dtcs=[("B1318", 0x00, 0x28)], bus="MS-CAN"),
    ],
    "suv-v6-maf": [
        MockModule("ECM", "18DA10F1", "18DAF110",
                   dids={**_misfires(6, 3), 0x1220: lambda s: _u8(s.ect + 40 + 2.0)},
                   nrc={0x1230: 0x31}),
        MockModule("TCM", "18DA18F1", "18DAF118",
                   dids={0x1101: lambda s: _u8(_atf(s) + 40), 0x1102: lambda s: _u8(_gear(s)),
                         0x1103: lambda s: _s16(140 if s.speed > 60 else 30 if s.speed else 0)},
                   nrc={0x1104: 0x33}),
        MockModule("IPC", "18DA60F1", "18DAF160",
                   dids={0x0110: lambda s: _u24(84213 + s.distance_km), 0x0111: lambda s: _u8(57)}),
        # El BCM existe en el perfil de DIDs, pero en el simulador no contesta (→ NO DATA).
        MockModule("VSA", "18DA28F1", "18DAF128", uds_dtcs=[]),
        MockModule("SRS", "18DA53F1", "18DAF153", uds_dtcs=[("B0051", 0x00, 0x89), ("B1404", 0x13, 0x28)]),
        MockModule("TPMS", "18DAA0F1", "18DAF1A0", kwp_dtcs=[("C0750", 0xE0)]),
    ],
}
# Tras la reparación ya no hay misfires acumulándose en el cilindro 3.
MODULES["suv-v6-reparado"] = [
    MockModule(m.name, m.tx, m.rx, {**m.dids, **(_misfires(6, None) if m.name == "ECM" else {})}, dict(m.nrc),
               m.uds_dtcs, m.kwp_dtcs, m.needs_session, list(m.supported_dtcs),
               m.needs_kwp_session)
    for m in MODULES["suv-v6-maf"]
]


def module_for_tx(profile_key: str, tx: str, bus: str = "HS-CAN") -> MockModule | None:
    return next((m for m in MODULES.get(profile_key, []) if m.tx == tx.upper() and m.bus == bus), None)


def module_for_rx(profile_key: str, rx: str, bus: str = "HS-CAN") -> MockModule | None:
    return next((m for m in MODULES.get(profile_key, []) if m.rx == rx.upper() and m.bus == bus), None)


# ---------------------------------------------------------------------------- tráfico del bus
PayloadFn = Callable[[_State, int], bytes]


@dataclass(frozen=True)
class BusSignal:
    can_id: int
    period_s: float
    payload: PayloadFn


def _rpm_frame(s: _State, n: int) -> bytes:
    return _u16(s.rpm * 4) + _u8(s.tps * 2.55) + bytes([0, 0, 0, n & 0x0F, 0])


def _speed_frame(s: _State, n: int) -> bytes:
    return _u16(s.speed * 100) + _u16(s.speed * 100) + bytes([0, 0, (n * 3) & 0xFF, n & 0x0F])


def _temp_frame(s: _State, n: int) -> bytes:
    return _u8(s.ect + 40) + _u8(_atf(s) + 40) + _u8(s.voltage * 10) + bytes([0, 0, 0, 0, n & 0x0F])


def _gear_frame(s: _State, n: int) -> bytes:
    return bytes([_gear(s), 0x20 if s.speed else 0x00, 0, 0, 0, 0, 0, n & 0x0F])


def _static(data: bytes) -> PayloadFn:
    return lambda s, n: data


def _counter_frame(s: _State, n: int) -> bytes:
    return bytes([n & 0xFF, 0, 0, 0, 0, 0, 0, 0])


def _wheel_frame(s: _State, n: int) -> bytes:
    w = s.speed * 100
    return _u16(w) + _u16(w + 3) + _u16(w - 2) + _u16(w + 1)


BUS: dict[str, list[BusSignal]] = {
    "sedan-i4-map": [
        BusSignal(0x0C9, 0.010, _rpm_frame),
        BusSignal(0x1A0, 0.020, _speed_frame),
        BusSignal(0x1F5, 0.025, _gear_frame),
        BusSignal(0x2B0, 0.020, _wheel_frame),
        BusSignal(0x3E9, 0.100, _temp_frame),
        BusSignal(0x4C1, 0.500, _static(bytes.fromhex("0200000000000000"))),
        BusSignal(0x5F0, 1.000, _counter_frame),
        # Tráfico de chasis/ABS de alta frecuencia: sin filtro supera lo que cabe por USB.
        BusSignal(0x0D1, 0.010, _wheel_frame),
        BusSignal(0x0F1, 0.010, _counter_frame),
        BusSignal(0x130, 0.010, _static(bytes.fromhex("0000FF7F00000000"))),
        BusSignal(0x140, 0.020, _counter_frame),
    ],
    "suv-v6-maf": [
        BusSignal(0x0CF00400, 0.010, _rpm_frame),
        BusSignal(0x18F00500, 0.020, _gear_frame),
        BusSignal(0x18FEF100, 0.020, _speed_frame),
        BusSignal(0x18FEBF0B, 0.020, _wheel_frame),
        BusSignal(0x18FEEE00, 0.100, _temp_frame),
        BusSignal(0x18FEE500, 1.000, _counter_frame),
        BusSignal(0x18FECA00, 0.500, _static(bytes.fromhex("00FF00000000FFFF"))),
        BusSignal(0x0CF00300, 0.010, _counter_frame),
        BusSignal(0x0CF00203, 0.010, _gear_frame),
        BusSignal(0x18F0010B, 0.010, _wheel_frame),
        BusSignal(0x18FEF200, 0.020, _counter_frame),
    ],
}
BUS["suv-v6-reparado"] = BUS["suv-v6-maf"]


def matches_filters(can_id: int, extended: bool, cra: str | None, cf: int | None, cm: int | None) -> bool:
    if cra:
        width = 8 if extended else 3
        text = f"{can_id:0{width}X}"
        if len(cra) != width or any(c != "X" and c != t for c, t in zip(cra, text, strict=True)):
            return False
    return cf is None or cm is None or (can_id & cm) == (cf & cm)


class BusMonitor:
    """Generador de tramas para ATMA con el ancho de banda real de un ELM327 a 115200 bps.

    Si el bus produce más de lo que cabe por el puerto serie, el retraso crece hasta llenar el
    buffer del adaptador y se emite "BUFFER FULL" (como el chip real), terminando el monitor.
    """

    CAPACITY_FPS = 380.0
    MAX_BACKLOG_S = 0.6

    def __init__(
        self,
        signals: list[BusSignal],
        state: Callable[[float], _State],
        extended: bool,
        cra: str | None,
        cf: int | None,
        cm: int | None,
        start: float,
        rng: random.Random,
    ) -> None:
        self.extended = extended
        self._state = state
        self._signals = [s for s in signals if matches_filters(s.can_id, extended, cra, cf, cm)]
        self._heap: list[tuple[float, int]] = [
            (start + rng.uniform(0, s.period_s), i) for i, s in enumerate(self._signals)
        ]
        heapq.heapify(self._heap)
        self._counters = [0] * len(self._signals)
        self._last_emit = start
        self._rng = rng
        self.buffer_full = False

    def next_frame(self, now: float) -> tuple[float, int, bytes] | None:
        """Devuelve (instante de salida, id, datos) de la siguiente trama, o None si el filtro no deja nada."""
        if not self._heap:
            return None
        due, idx = heapq.heappop(self._heap)
        signal = self._signals[idx]
        jitter = signal.period_s * self._rng.uniform(-0.03, 0.03)
        heapq.heappush(self._heap, (due + signal.period_s + jitter, idx))
        emit = max(due, self._last_emit + 1.0 / self.CAPACITY_FPS)
        if emit - due > self.MAX_BACKLOG_S:
            self.buffer_full = True
        self._last_emit = emit
        self._counters[idx] += 1
        data = signal.payload(self._state(due), self._counters[idx])
        return emit, signal.can_id, data
