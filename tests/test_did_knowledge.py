"""DID support and calibrations learned per VIN (services/did_knowledge.py)."""

from __future__ import annotations

import json
import tempfile
import unittest
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from vektor_obd.analytics.snapshot_builder import summarize_extended
from vektor_obd.config import load_config
from vektor_obd.models.extended import signal_id
from vektor_obd.models.telemetry import PIDReading
from vektor_obd.obd.mock_transport import MockTransport
from vektor_obd.obd.protocol import ELM327
from vektor_obd.obd.uds_client import UDSClient
from vektor_obd.services.did_knowledge import (
    CalibrationPoint,
    DIDKnowledge,
    fit_correction,
    inventory,
    sanity_warning,
    verification_texts,
)
from vektor_obd.services.obdb_converter import convert_signalset
from vektor_obd.storage.database import Database

VIN = "KMHDH4AE0GU000001"
FIXTURE = Path(__file__).parent / "fixtures" / "obdb_signalset_sample.json"


def _doc() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return data


@contextmanager
def _elm(tmp: str) -> Iterator[ELM327]:
    transport = MockTransport(profile="sedan-i4-map", latency_s=0.0)
    transport.open()
    elm = ELM327(transport, load_config(Path(tmp) / "elm.db").serial)
    elm.initialize()
    try:
        yield elm
    finally:
        elm.close()


def _point(app: float, real: float, mode: Any = "auto") -> CalibrationPoint:
    return CalibrationPoint(app, real, mode, None, None, datetime.now(UTC))


class CorrectionTests(unittest.TestCase):
    def test_single_point_uses_offset_for_temperature_and_factor_otherwise(self) -> None:
        temp = fit_correction([_point(80, 83)], "auto", "°C")
        self.assertAlmostEqual(temp.apply(80), 83)
        self.assertAlmostEqual(temp.gain, 1)
        psi = fit_correction([_point(30, 32)], "auto", "psi")
        self.assertAlmostEqual(psi.offset, 0)
        self.assertAlmostEqual(psi.apply(30), 32)
        self.assertAlmostEqual(fit_correction([_point(30, 32)], "offset", "psi").apply(10), 12)

    def test_two_points_fit_a_line_and_zero_reading_falls_back_to_offset(self) -> None:
        line = fit_correction([_point(20, 25), _point(80, 85)], "auto", "°C")
        self.assertAlmostEqual(line.gain, 1)
        self.assertAlmostEqual(line.offset, 5)
        steep = fit_correction([_point(10, 20), _point(20, 40)], "auto", "kPa")
        self.assertAlmostEqual(steep.gain, 2)
        self.assertAlmostEqual(fit_correction([_point(0, 3)], "factor", "kPa").apply(0), 3)
        self.assertTrue(fit_correction([], "auto").is_identity)

    def test_sanity_warnings(self) -> None:
        self.assertIn("psi ↔ kPa", sanity_warning(32, 220.6, "psi") or "")
        self.assertIn("doble", sanity_warning(30, 90, "psi") or "")
        self.assertIsNone(sanity_warning(30, 32, "psi"))


class KnowledgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "t.db")

    def tearDown(self) -> None:
        self.db.close()
        self._tmp.cleanup()

    def test_support_persists_only_definitive_answers(self) -> None:
        k = DIDKnowledge(self.db, VIN)
        k.record("7e0", "221230", False, 0x31, "NRC 0x31 requestOutOfRange", "p")
        k.record("7E1", "221101", True)
        k.record("7E1", "221102", False, 0x22, "NRC 0x22")              # conditions: transient, not stored
        k.record("7E1", "221103", False, None, "NO DATA")
        again = DIDKnowledge(self.db, VIN)                               # another connection
        self.assertIn("0x31", again.unsupported_detail("7E0", "221230") or "")
        self.assertIsNone(again.unsupported_detail("7E1", "221102"))
        self.assertEqual(inventory(again.support_entries()), {"7E0": (0, 1), "7E1": (1, 0)})
        self.assertIsNone(DIDKnowledge(self.db, "KMHDH4AE0GU000002").unsupported_detail("7E0", "221230"))
        again.record("7E0", "221230", True)                              # e.g. after replacing a module
        self.assertIsNone(DIDKnowledge(self.db, VIN).unsupported_detail("7E0", "221230"))
        self.assertEqual(again.forget_support(), 2)
        self.assertEqual(again.support_entries(), [])

    def test_calibrations_are_per_vin_and_removable(self) -> None:
        k = DIDKnowledge(self.db, VIN)
        cal = k.add_calibration("7A0:22C00B:fl", "Presión DI", "psi", 30, 32, instrument="manómetro")
        self.assertIn("manómetro", cal.summary())
        self.assertAlmostEqual(DIDKnowledge(self.db, VIN).correct("7A0:22C00B:fl", 30)[0], 32)
        self.assertEqual(DIDKnowledge(self.db, "KMHDH4AE0GU000002").correct("7A0:22C00B:fl", 30), (30, False))
        k.add_calibration("7A0:22C00B:fl", "Presión DI", "psi", 40, 43)
        self.assertEqual(len(k.calibration("7A0:22C00B:fl").points), 2)  # type: ignore[union-attr]
        k.remove_calibration("7A0:22C00B:fl")
        self.assertEqual(k.correct("7A0:22C00B:fl", 30), (30, False))


class LiveTests(unittest.TestCase):
    """Simulator: the ECM answers NRC 0x31 to 1230 and the TCM answers 1101 (ATF)."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "t.db")
        self.profile = convert_signalset(_doc(), repo="Hyundai-Elantra", year=2016).profile
        self.wanted = [d for d in self.profile.dids if d.did in ("1101", "1230")]

    def tearDown(self) -> None:
        self.db.close()
        self._tmp.cleanup()

    def test_unsupported_is_skipped_on_next_connection_and_calibration_applies(self) -> None:
        with _elm(self._tmp.name) as elm:
            first = {r.key: r for r in UDSClient(elm, self.profile.name,
                                                 knowledge=DIDKnowledge(self.db, VIN)).read_dids(self.profile,
                                                                                                self.wanted)}
            self.assertEqual(first["test_turbo"].status, "nrc")
            atf_raw = first["test_atf_t"].value
            assert atf_raw is not None

            knowledge = DIDKnowledge(self.db, VIN)                    # "another connection" with the same car
            atf = next(d for d in self.profile.dids if d.key == "test_atf_t")
            sid = signal_id(self.profile.module(atf.target_module), atf)
            knowledge.add_calibration(sid, atf.name, atf.unit, atf_raw, atf_raw + 4)
            sent: list[str] = []
            original = elm.request

            def counting(command: str, timeout: float | None = None) -> Any:
                sent.append(command)
                return original(command, timeout=timeout)

            elm.request = counting  # type: ignore[method-assign]
            second = {r.key: r for r in UDSClient(elm, self.profile.name, knowledge=knowledge).read_dids(
                self.profile, self.wanted, include_skipped=True)}
            self.assertEqual(sent, ["221101"])                         # 1230 is no longer requested, not even by hand
            self.assertEqual(second["test_turbo"].status, "disabled")
            self.assertIn("No existe en este auto", second["test_turbo"].detail or "")
            reading = second["test_atf_t"]
            self.assertTrue(reading.calibrated)
            assert reading.value is not None and reading.uncorrected is not None
            self.assertAlmostEqual(reading.value - reading.uncorrected, 4, places=3)

            texts = verification_texts(knowledge, [self.profile])
            self.assertEqual(list(texts), ["test_atf_t"])
            sample = PIDReading(key="X:test_atf_t", name=atf.name, value=reading.value, unit=atf.unit,
                                timestamp=reading.timestamp)
            summary = summarize_extended([sample], {d.key: d for d in self.profile.dids}, None, None, texts)[0]
            self.assertTrue(summary.verified)
            self.assertEqual(summary.source, "obdb")
            self.assertIn("verificada", summary.verification or "")


class RawConsoleTests(unittest.TestCase):
    """The console (and the AI) can only send read services: an allowlist, not a denylist."""

    def test_only_read_services_reach_the_bus(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, _elm(tmp) as elm:
            sent: list[str] = []
            original = elm.request

            def counting(command: str, timeout: float | None = None) -> Any:
                sent.append(command)
                return original(command, timeout=timeout)

            elm.request = counting  # type: ignore[method-assign]
            client = UDSClient(elm, "manual")
            for request in ("3B 01 FF", "30 01 03", "2C 01 F2 00", "2E F1 90 00", "2F 01 01 03", "14 FF FF FF",
                            "10 03", "11 01", "27 01", "31 01 FF 00", "3E 00", "85 02", "23 00 10"):
                with self.subTest(request=request), self.assertRaises(ValueError):
                    client.read_raw("7E1", "7E9", request)
            self.assertEqual(sent, [])                               # nothing reached the bus
            replies = client.read_raw("7E1", "7E9", "22 1101")
            self.assertEqual(sent, ["221101"])
            self.assertTrue(replies and replies[0][1].startswith("62 11 01"))


if __name__ == "__main__":
    unittest.main()
