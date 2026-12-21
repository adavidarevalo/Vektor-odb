"""Códigos de falla de TODOS los módulos (airbag, ABS, TPMS, carrocería…), no sólo motor/emisiones.

El OBD-II genérico (modos 03/07/0A) sólo habla con el motor y la transmisión, por eso un testigo de
airbag o de presión de llantas no aparece ahí: esos códigos viven en su propio módulo. Este escáner
pregunta a cada dirección CAN física con servicios de SÓLO LECTURA:

* UDS (ISO 14229) ``19 02 FF`` — reportDTCByStatusMask → ``59 02 <máscara> [DTC(3) estado]…``
  (si rechaza la máscara: ``19 02 09`` / ``19 02 08``; si dice «sin códigos»: ``19 0A``, la lista de
  todos los DTC que soporta con su estado, para no perder uno con un estado poco común).
* KWP2000 sobre CAN (ISO 14230) ``18 02 FF 00`` — readDTCByStatus → ``58 <n> [DTC(2) estado]…``
  (muchos módulos de carrocería de Hyundai/Kia 2010-2018 siguen hablando KWP).
* Si el módulo exige otra sesión (el airbag suele hacerlo), abre la sesión EXTENDIDA ``10 03``, repite
  las lecturas y vuelve siempre a ``10 01``.

Nunca envía borrado (14), sesión de programación (10 02), seguridad (27) ni nada que escriba:
``_assert_read_only`` lo bloquea aunque alguien lo pida. Borrar los códigos de un módulo es otra clase,
:class:`~vektor_obd.obd.module_clear.ModuleDTCClearer`, que sólo se usa a pedido del usuario.

Con ``buses=["HS-CAN", "MS-CAN"]`` repite el escaneo en el MS-CAN del conector (Ford, Mazda…): ver
:mod:`~vektor_obd.obd.bus_manager`. Para no pisar IDs de respuesta, en 11 bits
sólo se pregunta a 7x0–7x7 (la respuesta llega en +8: 7x8–7xF).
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

# Direcciones de 11 bits conocidas. Los nombres sin «OBD» son los habituales del fabricante y se
# muestran como «probable»: lo que cuenta es la dirección que respondió.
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

# Escaneo rápido: grupos donde viven casi todos los módulos de seguridad/carrocería.
QUICK_11BIT = [f"{base + i:03X}" for base in (0x7E0, 0x7D0, 0x7A0, 0x7B0, 0x7C0) for i in range(8)] + \
    ["760", "737", "726", "720", "780", "740", "772", "745", "743", "750"]
FULL_11BIT = [f"{base + i:03X}" for base in range(0x700, 0x7F0, 0x10) for i in range(8)]
QUICK_29BIT = ["10", "11", "18", "28", "29", "30", "40", "53", "58", "60", "61", "A0", "A1", "B0", "C0", "D0"]
FULL_29BIT = [f"{i:02X}" for i in range(0x100) if i not in (0xF1, 0x33)]


@dataclass(frozen=True)
class ModuleDTC:
    code: str            # «B1620»
    ftb: int | None      # failure type byte de UDS (None en KWP)
    status: int
    state: ModuleDTCState
    lamp: bool           # el módulo pide encender un testigo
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
    note: str | None = None                     # no se pudieron leer sus códigos: por qué
    trace: list[str] = field(default_factory=list)   # «19 02 FF → NRC 0x7F …» para depurar en autos reales
    extended_session: bool = False              # se leyó tras abrir la sesión extendida (10 03)
    bus: BusName = "HS-CAN"                     # bus por el que contestó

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
    notes: list[str] = field(default_factory=list)     # p. ej. «MS-CAN no disponible en este adaptador»

    @property
    def dtcs(self) -> list[tuple[ModuleScanEntry, ModuleDTC]]:
        return [(m, d) for m in self.modules for d in m.dtcs]

    @property
    def lamp_on(self) -> bool:
        return any(d.lamp for _, d in self.dtcs)

    @property
    def unread(self) -> list[ModuleScanEntry]:
        """Módulos que contestan pero cuyos códigos NO se pudieron leer: «sin códigos» sería mentira."""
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
    """Guarda el detalle técnico del escaneo en ``<directory>/AAAAMMDD-HHMMSS.txt`` (conserva los ``keep``
    más recientes): así un escaneo hecho en el auto se puede revisar después sin copiarlo a mano."""
    directory.mkdir(parents=True, exist_ok=True)
    now = datetime.now()
    path = directory / f"{now:%Y%m%d-%H%M%S}.txt"
    header = f"Vektor OBD · escaneo de módulos · {now:%Y-%m-%d %H:%M:%S}" + (f" · {vehicle}" if vehicle else "")
    path.write_text(header + "\n" + result.technical_detail() + "\n", encoding="utf-8")
    for old in sorted(directory.glob("*.txt"))[:-keep]:
        old.unlink(missing_ok=True)
    return path


# ---------------------------------------------------------------------------- decodificación
def _uds_state(status: int) -> ModuleDTCState | None:
    # bit 0 testFailed, bit 1 testFailedThisOperationCycle, bit 7 warningIndicatorRequested: falla actual.
    if status & 0x83:
        return "active"
    if status & 0x08:
        return "stored"
    if status & 0x04:
        return "pending"
    if status & 0x20:
        return "history"
    return None          # sólo «prueba no completada»: no es una falla


def decode_uds_dtcs(payload: bytes) -> list[ModuleDTC]:
    """``59 02|0A <máscara> [H M L estado]…`` → DTCs con falla real (ignora «prueba no completada»)."""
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
    """``58 <n> [H L estado]…``; estado bits 5-6: 01 guardado, 10 pendiente, 11 presente; bit 7 testigo."""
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


# NRC que significan «el servicio existe, pero no en esta sesión / condición».
NEEDS_SESSION = {0x7E, 0x7F, 0x80, 0x22}
# Rechazo de la máscara o del sub-servicio: probar otra máscara.
BAD_MASK = {0x12, 0x31}

# Servicios que NUNCA se envían desde el escáner: borrar (14), reset (11), seguridad (27), escrituras
# (2E/2F/3B), rutinas (31), descargas (34-37), control de comunicación/DTC (28/85) y programación (10 02/85).
_FORBIDDEN_SERVICES = {"11", "14", "27", "28", "2E", "2F", "31", "34", "35", "36", "37", "3B", "3D", "85"}
# 10 01 default UDS · 10 03 extendida UDS · 10 81 sesión estándar KWP2000 (Hyundai/Kia de carrocería).
_ALLOWED_SESSIONS = {"1001", "1003", "1081"}
# Marcas cuyos módulos de carrocería/seguridad 2010-2018 suelen hablar KWP2000 sobre CAN.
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
    """Máscaras para ``19 02`` cuando FF no trae nada: la de disponibilidad del módulo (si no es FF), falla
    confirmada o actual (09) y cada bit útil por separado, sólo los que el módulo dice soportar."""
    out: list[int] = []
    for mask in (available, 0x09, 0x08, 0x01, 0x80, 0x04, 0x20):
        mask &= available
        if mask and mask != 0xFF and mask not in out:
            out.append(mask)
    return out


def _nrc(payload: bytes, service: int) -> int | None:
    return payload[2] if len(payload) >= 3 and payload[0] == 0x7F and payload[1] == service else None


# ---------------------------------------------------------------------------- escáner
def addresses_for(can_bits: int, full: bool, make: str | None = None,
                  extra: Iterable[tuple[str, str, str]] = ()) -> list[tuple[str, str, str]]:
    """[(tx, rx, nombre)] a sondear. ``extra`` añade los módulos de un perfil de DIDs."""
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
    """Recorre direcciones físicas y pide los DTCs de cada módulo que conteste."""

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
                # «responsePending»: el módulo pide más tiempo; una segunda vuelta suele traer la respuesta.
                time.sleep(0.3)
                payloads = [m.payload for m in self.elm.request(request, timeout=3.0).messages if m.payload]
        except NoDataError:
            payloads = []
        # Un 0x78 seguido de la respuesta real llega en la misma lectura: el detalle debe mostrar la real.
        final = [p for p in payloads if _nrc(p, p[1] if len(p) > 1 else 0) != 0x78]
        payloads = final or payloads
        if trace is not None:
            trace.append(f"{_spaced(request)} → {_describe(payloads)}")
        return payloads

    @staticmethod
    def _positive(replies: list[bytes], prefix: bytes) -> bytes | None:
        return next((p for p in replies if p[:len(prefix)] == prefix), None)

    def _uds_dtcs(self, entry: ModuleScanEntry, first: list[bytes]) -> tuple[bytes | None, int | None]:
        """19 02 FF (ya enviado: ``first``) → otras máscaras → 19 0A. Devuelve (respuesta positiva, NRC)."""
        positive = self._positive(first, b"\x59\x02")
        nrc = _nrc(first[0], 0x19) if first and positive is None else None
        if positive is None and nrc in BAD_MASK:
            for mask in ("190209", "190208"):
                replies = self._ask(mask, entry.trace)
                positive = self._positive(replies, b"\x59\x02")
                if positive is not None:
                    break
        if positive is not None and not decode_uds_dtcs(positive):
            # «Sin códigos» con la máscara pedida: la lista completa con estado no deja escapar ninguno.
            supported = self._positive(self._ask("190A", entry.trace), b"\x59\x0A")
            if supported is not None and decode_uds_dtcs(supported):
                positive = supported
            else:
                positive = self._uds_by_single_masks(entry, positive)
        return positive, nrc

    def _uds_by_single_masks(self, entry: ModuleScanEntry, empty: bytes) -> bytes:
        """Último recurso cuando ``19 02 FF`` dice «sin códigos» y ``19 0A`` no existe (como el airbag de
        Hyundai, que contesta ``59 02 89`` vacío y ``19 0A`` → NRC 0x12): hay módulos que sólo devuelven un
        código si su estado tiene TODOS los bits de la máscara pedida, así que FF nunca coincide. Cuenta los
        códigos con ``19 01`` (sólo para el detalle) y pregunta con la máscara de disponibilidad y con cada
        uno de sus bits por separado; junta todo lo que aparezca. Devuelve ``empty`` si nada aparece."""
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
        """Abre la sesión de diagnóstico EXTENDIDA (10 03: sólo habilita servicios de lectura; nunca la 10 02
        de programación), repite las lecturas UDS y KWP y vuelve SIEMPRE a la sesión por defecto (10 01)."""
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
        """UDS dijo «sin códigos»: prueba KWP 18 en la misma sesión y sólo se queda con él si trae códigos."""
        protocol, dtcs = entry.protocol, entry.dtcs
        if not (self._read_kwp(entry) and entry.dtcs):
            entry.protocol, entry.dtcs = protocol, dtcs

    def _read_kwp(self, entry: ModuleScanEntry) -> bool:
        # readDTCByStatus: tipo 02 (todos los identificados) y 00 (guardados), grupo FF00 (todos los sistemas).
        for request in ("1802FF00", "1800FF00"):
            replies = self._ask(request, entry.trace)
            positive = self._positive(replies, b"\x58")
            if positive is not None:
                entry.protocol = "KWP"
                entry.dtcs = decode_kwp_dtcs(positive)
                return True
            if not replies or _nrc(replies[0], 0x18) == 0x11:
                break                       # KWP 18 no existe en este módulo: no insistir
        return False

    def _read_in_kwp_session(self, entry: ModuleScanEntry) -> bool:
        """Dialecto Hyundai/Kia: abre la sesión ESTÁNDAR de KWP2000 (10 81, sólo lectura) y repite las
        lecturas KWP y UDS. Vuelve con 10 01 para dejar el módulo como estaba."""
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
        self.client._set_headers(tx, rx)       # mismo manejo de ATSH/ATCP/ATCRA que los DIDs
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
            # Último intento: hay módulos que contestan «no soportado» (0x11) en vez de «no en esta sesión».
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
        """Vuelve a leer los códigos de UN módulo (p. ej. después de borrarlos). None si no contesta."""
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
                                    log.debug("Módulo %s %s: %s", bus, tx, exc)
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
