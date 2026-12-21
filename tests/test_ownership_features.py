"""Maintenance, code tracking, battery test and fuel consumption per trip."""

from __future__ import annotations

import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

from vektor_obd.analytics.fuel_economy import TripEconomy, trend, trip_economy
from vektor_obd.models.telemetry import DTCCode, MonitorStatus, PIDReading, ReadinessStatus
from vektor_obd.services.battery_test import StepResult, evaluate
from vektor_obd.services.diagnostics import DiagnosticReport
from vektor_obd.services.dtc_history import analyze, record_check, report_dtcs
from vektor_obd.services.maintenance import MaintenanceService
from vektor_obd.storage.database import Database

VIN = "KMHDH4AE7GU000001"
T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def _db() -> Database:
    return Database(Path(tempfile.mkdtemp()) / "t.db")


class MaintenanceTests(unittest.TestCase):
    def test_plan_due_soon_and_done(self) -> None:
        db = _db()
        service = MaintenanceService(db)
        statuses = service.status(VIN, 50000, now=T0)
        self.assertTrue(all(s.state == "sin_datos" for s in statuses))
        oil = next(s for s in statuses if s.kind == "aceite")
        service.mark_done(oil.item_id, 42500, when=T0 - timedelta(days=30))
        oil = next(s for s in service.status(VIN, 50000, now=T0) if s.kind == "aceite")
        self.assertEqual(oil.km_left, 500)
        self.assertEqual(oil.state, "pronto")
        self.assertIn("te toca en 500 km", oil.text)
        oil = next(s for s in service.status(VIN, 51000, now=T0) if s.kind == "aceite")
        self.assertEqual(oil.state, "vencido")
        self.assertEqual(len(db.maintenance_log(VIN)), 1)
        self.assertEqual([r.kind for r in service.reminders(VIN, 51000)], ["aceite"])

    def test_by_time_only(self) -> None:
        db = _db()
        service = MaintenanceService(db)
        item = next(s for s in service.status(VIN, None, now=T0) if s.kind == "liquido_frenos")
        service.mark_done(item.item_id, None, when=T0 - timedelta(days=740))
        item = next(s for s in service.status(VIN, None, now=T0) if s.kind == "liquido_frenos")
        self.assertEqual(item.state, "vencido")


def _report(codes: list[str], incomplete: list[str], mil: bool = False) -> DiagnosticReport:
    monitors = [MonitorStatus(name=n, available=True, complete=n not in incomplete)
                for n in ("Catalizador", "Sensor O2", "EVAP")]
    return DiagnosticReport(ReadinessStatus(mil_on=mil, dtc_count=len(codes), ignition="spark", monitors=monitors),
                            stored=[DTCCode(code=c, kind="stored") for c in codes])


class HistoryTests(unittest.TestCase):
    def _check(self, db: Database, day: int, source: str, codes: list[str], incomplete: list[str] | None = None,
               km: float | None = None, mil: bool = False) -> None:
        report = _report(codes, incomplete or [], mil)
        record_check(db, VIN, source, report_dtcs(report) if source != "clear" else [], report, km,  # type: ignore[arg-type]
                     ts=T0 + timedelta(days=day))

    def test_new_returned_resolved_and_mil(self) -> None:
        db = _db()
        self._check(db, 0, "connect", ["P0420"])
        self._check(db, 1, "clear", [])
        self._check(db, 2, "connect", [])
        self._check(db, 5, "connect", ["P0420", "P0171"], mil=True)
        alerts = analyze(db.diagnostic_checks(VIN))
        kinds = {a.kind: a for a in alerts}
        self.assertEqual(kinds["returned"].codes, ("P0420",))
        self.assertEqual(kinds["new"].codes, ("P0171",))
        self.assertIn("mil", kinds)
        self.assertEqual(alerts[0].level, "crit")

    def test_resolved_and_stuck_monitor(self) -> None:
        db = _db()
        self._check(db, 0, "connect", ["P0300"], ["EVAP"], km=1000)
        self._check(db, 1, "connect", [], ["EVAP"], km=1040)
        self._check(db, 2, "connect", [], ["EVAP"], km=1080)
        alerts = {a.kind: a for a in analyze(db.diagnostic_checks(VIN))}
        self.assertEqual(alerts["monitor"].level, "warn")
        self.assertIn("EVAP", alerts["monitor"].text)
        self.assertNotIn("resolved", alerts)          # P0300 disappeared two checks ago, not in the last one

    def test_module_scope_is_separate(self) -> None:
        db = _db()
        db.add_diagnostic_check(VIN, "module_scan", [{"code": "B1620", "kind": "module", "module": "Airbag"}], [],
                                None, None, T0)
        db.add_diagnostic_check(VIN, "connect", [], [], False, None, T0 + timedelta(hours=1))
        db.add_diagnostic_check(VIN, "module_scan", [{"code": "B1620", "kind": "module", "module": "Airbag"},
                                                     {"code": "C1312", "kind": "module", "module": "TPMS"}], [],
                                None, None, T0 + timedelta(days=1))
        alerts = analyze(db.diagnostic_checks(VIN))
        self.assertEqual([(a.kind, a.codes) for a in alerts], [("new", ("C1312",))])


class BatteryTests(unittest.TestCase):
    def test_grades(self) -> None:
        ok = evaluate({"rest": StepResult("rest", [12.65, 12.66]), "crank": StepResult("crank", [12.6, 10.4, 11.9]),
                       "idle": StepResult("idle", [14.1]), "rev": StepResult("rev", [14.2])})
        self.assertEqual(ok.overall, "bien")
        self.assertIn("Batería en buen estado", ok.summary)
        weak = evaluate({"rest": StepResult("rest", [12.1]), "crank": StepResult("crank", [9.1])})
        self.assertEqual(weak.overall, "mal")
        self.assertIn("2 de 4", weak.summary)

    def test_wrong_conditions_are_not_graded(self) -> None:
        rest_running = StepResult("rest", [14.1], rpm=[750.0])
        idle_off = StepResult("idle", [12.5], rpm=[0.0])
        verdict = evaluate({"rest": rest_running, "idle": idle_off})
        self.assertEqual(verdict.overall, "sin_dato")
        self.assertIn("motor ENCENDIDO", verdict.items[0].text)
        self.assertIn("apagado", verdict.items[2].text)
        low_rev = evaluate({"rev": StepResult("rev", [14.0], rpm=[900.0])})
        self.assertIn("900 rpm", low_rev.items[3].text)

    def test_smart_alternator(self) -> None:
        idle = {"idle": StepResult("idle", [12.9])}
        self.assertEqual(evaluate(idle, "Hyundai").items[2].grade, "atención")
        self.assertEqual(evaluate(idle, "Toyota").items[2].grade, "mal")
        self.assertEqual(evaluate({}).overall, "sin_dato")


def _drive(minutes: int, speed: float, map_kpa: float, rpm: float = 2000) -> list[PIDReading]:
    out = []
    for i in range(minutes * 60):
        ts = T0 + timedelta(seconds=i)
        out += [PIDReading(key="010D", name="v", value=speed, unit="km/h", timestamp=ts),
                PIDReading(key="010C", name="rpm", value=rpm, unit="rpm", timestamp=ts),
                PIDReading(key="010B", name="map", value=map_kpa, unit="kPa", timestamp=ts),
                PIDReading(key="010F", name="iat", value=30, unit="°C", timestamp=ts)]
    return out


class FuelEconomyTests(unittest.TestCase):
    def test_map_estimate(self) -> None:
        trip = trip_economy(_drive(10, 60, 50), displacement_l=1.8)
        assert trip is not None
        self.assertEqual(trip.method, "map_estimate")
        self.assertAlmostEqual(trip.distance_km, 10.0, delta=0.1)
        self.assertAlmostEqual(trip.km_per_l or 0, 12.4, delta=0.3)
        self.assertEqual(trip.kind, "carretera")
        self.assertIsNone(trip_economy(_drive(10, 60, 50), displacement_l=None))   # without displacement there is no estimate

    def test_fuel_rate_and_trend_alert(self) -> None:
        samples = [PIDReading(key="015E", name="f", value=5.0, unit="L/h", timestamp=s.timestamp)
                   for s in _drive(5, 80, 40) if s.key == "010D"] + [s for s in _drive(5, 80, 40)]
        trip = trip_economy(samples, None)
        assert trip is not None
        self.assertEqual(trip.method, "fuel_rate")
        self.assertAlmostEqual(trip.km_per_l or 0, 16.0, delta=0.2)

        def mk(kmpl: float) -> TripEconomy:
            return TripEconomy(None, None, 20.0, 20.0 / kmpl, 20, 60, 0.05, "carretera", "maf")
        result = trend([mk(15), mk(15.5), mk(14.8), mk(12.0)])
        assert result is not None
        self.assertTrue(result.alert)
        self.assertIn("peor", result.text)
        steady = trend([mk(15), mk(15.5), mk(14.8), mk(15.1)])
        assert steady is not None
        self.assertFalse(steady.alert)
        self.assertIsNone(trend([mk(15), mk(12)]))


if __name__ == "__main__":
    unittest.main()


class WorkshopReportTests(unittest.TestCase):
    def test_html_and_pdf(self) -> None:
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from vektor_obd.models.vehicle import VehicleProfile
        from vektor_obd.services.workshop_report import collect, render_html, write_pdf
        db = _db()
        db.upsert_vehicle(VehicleProfile(vin=VIN, year=2016, make="HYUNDAI", model="Elantra", displacement_l=1.8))
        report = _report(["P0420"], ["EVAP"], mil=True)
        record_check(db, VIN, "connect", report_dtcs(report), report, 80000)
        db.add_diagnostic_check(VIN, "module_scan", [{"code": "B1620", "label": "B1620", "kind": "module",
                                                      "module": "Airbag", "address": "7D2", "state": "Activo",
                                                      "lamp": True}], ["MDPS (7D4)"], None, None)
        data = collect(db, VIN, odometer_km=80000)
        self.assertEqual([d.code for d in data.dtcs], ["P0420"])
        self.assertTrue(data.mil_on)
        self.assertEqual(data.module_unread, ["MDPS (7D4)"])
        html = render_html(data, anonymize_vin=True)
        self.assertIn("KMHDH4AE7GU******", html)
        self.assertNotIn(VIN, html)
        self.assertIn("módulo de control del airbag", html)
        self.assertIn("EVAP", html)
        path = write_pdf(html, Path(tempfile.mkdtemp()) / "r.pdf")
        self.assertTrue(path.read_bytes().startswith(b"%PDF"))
