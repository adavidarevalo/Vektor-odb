"""Regresiones: PIDs intermitentes, timeouts del adaptador, fórmulas desmedidas y endpoints de IA inseguros."""

from __future__ import annotations

import threading
import unittest

from vektor_obd.config import LoggerConfig, SerialConfig
from vektor_obd.models.telemetry import PIDReading
from vektor_obd.models.vehicle import ECUCapabilities, ProtocolInfo
from vektor_obd.obd.protocol import ELM327
from vektor_obd.obd.transport import Transport, TransportTimeoutError
from vektor_obd.obd.uds_client import Formula, UDSClient
from vektor_obd.services.session_logger import SessionLogger
from vektor_obd.services.settings_service import SettingsService
from vektor_obd.storage.database import Database


class FakeELM(Transport):
    """ELM mínimo: si recibe algo mientras sigue ocupado, se interrumpe (STOPPED) y descarta lo recibido."""

    def __init__(self, late_reply: bool = False) -> None:
        super().__init__()
        self.late_reply = late_reply        # la respuesta del DID llega justo después del timeout
        self.busy = False
        self.header = "7DF"
        self.pending: str | None = None
        self.sent: list[str] = []
        self.rpm_reads = 0
        self.rpm_missing = lambda n: False

    name = "fake"
    is_open = True

    def open(self) -> None: ...

    def close(self) -> None: ...

    def _discard_input(self) -> None:
        self.pending = None

    def _read_line(self, timeout: float) -> bytes | None:
        return None

    def _write(self, data: bytes) -> None:
        self.sent.append(data.decode("ascii"))
        if self.busy:
            self.busy, self.pending = False, "STOPPED\r\r"
            return
        command = data.decode("ascii").strip()
        if not data.endswith(b"\r"):
            return                          # un espacio con el adaptador libre se ignora
        if command.startswith("22"):
            self.busy = True
        elif command.startswith("AT"):
            if command.startswith("ATSH"):
                self.header = command[4:]
            self.pending = "12.6V\r" if command == "ATRV" else "OK\r"
        elif command == "010C":
            self.rpm_reads += 1
            self.pending = "NO DATA\r" if self.rpm_missing(self.rpm_reads) else "7E8 04 41 0C 1A F8\r"
        else:
            self.pending = "7E8 03 41 0D 32\r"

    def _read_until_prompt(self, timeout: float) -> bytes:
        if self.pending is None:
            if self.busy and self.late_reply:
                self.busy, self.pending = False, "7E9 04 62 11 01 50\r"
            raise TransportTimeoutError("sin prompt")
        out, self.pending = self.pending, None
        return out.encode("ascii")


def _elm(transport: Transport) -> ELM327:
    elm = ELM327(transport, SerialConfig())
    elm.protocol = ProtocolInfo(elm_version="x", protocol_number="6", description="CAN", auto_detected=True)
    return elm


class TimeoutResyncTest(unittest.TestCase):
    def test_header_is_restored_after_timeout(self) -> None:
        for late in (False, True):
            with self.subTest(late_reply=late):
                transport = FakeELM(late_reply=late)
                with self.assertRaises(TransportTimeoutError):
                    UDSClient(_elm(transport)).read_raw("7E1", "7E9", "221101")
                self.assertEqual(transport.header, "7DF")
                self.assertEqual(transport.sent.count("221101\r"), 1)       # nunca se repite la petición
                self.assertEqual(" " in transport.sent, not late)           # sólo interrumpe si sigue ocupado


class IntermittentPIDTest(unittest.TestCase):
    def _run(self, transport: FakeELM, reads: int) -> SessionLogger:
        enough = threading.Event()
        count = 0

        def on_reading(reading: PIDReading) -> None:
            nonlocal count
            count += reading.key == "010D"
            if count >= reads:
                enough.set()

        db = Database(":memory:")
        self.addCleanup(db.close)
        logger = SessionLogger(_elm(transport), db, ECUCapabilities(mode01=[0x0C, 0x0D]), None, "parked",
                               LoggerConfig(parked_fast_interval_s=0.0), on_reading, persist=False)
        logger.start()
        self.assertTrue(enough.wait(10))
        logger.stop()
        return logger

    def test_isolated_failures_do_not_exclude_pid(self) -> None:
        transport = FakeELM()
        transport.rpm_missing = lambda n: n % 5 == 0
        logger = self._run(transport, 100)
        self.assertEqual(logger.disabled_pids, set())
        self.assertGreaterEqual(transport.rpm_reads, 99)

    def test_consecutive_failures_exclude_pid(self) -> None:
        transport = FakeELM()
        transport.rpm_missing = lambda n: True
        logger = self._run(transport, 20)
        self.assertEqual(logger.disabled_pids, {0x0C})
        self.assertEqual(transport.rpm_reads, 3)


class FormulaLimitsTest(unittest.TestCase):
    def test_huge_results_are_rejected(self) -> None:
        for text in ("9**9**9", "((((A**16)**16)**16)**16)", "1 << 100000", "1 << N", "(-A)**0.5"):
            with self.subTest(text), self.assertRaises(ValueError):
                Formula(text).evaluate(b"\xff\xff\xff\xff")

    def test_normal_formulas_still_work(self) -> None:
        self.assertEqual(Formula("A**2 + (B << 8)").evaluate(b"\x03\x02"), 521)
        self.assertEqual(Formula("A * 10**-2").evaluate(b"\x32"), 0.5)

    def test_internal_names_are_not_exposed(self) -> None:
        with self.assertRaises(ValueError):
            Formula("_pow(A, 2)")


class BaseURLTest(unittest.TestCase):
    def setUp(self) -> None:
        self.db = Database(":memory:")
        self.addCleanup(self.db.close)
        self.settings = SettingsService(self.db, "vektor-test")

    def test_only_real_localhost_may_use_http(self) -> None:
        for url in ("http://localhost:8000/v1", "http://127.0.0.1:11434", "http://[::1]:8000", "https://api.example.com"):
            self.settings.set_base_url("deepseek", url)
            self.assertEqual(self.settings.get_base_url("deepseek"), url)
        for url in ("http://localhost.example.com", "http://127.0.0.1.example.com", "http://localhost@example.com",
                    "http://example.com", "https://", "ftp://localhost"):
            with self.subTest(url), self.assertRaises(ValueError):
                self.settings.set_base_url("deepseek", url)

    def test_unsafe_stored_url_falls_back_to_default(self) -> None:
        self.db.set_setting("ai_base_url.deepseek", "http://localhost.example.com")
        self.assertEqual(self.settings.get_base_url("deepseek"), "https://api.deepseek.com")


if __name__ == "__main__":
    unittest.main()
