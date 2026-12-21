"""Ruedas/TPMS, transmisión y asistente por síntoma: roles de DIDs y hallazgos."""

from __future__ import annotations

import unittest

from vektor_obd.analytics.symptoms import SYMPTOMS, symptom
from vektor_obd.analytics.wheels_transmission import (
    analyze_transmission,
    analyze_wheels,
    origin_label,
    pick_roles,
    role_of,
)
from vektor_obd.models.extended import DIDDefinition, ExtendedReading


def _did(key: str, name: str, unit: str = "", metric: str | None = None, request: str = "C00B",
         module: str = "tpms", source: str | None = None) -> DIDDefinition:
    return DIDDefinition(key=key, name=name, did=request, target_module=module, unit=unit, metric=metric,
                         source=source, verified=source is None)


def _ok(did: DIDDefinition, value: float) -> ExtendedReading:
    return ExtendedReading(profile="p", key=did.key, name=did.name, module=did.target_module, did=did.did,
                           value=value, unit=did.unit)


class RoleTests(unittest.TestCase):
    def test_metric_wins_and_names_work_in_english_and_spanish(self) -> None:
        self.assertEqual(role_of(_did("ka", "Lo que sea", "psi", "rearLeftTirePressure")), "tire_pressure_rl")
        self.assertEqual(role_of(_did("kb", "Presión llanta delantera derecha", "psi")), "tire_pressure_fr")
        self.assertEqual(role_of(_did("kc", "Wheel speed rear right", "km/h")), "wheel_speed_rr")
        self.assertEqual(role_of(_did("kd", "Transmission fluid temperature", "°C")), "atf_temp")
        self.assertIsNone(role_of(_did("ke", "Odómetro", "km")))

    def test_pick_prefers_answering_request_and_calibrated_signal(self) -> None:
        bcm = _did("p_bcm", "Tire pressure FL", "psi", "frontLeftTirePressure", request="C00B", module="bcm",
                   source="obdb")
        tpms = _did("p_tpms", "Tire pressure FL", "psi", "frontLeftTirePressure", request="2106", module="tpms",
                    source="obdb")
        failed = ExtendedReading(profile="p", key="p_bcm", name="x", module="bcm", did="C00B", status="nrc")
        roles = pick_roles([bcm, tpms], {"p_bcm": failed, "p_tpms": _ok(tpms, 33)})
        self.assertEqual(roles["tire_pressure_fl"].did.key, "p_tpms")
        self.assertEqual(roles["tire_pressure_fl"].origin, "OBDb comunitaria, sin verificar")
        roles = pick_roles([bcm, tpms], {"p_bcm": failed, "p_tpms": _ok(tpms, 33)}, {"p_bcm": "verificada"})
        self.assertEqual(roles["tire_pressure_fl"].did.key, "p_bcm")
        self.assertEqual(origin_label(None), "OBD-II estándar")


class AnalysisTests(unittest.TestCase):
    def _wheels(self, pressures: dict[str, float], speeds: dict[str, float] | None = None) -> dict:
        dids, readings = [], {}
        for pos, value in pressures.items():
            d = _did(f"p_{pos}", f"Presión {pos}", "psi", {"fl": "frontLeft", "fr": "frontRight", "rl": "rearLeft",
                                                         "rr": "rearRight"}[pos] + "TirePressure")
            dids.append(d)
            readings[d.key] = _ok(d, value)
        for pos, value in (speeds or {}).items():
            names = {"fl": "front left", "fr": "front right", "rl": "rear left", "rr": "rear right"}
            d = _did(f"w_{pos}", f"Wheel speed {names[pos]}", "km/h", request="C101", module="abs")
            dids.append(d)
            readings[d.key] = _ok(d, value)
        return pick_roles(dids, readings)

    def test_low_tire_spread_and_dead_sensor(self) -> None:
        report = analyze_wheels(self._wheels({"fl": 33, "fr": 33, "rl": 27, "rr": 33}))
        self.assertTrue(report.has_tpms)
        self.assertTrue(any("Diferencia" in f.title and f.level == "warn" for f in report.findings))
        report = analyze_wheels(self._wheels({"fl": 33, "fr": 33, "rl": 0, "rr": 33}))
        self.assertTrue(any(f.position == "rl" and "sensor" in (f.title + f.detail).lower() for f in report.findings))
        report = analyze_wheels(self._wheels({"fl": 33, "fr": 33, "rl": 33, "rr": 33}))
        self.assertFalse(any(f.level in ("warn", "crit") for f in report.findings))

    def test_wheel_speed_deviation_only_when_moving(self) -> None:
        roles = self._wheels({}, {"fl": 72.5, "fr": 72.5, "rl": 74.4, "rr": 72.5})
        moving = analyze_wheels(roles, 72.5)
        self.assertTrue(any(f.position == "rl" and "2.6 %" in f.title for f in moving.findings))
        parked = analyze_wheels(self._wheels({}, {"fl": 3, "fr": 3, "rl": 3.2, "rr": 3}), 3)
        self.assertFalse(any(f.level == "warn" for f in parked.findings))

    def test_transmission_hot_fluid_and_slip_in_cruise(self) -> None:
        atf = _did("atf", "Transmission fluid temperature", "°F", "transmissionFluidTemperature", "2101", "tcm")
        slip = _did("slip", "Torque converter slip", "rpm", request="2101", module="tcm")
        roles = pick_roles([atf, slip], {"atf": _ok(atf, 250), "slip": _ok(slip, 300)})
        report = analyze_transmission(roles, 100)
        self.assertAlmostEqual(report.atf_c or 0, 121.1, places=1)
        levels = {f.level for f in report.findings}
        self.assertIn("crit", levels)
        self.assertTrue(any("convertidor" in f.title.lower() or "desliz" in f.title.lower() for f in report.findings))
        self.assertFalse(analyze_transmission({}, None).available)


class SymptomTests(unittest.TestCase):
    def test_symptoms_are_complete_and_unique(self) -> None:
        self.assertEqual(len({s.id for s in SYMPTOMS}), len(SYMPTOMS))
        for s in SYMPTOMS:
            self.assertTrue(s.checks and s.question and (s.pids or s.roles), s.id)
        self.assertEqual(symptom("tpms_no_code").title.split()[0], "Testigo")


if __name__ == "__main__":
    unittest.main()
