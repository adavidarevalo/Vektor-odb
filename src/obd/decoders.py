"""Decodificadores puros (sin E/S) para SAE J1979 / ISO 15031-5.

Cubre: bitmaps de PIDs soportados, Mode 01 (datos actuales), Mode 01 PID 01 (readiness),
Mode 02 (freeze frame), Mode 03/07/0A (DTCs) y Mode 09 PID 02 (VIN).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from ..models.telemetry import DTCCode, DTCKind, MonitorStatus, PIDReading, ReadinessStatus, SampleRate


class DecodeError(ValueError):
    pass


# ---------------------------------------------------------------------------- helpers
def _u16(d: bytes) -> int:
    return (d[0] << 8) | d[1]


def _pct(d: bytes) -> float:
    return d[0] * 100.0 / 255.0


def _temp(d: bytes) -> float:
    return float(d[0] - 40)


def _trim(d: bytes) -> float:
    return (d[0] - 128) * 100.0 / 128.0


def _o2_voltage(d: bytes) -> float:
    return d[0] / 200.0


@dataclass(frozen=True)
class PIDDefinition:
    pid: int
    name: str
    unit: str
    length: int
    decode: Callable[[bytes], float]
    rate: SampleRate


# PID 0103: bits de estado del sistema de combustible (banco 1 en A).
FUEL_SYSTEM_STATUS = {
    0x01: "Lazo abierto (motor frío)",
    0x02: "Lazo cerrado (usa sensor O2)",
    0x04: "Lazo abierto por carga/desaceleración",
    0x08: "Lazo abierto por falla del sistema",
    0x10: "Lazo cerrado con falla en sensor O2",
}

_DEFS: list[PIDDefinition] = [
    PIDDefinition(0x03, "Estado del sistema de combustible", "code", 2, lambda d: float(d[0]), "fast"),
    PIDDefinition(0x04, "Carga calculada del motor", "%", 1, _pct, "fast"),
    PIDDefinition(0x05, "Temperatura refrigerante (ECT)", "°C", 1, _temp, "slow"),
    PIDDefinition(0x06, "STFT Banco 1", "%", 1, _trim, "fast"),
    PIDDefinition(0x07, "LTFT Banco 1", "%", 1, _trim, "fast"),
    PIDDefinition(0x08, "STFT Banco 2", "%", 1, _trim, "fast"),
    PIDDefinition(0x09, "LTFT Banco 2", "%", 1, _trim, "fast"),
    PIDDefinition(0x0A, "Presión de combustible", "kPa", 1, lambda d: d[0] * 3.0, "slow"),
    PIDDefinition(0x0B, "Presión absoluta del colector (MAP)", "kPa", 1, lambda d: float(d[0]), "fast"),
    PIDDefinition(0x0C, "RPM del motor", "rpm", 2, lambda d: _u16(d) / 4.0, "fast"),
    PIDDefinition(0x0D, "Velocidad del vehículo", "km/h", 1, lambda d: float(d[0]), "fast"),
    PIDDefinition(0x0E, "Avance de encendido", "°", 1, lambda d: d[0] / 2.0 - 64.0, "fast"),
    PIDDefinition(0x0F, "Temperatura aire admisión (IAT)", "°C", 1, _temp, "slow"),
    PIDDefinition(0x10, "Flujo de aire (MAF)", "g/s", 2, lambda d: _u16(d) / 100.0, "fast"),
    PIDDefinition(0x11, "Posición del acelerador (TPS)", "%", 1, _pct, "fast"),
    PIDDefinition(0x14, "Sensor O2 B1S1", "V", 2, _o2_voltage, "fast"),
    PIDDefinition(0x15, "Sensor O2 B1S2", "V", 2, _o2_voltage, "fast"),
    PIDDefinition(0x16, "Sensor O2 B1S3", "V", 2, _o2_voltage, "fast"),
    PIDDefinition(0x17, "Sensor O2 B1S4", "V", 2, _o2_voltage, "fast"),
    PIDDefinition(0x18, "Sensor O2 B2S1", "V", 2, _o2_voltage, "fast"),
    PIDDefinition(0x19, "Sensor O2 B2S2", "V", 2, _o2_voltage, "fast"),
    PIDDefinition(0x1A, "Sensor O2 B2S3", "V", 2, _o2_voltage, "fast"),
    PIDDefinition(0x1B, "Sensor O2 B2S4", "V", 2, _o2_voltage, "fast"),
    PIDDefinition(0x1F, "Tiempo desde arranque", "s", 2, lambda d: float(_u16(d)), "slow"),
    PIDDefinition(0x21, "Distancia con MIL encendida", "km", 2, lambda d: float(_u16(d)), "slow"),
    PIDDefinition(0x2C, "EGR comandado", "%", 1, _pct, "slow"),
    PIDDefinition(0x2F, "Nivel de combustible", "%", 1, _pct, "slow"),
    PIDDefinition(0x30, "Calentamientos desde borrado", "", 1, lambda d: float(d[0]), "slow"),
    PIDDefinition(0x31, "Distancia desde borrado de códigos", "km", 2, lambda d: float(_u16(d)), "slow"),
    PIDDefinition(0x33, "Presión barométrica", "kPa", 1, lambda d: float(d[0]), "slow"),
    PIDDefinition(0x42, "Voltaje del módulo de control", "V", 2, lambda d: _u16(d) / 1000.0, "slow"),
    PIDDefinition(0x43, "Carga absoluta", "%", 2, lambda d: _u16(d) * 100.0 / 255.0, "fast"),
    PIDDefinition(0x44, "Relación equivalente comandada (λ)", "λ", 2, lambda d: _u16(d) * 2.0 / 65536.0, "fast"),
    PIDDefinition(0x45, "Posición relativa del acelerador", "%", 1, _pct, "fast"),
    PIDDefinition(0x46, "Temperatura ambiente", "°C", 1, _temp, "slow"),
    PIDDefinition(0x47, "Posición absoluta acelerador B", "%", 1, _pct, "fast"),
    PIDDefinition(0x49, "Posición pedal acelerador D", "%", 1, _pct, "fast"),
    PIDDefinition(0x4A, "Posición pedal acelerador E", "%", 1, _pct, "fast"),
    PIDDefinition(0x4C, "Actuador de acelerador comandado", "%", 1, _pct, "fast"),
    PIDDefinition(0x4D, "Tiempo con MIL encendida", "min", 2, lambda d: float(_u16(d)), "slow"),
    PIDDefinition(0x4E, "Tiempo desde borrado de códigos", "min", 2, lambda d: float(_u16(d)), "slow"),
    PIDDefinition(0x52, "Porcentaje de etanol", "%", 1, _pct, "slow"),
    PIDDefinition(0x5A, "Posición relativa del pedal", "%", 1, _pct, "fast"),
    PIDDefinition(0x5B, "Vida restante batería híbrida", "%", 1, _pct, "slow"),
    PIDDefinition(0x5C, "Temperatura de aceite", "°C", 1, _temp, "slow"),
    PIDDefinition(0x5E, "Consumo de combustible", "L/h", 2, lambda d: _u16(d) / 20.0, "fast"),
    PIDDefinition(
        0xA6, "Odómetro", "km", 4, lambda d: ((d[0] << 24) | (d[1] << 16) | (d[2] << 8) | d[3]) / 10.0, "slow"
    ),
]

PID_TABLE: dict[int, PIDDefinition] = {d.pid: d for d in _DEFS}


def pid_key(mode: int, pid: int) -> str:
    return f"{mode:02X}{pid:02X}"


# ---------------------------------------------------------------------------- bitmaps
def decode_supported_bitmap(base: int, data: bytes) -> set[int]:
    """4 bytes A..D: el bit 7 de A corresponde a base+1 y el bit 0 de D a base+32."""
    if len(data) < 4:
        raise DecodeError(f"Bitmap de PIDs truncado ({len(data)} bytes)")
    value = int.from_bytes(data[:4], "big")
    return {base + i + 1 for i in range(32) if value & (1 << (31 - i))}


# ---------------------------------------------------------------------------- Mode 01 / 02
def decode_pid_data(pid: int, data: bytes, mode: int = 0x01, ecu: str | None = None) -> PIDReading:
    definition = PID_TABLE.get(pid)
    if definition is None:
        raise DecodeError(f"PID {pid:02X} sin decodificador")
    if len(data) < definition.length:
        raise DecodeError(f"PID {pid:02X}: se esperaban {definition.length} bytes, llegaron {len(data)}")
    chunk = data[: definition.length]
    return PIDReading(
        key=pid_key(mode, pid),
        pid=pid,
        name=definition.name,
        value=round(definition.decode(chunk), 3),
        unit=definition.unit,
        raw=chunk.hex(" ").upper(),
        ecu=ecu,
    )


def decode_mode01_payload(payload: bytes, ecu: str | None = None) -> PIDReading:
    """payload = [0x41, PID, datos...]"""
    if len(payload) < 3 or payload[0] != 0x41:
        raise DecodeError(f"Respuesta Mode 01 inválida: {payload.hex(' ')}")
    return decode_pid_data(payload[1], payload[2:], 0x01, ecu)


def decode_mode02_payload(payload: bytes, ecu: str | None = None) -> PIDReading:
    """payload = [0x42, PID, frame, datos...]"""
    if len(payload) < 4 or payload[0] != 0x42:
        raise DecodeError(f"Respuesta Mode 02 inválida: {payload.hex(' ')}")
    return decode_pid_data(payload[1], payload[3:], 0x02, ecu)


# ---------------------------------------------------------------------------- DTCs
_DTC_LETTERS = "PCBU"

DTC_DESCRIPTIONS: dict[str, str] = {
    "P0010": "Actuador posición árbol de levas 'A' - circuito (Banco 1)",
    "P0011": "Árbol de levas 'A' - avance excesivo (Banco 1)",
    "P0101": "Sensor MAF - rango/rendimiento",
    "P0102": "Sensor MAF - entrada baja",
    "P0106": "Sensor MAP - rango/rendimiento",
    "P0113": "Sensor IAT - entrada alta",
    "P0117": "Sensor ECT - entrada baja",
    "P0128": "Termostato - temperatura de refrigerante bajo lo regulado",
    "P0131": "Sensor O2 B1S1 - voltaje bajo",
    "P0133": "Sensor O2 B1S1 - respuesta lenta",
    "P0171": "Sistema demasiado pobre (Banco 1)",
    "P0172": "Sistema demasiado rico (Banco 1)",
    "P0174": "Sistema demasiado pobre (Banco 2)",
    "P0175": "Sistema demasiado rico (Banco 2)",
    "P0300": "Falla de encendido aleatoria/múltiple",
    "P0301": "Falla de encendido cilindro 1",
    "P0302": "Falla de encendido cilindro 2",
    "P0303": "Falla de encendido cilindro 3",
    "P0304": "Falla de encendido cilindro 4",
    "P0305": "Falla de encendido cilindro 5",
    "P0306": "Falla de encendido cilindro 6",
    "P0335": "Sensor posición cigüeñal 'A' - circuito",
    "P0340": "Sensor posición árbol de levas 'A' - circuito",
    "P0401": "Flujo EGR insuficiente",
    "P0420": "Eficiencia del catalizador bajo el umbral (Banco 1)",
    "P0430": "Eficiencia del catalizador bajo el umbral (Banco 2)",
    "P0440": "Sistema EVAP - mal funcionamiento",
    "P0442": "Sistema EVAP - fuga pequeña detectada",
    "P0455": "Sistema EVAP - fuga grande detectada",
    "P0456": "Sistema EVAP - fuga muy pequeña detectada",
    "P0500": "Sensor de velocidad del vehículo 'A'",
    "P0505": "Sistema de control de ralentí",
    "P0562": "Voltaje del sistema bajo",
    "P0700": "Sistema de control de transmisión (solicitud MIL)",
    "C0035": "Sensor de velocidad de rueda delantera izquierda - circuito",
    "B0001": "Control de despliegue del airbag frontal del conductor - etapa 1",
    "U0100": "Pérdida de comunicación con ECM/PCM 'A'",
    "U0101": "Pérdida de comunicación con TCM",
    "U0121": "Pérdida de comunicación con módulo ABS",
}


def dtc_from_bytes(a: int, b: int) -> str:
    letter = _DTC_LETTERS[(a >> 6) & 0x03]
    digit = (a >> 4) & 0x03
    return f"{letter}{digit}{a & 0x0F:X}{b >> 4:X}{b & 0x0F:X}"


def dtc_to_bytes(code: str) -> bytes:
    """Inverso de dtc_from_bytes (usado por el simulador y pruebas)."""
    if not re.fullmatch(r"[PCBU][0-3][0-9A-F]{3}", code):
        raise DecodeError(f"DTC inválido: {code}")
    a = (_DTC_LETTERS.index(code[0]) << 6) | (int(code[1]) << 4) | int(code[2], 16)
    return bytes([a, int(code[3:5], 16)])


_DTC_MODE_RESPONSE: dict[int, DTCKind] = {0x43: "stored", 0x47: "pending", 0x4A: "permanent"}


def decode_dtc_payload(payload: bytes, has_count_byte: bool, ecu: str | None = None) -> list[DTCCode]:
    """payload = [0x43|0x47|0x4A, (nº DTCs en CAN), A1, B1, A2, B2, ...]"""
    if not payload or payload[0] not in _DTC_MODE_RESPONSE:
        raise DecodeError(f"Respuesta de DTC inválida: {payload.hex(' ')}")
    kind = _DTC_MODE_RESPONSE[payload[0]]
    body = payload[2:] if has_count_byte and len(payload) >= 2 else payload[1:]
    if has_count_byte and len(payload) >= 2:
        body = body[: payload[1] * 2]
    codes: list[DTCCode] = []
    seen: set[str] = set()
    for i in range(0, len(body) - 1, 2):
        a, b = body[i], body[i + 1]
        if a == 0 and b == 0:
            continue
        code = dtc_from_bytes(a, b)
        if code in seen:
            continue
        seen.add(code)
        codes.append(DTCCode(code=code, kind=kind, description=DTC_DESCRIPTIONS.get(code), ecu=ecu))
    return codes


def decode_freeze_frame_dtc(payload: bytes) -> str | None:
    """Mode 02 PID 02: DTC que provocó el freeze frame. payload = [0x42, 0x02, frame, A, B]"""
    if len(payload) < 5 or payload[0] != 0x42 or payload[1] != 0x02:
        raise DecodeError(f"Respuesta 0202 inválida: {payload.hex(' ')}")
    a, b = payload[3], payload[4]
    return None if a == 0 and b == 0 else dtc_from_bytes(a, b)


# ---------------------------------------------------------------------------- readiness
_COMMON_MONITORS = (("Fallas de encendido", 0), ("Sistema de combustible", 1), ("Componentes integrales", 2))
_SPARK_MONITORS = (
    "Catalizador", "Catalizador calefactado", "Sistema EVAP", "Aire secundario",
    "Refrigerante A/C", "Sensor de oxígeno", "Calefactor sensor O2", "Sistema EGR/VVT",
)
_COMPRESSION_MONITORS = (
    "Catalizador NMHC", "NOx/SCR", None, "Presión de sobrealimentación",
    None, "Sensor de gases de escape", "Filtro de partículas (DPF)", "Sistema EGR/VVT",
)


def decode_readiness(data: bytes) -> ReadinessStatus:
    """Mode 01 PID 01: A=MIL+conteo, B=monitores continuos, C=disponibles, D=incompletos."""
    if len(data) < 4:
        raise DecodeError("Respuesta 0101 truncada")
    a, b, c, d = data[:4]
    ignition: Literal["spark", "compression"] = "compression" if b & 0x08 else "spark"
    monitors: list[MonitorStatus] = []
    for name, bit in _COMMON_MONITORS:
        available = bool(b & (1 << bit))
        incomplete = bool(b & (1 << (bit + 4)))
        monitors.append(MonitorStatus(name=name, available=available, complete=available and not incomplete))
    names = _COMPRESSION_MONITORS if ignition == "compression" else _SPARK_MONITORS
    for bit, monitor_name in enumerate(names):
        if monitor_name is None:
            continue
        available = bool(c & (1 << bit))
        incomplete = bool(d & (1 << bit))
        monitors.append(MonitorStatus(name=monitor_name, available=available, complete=available and not incomplete))
    return ReadinessStatus(mil_on=bool(a & 0x80), dtc_count=a & 0x7F, ignition=ignition, monitors=monitors)


# ---------------------------------------------------------------------------- VIN
_VIN_RE = re.compile(r"^[A-HJ-NPR-Z0-9]{17}$")
_VIN_TRANSLIT = {
    **{str(n): n for n in range(10)},
    "A": 1, "B": 2, "C": 3, "D": 4, "E": 5, "F": 6, "G": 7, "H": 8,
    "J": 1, "K": 2, "L": 3, "M": 4, "N": 5, "P": 7, "R": 9,
    "S": 2, "T": 3, "U": 4, "V": 5, "W": 6, "X": 7, "Y": 8, "Z": 9,
}
_VIN_WEIGHTS = (8, 7, 6, 5, 4, 3, 2, 10, 0, 9, 8, 7, 6, 5, 4, 3, 2)


def is_valid_vin(vin: str) -> bool:
    return bool(_VIN_RE.match(vin))


def vin_check_digit(vin: str) -> str:
    """Dígito verificador (posición 9) según 49 CFR 565 — obligatorio sólo en Norteamérica."""
    total = sum(_VIN_TRANSLIT[ch] * w for ch, w in zip(vin.upper(), _VIN_WEIGHTS))
    remainder = total % 11
    return "X" if remainder == 10 else str(remainder)


def vin_check_digit_ok(vin: str) -> bool:
    return is_valid_vin(vin) and vin[8] == vin_check_digit(vin)


def decode_vin_payload(payload: bytes) -> str:
    """payload = [0x49, 0x02, (nº de items en CAN), 17 bytes ASCII...] (con posible relleno 0x00)."""
    if len(payload) < 2 or payload[0] != 0x49 or payload[1] != 0x02:
        raise DecodeError(f"Respuesta 0902 inválida: {payload.hex(' ')}")
    text = "".join(chr(b) for b in payload[2:] if 0x30 <= b <= 0x39 or 0x41 <= b <= 0x5A)
    if len(text) < 17:
        raise DecodeError(f"VIN incompleto ({len(text)} caracteres): {text!r}")
    vin = text[-17:]
    if not is_valid_vin(vin):
        raise DecodeError(f"VIN con caracteres inválidos: {vin!r}")
    return vin
