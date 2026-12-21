"""Bench mode: what was recorded from a connection replays the same without the car."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path

from vektor_obd.config import BUNDLED_PROFILES_DIR, load_config
from vektor_obd.obd.bench import BenchRecorder, BenchTransport, list_recordings
from vektor_obd.obd.mock_transport import MockTransport
from vektor_obd.obd.protocol import ELM327, NoDataError
from vektor_obd.obd.transport import TransportError
from vektor_obd.obd.uds_client import UDSClient
from vektor_obd.services.profile_loader import ProfileLibrary


def _session(elm: ELM327) -> dict[str, str]:
    """What the app does on connect, in miniature: Mode 01, VIN and a DID from another module with ATSH."""
    out = {"rpm": elm.query(0x01, 0x0C).primary(0x01, 0x0C).hex, "vin": elm.request("0902").raw}
    library = ProfileLibrary(Path(tempfile.mkdtemp()), BUNDLED_PROFILES_DIR)
    spec = next(p.spec for p in library.reload() if p.spec is not None and p.spec.name == "simulador-sedan-i4")
    uds = UDSClient(elm, spec.name)
    for reading in uds.read_dids(spec, [d for d in spec.dids if d.key in ("atf_temp", "tire_p_rl")]):
        out[reading.key] = f"{reading.status}:{reading.value}"
    return out


class BenchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.serial = load_config(self.tmp / "b.db").serial

    def _record(self) -> tuple[Path, dict[str, str]]:
        transport = MockTransport(profile="sedan-i4-map", latency_s=0.0)
        recorder = BenchRecorder()
        transport.recorder = recorder
        transport.open()
        elm = ELM327(transport, self.serial)
        elm.initialize()
        result = _session(elm)
        elm.close()
        path = recorder.save(self.tmp / "bench", vin="KMHDH4AE0GU000001", vehicle="Hyundai Elantra 2016")
        assert path is not None
        return path, result

    def test_replay_matches_recording_including_other_modules(self) -> None:
        path, recorded = self._record()
        self.assertTrue(path.name.endswith("GU000001.json"))
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data["meta"]["vehicle"], "Hyundai Elantra 2016")
        self.assertTrue(any("ATSH7A5" in k or "7A5>" in k for k in data["responses"]))   # the TPMS DID with its header
        transport = BenchTransport(path, latency_s=0.0)
        transport.open()
        elm = ELM327(transport, self.serial)
        elm.initialize()
        self.assertEqual(_session(elm), recorded)
        elm.close()
        self.assertEqual([p for p, _ in list_recordings(self.tmp / "bench")], [path])

    def test_unrecorded_requests_answer_no_data_and_monitor_is_refused(self) -> None:
        path, _ = self._record()
        transport = BenchTransport(path, latency_s=0.0)
        transport.open()
        elm = ELM327(transport, self.serial)
        elm.initialize()
        with self.assertRaises(NoDataError):          # same as a module that does not answer
            elm.request("0151")
        self.assertIn("OK", transport.exchange("ATST64", 1.0))
        with self.assertRaises(TransportError):
            transport.monitor("ATMA", lambda _line: None, threading.Event(), 1.0)

    def test_rejects_files_that_are_not_recordings(self) -> None:
        bad = self.tmp / "banco-x.json"
        bad.write_text('{"format": "otra-cosa"}', encoding="utf-8")
        with self.assertRaises(TransportError):
            BenchTransport(bad)
        self.assertEqual(list_recordings(self.tmp), [])


if __name__ == "__main__":
    unittest.main()
