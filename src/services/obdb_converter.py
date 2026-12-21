"""Convierte un signalset de OBDb (`signalsets/v3/default.json`) en un perfil de DIDs de Vektor.

OBDb (https://github.com/OBDb, CC BY-SA 4.0) describe, por marca y modelo, peticiones Mode 21/22 y cómo
sacar cada señal de la respuesta:

    {"hdr": "7E1", "rax": "7E9", "cmd": {"22": "01A0"}, "filter": {"to": 2020},
     "signals": [{"id": "X_RPM", "name": "Engine RPM", "path": "Engine",
                  "fmt": {"bix": 32, "len": 16, "div": 4, "unit": "rpm"}}]}

* `bix`/`len`: bits desde el primer byte DESPUÉS del eco del DID, el bit 0 es el más significativo;
* `blsb`: bytes en orden little-endian; `sign`: complemento a dos;
* valor = raw · mul / div + add; `map`: enumeración (se conserva el número crudo y la tabla).
* `filter`/`years`: la v3 no usa archivos por año; cada comando dice a qué años aplica (unión de
  `to` ≤ año, `from` ≥ año y la lista `years`). Sin `filter` aplica a todos.

Cada señal se traduce a una fórmula de Vektor (A..H, N y operaciones de bits) que valida el mismo AST
seguro que los perfiles escritos a mano: nada de OBDb se ejecuta como código. Lo que no se puede traducir
con certeza (control de flujo especial `fcm1`, direccionamiento extendido, little-endian sin alinear a
byte, campos de más de 8 bytes) se omite y se reporta, en vez de adivinar.

Todas las señales salen con `source="obdb"`, `verified=False` y `rate="slow"`: son definiciones
comunitarias que pueden no aplicar al motor conectado, y un perfil grande no debe quitarle tiempo
de bus a la telemetría Mode 01.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from ..models.extended import DIDDefinition, ModuleSpec, VehicleMatch, VehicleProfileSpec

OBDB_LICENSE = "CC BY-SA 4.0"
OBDB_CONTACT = "obdb@clutch.engineering"
OBDB_ORG_URL = "https://github.com/OBDb"
OBDB_SOURCE = "obdb"

# Unidades de OBDb → símbolo que muestra Vektor.
UNITS: dict[str, str] = {
    "celsius": "°C", "fahrenheit": "°F", "kilometersPerHour": "km/h", "milesPerHour": "mph", "percent": "%",
    "volts": "V", "millivolts": "mV", "amps": "A", "milliamps": "mA", "rpm": "rpm", "kilopascal": "kPa",
    "kilopascals": "kPa", "pascal": "Pa", "bars": "bar", "psi": "psi", "liters": "L", "gallons": "gal",
    "kilometers": "km", "miles": "mi", "meters": "m", "degrees": "°", "seconds": "s", "minutes": "min",
    "hours": "h", "milliseconds": "ms", "newtonMeters": "N·m", "kilowatts": "kW", "watts": "W",
    "kilowattHours": "kWh", "gramsPerSecond": "g/s", "litersPerHour": "L/h", "ohms": "Ω", "hertz": "Hz",
    "metersPerSecondSquared": "m/s²", "degreesPerSecond": "°/s", "scalar": "", "offon": "", "yesno": "",
    "normal": "", "unknown": "",
}

# Tipo de ECU de OBDb (`ecu[].type`) o ruta de las señales → id corto del módulo.
_ECU_TYPES = {
    "engine": "ECM", "transmission": "TCM", "abs": "ABS", "cluster": "IPC", "bodyControl": "BCM",
    "battery": "BMS", "hybridControl": "HCU", "airbag": "SRS", "steering": "EPS", "climate": "HVAC",
    "tpms": "TPMS", "gateway": "GW",
}
_PATH_TYPES = {
    "Tires": "TPMS", "Transmission": "TCM", "Engine": "ECM", "Brakes": "ABS", "Climate": "HVAC",
    "Battery": "BMS", "Doors": "BCM", "Lights": "BCM",
}
_MODULE_NAMES = {
    "ECM": "Motor", "TCM": "Transmisión", "ABS": "ABS / ruedas", "IPC": "Tablero", "BCM": "Carrocería",
    "BMS": "Batería", "HCU": "Control híbrido", "SRS": "Airbag", "EPS": "Dirección", "HVAC": "Clima",
    "TPMS": "Presión de llantas", "GW": "Gateway", "MOD": "Módulo",
}
_UNSUPPORTED_COMMAND_KEYS = {"eax": "direccionamiento extendido (eax)", "fcm1": "control de flujo especial (fcm1)",
                             "tst": "tester present (tst)"}
_HEX = re.compile(r"^[0-9A-Fa-f]+$")
_KEY_CLEAN = re.compile(r"[^a-z0-9_]+")


class OBDbError(ValueError):
    """El archivo no es un signalset v3 de OBDb utilizable; el mensaje es para el usuario."""


@dataclass
class SkippedSignal:
    signal_id: str
    name: str
    reason: str


@dataclass
class ConversionResult:
    profile: VehicleProfileSpec
    year: int
    commands_total: int
    commands_for_year: int
    skipped: list[SkippedSignal] = field(default_factory=list)
    excluded_by_year: int = 0

    @property
    def signal_count(self) -> int:
        return len(self.profile.dids)


# ---------------------------------------------------------------------------------------------- años
def applies_to_year(filt: Mapping[str, Any] | None, year: int) -> bool:
    """`filter` de OBDb: unión de `to` (≤), `from` (≥) y `years`. Vacío o ausente = todos los años."""
    if not filt:
        return True
    hit = False
    if "to" in filt:
        hit = hit or year <= int(filt["to"])
    if "from" in filt:
        hit = hit or year >= int(filt["from"])
    if "years" in filt:
        hit = hit or year in {int(y) for y in filt["years"]}
    return hit


# ---------------------------------------------------------------------------------------------- headers
def _header(value: Any, what: str) -> str:
    text = str(value or "").strip().upper()
    if not _HEX.match(text) or len(text) not in (3, 8):
        raise ValueError(f"{what} {value!r} no es un header CAN de 11 (3 hex) o 29 bits (8 hex)")
    return text


def response_header(hdr: str, rax: Any | None) -> str:
    """`rax` si viene; si no, la convención ISO 15765-4: 11 bits = petición + 8; 29 bits = 18DA<tx><rx>."""
    if rax:
        return _header(rax, "rax")
    if len(hdr) == 3:
        return f"{int(hdr, 16) + 8:03X}"
    if hdr.startswith("18DA"):
        return f"18DA{hdr[6:8]}{hdr[4:6]}"
    raise ValueError(f"No se puede deducir el header de respuesta de {hdr}; falta `rax`")


# ---------------------------------------------------------------------------------------------- fórmulas
def _num(value: float) -> str:
    """Constante para la fórmula sin notación científica (el AST sólo acepta números)."""
    if float(value).is_integer():
        return str(int(value))
    return f"{float(value):.12f}".rstrip("0").rstrip(".")


@dataclass(frozen=True)
class Extraction:
    start_byte: int
    length: int
    formula: str


def build_extraction(fmt: Mapping[str, Any]) -> Extraction:
    """Traduce `bix/len/blsb/sign/mul/div/add` a (start_byte, length, fórmula). ValueError si no se puede."""
    try:
        bits = int(fmt["len"])
        bix = int(fmt.get("bix", 0))
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("falta `len` o `bix` no es un entero") from exc
    if bits <= 0 or bix < 0:
        raise ValueError(f"bix={bix} len={bits} fuera de rango")
    start, offset = divmod(bix, 8)
    nbytes = (offset + bits + 7) // 8
    if nbytes > 8:
        raise ValueError(f"campo de {nbytes} bytes (Vektor lee hasta 8 por señal)")
    if start > 250:
        raise ValueError(f"empieza en el byte {start} (máximo 250)")

    if fmt.get("blsb"):
        if offset or bits % 8:
            raise ValueError("little-endian que no empieza ni termina en un byte completo")
        raw = " + ".join(f"{'ABCDEFGH'[i]}" + (f" * {256 ** i}" if i else "") for i in range(nbytes))
        raw = f"({raw})" if nbytes > 1 else raw
    elif offset == 0 and bits % 8 == 0:
        raw = "N"
    else:
        shift = nbytes * 8 - offset - bits
        mask = (1 << bits) - 1
        raw = f"((N >> {shift}) & {mask})" if shift else f"(N & {mask})"

    if fmt.get("sign"):
        raw = f"({raw} - {1 << bits} if {raw} >= {1 << (bits - 1)} else {raw})"

    expression = raw
    mul, div, add = fmt.get("mul", 1), fmt.get("div", 1), fmt.get("add", 0)
    try:
        mul, div, add = float(mul), float(div), float(add)
    except (TypeError, ValueError) as exc:
        raise ValueError("mul/div/add no son números") from exc
    if div == 0:
        raise ValueError("div = 0")
    if mul != 1:
        expression = f"({expression}) * {_num(mul)}"
    if div != 1:
        expression = f"({expression}) / {_num(div)}"
    if add > 0:
        expression = f"{expression} + {_num(add)}"
    elif add < 0:
        expression = f"{expression} - {_num(-add)}"
    return Extraction(start, nbytes, expression)


# ---------------------------------------------------------------------------------------------- módulos
def _module_type(hdr: str, ecu_types: Mapping[str, str], signals: list[Mapping[str, Any]]) -> str:
    if hdr in ecu_types:
        return _ECU_TYPES.get(ecu_types[hdr], "MOD")
    paths = [str(s.get("path", "")).split(".")[0] for s in signals]
    for path in sorted(set(paths), key=paths.count, reverse=True):
        if path in _PATH_TYPES:
            return _PATH_TYPES[path]
    return "MOD"


def _did_key(raw_id: str, used: set[str]) -> str:
    base = _KEY_CLEAN.sub("_", raw_id.lower()).strip("_")[:36] or "obdb"
    if len(base) < 2:
        base = f"obdb_{base}"
    key, n = base, 2
    while key in used:
        key = f"{base[:36]}_{n}"
        n += 1
    return key


def _describe(signal: Mapping[str, Any], fmt: Mapping[str, Any], repo: str) -> str:
    parts = [f"OBDb {repo} · {signal.get('id', '?')} (comunitaria, sin verificar en este auto)"]
    if signal.get("description"):
        parts.append(str(signal["description"])[:200])
    mapping = fmt.get("map")
    if isinstance(mapping, Mapping) and mapping:
        items = [f"{k}={(v or {}).get('description') or (v or {}).get('value', '')}"
                 for k, v in list(mapping.items())[:12] if isinstance(v, Mapping)]
        parts.append("Valores: " + "; ".join(items))
    nulls = [f"{fmt[k]}" for k in ("nullmin", "nullmax") if k in fmt]
    if nulls:
        parts.append(f"{' o '.join(nulls)} = sin dato")
    return " · ".join(parts)


# ---------------------------------------------------------------------------------------------- conversión
def _metric(signal: Mapping[str, Any]) -> str | None:
    value = signal.get("suggestedMetric")
    return value[:60] if isinstance(value, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", value) else None


def convert_signalset(document: Mapping[str, Any], *, repo: str, year: int, make: str | None = None,
                      model: str | None = None, source_url: str | None = None) -> ConversionResult:
    """Convierte el JSON de un signalset v3 al perfil de Vektor para `year`. OBDbError si no es utilizable."""
    if not isinstance(document, Mapping) or not isinstance(document.get("commands"), list):
        raise OBDbError("El archivo no tiene la estructura de un signalset v3 de OBDb (falta `commands`).")
    if not 1980 <= year <= 2100:
        raise OBDbError(f"Año fuera de rango: {year}")
    ecu_types = {}
    for ecu in document.get("ecu") or []:
        if isinstance(ecu, Mapping) and ecu.get("hdr") and ecu.get("type"):
            ecu_types[str(ecu["hdr"]).upper()] = str(ecu["type"])

    commands = [c for c in document["commands"] if isinstance(c, Mapping)]
    modules: dict[tuple[str, str], ModuleSpec] = {}
    module_ids: set[str] = set()
    dids: list[DIDDefinition] = []
    skipped: list[SkippedSignal] = []
    used_keys: set[str] = set()
    excluded = 0
    for_year = 0

    for command in commands:
        signals = [s for s in command.get("signals") or [] if isinstance(s, Mapping)]
        if not applies_to_year(command.get("filter"), year):
            excluded += len(signals)
            continue
        for_year += 1

        def skip_all(reason: str, signals: list[Mapping[str, Any]] = signals) -> None:
            skipped.extend(SkippedSignal(str(s.get("id", "?")), str(s.get("name", "?")), reason) for s in signals)

        unsupported = [text for key, text in _UNSUPPORTED_COMMAND_KEYS.items() if command.get(key)]
        if unsupported:
            skip_all("requiere " + ", ".join(unsupported) + ", que Vektor no usa")
            continue
        cmd = command.get("cmd")
        if not isinstance(cmd, Mapping) or len(cmd) != 1:
            skip_all("comando con formato desconocido")
            continue
        service, ident = next(iter(cmd.items()))
        service, ident = str(service), str(ident).upper()
        if service not in ("21", "22") or not _HEX.match(ident) or len(ident) != (4 if service == "22" else 2):
            skip_all(f"servicio {service} {ident}: Vektor sólo lee Mode 21/22 desde perfiles")
            continue
        try:
            tx = _header(command.get("hdr"), "hdr")
            rx = response_header(tx, command.get("rax"))
        except ValueError as exc:
            skip_all(str(exc))
            continue

        module = modules.get((tx, rx))
        if module is None:
            kind = _module_type(tx, ecu_types, signals)
            module_id = f"{kind}_{tx}"[:12]
            while module_id in module_ids:
                module_id = f"{module_id[:9]}_{len(module_ids)}"
            module_ids.add(module_id)
            module = ModuleSpec(id=module_id, name=f"{_MODULE_NAMES.get(kind, 'Módulo')} ({tx})", tx_header=tx,
                                rx_header=rx, notes=f"OBDb {repo}")
            modules[(tx, rx)] = module

        for signal in signals:
            fmt = signal.get("fmt")
            sid, name = str(signal.get("id", "?")), str(signal.get("name") or signal.get("id") or "?")
            if not isinstance(fmt, Mapping):
                skipped.append(SkippedSignal(sid, name, "sin `fmt`"))
                continue
            try:
                extraction = build_extraction(fmt)
                lo, hi = fmt.get("min"), fmt.get("max")
                did = DIDDefinition(
                    key=_did_key(sid, used_keys), name=name[:120], mode=service,
                    did=ident, target_module=module.id, start_byte=extraction.start_byte,
                    length=extraction.length, formula=extraction.formula,
                    unit=UNITS.get(str(fmt.get("unit", "")), str(fmt.get("unit", ""))[:12]),
                    expected_min=float(lo) if isinstance(lo, int | float) else None,
                    expected_max=float(hi) if isinstance(hi, int | float) else None,
                    rate="slow", category=(str(signal.get("path") or "obdb").split(".")[0].lower()[:30] or "obdb"),
                    description=_describe(signal, fmt, repo), source=OBDB_SOURCE, verified=False,
                    metric=_metric(signal))
            except (ValueError, ValidationError) as exc:
                reason = exc.errors()[0]["msg"] if isinstance(exc, ValidationError) else str(exc)
                skipped.append(SkippedSignal(sid, name, reason))
                continue
            used_keys.add(did.key)
            dids.append(did)

    if not dids:
        raise OBDbError(f"El signalset de {repo} no tiene señales utilizables para {year}"
                        + (f" ({len(skipped)} omitidas)." if skipped else "."))
    used_modules = {d.target_module for d in dids}
    slug = _KEY_CLEAN.sub("-", repo.lower()).strip("-")
    profile = VehicleProfileSpec(
        name=f"obdb-{slug}-{year}",
        description=(f"Señales comunitarias de OBDb para {make or ''} {model or repo} {year}. Sin verificar en "
                     "este auto: algunos DIDs pueden no existir en tu motor y la escala puede estar mal.").strip(),
        author=f"OBDb ({OBDB_ORG_URL}) · {OBDB_LICENSE}",
        source=(f"OBDb {repo}, {OBDB_LICENSE} — {source_url or OBDB_ORG_URL}. Uso comercial: escribir antes a "
                f"{OBDB_CONTACT}."),
        vehicle_match=VehicleMatch(makes=[make] if make else [], models=[model] if model else [],
                                   year_min=year, year_max=year),
        modules=[m for m in modules.values() if m.id in used_modules],
        dids=dids,
    )
    return ConversionResult(profile=profile, year=year, commands_total=len(commands), commands_for_year=for_year,
                            skipped=skipped, excluded_by_year=excluded)
