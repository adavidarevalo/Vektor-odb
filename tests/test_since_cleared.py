"""Contadores desde el borrado de códigos (0130/0131/014E) en el reporte de diagnóstico."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from vektor_obd.config import load_config
from vektor_obd.models.vehicle import ECUCapabilities
from vektor_obd.obd.mock_transport import MockTransport
from vektor_obd.obd.protocol import ELM327
from vektor_obd.services.diagnostics import DiagnosticsService


class SinceClearedTests(unittest.TestCase):
    def _report(self, caps: ECUCapabilities | None):  # type: ignore[no-untyped-def]
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config(db_path=str(Path(tmp) / "t.db"))
            transport = MockTransport(profile="sedan-i4-map")
            transport.open()
            elm = ELM327(transport, cfg.serial)
            elm.initialize()
            try:
                return DiagnosticsService(elm).full_report(caps, include_freeze_frame=False)
            finally:
                elm.close()

    def test_reads_distance_since_cleared(self) -> None:
        report = self._report(None)
        self.assertIn(0x31, report.since_cleared)
        self.assertGreater(report.since_cleared[0x31], 0)
        self.assertIn("0131", json.loads(report.to_json())["since_cleared"])

    def test_skips_pids_the_ecu_does_not_announce(self) -> None:
        report = self._report(ECUCapabilities(mode01={0x01, 0x0C}))
        self.assertEqual(report.since_cleared, {})


if __name__ == "__main__":
    unittest.main()
