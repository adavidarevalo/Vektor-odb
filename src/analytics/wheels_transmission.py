"""Llantas/TPMS, velocidades de rueda y salud de la transmisión a partir de los DIDs de cualquier perfil.

Cada DID se reconoce por su **rol** («presión de la llanta delantera izquierda», «temperatura del ATF»…):
primero por la etiqueta estándar de OBDb (`metric`, p. ej. `frontLeftTirePressure`) y, si no la trae, por el
nombre (OBDb no etiqueta las velocidades de rueda ni el deslizamiento del convertidor). Un perfil de OBDb suele
traer varias versiones del mismo dato (según año o módulo): gana la que contestó en ESTE auto.

Todo es puro (sin Qt ni bus): recibe definiciones y lecturas y devuelve hallazgos para la vista y el copiloto.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Literal

from ..models.extended import DIDDefinition, ExtendedReading

POSITIONS = ("fl", "fr", "rl", "rr")
POSITION_LABELS = {"fl": "Delantera izquierda", "fr": "Delantera derecha", "rl": "Trasera izquierda",
                   "rr": "Trasera derecha"}
_METRIC_POSITIONS = {"frontLeft": "fl", "frontRight": "fr", "rearLeft": "rl", "rearRight": "rr"}
_METRIC_ROLES = {
    "transmissionFluidTemperature": "atf_temp", "gear": "gear", "speed": "vehicle_speed",
    "engineSpeed": "engine_rpm", "engineOilTemperature": "oil_temp", "starterBatteryVoltage": "battery_voltage",
    "starterBatteryStateOfCharge": "battery_soc",
}
# Nombres en inglés (OBDb) y en español (perfiles propios / simulador).
_POS_PATTERNS = {
    "fl": r"(front[\s_-]*left|\bfl\b|delanter[ao] izquierd[ao])",
    "fr": r"(front[\s_-]*right|\bfr\b|delanter[ao] derech[ao])",
    "rl": r"(rear[\s_-]*left|\brl\b|traser[ao] izquierd[ao])",
    "rr": r"(rear[\s_-]*right|\brr\b|traser[ao] derech[ao])",
}
_NAME_ROLES: tuple[tuple[str, str], ...] = (
    (r"(torque[\s_-]*conv\w*[\s_-]*slip|tc[\s_-]*slip|deslizamiento del convertidor)", "tc_slip"),
    (r"(commanded[\s_-]*gear|marcha[\s_-]*comandada)", "gear_commanded"),
    (r"(transmission[\s_-]*fluid[\s_-]*temp|\batf\b.*temp|temperatura[\s_-]*atf)", "atf_temp"),
    (r"(current[\s_-]*gear|marcha[\s_-]*actual)", "gear"),
)

Level = Literal["ok", "info", "warn", "crit"]
PSI_PER_UNIT = {"psi": 1.0, "bar": 14.5038, "kPa": 0.145038}


def role_of(did: DIDDefinition) -> str | None:
    """'tire_pressure_fl', 'tire_temp_rr', 'wheel_speed_fl', 'atf_temp', 'gear', 'gear_commanded', 'tc_slip'…"""
    metric = did.metric or ""
    for prefix, pos in _METRIC_POSITIONS.items():
        if metric.startswith(prefix):
            if metric.endswith("TirePressure"):
                return f"tire_pressure_{pos}"
            if metric.endswith("TireTemperature"):
                return f"tire_temp_{pos}"
            if metric.endswith("WheelSpeed"):
                return f"wheel_speed_{pos}"
    if metric in _METRIC_ROLES:
        return _METRIC_ROLES[metric]
    name = did.name.lower()
    for pattern, role in _NAME_ROLES:
        if re.search(pattern, name):
            return role
    kind = ("wheel_speed" if re.search(r"(wheel[\s_-]*speed|velocidad de rueda)", name)
            else "tire_pressure" if re.search(r"(tire|tyre|llanta).*(pressure|presi)|(pressure|presi).*(tire|tyre|llanta)",
                                              name)
            else "tire_temp" if re.search(r"(tire|tyre|llanta).*(temp)|(temp).*(tire|tyre|llanta)", name)
            else None)
    if kind:
        for pos, pattern in _POS_PATTERNS.items():
            if re.search(pattern, name):
                return f"{kind}_{pos}"
    return None


@dataclass(frozen=True)
class RoleValue:
    role: str
    did: DIDDefinition
    reading: ExtendedReading | None
    verification: str | None = None          # «verificada el … con manómetro…»

    @property
    def ok(self) -> bool:
        return self.reading is not None and self.reading.status == "ok" and self.reading.value is not None

    @property
    def value(self) -> float | None:
        return self.reading.value if self.ok and self.reading else None

    @property
    def origin(self) -> str:
        return origin_label(self.did, self.verification)


def origin_label(did: DIDDefinition | None, verification: str | None = None) -> str:
    if did is None:
        return "OBD-II estándar"
    if verification:
        return "verificada en este auto"
    if did.source == "obdb":
        return "OBDb comunitaria, sin verificar"
    return "perfil propio" if did.verified else "sin verificar"


def pick_roles(dids: Iterable[DIDDefinition], readings: Mapping[str, ExtendedReading],
               verifications: Mapping[str, str] | None = None) -> dict[str, RoleValue]:
    """Para cada rol, la mejor candidata: calibrada > respondió OK > sin leer aún > falló.

    Entre las que respondieron, gana la petición con más roles OK (las 4 presiones de la MISMA respuesta se
    comparan mejor entre sí que mezcladas de dos módulos)."""
    verifications = verifications or {}
    candidates: dict[str, list[DIDDefinition]] = {}
    for did in dids:
        role = role_of(did)
        if role:
            candidates.setdefault(role, []).append(did)
    ok_per_request: dict[str, int] = {}
    for options in candidates.values():
        for did in options:
            r = readings.get(did.key)
            if r is not None and r.status == "ok":
                ok_per_request[did.request_hex + did.target_module] = (
                    ok_per_request.get(did.request_hex + did.target_module, 0) + 1)

    def rank(did: DIDDefinition) -> tuple[int, int, int]:
        r = readings.get(did.key)
        status = 3 if r is None else 4 if r.status == "ok" else 2 if r.status in ("no_data", "error") else 0
        return (1 if did.key in verifications else 0, status, ok_per_request.get(did.request_hex + did.target_module, 0))

    out: dict[str, RoleValue] = {}
    for role, options in candidates.items():
        best = max(options, key=rank)
        out[role] = RoleValue(role, best, readings.get(best.key), verifications.get(best.key))
    return out


# ============================================================================ hallazgos
@dataclass(frozen=True)
class Finding:
    level: Level
    title: str
    detail: str
    position: str | None = None


def to_psi(value: float, unit: str) -> float | None:
    factor = PSI_PER_UNIT.get(unit) or PSI_PER_UNIT.get(unit.lower() if unit else "")
    return value * factor if factor else None


def to_celsius(value: float, unit: str) -> float | None:
    if unit in ("°C", "C", "celsius"):
        return value
    if unit in ("°F", "F", "fahrenheit"):
        return (value - 32) / 1.8
    return None


@dataclass(frozen=True)
class WheelThresholds:
    spread_psi: float = 4.0          # diferencia entre llantas que merece revisarse
    low_psi: float = 25.0            # por debajo, casi seguro hay una llanta baja (sin conocer la placa)
    wheel_speed_pct: float = 2.0     # diferencia de giro respecto del promedio
    min_speed_kmh: float = 20.0      # por debajo, las velocidades de rueda no se comparan


@dataclass(frozen=True)
class WheelReport:
    pressures_psi: dict[str, float] = field(default_factory=dict)
    temps_c: dict[str, float] = field(default_factory=dict)
    wheel_speeds: dict[str, float] = field(default_factory=dict)
    findings: list[Finding] = field(default_factory=list)
    has_tpms: bool = False
    has_wheel_speeds: bool = False


def analyze_wheels(roles: Mapping[str, RoleValue], vehicle_speed_kmh: float | None = None,
                   thresholds: WheelThresholds | None = None) -> WheelReport:
    t = thresholds or WheelThresholds()
    findings: list[Finding] = []
    pressures: dict[str, float] = {}
    temps: dict[str, float] = {}
    speeds: dict[str, float] = {}
    has_tpms = any(f"tire_pressure_{p}" in roles for p in POSITIONS)
    has_speeds = any(f"wheel_speed_{p}" in roles for p in POSITIONS)
    for pos in POSITIONS:
        label = POSITION_LABELS[pos]
        pressure = roles.get(f"tire_pressure_{pos}")
        if pressure is not None:
            if pressure.reading is not None and not pressure.ok:
                findings.append(Finding("warn", f"{label}: el módulo no entrega la presión",
                                        f"{pressure.reading.status}: {pressure.reading.detail or ''}".strip(" :"),
                                        pos))
            elif pressure.value is not None:
                psi = to_psi(pressure.value, pressure.did.unit)
                if psi is None:
                    pass
                elif psi <= 0.5:
                    findings.append(Finding("crit", f"{label}: sensor sin señal",
                                            "Presión 0: el sensor TPMS no transmite (batería agotada, sensor dañado o "
                                            "sin aprender). Un testigo de llantas sin código suele ser esto.", pos))
                else:
                    pressures[pos] = psi
        temp = roles.get(f"tire_temp_{pos}")
        if temp is not None and temp.value is not None:
            celsius = to_celsius(temp.value, temp.did.unit)
            if celsius is not None:
                temps[pos] = celsius
        speed = roles.get(f"wheel_speed_{pos}")
        if speed is not None and speed.value is not None:
            speeds[pos] = speed.value
    if pressures:
        low = [p for p, v in pressures.items() if v < t.low_psi]
        for pos in low:
            findings.append(Finding("crit", f"{POSITION_LABELS[pos]}: presión baja ({pressures[pos]:.1f} psi)",
                                    "Mide con manómetro en frío y compara con la etiqueta de la puerta.", pos))
        if len(pressures) >= 2:
            hi_pos = max(pressures, key=lambda p: pressures[p])
            lo_pos = min(pressures, key=lambda p: pressures[p])
            spread = pressures[hi_pos] - pressures[lo_pos]
            if spread >= t.spread_psi and lo_pos not in low:
                findings.append(Finding("warn", f"Diferencia de {spread:.1f} psi entre llantas",
                                        f"La más baja es la {POSITION_LABELS[lo_pos].lower()} "
                                        f"({pressures[lo_pos]:.1f} psi). Revisa fugas o válvula.", lo_pos))
    if len(speeds) >= 3 and (vehicle_speed_kmh or max(speeds.values())) >= t.min_speed_kmh:
        for pos, value in speeds.items():
            others = [v for p, v in speeds.items() if p != pos]
            mean = sum(others) / len(others)        # contra las OTRAS ruedas: incluirla diluye su diferencia
            pct = (value - mean) / mean * 100 if mean else 0.0
            if abs(pct) >= t.wheel_speed_pct:
                findings.append(Finding(
                    "warn", f"{POSITION_LABELS[pos]}: gira {abs(pct):.1f} % {'más' if pct > 0 else 'menos'} rápido",
                    "Sin código: suele ser llanta baja o de otra medida (gira más rápido), o sensor/tono de ABS "
                    "sucio si salta. Compara en recta a velocidad constante.", pos))
    elif has_speeds and speeds and (vehicle_speed_kmh or 0) < t.min_speed_kmh:
        findings.append(Finding("info", "Velocidades de rueda: maneja en recta a más de "
                                        f"{t.min_speed_kmh:.0f} km/h para compararlas", ""))
    if has_tpms and not pressures and not any(f.level == "crit" for f in findings):
        findings.append(Finding("info", "Sin presiones todavía", "Pulsa «Leer ahora» o espera el muestreo (~10 s)."))
    if pressures and not any(f.level in ("warn", "crit") for f in findings):
        findings.append(Finding("ok", "Presiones parejas", "Sin diferencias importantes entre llantas."))
    return WheelReport(pressures, temps, speeds, findings, has_tpms, has_speeds)


@dataclass(frozen=True)
class TransmissionThresholds:
    atf_warn_c: float = 110.0
    atf_crit_c: float = 120.0
    slip_lockup_rpm: float = 100.0   # en crucero (>70 km/h) el convertidor suele ir bloqueado
    cruise_kmh: float = 70.0


@dataclass(frozen=True)
class TransmissionReport:
    atf_c: float | None = None
    gear: float | None = None
    gear_commanded: float | None = None
    slip_rpm: float | None = None
    findings: list[Finding] = field(default_factory=list)
    available: bool = False


def analyze_transmission(roles: Mapping[str, RoleValue], vehicle_speed_kmh: float | None = None,
                         thresholds: TransmissionThresholds | None = None) -> TransmissionReport:
    t = thresholds or TransmissionThresholds()
    findings: list[Finding] = []
    atf_role = roles.get("atf_temp")
    atf = to_celsius(atf_role.value, atf_role.did.unit) if atf_role and atf_role.value is not None else None
    gear = roles["gear"].value if "gear" in roles else None
    commanded = roles["gear_commanded"].value if "gear_commanded" in roles else None
    slip = roles["tc_slip"].value if "tc_slip" in roles else None
    available = any(r in roles for r in ("atf_temp", "gear", "gear_commanded", "tc_slip"))
    if atf is not None:
        if atf >= t.atf_crit_c:
            findings.append(Finding("crit", f"ATF {atf:.0f} °C: sobrecalentamiento",
                                    "Detén la carga (subida, remolque). Revisa nivel y estado del aceite, enfriador "
                                    "y si el convertidor patina."))
        elif atf >= t.atf_warn_c:
            findings.append(Finding("warn", f"ATF {atf:.0f} °C: alta",
                                    f"Por encima de {t.atf_warn_c:.0f} °C el aceite se degrada rápido."))
        elif atf < 40:
            findings.append(Finding("info", f"ATF {atf:.0f} °C: en frío",
                                    "Cambios algo más firmes son normales hasta ~60 °C; si hay tirón sólo en frío, "
                                    "compáralo con el mismo trayecto en caliente."))
    if gear is not None and commanded is not None and round(gear) != round(commanded):
        findings.append(Finding("info", f"Marcha comandada {commanded:g}, actual {gear:g}",
                                "Normal durante un cambio. Si persiste, la caja no está entrando en la marcha "
                                "pedida (patina o falla un solenoide)."))
    if slip is not None and vehicle_speed_kmh is not None and vehicle_speed_kmh >= t.cruise_kmh \
            and abs(slip) >= t.slip_lockup_rpm:
        findings.append(Finding("warn", f"Convertidor desliza {abs(slip):.0f} rpm en crucero",
                                f"A más de {t.cruise_kmh:.0f} km/h suele ir bloqueado (<{t.slip_lockup_rpm:.0f} rpm). "
                                "Si se repite en llano a velocidad constante: embrague del convertidor o nivel de ATF."))
    if available and atf is None and gear is None and slip is None:
        findings.append(Finding("info", "Sin datos de la transmisión todavía",
                                "Pulsa «Leer ahora» o espera el muestreo."))
    elif available and not any(f.level in ("warn", "crit") for f in findings):
        findings.append(Finding("ok", "Transmisión sin alertas", "Temperatura y marchas dentro de lo esperado."))
    return TransmissionReport(atf, gear, commanded, slip, findings, available)
