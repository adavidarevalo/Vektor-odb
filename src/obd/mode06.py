"""OBD-II Mode 06: resultados de las pruebas de automonitoreo de la ECU (formato CAN, SAE J1979).

Petición `06 MID`. Respuesta: `46` seguido de registros de 9 bytes, uno por prueba:

    OBDMID  TID  UASID  valor(2)  mínimo(2)  máximo(2)

- **OBDMID** identifica el monitor (sensor O2, catalizador, EGR/VVT, EVAP, fallas de encendido…).
  Los MID 00, 20, 40… son bitmaps de soporte, igual que los PID 00/20/40 del Mode 01.
- **TID** es la prueba dentro del monitor. 0x01–0x0C son estándar; 0x80–0xFE los define el fabricante
  (se muestran como «Prueba del fabricante»).
- **UASID** fija unidad y escala. Los IDs 0x01–0x7F son sin signo; 0x81–0xFE, con signo (complemento a 2).

Sólo aplica a protocolos CAN (ISO 15765-4, autos 2008+ en EE. UU.). En protocolos anteriores el
formato del Mode 06 lo define cada fabricante y no se decodifica.
"""

from __future__ import annotations

from dataclasses import dataclass

from .decoders import DecodeError

RECORD_LEN = 9
SUPPORT_MIDS = tuple(range(0x00, 0x100, 0x20))      # 00, 20, 40 … E0: bitmaps de MIDs soportados
MISFIRE_MIDS = range(0xA1, 0xAE)                    # A1 general + A2..AD cilindros 1..12

# --------------------------------------------------------------------------- OBDMID (monitores)
_O2_POS = {1: "Banco 1 Sensor 1", 2: "Banco 1 Sensor 2", 3: "Banco 1 Sensor 3", 4: "Banco 1 Sensor 4",
           5: "Banco 2 Sensor 1", 6: "Banco 2 Sensor 2", 7: "Banco 2 Sensor 3", 8: "Banco 2 Sensor 4",
           9: "Banco 3 Sensor 1", 10: "Banco 3 Sensor 2", 11: "Banco 3 Sensor 3", 12: "Banco 3 Sensor 4",
           13: "Banco 4 Sensor 1", 14: "Banco 4 Sensor 2", 15: "Banco 4 Sensor 3", 16: "Banco 4 Sensor 4"}

MID_NAMES: dict[int, str] = {
    **{mid: f"Sensor de oxígeno · {_O2_POS[mid]}" for mid in range(0x01, 0x11)},
    0x21: "Catalizador · Banco 1", 0x22: "Catalizador · Banco 2",
    0x23: "Catalizador · Banco 3", 0x24: "Catalizador · Banco 4",
    0x31: "EGR · Banco 1", 0x32: "EGR · Banco 2", 0x33: "EGR · Banco 3", 0x34: "EGR · Banco 4",
    0x35: "Distribución variable (VVT) · Banco 1", 0x36: "Distribución variable (VVT) · Banco 2",
    0x37: "Distribución variable (VVT) · Banco 3", 0x38: "Distribución variable (VVT) · Banco 4",
    0x39: "EVAP · fuga de 0.150\"", 0x3A: "EVAP · fuga de 0.090\"",
    0x3B: "EVAP · fuga de 0.040\"", 0x3C: "EVAP · fuga de 0.020\"", 0x3D: "EVAP · flujo de purga",
    **{0x40 + mid: f"Calentador del sensor O2 · {_O2_POS[mid]}" for mid in range(0x01, 0x11)},
    0x61: "Catalizador calefaccionado · Banco 1", 0x62: "Catalizador calefaccionado · Banco 2",
    0x63: "Catalizador calefaccionado · Banco 3", 0x64: "Catalizador calefaccionado · Banco 4",
    0x71: "Aire secundario 1", 0x72: "Aire secundario 2", 0x73: "Aire secundario 3", 0x74: "Aire secundario 4",
    0x81: "Sistema de combustible · Banco 1", 0x82: "Sistema de combustible · Banco 2",
    0x83: "Sistema de combustible · Banco 3", 0x84: "Sistema de combustible · Banco 4",
    0x85: "Presión de sobrealimentación · Banco 1", 0x86: "Presión de sobrealimentación · Banco 2",
    0x90: "Adsorbedor de NOx · Banco 1", 0x91: "Adsorbedor de NOx · Banco 2",
    0x98: "Catalizador de NOx · Banco 1", 0x99: "Catalizador de NOx · Banco 2",
    0xA1: "Fallas de encendido · datos generales",
    **{0xA1 + cyl: f"Fallas de encendido · cilindro {cyl}" for cyl in range(1, 13)},
    0xB0: "Filtro de partículas · Banco 1", 0xB1: "Filtro de partículas · Banco 2",
}

# Grupo para ordenar y agrupar en la UI.
def mid_group(mid: int) -> str:
    if 0x01 <= mid <= 0x10:
        return "Sensores de oxígeno"
    if 0x21 <= mid <= 0x24 or 0x61 <= mid <= 0x64:
        return "Catalizador"
    if 0x31 <= mid <= 0x38:
        return "EGR / VVT"
    if 0x39 <= mid <= 0x3D:
        return "EVAP"
    if 0x41 <= mid <= 0x50:
        return "Calentadores O2"
    if 0x71 <= mid <= 0x74:
        return "Aire secundario"
    if 0x81 <= mid <= 0x86:
        return "Combustible / sobrealimentación"
    if mid in MISFIRE_MIDS:
        return "Fallas de encendido"
    return "Otros"


def mid_name(mid: int) -> str:
    return MID_NAMES.get(mid, f"Monitor 0x{mid:02X}")


# --------------------------------------------------------------------------- TID estándar
_O2_TIDS: dict[int, str] = {
    0x01: "Umbral de voltaje rico → pobre",
    0x02: "Umbral de voltaje pobre → rico",
    0x03: "Voltaje bajo para tiempo de conmutación",
    0x04: "Voltaje alto para tiempo de conmutación",
    0x05: "Tiempo de conmutación rico → pobre",
    0x06: "Tiempo de conmutación pobre → rico",
    0x07: "Voltaje mínimo del sensor",
    0x08: "Voltaje máximo del sensor",
    0x09: "Tiempo entre transiciones",
    0x0A: "Periodo del sensor",
}
_MISFIRE_TIDS: dict[int, str] = {
    0x0B: "Fallas de encendido · promedio de los últimos 10 ciclos (EWMA)",
    0x0C: "Fallas de encendido · último ciclo / ciclo actual",
}


def tid_name(mid: int, tid: int) -> str:
    if tid >= 0x80:
        return f"Prueba del fabricante 0x{tid:02X}"
    if mid in MISFIRE_MIDS and tid in _MISFIRE_TIDS:
        return _MISFIRE_TIDS[tid]
    if 0x01 <= mid <= 0x10 and tid in _O2_TIDS:
        return _O2_TIDS[tid]
    return f"Prueba estándar 0x{tid:02X}"


# --------------------------------------------------------------------------- UASID (unidad y escala)
@dataclass(frozen=True)
class UnitScale:
    unit: str
    scale: float
    offset: float = 0.0
    signed: bool = False


_UNSIGNED: dict[int, UnitScale] = {
    0x01: UnitScale("", 1), 0x02: UnitScale("", 0.1), 0x03: UnitScale("", 0.01), 0x04: UnitScale("", 0.001),
    0x05: UnitScale("", 0.0000305), 0x06: UnitScale("", 0.000305),
    0x07: UnitScale("rpm", 0.25), 0x08: UnitScale("km/h", 0.01), 0x09: UnitScale("km/h", 1),
    0x0A: UnitScale("mV", 0.122), 0x0B: UnitScale("V", 0.001), 0x0C: UnitScale("V", 0.01),
    0x0D: UnitScale("mA", 0.00390625), 0x0E: UnitScale("A", 0.001), 0x0F: UnitScale("A", 0.01),
    0x10: UnitScale("ms", 1), 0x11: UnitScale("ms", 100), 0x12: UnitScale("s", 1),
    0x13: UnitScale("mΩ", 1), 0x14: UnitScale("Ω", 1), 0x15: UnitScale("kΩ", 1),
    0x16: UnitScale("°C", 0.1, -40.0),
    0x17: UnitScale("kPa", 0.01), 0x18: UnitScale("kPa", 0.0117), 0x19: UnitScale("kPa", 0.079),
    0x1A: UnitScale("kPa", 1), 0x1B: UnitScale("kPa", 10),
    0x1C: UnitScale("°", 0.01), 0x1D: UnitScale("°", 0.5),
    0x1E: UnitScale("λ", 0.0000305), 0x1F: UnitScale("A/F", 0.05), 0x20: UnitScale("", 0.0039062),
    0x21: UnitScale("mHz", 1), 0x22: UnitScale("Hz", 1), 0x23: UnitScale("kHz", 1),
    0x24: UnitScale("cuentas", 1), 0x25: UnitScale("km", 1),
    0x26: UnitScale("mV/ms", 0.1), 0x27: UnitScale("g/s", 0.01), 0x28: UnitScale("g/s", 1),
    0x29: UnitScale("Pa/s", 0.25), 0x2A: UnitScale("kg/h", 0.001), 0x2B: UnitScale("conmutaciones", 1),
    0x2C: UnitScale("g/cil", 0.01), 0x2D: UnitScale("mg/carrera", 0.01), 0x2E: UnitScale("sí/no", 1),
    0x2F: UnitScale("%", 0.01), 0x30: UnitScale("%", 0.001526), 0x31: UnitScale("L", 0.001),
    0x32: UnitScale("in", 0.0000305), 0x33: UnitScale("λ", 0.00024414), 0x34: UnitScale("min", 1),
    0x35: UnitScale("ms", 10), 0x36: UnitScale("g", 0.01), 0x37: UnitScale("g", 0.1), 0x38: UnitScale("g", 1),
    0x39: UnitScale("%", 0.01, -327.68), 0x3A: UnitScale("g", 0.001), 0x3B: UnitScale("g", 0.0001),
    0x3C: UnitScale("µs", 0.1), 0x3D: UnitScale("mA", 0.01), 0x3E: UnitScale("mm²", 0.00006103516),
    0x3F: UnitScale("Pa", 0.01),
}
_SIGNED: dict[int, UnitScale] = {
    0x81: UnitScale("", 1, signed=True), 0x82: UnitScale("", 0.1, signed=True),
    0x83: UnitScale("", 0.01, signed=True), 0x84: UnitScale("", 0.001, signed=True),
    0x85: UnitScale("", 0.0000305, signed=True), 0x86: UnitScale("", 0.000305, signed=True),
    0x87: UnitScale("ppm", 1, signed=True),
    0x8A: UnitScale("mV", 0.122, signed=True), 0x8B: UnitScale("V", 0.001, signed=True),
    0x8C: UnitScale("V", 0.01, signed=True), 0x8D: UnitScale("mA", 0.00390625, signed=True),
    0x8E: UnitScale("A", 0.001, signed=True), 0x90: UnitScale("ms", 1, signed=True),
    0x96: UnitScale("°C", 0.1, signed=True), 0x99: UnitScale("kPa", 0.1, signed=True),
    0x9C: UnitScale("°", 0.01, signed=True), 0x9D: UnitScale("°", 0.5, signed=True),
    0xA8: UnitScale("g/s", 1, signed=True), 0xA9: UnitScale("Pa/s", 0.25, signed=True),
    0xAD: UnitScale("mg/carrera", 0.01, signed=True), 0xAE: UnitScale("mg/carrera", 0.1, signed=True),
    0xAF: UnitScale("%", 0.01, signed=True), 0xB0: UnitScale("%", 0.003052, signed=True),
    0xB1: UnitScale("mV/s", 2, signed=True),
    0xFC: UnitScale("kPa", 0.01, signed=True), 0xFD: UnitScale("kPa", 0.001, signed=True),
    0xFE: UnitScale("Pa", 0.25, signed=True),
}


def unit_scale(uasid: int) -> UnitScale | None:
    return _UNSIGNED.get(uasid) or _SIGNED.get(uasid)


def scale_value(uasid: int, raw: int) -> tuple[float, str, bool]:
    """Valor crudo de 16 bits → (valor físico, unidad, escala_conocida)."""
    spec = unit_scale(uasid)
    if spec is None:
        signed = uasid >= 0x80
        value = raw - 0x10000 if signed and raw >= 0x8000 else raw
        return float(value), "", False
    value = raw - 0x10000 if spec.signed and raw >= 0x8000 else raw
    return round(value * spec.scale + spec.offset, 6), spec.unit, True


# --------------------------------------------------------------------------- registros
@dataclass(frozen=True)
class Mode06Record:
    mid: int
    tid: int
    uasid: int
    value_raw: int
    min_raw: int
    max_raw: int


def decode_mode06_payload(payload: bytes) -> list[Mode06Record]:
    """`46 [MID TID UASID V V MIN MIN MAX MAX]…` → registros. Ignora relleno al final."""
    if not payload or payload[0] != 0x46:
        raise DecodeError(f"No es una respuesta Mode 06: {payload.hex(' ').upper()}")
    body = payload[1:]
    if len(body) == 1 or (len(body) and body[0] in SUPPORT_MIDS and len(body) == 5):
        return []  # respuesta a un MID de soporte (bitmap): no son pruebas
    records: list[Mode06Record] = []
    for start in range(0, len(body) - RECORD_LEN + 1, RECORD_LEN):
        chunk = body[start : start + RECORD_LEN]
        mid, tid, uasid = chunk[0], chunk[1], chunk[2]
        if mid == 0 and tid == 0 and uasid == 0:
            break  # relleno
        records.append(Mode06Record(mid, tid, uasid, int.from_bytes(chunk[3:5], "big"),
                                    int.from_bytes(chunk[5:7], "big"), int.from_bytes(chunk[7:9], "big")))
    if not records and len(body) >= RECORD_LEN:
        raise DecodeError("Respuesta Mode 06 sin registros válidos")
    return records


def encode_mode06_record(mid: int, tid: int, uasid: int, value_raw: int, min_raw: int, max_raw: int) -> bytes:
    """Inverso de `decode_mode06_payload` para un registro (lo usa el simulador)."""
    return bytes([mid, tid, uasid]) + b"".join(v.to_bytes(2, "big") for v in (value_raw, min_raw, max_raw))
