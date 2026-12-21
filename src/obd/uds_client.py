"""Cliente de peticiones extendidas (UDS 0x22 ReadDataByIdentifier / KWP 0x21) a módulos concretos.

Flujo por módulo, todo dentro de `transport.exclusive()` para que el SessionLogger nunca envíe un
Mode 01 con un header ajeno ni lea la respuesta de otro módulo:

    ATCP 18 + ATSH DA18F1   (29-bit)   |  ATSH 7E1   (11-bit)
    ATCRA 18DAF118                     |  ATCRA 7E9
    22 1101 → 62 11 01 …  / 7F 22 31 / NO DATA
    finally: ATSH funcional, ATCP 18, ATCRA (sin argumento) y ATAR

Un DID con NRC o sin respuesta se marca como no disponible y el resto continúa.
"""

from __future__ import annotations

import ast
import logging
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from ..models.extended import (
    DIDDefinition,
    ExtendedReading,
    ModuleSpec,
    VehicleProfileSpec,
    check_formula,
    signal_id,
)
from .protocol import ELM327, AdapterError, NoDataError, OBDError, OBDResponse, UnableToConnectError
from .transport import TransportTimeoutError

log = logging.getLogger(__name__)

# Servicios que la consola y la IA pueden mandar a mano: sólo lecturas. OBD-II 01/02/03/06/07/09/0A (datos, freeze
# frame, códigos, monitores, VIN), KWP2000 18/21 y UDS 19/22. Todo lo demás se rechaza.
RAW_READ_SERVICES = frozenset({"01", "02", "03", "06", "07", "09", "0A", "18", "19", "21", "22"})

# Códigos de respuesta negativa ISO 14229 más comunes.
NRC_NAMES: dict[int, str] = {
    0x10: "generalReject",
    0x11: "serviceNotSupported",
    0x12: "subFunctionNotSupported",
    0x13: "incorrectMessageLength",
    0x14: "responseTooLong",
    0x21: "busyRepeatRequest",
    0x22: "conditionsNotCorrect",
    0x31: "requestOutOfRange (DID no existe)",
    0x33: "securityAccessDenied",
    0x7E: "subFunctionNotSupportedInActiveSession",
    0x7F: "serviceNotSupportedInActiveSession",
    0x80: "serviceNotSupportedInActiveDiagnosticMode",
}
NRC_PENDING = 0x78

# Los mismos códigos, explicados en español para la interfaz y los mensajes de error.
NRC_TEXT_ES: dict[int, str] = {
    0x10: "rechazo general del módulo",
    0x11: "el módulo no tiene ese servicio",
    0x12: "el módulo no acepta esa variante del servicio",
    0x13: "largo del mensaje incorrecto",
    0x14: "la respuesta no cabe en un mensaje",
    0x21: "módulo ocupado: repetir la petición",
    0x22: "condiciones no correctas (motor, velocidad, voltaje o contacto)",
    0x24: "orden de peticiones incorrecto",
    0x25: "otro módulo no respondió a tiempo",
    0x26: "falla al ejecutar la acción pedida",
    0x31: "fuera de rango (ese identificador no existe)",
    0x33: "acceso de seguridad denegado",
    0x35: "clave de seguridad inválida",
    0x36: "demasiados intentos de acceso",
    0x37: "hay que esperar antes de reintentar el acceso",
    0x70: "no acepta descargas",
    0x72: "falla general de programación",
    0x78: "respuesta pendiente: el módulo pidió más tiempo",
    0x7E: "esa variante no está disponible en la sesión actual",
    0x7F: "ese servicio no está disponible en la sesión actual",
    0x80: "no está disponible en el modo de diagnóstico actual",
    0x81: "rpm demasiado altas", 0x82: "rpm demasiado bajas", 0x83: "el motor está encendido",
    0x84: "el motor está apagado", 0x88: "el vehículo se está moviendo", 0x8D: "voltaje demasiado alto",
    0x8E: "voltaje demasiado bajo",
}


def nrc_text(code: int) -> str:
    """«NRC 0x22 condiciones no correctas (…)»: código UDS con su explicación en español."""
    return f"NRC 0x{code:02X} {NRC_TEXT_ES.get(code, NRC_NAMES.get(code, 'desconocido'))}"
# Estos NRC son definitivos: no tiene sentido reintentar el DID en esta conexión.
PERMANENT_NRC = {0x11, 0x12, 0x31, 0x33, 0x7F}
DEFAULT_PRIORITY = "18"


# ---------------------------------------------------------------------------- fórmulas
def _s(value: int, bits: int) -> int:
    return value - (1 << bits) if value & (1 << (bits - 1)) else value


_MAX_BITS = 4096           # tamaño máximo de un entero intermedio
_MAX_EXPONENT = 16
_MAX_SHIFT = 64


def _safe_pow(base: float, exponent: float) -> float:
    """``**`` acotado: ``9**9**9`` colgaría la app calculando un entero de millones de cifras."""
    if abs(exponent) > _MAX_EXPONENT or (isinstance(base, int) and base.bit_length() * abs(exponent) > _MAX_BITS):
        raise ValueError("potencia demasiado grande")
    result = base ** exponent
    if isinstance(result, complex):
        raise ValueError("potencia sin resultado real")  # noqa: TRY004
    return float(result) if isinstance(result, float) else int(result)


def _safe_lshift(value: int, bits: int) -> int:
    if not 0 <= bits <= _MAX_SHIFT or value.bit_length() + bits > _MAX_BITS:
        raise ValueError("desplazamiento de bits fuera de rango")
    return value << bits


class _BoundedOperators(ast.NodeTransformer):
    """Cambia ``**`` y ``<<`` por sus versiones acotadas (se aplica después de validar la fórmula)."""

    def visit_BinOp(self, node: ast.BinOp) -> ast.AST:
        self.generic_visit(node)
        name = {ast.Pow: "_pow", ast.LShift: "_shl"}.get(type(node.op))
        if name is None:
            return node
        return ast.copy_location(ast.Call(ast.Name(name, ast.Load()), [node.left, node.right], []), node)


_FUNCS = {
    "_pow": _safe_pow,         # nombres internos: check_formula no los admite en el texto de la fórmula
    "_shl": _safe_lshift,
    "s8": lambda a: _s(int(a) & 0xFF, 8),
    "s16": lambda a, b: _s(((int(a) & 0xFF) << 8) | (int(b) & 0xFF), 16),
    "u16": lambda a, b: ((int(a) & 0xFF) << 8) | (int(b) & 0xFF),
    "u24": lambda a, b, c: ((int(a) & 0xFF) << 16) | ((int(b) & 0xFF) << 8) | (int(c) & 0xFF),
    "u32": lambda a, b, c, d: (((int(a) & 0xFF) << 24) | ((int(b) & 0xFF) << 16) | ((int(c) & 0xFF) << 8)
                               | (int(d) & 0xFF)),
    "bit": lambda value, n: (int(value) >> int(n)) & 1,
    "min": min,
    "max": max,
    "abs": abs,
    "round": round,
}


class Formula:
    """Fórmula validada por AST y compilada una sola vez. Sin builtins ni atributos."""

    def __init__(self, text: str) -> None:
        self.text = text
        tree = ast.fix_missing_locations(_BoundedOperators().visit(check_formula(text)))
        self._code = compile(tree, f"<formula {text}>", "eval")

    def evaluate(self, data: bytes) -> float:
        names: dict[str, object] = {name: 0 for name in "ABCDEFGH"}
        for index, byte in enumerate(data[:8]):
            names["ABCDEFGH"[index]] = byte
        names["N"] = int.from_bytes(data, "big") if data else 0
        names["X"] = names["N"]
        names.update(_FUNCS)
        result = eval(self._code, {"__builtins__": {}}, names)
        return float(result)


# ---------------------------------------------------------------------------- cliente
class DIDKnowledgeLike(Protocol):
    """Lo aprendido de este VIN (services.did_knowledge.DIDKnowledge): soporte persistente y calibraciones."""

    def unsupported_detail(self, tx: str, request: str) -> str | None: ...
    def record(self, tx: str, request: str, ok: bool, nrc: int | None = None, detail: str | None = None,
               profile: str | None = None) -> None: ...
    def correct(self, sid: str, value: float) -> tuple[float, bool]: ...


@dataclass
class DIDStatus:
    """Disponibilidad aprendida en esta conexión (por módulo + DID)."""

    available: bool | None = None
    last_nrc: int | None = None
    failures: int = 0
    detail: str | None = None


@dataclass
class UDSClient:
    elm: ELM327
    profile_name: str = "manual"
    request_timeout_s: float = 0.6
    max_failures: int = 3
    status: dict[tuple[str, str], DIDStatus] = field(default_factory=dict)
    knowledge: DIDKnowledgeLike | None = None   # soporte y calibraciones de este VIN (persisten entre conexiones)

    def __post_init__(self) -> None:
        self._formulas: dict[str, Formula] = {}

    # --- headers -------------------------------------------------------------------------
    @property
    def is_29bit(self) -> bool:
        number = self.elm.protocol.protocol_number if self.elm.protocol else "6"
        return number.upper() in {"7", "9", "A"}

    @property
    def is_can(self) -> bool:
        number = self.elm.protocol.protocol_number if self.elm.protocol else "6"
        return number.upper() in {"6", "7", "8", "9", "A", "B", "C"}

    def _set_headers(self, tx: str, rx: str) -> None:
        if len(tx) == 8:
            if not self.is_29bit:
                raise AdapterError(f"Header 29-bit {tx} en un bus de 11 bits")
            self.elm.send_at(f"ATCP{tx[:2]}", expect_ok=True)
            self.elm.send_at(f"ATSH{tx[2:]}", expect_ok=True)
        else:
            if self.is_29bit:
                raise AdapterError(f"Header 11-bit {tx} en un bus de 29 bits")
            self.elm.send_at(f"ATSH{tx}", expect_ok=True)
        self.elm.send_at(f"ATCRA{rx}", expect_ok=True)

    def restore_defaults(self) -> None:
        """Vuelve al header funcional OBD y quita filtros de recepción. Nunca lanza."""
        commands = (["ATCP18", "ATSHDB33F1"] if self.is_29bit else ["ATSH7DF"]) + ["ATCRA", "ATAR"]
        for command in commands:
            for attempt in (1, 2):
                try:
                    self.elm.send_at(command, expect_ok=True)
                    break
                except (AdapterError, TransportTimeoutError) as exc:
                    if attempt == 2:
                        log.warning("No se pudo restaurar %s: %s", command, exc)

    # --- lectura -------------------------------------------------------------------------
    def _formula(self, did: DIDDefinition) -> Formula:
        cached = self._formulas.get(did.key)
        if cached is None or cached.text != did.formula:
            cached = Formula(did.formula)
            self._formulas[did.key] = cached
        return cached

    def is_skipped(self, module: str, did: DIDDefinition) -> bool:
        st = self.status.get((module, did.request_hex))
        return st is not None and st.available is False and (
            st.last_nrc in PERMANENT_NRC or st.failures >= self.max_failures)

    def _mark(self, module: str, did: DIDDefinition, ok: bool, nrc: int | None = None, detail: str | None = None) -> None:
        st = self.status.setdefault((module, did.request_hex), DIDStatus())
        if ok:
            st.available, st.failures, st.last_nrc, st.detail = True, 0, None, None
        else:
            st.available = False
            st.failures += 1
            st.last_nrc = nrc
            st.detail = detail

    def _learn(self, module: ModuleSpec, did: DIDDefinition, ok: bool, nrc: int | None = None,
               detail: str | None = None) -> None:
        if self.knowledge is None:
            return
        tx = (did.tx_header or module.tx_header).upper()
        try:
            self.knowledge.record(tx, did.request_hex, ok, nrc, detail, self.profile_name)
        except Exception:                       # guardar lo aprendido nunca debe cortar la lectura
            log.exception("No se pudo guardar el soporte de %s %s", tx, did.request_hex)

    def _reading(self, did: DIDDefinition, module: str, **kwargs: object) -> ExtendedReading:
        return ExtendedReading(profile=self.profile_name, key=did.key, name=did.name, module=module, did=did.did,
                               mode=did.mode, unit=did.unit, **kwargs)

    def _query_one(self, did: DIDDefinition, module: ModuleSpec,
                   cache: dict[str, OBDResponse | Exception] | None = None) -> ExtendedReading:
        """Lee un DID. Con `cache`, varias señales del mismo comando (p.ej. las cuatro presiones de llanta
        de un perfil OBDb) comparten UNA petición al módulo en este ciclo."""
        rx = (did.rx_header or module.rx_header).upper()
        try:
            if cache is not None and did.request_hex in cache:
                cached = cache[did.request_hex]
                if isinstance(cached, Exception):
                    raise cached
                response = cached
            else:
                try:
                    response = self.elm.request(did.request_hex, timeout=self.request_timeout_s)
                except (NoDataError, AdapterError, UnableToConnectError, TransportTimeoutError) as exc:
                    if cache is not None:
                        cache[did.request_hex] = exc
                    raise
                if cache is not None:
                    cache[did.request_hex] = response
        except NoDataError:
            self._mark(module.id, did, False, detail="NO DATA")
            return self._reading(did, module.id, status="no_data", detail="El módulo no respondió (NO DATA)")
        except (AdapterError, UnableToConnectError, TransportTimeoutError) as exc:
            self._mark(module.id, did, False, detail=str(exc))
            return self._reading(did, module.id, status="error", detail=str(exc))

        did_bytes = bytes.fromhex(did.did)
        positive = 0x62 if did.mode == "22" else 0x61
        request_sid = int(did.mode, 16)
        messages = [m for m in response.messages if m.ecu in (rx, "UNK")] or list(response.messages)
        nrc: int | None = None
        for message in messages:
            payload = message.payload
            if len(payload) >= 3 and payload[0] == 0x7F and payload[1] == request_sid:
                if payload[2] == NRC_PENDING:
                    continue  # responsePending: la respuesta real viene en otro mensaje
                nrc = payload[2]
                continue
            if payload[:1] == bytes([positive]) and payload[1 : 1 + len(did_bytes)] == did_bytes:
                data = payload[1 + len(did_bytes):]
                window = data[did.start_byte : did.start_byte + did.length]
                if len(window) < did.length:
                    detail = f"Respuesta corta: {len(data)} bytes, se esperaban {did.start_byte + did.length}"
                    self._mark(module.id, did, False, detail=detail)
                    return self._reading(did, module.id, status="error", raw_hex=payload.hex().upper(), detail=detail)
                try:
                    value = self._formula(did).evaluate(window)
                except (ArithmeticError, ValueError, TypeError) as exc:
                    detail = f"Fórmula {did.formula!r}: {exc}"
                    self._mark(module.id, did, False, detail=detail)
                    return self._reading(did, module.id, status="error", raw_hex=payload.hex().upper(), detail=detail)
                self._mark(module.id, did, True)
                self._learn(module, did, True)
                if self.knowledge is not None:
                    corrected, calibrated = self.knowledge.correct(signal_id(module, did), value)
                    if calibrated:
                        return self._reading(did, module.id, value=round(corrected, 4), raw_hex=payload.hex().upper(),
                                             uncorrected=round(value, 4), calibrated=True)
                return self._reading(did, module.id, value=round(value, 4), raw_hex=payload.hex().upper())
        if nrc is not None:
            name = NRC_NAMES.get(nrc, "NRC desconocido")
            self._mark(module.id, did, False, nrc=nrc, detail=f"NRC 0x{nrc:02X} {name}")
            self._learn(module, did, False, nrc, f"NRC 0x{nrc:02X} {name}")
            return self._reading(did, module.id, status="nrc", detail=f"7F {did.mode} {nrc:02X} · {name}")
        self._mark(module.id, did, False, detail="Respuesta sin el DID pedido")
        raw = " | ".join(m.payload.hex().upper() for m in response.messages)
        return self._reading(did, module.id, status="error", raw_hex=raw[:120], detail="Respuesta sin el DID pedido")

    def read_dids(
        self,
        profile: VehicleProfileSpec,
        dids: Iterable[DIDDefinition] | None = None,
        include_skipped: bool = False,
    ) -> list[ExtendedReading]:
        """Lee los DIDs pedidos agrupándolos por (tx, rx) para cambiar de header una sola vez por módulo."""
        if not self.is_can:
            raise AdapterError("Las peticiones Mode 22 con headers sólo están soportadas en buses CAN (ISO 15765)")
        selected = list(profile.dids if dids is None else dids)
        groups: dict[tuple[str, str, str], list[DIDDefinition]] = {}
        readings: list[ExtendedReading] = []
        for did in selected:
            module = profile.module(did.target_module)
            if self.knowledge is not None:
                learned = self.knowledge.unsupported_detail(did.tx_header or module.tx_header, did.request_hex)
                if learned is not None:
                    readings.append(self._reading(did, module.id, status="disabled",
                                                  detail=f"No existe en este auto: {learned}"))
                    continue
            st_known = self.status.get((module.id, did.request_hex))
            permanent = st_known is not None and st_known.last_nrc in PERMANENT_NRC
            # `include_skipped` (lectura manual) reintenta fallas pasajeras (NO DATA, timeouts), nunca un
            # «no existe» definitivo: un perfil comunitario puede traer cientos de DIDs ajenos a este motor.
            if (permanent or not include_skipped) and self.is_skipped(module.id, did):
                st = self.status[(module.id, did.request_hex)]
                readings.append(self._reading(did, module.id, status="disabled",
                                              detail=f"No disponible: {st.detail or 'sin respuesta'}"))
                continue
            tx = (did.tx_header or module.tx_header).upper()
            rx = (did.rx_header or module.rx_header).upper()
            groups.setdefault((module.id, tx, rx), []).append(did)

        for (module_id, tx, rx), group in groups.items():
            module = profile.module(module_id)
            with self.elm.transport.exclusive():
                try:
                    try:
                        self._set_headers(tx, rx)
                    except (AdapterError, TransportTimeoutError) as exc:
                        for did in group:
                            readings.append(self._reading(did, module_id, status="error",
                                                          detail=f"No se pudo fijar el header {tx}/{rx}: {exc}"))
                        continue
                    responses: dict[str, OBDResponse | Exception] = {}
                    for did in group:
                        readings.append(self._query_one(did, module, responses))
                finally:
                    # Siempre: aunque haya NRC, timeout o una excepción, el resto del programa
                    # (SessionLogger, DTCs) debe volver a hablar con el header funcional.
                    if self.elm.transport.is_open:
                        self.restore_defaults()
        order = {d.key: i for i, d in enumerate(selected)}
        return sorted(readings, key=lambda r: order.get(r.key, 0))

    def read_raw(self, tx: str, rx: str, request_hex: str) -> list[tuple[str, str]]:
        """Petición manual (consola de la UI/CLI): devuelve [(ecu, payload hex)] sin interpretar."""
        if not self.is_can:
            raise AdapterError("Peticiones con header sólo en CAN")
        cleaned = request_hex.replace(" ", "").upper()
        if not cleaned or len(cleaned) % 2 or any(c not in "0123456789ABCDEF" for c in cleaned):
            raise ValueError(f"Petición hex inválida: {request_hex!r}")
        if cleaned[:2] not in RAW_READ_SERVICES:
            # Lista de PERMITIDOS, no de prohibidos: un servicio desconocido (p. ej. 0x3B o 0x30 de KWP2000, que
            # escriben o mueven actuadores) queda fuera aunque nadie lo haya previsto.
            raise ValueError(f"Servicio 0x{cleaned[:2]} bloqueado: la consola sólo permite lecturas "
                             f"({', '.join(sorted(RAW_READ_SERVICES))})")
        with self.elm.transport.exclusive():
            try:
                self._set_headers(tx.upper(), rx.upper())
                try:
                    response = self.elm.request(cleaned, timeout=self.request_timeout_s * 2)
                except NoDataError:
                    return []
                return [(m.ecu, m.payload.hex(" ").upper()) for m in response.messages]
            finally:
                if self.elm.transport.is_open:
                    self.restore_defaults()


class ExtendedPoller:
    """Decide qué DIDs tocan en cada ciclo del SessionLogger (fast ≥1 s, slow cada 10 s)."""

    def __init__(
        self,
        client: UDSClient,
        profile: VehicleProfileSpec,
        dids: Sequence[DIDDefinition] | None = None,
        fast_interval_s: float = 1.0,
        slow_interval_s: float = 10.0,
        fast_keys: Iterable[str] = (),
    ) -> None:
        self.client = client
        self.profile = profile
        selected = list(profile.dids if dids is None else dids)
        promoted = set(fast_keys)        # p. ej. el Asistente pide la transmisión cada segundo
        self.fast = [d for d in selected if d.rate == "fast" or d.key in promoted]
        self.slow = [d for d in selected if d.rate == "slow" and d.key not in promoted]
        self.fast_interval_s = max(0.5, fast_interval_s)
        self.slow_interval_s = max(self.fast_interval_s, slow_interval_s)
        self._next_fast = 0.0
        self._next_slow = 0.0
        self.last: dict[str, ExtendedReading] = {}

    def due(self) -> bool:
        now = time.monotonic()
        return (bool(self.fast) and now >= self._next_fast) or (bool(self.slow) and now >= self._next_slow)

    def poll(self) -> list[ExtendedReading]:
        now = time.monotonic()
        batch: list[DIDDefinition] = []
        if self.fast and now >= self._next_fast:
            batch += self.fast
            self._next_fast = now + self.fast_interval_s
        if self.slow and now >= self._next_slow:
            batch += self.slow
            self._next_slow = now + self.slow_interval_s
        if not batch:
            return []
        try:
            readings = self.client.read_dids(self.profile, batch)
        except AdapterError as exc:
            log.warning("DIDs extendidos no disponibles: %s", exc)
            self.fast, self.slow = [], []
            return []
        dropped = {r.key for r in readings if r.status == "disabled"}
        if dropped:
            # Ya se registraron como NRC/NO DATA; no se vuelven a pedir ni a guardar en esta conexión.
            self.fast = [d for d in self.fast if d.key not in dropped]
            self.slow = [d for d in self.slow if d.key not in dropped]
        for reading in readings:
            if reading.status == "disabled" and reading.key in self.last:
                continue
            self.last[reading.key] = reading
        return [r for r in readings if r.status != "disabled"]


def poll_once(client: UDSClient, profile: VehicleProfileSpec, rate: str | None = None) -> list[ExtendedReading]:
    dids: Sequence[DIDDefinition] = [d for d in profile.dids if rate is None or d.rate == rate]
    try:
        return client.read_dids(profile, dids)
    except OBDError as exc:
        log.warning("Lectura de DIDs fallida: %s", exc)
        return [ExtendedReading(profile=profile.name, key=d.key, name=d.name, module=d.target_module, did=d.did,
                                mode=d.mode, unit=d.unit, status="error", detail=str(exc)) for d in dids]
