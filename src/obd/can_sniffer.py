"""Monitor controlado del bus CAN con el vLinker FS (ATMA + filtros ATCRA / ATCF / ATCM).

Garantías de seguridad:
- Ring buffer acotado (`collections.deque(maxlen=…)`): un bus activo nunca llena la memoria;
  las tramas más antiguas se descartan y se cuentan en `evicted`.
- Duración máxima por captura y reanudación automática tras "BUFFER FULL" (límite de veces).
- La UI no recibe una señal por trama: consulta `view()` con su propio temporizador (throttle).
- Todo ocurre dentro de `transport.exclusive()` y al final se restauran CAF, DLC y filtros, así el
  siguiente Mode 01 / Mode 22 encuentra el adaptador en el estado por defecto.

Los timestamps son del host (llegada de la línea por USB), no del controlador CAN: sirven para
periodos y huecos de decenas de ms, no para medir jitter sub-milisegundo.
"""

from __future__ import annotations

import csv
import logging
import math
import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from ..models.extended import CanCaptureSummary, CANFrame, CanIdStats
from ..models.vehicle import utcnow
from .protocol import ELM327, AdapterError
from .transport import TransportTimeoutError

log = logging.getLogger(__name__)

ELM_LINE_CAPACITY_FPS = 380.0  # ~115200 bps / ~30 caracteres por línea
_ERROR_LINES = ("CAN ERROR", "BUS ERROR", "<RX ERROR", "RX ERROR", "DATA ERROR", "<DATA ERROR", "FB ERROR",
                "LV RESET", "ERR")
_HEX2 = re.compile(r"^[0-9A-F]{2}$")
_WILDCARD = re.compile(r"^[0-9A-FX]{3}$|^[0-9A-FX]{8}$")


# ---------------------------------------------------------------------------- filtros
@dataclass(frozen=True)
class CanFilter:
    """Filtro por IDs exactos, rango o comodín ELM ("7EX"). Vacío = todo el bus."""

    extended: bool = False
    ids: tuple[int, ...] = ()
    id_min: int | None = None
    id_max: int | None = None
    wildcard: str | None = None

    @classmethod
    def parse(cls, text: str, extended: bool) -> CanFilter:
        """Acepta "", "7E8", "0C9,1A0,3E9", "700-7FF" o "7EX"/"18DAF1XX"."""
        cleaned = text.replace(" ", "").upper()
        if not cleaned or cleaned in {"*", "ALL", "TODO"}:
            return cls(extended=extended)
        limit = 0x1FFFFFFF if extended else 0x7FF
        if "X" in cleaned:
            if not _WILDCARD.match(cleaned) or len(cleaned) != (8 if extended else 3):
                raise ValueError(f"Comodín inválido {text!r}: usa {'8' if extended else '3'} dígitos con X")
            return cls(extended=extended, wildcard=cleaned)
        try:
            if "-" in cleaned:
                low_s, high_s = cleaned.split("-", 1)
                low, high = int(low_s, 16), int(high_s, 16)
                if low > high:
                    low, high = high, low
                if high > limit:
                    raise ValueError(f"ID fuera de rango para {'29' if extended else '11'} bits: {high:X}")
                return cls(extended=extended, id_min=low, id_max=high)
            ids = tuple(sorted({int(part, 16) for part in cleaned.split(",") if part}))
        except ValueError as exc:
            raise ValueError(f"Filtro CAN inválido {text!r}: {exc}") from exc
        if any(i > limit for i in ids):
            raise ValueError(f"Hay IDs fuera de rango para {'29' if extended else '11'} bits")
        return cls(extended=extended, ids=ids)

    @property
    def width(self) -> int:
        return 8 if self.extended else 3

    @property
    def bits(self) -> int:
        return 29 if self.extended else 11

    def describe(self) -> str:
        if self.wildcard:
            return f"ID {self.wildcard}"
        if self.ids:
            return "IDs " + ", ".join(f"{i:0{self.width}X}" for i in self.ids)
        if self.id_min is not None and self.id_max is not None:
            return f"rango {self.id_min:0{self.width}X}–{self.id_max:0{self.width}X}"
        return "sin filtro (todo el bus)"

    def _covering_mask(self, values: list[int]) -> tuple[int, int]:
        """Filtro/máscara ATCF/ATCM más estrechos que dejan pasar todos los valores."""
        full = (1 << self.bits) - 1
        common = full
        for value in values[1:]:
            common &= ~(value ^ values[0]) & full
        return values[0] & common, common

    def hardware_commands(self) -> list[str]:
        """Comandos AT para filtrar en el adaptador (reduce lo que viaja por USB)."""
        if self.wildcard:
            return [f"ATCRA{self.wildcard}"]
        if len(self.ids) == 1:
            return [f"ATCRA{self.ids[0]:0{self.width}X}"]
        values: list[int] = []
        if self.ids:
            values = list(self.ids)
        elif self.id_min is not None and self.id_max is not None:
            values = [self.id_min, self.id_max]
        if not values:
            return []
        value, mask = self._covering_mask(values)
        return [f"ATCF{value:0{self.width}X}", f"ATCM{mask:0{self.width}X}"]

    def accepts(self, can_id: int) -> bool:
        """Filtro exacto en software (la máscara de hardware puede dejar pasar de más)."""
        if self.wildcard:
            text = f"{can_id:0{self.width}X}"
            return all(w in ("X", t) for w, t in zip(self.wildcard, text, strict=True))
        if self.ids:
            return can_id in self.ids
        if self.id_min is not None and self.id_max is not None:
            return self.id_min <= can_id <= self.id_max
        return True

    @property
    def is_empty(self) -> bool:
        return not (self.wildcard or self.ids or self.id_min is not None)


# ---------------------------------------------------------------------------- estadísticas
@dataclass(slots=True)
class RawFrame:
    t: float
    can_id: int
    data: bytes
    delta_ms: float | None


@dataclass(slots=True)
class _IdStats:
    count: int = 0
    last_t: float | None = None
    n_int: int = 0
    mean: float = 0.0
    m2: float = 0.0  # Welford
    max_gap: float = 0.0
    last_data: bytes = b""
    changing: int = 0  # bitmask de bytes que cambiaron alguna vez

    def add(self, t: float, data: bytes) -> float | None:
        delta: float | None = None
        if self.last_t is not None:
            delta = t - self.last_t
            self.n_int += 1
            diff = delta - self.mean
            self.mean += diff / self.n_int
            self.m2 += diff * (delta - self.mean)
            self.max_gap = max(self.max_gap, delta)
        if self.last_data:
            for i, (a, b) in enumerate(zip(self.last_data, data, strict=False)):
                if a != b:
                    self.changing |= 1 << i
        self.count += 1
        self.last_t = t
        self.last_data = data
        return delta

    @property
    def jitter(self) -> float | None:
        return math.sqrt(self.m2 / (self.n_int - 1)) if self.n_int > 1 else None


@dataclass
class SnifferView:
    """Copia inmutable para que la UI pinte sin tocar el estado del hilo de captura."""

    running: bool
    elapsed_s: float
    total: int
    fps: float
    unique_ids: int
    evicted: int
    buffer_full_events: int
    bus_errors: int
    parse_errors: int
    filter: str
    tail: list[CANFrame]
    ids: list[CanIdStats]
    message: str | None = None


@dataclass
class CANSniffer:
    elm: ELM327
    max_frames: int = 20_000
    max_duration_s: float = 120.0
    max_resumes: int = 20
    _buffer: deque[RawFrame] = field(init=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False)
    _stop: threading.Event = field(default_factory=threading.Event, init=False)

    def __post_init__(self) -> None:
        self._buffer = deque(maxlen=self.max_frames)
        self._reset()

    def _reset(self) -> None:
        self._buffer.clear()
        self._stats: dict[int, _IdStats] = {}
        self._rate: deque[float] = deque(maxlen=4096)
        self.total = 0
        self.evicted = 0
        self.parse_errors = 0
        self.bus_errors = 0
        self.buffer_full_events = 0
        self.running = False
        self.message: str | None = None
        self.filter = CanFilter()
        self._t0 = time.monotonic()
        self._t_end: float | None = None
        self.started_at: datetime = utcnow()
        self.ended_at: datetime | None = None

    @property
    def extended(self) -> bool:
        number = self.elm.protocol.protocol_number if self.elm.protocol else "6"
        return number.upper() in {"7", "9", "A"}

    # --- control -------------------------------------------------------------------------
    def stop(self) -> None:
        self._stop.set()

    def run(self, can_filter: CanFilter, max_duration_s: float | None = None) -> CanCaptureSummary:
        """Bloqueante: llámalo desde un hilo de trabajo. Termina con stop(), duración máxima o error."""
        number = self.elm.protocol.protocol_number.upper() if self.elm.protocol else "?"
        if number not in {"6", "7", "8", "9", "A", "B", "C"}:
            raise AdapterError("El monitor CAN requiere un protocolo CAN (ISO 15765); el vehículo usa " + number)
        with self._lock:
            self._reset()
            self.filter = can_filter
            self.running = True
        self._stop.clear()
        duration = min(max_duration_s or self.max_duration_s, self.max_duration_s)
        transport = self.elm.transport
        try:
            with transport.exclusive():
                try:
                    for command in ["ATCAF0", "ATD1", "ATS1", "ATH1", *can_filter.hardware_commands()]:
                        self.elm.send_at(command, expect_ok=True)
                    resumes = 0
                    while not self._stop.is_set():
                        remaining = duration - (time.monotonic() - self._t0)
                        if remaining <= 0:
                            self.message = f"Duración máxima alcanzada ({duration:.0f} s)"
                            break
                        end = transport.monitor("ATMA", self._on_line, self._stop, remaining)
                        if end == "max_duration":
                            self.message = f"Duración máxima alcanzada ({duration:.0f} s)"
                            break
                        if end == "adapter_prompt":
                            self.buffer_full_events += 1
                            resumes += 1
                            if resumes > self.max_resumes:
                                self.message = ("El adaptador se saturó repetidamente (BUFFER FULL): "
                                                "aplica un filtro por ID o rango")
                                break
                            continue
                        break
                finally:
                    if transport.is_open:
                        self._restore()
        finally:
            with self._lock:
                self.running = False
                self._t_end = time.monotonic()
                self.ended_at = utcnow()
        return self.summary()

    def _restore(self) -> None:
        for command in ("ATCAF1", "ATD0", "ATCRA", "ATAR"):
            try:
                self.elm.send_at(command)
            except (AdapterError, TransportTimeoutError) as exc:
                log.warning("No se pudo restaurar %s tras el monitor CAN: %s", command, exc)

    # --- parseo --------------------------------------------------------------------------
    def parse_line(self, line: str) -> tuple[int, bytes] | None:
        upper = line.strip().upper()
        if not upper:
            return None
        if upper.startswith("BUFFER FULL"):
            return None
        if any(upper.startswith(token) or upper.endswith(token.strip("<")) for token in _ERROR_LINES):
            self.bus_errors += 1
            return None
        tokens = upper.split()
        if len(tokens) == 1 and len(tokens[0]) > 3:  # sin espacios (ATS0): partir por ancho
            compact = tokens[0]
            width = 8 if self.extended else 3
            tokens = [compact[:width]] + [compact[i : i + 2] for i in range(width, len(compact), 2)]
        try:
            if self.extended:
                if len(tokens[0]) == 8:
                    can_id, rest = int(tokens[0], 16), tokens[1:]
                else:
                    can_id, rest = int("".join(tokens[:4]), 16), tokens[4:]
            else:
                can_id, rest = int(tokens[0], 16), tokens[1:]
        except (ValueError, IndexError):
            self.parse_errors += 1
            return None
        if rest and len(rest[0]) == 1:  # DLC (ATD1)
            dlc = int(rest[0], 16)
            rest = rest[1:]
        else:
            dlc = len(rest)
        if not all(_HEX2.match(tok) for tok in rest) or dlc > 8 or len(rest) < min(dlc, 8):
            self.parse_errors += 1
            return None
        return can_id, bytes(int(tok, 16) for tok in rest[:dlc])

    def _on_line(self, line: str) -> None:
        parsed = self.parse_line(line)
        if parsed is None:
            return
        can_id, data = parsed
        if not self.filter.accepts(can_id):
            return
        t = time.monotonic() - self._t0
        with self._lock:
            stats = self._stats.get(can_id)
            if stats is None:
                stats = self._stats[can_id] = _IdStats()
            delta = stats.add(t, data)
            if len(self._buffer) == self._buffer.maxlen:
                self.evicted += 1
            self._buffer.append(RawFrame(t, can_id, data, None if delta is None else delta * 1000.0))
            self._rate.append(t)
            self.total += 1

    # --- lectura para UI / export --------------------------------------------------------
    def _fps(self, now: float) -> float:
        window = [t for t in self._rate if now - t <= 1.0]
        return float(len(window))

    def _to_frame(self, raw: RawFrame) -> CANFrame:
        return CANFrame(t=round(raw.t, 4), can_id=raw.can_id, extended=self.extended, dlc=len(raw.data),
                        data=raw.data.hex().upper(),
                        delta_ms=None if raw.delta_ms is None else round(raw.delta_ms, 1))

    def _id_stats(self) -> list[CanIdStats]:
        width = 8 if self.extended else 3
        result = []
        for can_id, st in sorted(self._stats.items(), key=lambda kv: (-kv[1].count, kv[0])):
            jitter = st.jitter
            result.append(CanIdStats(
                can_id=f"{can_id:0{width}X}", count=st.count,
                period_ms=round(st.mean * 1000, 1) if st.n_int else None,
                jitter_ms=round(jitter * 1000, 1) if jitter is not None else None,
                max_gap_ms=round(st.max_gap * 1000, 1) if st.n_int else None,
                changing_bytes=[i for i in range(8) if st.changing >> i & 1],
                last_data=st.last_data.hex(" ").upper()))
        return result

    def view(self, tail: int = 200) -> SnifferView:
        with self._lock:
            now = (self._t_end if self._t_end is not None else time.monotonic()) - self._t0
            frames = list(self._buffer)[-tail:]
            return SnifferView(
                running=self.running, elapsed_s=now, total=self.total, fps=self._fps(now) if self.running else 0.0,
                unique_ids=len(self._stats), evicted=self.evicted, buffer_full_events=self.buffer_full_events,
                bus_errors=self.bus_errors, parse_errors=self.parse_errors, filter=self.filter.describe(),
                tail=[self._to_frame(f) for f in frames], ids=self._id_stats(), message=self.message)

    def frames(self) -> list[CANFrame]:
        with self._lock:
            return [self._to_frame(f) for f in self._buffer]

    def summary(self, top: int = 15) -> CanCaptureSummary:
        with self._lock:
            end = self._t_end if self._t_end is not None else time.monotonic()
            duration = max(0.001, end - self._t0)
            ids = self._id_stats()
            fps = self.total / duration
            anomalies: list[str] = []
            for st in ids:
                if st.period_ms and st.max_gap_ms and st.count > 5 and st.max_gap_ms > 4 * st.period_ms + 50:
                    anomalies.append(f"ID {st.can_id}: hueco de {st.max_gap_ms:.0f} ms con periodo ~{st.period_ms:.0f} ms")
                if st.period_ms and st.jitter_ms and st.count > 10 and st.jitter_ms > 0.6 * st.period_ms + 5:
                    anomalies.append(f"ID {st.can_id}: periodo irregular ({st.period_ms:.0f} ± {st.jitter_ms:.0f} ms)")
            if self.bus_errors:
                anomalies.append(f"{self.bus_errors} líneas de error del bus (CAN ERROR / RX ERROR)")
            if self.buffer_full_events:
                anomalies.append(f"BUFFER FULL {self.buffer_full_events} veces: la captura perdió tramas")
            if fps > 0.9 * ELM_LINE_CAPACITY_FPS and self.filter.is_empty:
                anomalies.append("Tasa cercana al límite del puerto serie: los periodos medidos pueden estar sesgados")
            return CanCaptureSummary(
                duration_s=round(duration, 2), frames=self.total, fps=round(fps, 1), unique_ids=len(ids),
                filter=self.filter.describe(), dropped=self.evicted, buffer_full_events=self.buffer_full_events,
                bus_errors=self.bus_errors, top_ids=ids[:top], anomalies=anomalies[:12])


# ---------------------------------------------------------------------------- exportación
def export_csv(frames: list[CANFrame], path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["t_s", "id", "extended", "dlc", "data", "delta_ms"])
        for f in frames:
            writer.writerow([f"{f.t:.4f}", f.id_hex, int(f.extended), f.dlc, f.data_spaced,
                             "" if f.delta_ms is None else f"{f.delta_ms:.1f}"])
    return path


def export_candump(frames: list[CANFrame], path: Path, epoch: float = 0.0, interface: str = "vlinker0") -> Path:
    """Formato `candump -l` (compatible con can-utils: canplayer, cansniffer, SavvyCAN)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for f in frames:
            fh.write(f"({epoch + f.t:.6f}) {interface} {f.id_hex}#{f.data}\n")
    return path
