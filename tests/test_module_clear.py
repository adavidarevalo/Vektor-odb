"""Clearing codes per module (0x14), UDS session (0x78, TesterPresent, policy) and MS-CAN, without a car."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from vektor_obd.config import load_config
from vektor_obd.obd.bus_manager import BusManager, BusUnavailableError, default_buses
from vektor_obd.obd.mock_transport import MockTransport
from vektor_obd.obd.module_clear import ModuleDTCClearer, clear_warnings
from vektor_obd.obd.module_scan import ModuleDTCScanner, ModuleScanEntry, ModuleScanResult
from vektor_obd.obd.protocol import ELM327, AdapterError, ECUMessage, OBDResponse
from vektor_obd.obd.uds_client import nrc_text
from vektor_obd.obd.uds_session import CLEAR_POLICY, READ_POLICY, UDSSession
from vektor_obd.services.dtc_history import analyze, clear_dtcs
from vektor_obd.storage.database import Database


@contextmanager
def _elm(profile: str = "sedan-i4-map") -> Iterator[ELM327]:
    cfg = load_config(Path(tempfile.mkdtemp()) / "t.db")
    transport = MockTransport(profile=profile, latency_s=0.0)
    transport.open()
    elm = ELM327(transport, cfg.serial)
    elm.initialize()
    try:
        yield elm
    finally:
        elm.close()


def _scan(elm: ELM327, **kwargs: Any) -> ModuleScanResult:
    return ModuleDTCScanner(elm).scan(make="HYUNDAI", **kwargs)


def _module(result: ModuleScanResult, tx: str) -> ModuleScanEntry:
    return next(m for m in result.modules if m.tx == tx)


class FakeELM:
    """Minimal ELM: returns the scripted responses and records what was sent."""

    def __init__(self, script: list[list[bytes]]) -> None:
        self.script = script
        self.sent: list[str] = []

    def request(self, command: str, timeout: float | None = None) -> OBDResponse:
        self.sent.append(command)
        payloads = self.script.pop(0) if self.script else []
        return OBDResponse(command, "", [ECUMessage("7DA", p) for p in payloads])


class SessionTests(unittest.TestCase):
    def test_policy_blocks_writes_and_programming(self) -> None:
        for request in ("2E010203", "2F123403", "3101FF00", "2701", "1002", "1085", "1101"):
            with self.assertRaises(PermissionError):
                CLEAR_POLICY.check(request)
        with self.assertRaises(PermissionError):
            READ_POLICY.check("14FFFFFF")          # reading does not include clearing
        CLEAR_POLICY.check("14FFFFFF")
        CLEAR_POLICY.check("1003")

    def test_response_pending_then_final(self) -> None:
        # 78 and the final response in the same exchange.
        fake = FakeELM([[bytes([0x7F, 0x14, 0x78]), bytes([0x54])]])
        reply = UDSSession(fake, CLEAR_POLICY, sleep=lambda _s: None).request("14FFFFFF")  # type: ignore[arg-type]
        self.assertTrue(reply.ok)
        self.assertEqual(reply.pending, 1)
        # Only 78: the request is repeated until the final response.
        fake = FakeELM([[bytes([0x7F, 0x14, 0x78])], [bytes([0x7F, 0x14, 0x78])], [bytes([0x54])]])
        reply = UDSSession(fake, CLEAR_POLICY, sleep=lambda _s: None).request("14FFFFFF")  # type: ignore[arg-type]
        self.assertTrue(reply.ok)
        self.assertEqual(len(fake.sent), 3)
        # A final NRC stops right away and is described in Spanish.
        fake = FakeELM([[bytes([0x7F, 0x14, 0x22])]])
        reply = UDSSession(fake, CLEAR_POLICY).request("14FFFFFF")  # type: ignore[arg-type]
        self.assertEqual(reply.nrc, 0x22)
        self.assertIn("condiciones no correctas", reply.describe())
        self.assertEqual(nrc_text(0x33), "NRC 0x33 acceso de seguridad denegado")

    def test_tester_present_keeps_session_and_close_returns_to_default(self) -> None:
        now = [0.0]
        fake = FakeELM([[bytes([0x50, 0x03, 0, 0x32, 1, 0xF4])], [bytes([0x7E, 0x00])], [bytes([0x59, 0x02, 0xFF])],
                        [bytes([0x50, 0x01])]])
        session = UDSSession(fake, READ_POLICY, clock=lambda: now[0])  # type: ignore[arg-type]
        with session.in_session(0x03) as opened:
            self.assertTrue(opened)
            now[0] = 3.0                       # more than s3_s went by without requests
            session.request("1902FF")
        self.assertEqual(fake.sent, ["1003", "3E00", "1902FF", "1001"])
        self.assertEqual(session.session, 0x01)


class ClearTests(unittest.TestCase):
    def test_airbag_clear_opens_session_and_active_code_returns(self) -> None:
        with _elm() as elm:
            srs = _module(_scan(elm), "7D2")
            self.assertTrue(any("Airbag" in w for w in clear_warnings(srs)))
            self.assertTrue(any("B1620" in w for w in clear_warnings(srs)))     # fault present
            result = ModuleDTCClearer(elm).clear(srs, make="HYUNDAI")
            self.assertTrue(result.accepted)
            self.assertEqual(result.cleared, ["B1404-13"])
            self.assertEqual(result.returned, ["B1620"])                         # fault present: comes back
            self.assertIn("volvió enseguida", result.message)
            trace = "\n".join(result.trace)
            self.assertIn("14 FF FF FF → NRC 0x7F", trace)                      # asks for the extended session
            self.assertIn("10 03 → 50 03", trace)
            self.assertIn("tras 1 × 0x78", trace)
            self.assertIn("10 01", trace)
            # After the clear, normal reading still works and so does OBD-II.
            self.assertEqual([d.code for d in _module(_scan(elm), "7D2").dtcs], ["B1620"])
            self.assertTrue(elm.query(0x01, 0x0C).messages)

    def test_abs_clear_without_codes_left_and_kwp_session(self) -> None:
        with _elm() as elm:
            scan = _scan(elm)
            result = ModuleDTCClearer(elm).clear(_module(scan, "7D1"))
            self.assertEqual((result.cleared, result.remaining), (["C1611"], []))
            self.assertIn("la relectura no muestra ninguno", result.message)
            bcm = ModuleDTCClearer(elm).clear(_module(scan, "7A0"), make="HYUNDAI")    # KWP with session 10 81
            self.assertTrue(bcm.accepted)
            self.assertIn("14 FF 00", "\n".join(bcm.trace))
            self.assertIn("10 81", "\n".join(bcm.trace))

    def test_unread_module_is_never_cleared(self) -> None:
        with _elm() as elm:
            mdps = _module(_scan(elm), "7D4")
            with self.assertRaises(AdapterError):
                ModuleDTCClearer(elm).clear(mdps)


class BusTests(unittest.TestCase):
    def test_ms_can_modules_only_with_ms_can(self) -> None:
        with _elm() as elm:
            self.assertNotIn("740", {m.tx for m in _scan(elm).modules})
            result = _scan(elm, buses=["HS-CAN", "MS-CAN"])
            ddm = _module(result, "740")
            self.assertEqual((ddm.bus, [d.code for d in ddm.dtcs]), ("MS-CAN", ["B1318"]))
            self.assertEqual(result.buses, ["HS-CAN", "MS-CAN"])
            self.assertEqual(_module(result, "7D2").bus, "HS-CAN")
            cleared = ModuleDTCClearer(elm).clear(ddm)                  # clearing also switches bus
            self.assertEqual(cleared.remaining, [])
            self.assertTrue(elm.query(0x01, 0x0C).messages)             # returned to HS-CAN

    def test_adapter_without_ms_can_is_reported(self) -> None:
        with _elm() as elm:
            original = elm.send_at

            def no_ms(command: str, timeout: float | None = None, expect_ok: bool = False) -> str:
                if command.startswith("STP"):
                    raise AdapterError(f"{command}: comando no soportado por el adaptador")
                return original(command, timeout, expect_ok)

            elm.send_at = no_ms  # type: ignore[method-assign]
            with self.assertRaises(BusUnavailableError):
                BusManager(elm).switch("MS-CAN")
            result = _scan(elm, buses=["HS-CAN", "MS-CAN"])
            self.assertEqual(result.buses, ["HS-CAN"])
            self.assertTrue(any("MS-CAN no se escaneó" in n for n in result.notes))

    def test_default_buses(self) -> None:
        self.assertEqual(default_buses("FORD"), ["HS-CAN", "MS-CAN"])
        self.assertEqual(default_buses("HYUNDAI"), ["HS-CAN"])
        self.assertEqual(default_buses("HYUNDAI", ms_can=True), ["HS-CAN", "MS-CAN"])


class HistoryTests(unittest.TestCase):
    VIN = "KMHD84LF0GU000001"

    def _scan(self, db: Database, when: datetime, codes: list[tuple[str, str]]) -> None:
        db.add_diagnostic_check(self.VIN, "module_scan", [{"code": c, "kind": "module", "module": "m", "address": a}
                                                          for c, a in codes], [], None, None, when)

    def test_code_back_after_module_clear_only_in_that_module(self) -> None:
        db = Database(":memory:")
        t0 = datetime(2026, 12, 1, tzinfo=UTC)
        self._scan(db, t0, [("B1620", "7D2"), ("B1404", "7D2"), ("C1611", "7D1")])
        db.add_diagnostic_check(self.VIN, "module_clear", clear_dtcs("Airbag", "7D2", ["B1620", "B1404-13"]), [],
                                None, None, t0 + timedelta(minutes=5))
        self._scan(db, t0 + timedelta(days=1), [("B1620", "7D2"), ("C1611", "7D1")])
        alerts = {a.kind: a for a in analyze(db.diagnostic_checks(self.VIN))}
        self.assertEqual(alerts["returned"].codes, ("B1620",))      # C1611 (ABS) was not cleared: it did not "come back"
        self.assertNotIn("resolved", alerts)                       # B1404 disappeared because of the clear
        db.close()

    def test_v12_migration_keeps_checks(self) -> None:
        path = Path(tempfile.mkdtemp()) / "old.db"
        db = Database(path)
        db.add_diagnostic_check(self.VIN, "connect", [{"code": "P0171"}], [], True, 100.0)
        db.close()
        conn = sqlite3.connect(path)          # simulates a v11 database with the old CHECK
        conn.executescript("""
            CREATE TABLE old_checks AS SELECT * FROM diagnostic_checks; DROP TABLE diagnostic_checks;
            CREATE TABLE diagnostic_checks (id INTEGER PRIMARY KEY AUTOINCREMENT, vin TEXT NOT NULL, ts TEXT NOT NULL,
                source TEXT NOT NULL CHECK (source IN ('connect', 'refresh', 'clear', 'module_scan')),
                odometer_km REAL, mil_on INTEGER, dtcs_json TEXT NOT NULL DEFAULT '[]',
                incomplete_json TEXT NOT NULL DEFAULT '[]');
            INSERT INTO diagnostic_checks SELECT * FROM old_checks; DROP TABLE old_checks;
            PRAGMA user_version = 11;""")
        conn.close()
        db = Database(path)
        db.add_diagnostic_check(self.VIN, "module_clear", clear_dtcs("ABS", "7D1", ["C1611"]), [], None, None)
        checks = db.diagnostic_checks(self.VIN)
        self.assertEqual([c["source"] for c in checks], ["connect", "module_clear"])
        self.assertEqual(checks[0]["odometer_km"], 100.0)
        db.close()


if __name__ == "__main__":
    unittest.main()
