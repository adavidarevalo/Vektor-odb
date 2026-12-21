"""Code scan of all modules (airbag, ABS, TPMS) and session deletion."""

from __future__ import annotations

import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

from vektor_obd.config import load_config
from vektor_obd.models.telemetry import PIDReading
from vektor_obd.obd.mock_transport import MockTransport
from vektor_obd.obd.module_scan import (
    FULL_11BIT,
    QUICK_11BIT,
    ModuleDTCScanner,
    ModuleScanEntry,
    _assert_read_only,
    _single_masks,
    addresses_for,
    decode_kwp_dtcs,
    decode_uds_dtcs,
)
from vektor_obd.obd.protocol import ELM327
from vektor_obd.storage.database import Database


class DecodeTests(unittest.TestCase):
    def test_uds_ignores_not_completed_and_reads_lamp(self) -> None:
        # B1620-00 active with warning light, C0035-13 stored, P0300 only "test not completed" (0x50).
        payload = bytes.fromhex("5902FF" "962000" "89" "40351328" "03000050")
        dtcs = decode_uds_dtcs(payload)
        self.assertEqual([d.label for d in dtcs], ["B1620", "C0035-13"])
        self.assertEqual([d.state for d in dtcs], ["active", "stored"])
        self.assertTrue(dtcs[0].lamp)
        self.assertFalse(dtcs[1].lamp)
        self.assertIn("carrocería", dtcs[0].system)

    def test_uds_lamp_or_failed_this_cycle_alone_is_active(self) -> None:
        # Only "warning requested" (0x80) or "failed this cycle" (0x02): it is still a current fault.
        payload = bytes.fromhex("590AFF" "962000" "80" "96210002")
        self.assertEqual([(d.code, d.state, d.lamp) for d in decode_uds_dtcs(payload)],
                         [("B1620", "active", True), ("B1621", "active", False)])

    def test_read_only_guard(self) -> None:
        for request in ("14FFFFFF", "1002", "1085", "2701", "2EF190AA", "3101FF00", "1101"):
            with self.assertRaises(PermissionError):
                _assert_read_only(request)
        for request in ("1902FF", "190A", "1003", "1001", "1802FF00"):
            _assert_read_only(request)

    def test_kwp_states(self) -> None:
        payload = bytes.fromhex("5803" "5611E0" "4035" "40" "0300" "20")
        dtcs = decode_kwp_dtcs(payload)
        self.assertEqual([(d.code, d.state, d.lamp) for d in dtcs],
                         [("C1611", "active", True), ("C0035", "pending", False), ("P0300", "stored", False)])

    def test_bad_payload(self) -> None:
        with self.assertRaises(ValueError):
            decode_uds_dtcs(bytes.fromhex("7F1911"))


class AddressTests(unittest.TestCase):
    def test_11bit_never_sends_on_response_ids(self) -> None:
        for tx in FULL_11BIT + QUICK_11BIT:
            self.assertLess(int(tx, 16) & 0x0F, 8, tx)
        self.assertNotIn("7DF", FULL_11BIT)
        self.assertEqual(len(FULL_11BIT), 120)

    def test_brand_names_and_profile_modules(self) -> None:
        targets = {tx: (rx, name) for tx, rx, name in addresses_for(11, False, "hyundai", [("7E5", "7ED", "Extra")])}
        self.assertEqual(targets["7D2"], ("7DA", "Airbag (SRS)"))
        self.assertEqual(targets["7E5"], ("7ED", "Extra"))
        names29 = {tx: name for tx, _, name in addresses_for(29, False)}
        self.assertEqual(names29["18DA53F1"], "Airbag (SRS)")
        self.assertNotIn("18DAF1F1", {tx for tx, _, _ in addresses_for(29, True)})


class ScannerTests(unittest.TestCase):
    def _scan(self, profile: str, make: str | None = None) -> dict[str, list[tuple[str, str, bool]]]:
        cfg = load_config(Path(tempfile.mkdtemp()) / "t.db")
        transport = MockTransport(profile=profile)
        transport.open()
        elm = ELM327(transport, cfg.serial)
        elm.initialize()
        try:
            result = ModuleDTCScanner(elm, describe=lambda code: f"desc {code}").scan(make=make)
        finally:
            elm.close()
        self.assertTrue(result.lamp_on)
        return {m.tx: [(d.label, d.state, d.lamp) for d in m.dtcs] for m in result.modules}

    def test_11bit_uds_and_kwp(self) -> None:
        found = self._scan("sedan-i4-map", make="HYUNDAI")
        self.assertEqual(found["7D2"], [("B1620", "active", True), ("B1404-13", "stored", False)])
        self.assertEqual(found["7A5"], [("C1611", "active", True)])
        # ABS: 19 02 FF says "no codes", but 19 0A reveals C1611 with the warning light requested (status 0x82).
        self.assertEqual(found["7D1"], [("C1611", "active", True)])

    def test_airbag_needs_extended_session_and_unread_is_reported(self) -> None:
        cfg = load_config(Path(tempfile.mkdtemp()) / "t.db")
        transport = MockTransport(profile="sedan-i4-map")
        transport.open()
        elm = ELM327(transport, cfg.serial)
        elm.initialize()
        try:
            result = ModuleDTCScanner(elm).scan(make="HYUNDAI")
            srs = next(m for m in result.modules if m.tx == "7D2")
            self.assertTrue(srs.extended_session)
            self.assertEqual(srs.trace[0], "19 02 FF → NRC 0x7F ese servicio no está disponible en la sesión actual")
            self.assertIn("10 03 → 50 03 00 32 01 F4", srs.trace)
            self.assertTrue(srs.trace[-1].startswith("10 01 → 50 01"))       # always returns to the normal session
            sent = " ".join(t for m in result.modules for t in m.trace)
            self.assertNotIn("10 02", sent)
            self.assertNotIn("14 ", sent)
            unread = {m.tx for m in result.unread}
            self.assertIn("7D4", unread)                                      # answers but does not hand over codes
            self.assertNotIn("7D2", unread)
            self.assertIn("NRC 0x11", next(m for m in result.modules if m.tx == "7D4").note or "")
            self.assertIn("[7D2→7DA] Airbag (SRS) · UDS · 2 DTC", result.technical_detail())
        finally:
            elm.close()

    def test_29bit(self) -> None:
        found = self._scan("suv-v6-maf")
        self.assertEqual(found["18DA53F1"][0], ("B0051", "active", True))
        self.assertEqual(found["18DAA0F1"], [("C0750", "active", True)])

    def test_obd_still_works_after_scan(self) -> None:
        cfg = load_config(Path(tempfile.mkdtemp()) / "t.db")
        transport = MockTransport(profile="sedan-i4-map")
        transport.open()
        elm = ELM327(transport, cfg.serial)
        elm.initialize()
        try:
            ModuleDTCScanner(elm).scan()
            # The functional header was restored: Mode 01 is still answered by the engine.
            self.assertTrue(elm.query(0x01, 0x0C).messages)
        finally:
            elm.close()


class DeleteSessionsTests(unittest.TestCase):
    def test_cascade_and_open_session_guard(self) -> None:
        db = Database(Path(tempfile.mkdtemp()) / "t.db")
        now = datetime.now(UTC)
        a = db.create_session(None, "parked", "6", 12.5)
        db.insert_samples(a, [PIDReading(key="010C", pid=0x0C, name="RPM", value=800, unit="rpm", timestamp=now)])
        db.add_marker(a, "prueba")
        db.close_session(a, "user", 1)
        b = db.create_session(None, "driving", "6", 12.5)      # still open (recording)
        with self.assertRaises(ValueError):
            db.delete_sessions([a, b])
        self.assertIsNotNone(db.get_session(a))                # nothing was half deleted
        self.assertEqual(db.delete_sessions([a]), 1)
        self.assertIsNone(db.get_session(a))
        self.assertEqual(db.get_session_samples(a), [])
        self.assertEqual(db.get_markers(a), [])
        self.assertIsNotNone(db.get_session(b))
        self.assertEqual(db.delete_sessions([]), 0)


if __name__ == "__main__":
    unittest.main()


class HyundaiDialectTests(unittest.TestCase):
    def test_kwp_standard_session_reads_body_module_only_for_hyundai(self) -> None:
        cfg = load_config(Path(tempfile.mkdtemp()) / "t.db")
        for make, expect_read in (("HYUNDAI", True), (None, False)):
            transport = MockTransport(profile="sedan-i4-map")
            transport.open()
            elm = ELM327(transport, cfg.serial)
            elm.initialize()
            try:
                result = ModuleDTCScanner(elm).scan(make=make)
            finally:
                elm.close()
            bcm = next(m for m in result.modules if m.tx == "7A0")
            self.assertEqual(bcm.read_ok, expect_read, make)
            if expect_read:
                self.assertEqual([(d.code, d.state) for d in bcm.dtcs], [("B1690", "active")])
                self.assertIn("10 81 → 50 81", " ".join(bcm.trace))
                self.assertTrue(bcm.trace[-1].startswith("10 01"))

    def test_brand_meanings(self) -> None:
        from vektor_obd.obd.brand_dtcs import lookup_brand_dtc
        b1620 = lookup_brand_dtc("Hyundai", "B1620")
        self.assertIsNotNone(b1620)
        assert b1620 is not None
        self.assertIn("módulo de control del airbag", b1620.text)
        self.assertIn("orientativo", (lookup_brand_dtc("KIA", "C1315") or b1620).text)
        self.assertIsNone(lookup_brand_dtc("TOYOTA", "B1620"))
        self.assertIsNone(lookup_brand_dtc(None, "B1620"))


class HyundaiAirbagQuirkTests(unittest.TestCase):
    """Airbag like the real 2016 Elantra's: 19 02 FF → empty "59 02 89" and 19 0A → NRC 0x12."""

    def _srs(self, **overrides: object) -> ModuleScanEntry:
        from dataclasses import replace
        from unittest.mock import patch

        from vektor_obd.obd import mock_bus

        modules = list(mock_bus.MODULES["sedan-i4-map"])
        i = next(n for n, m in enumerate(modules) if m.tx == "7D2")
        modules[i] = replace(modules[i], availability_mask=0x89, mask_needs_all_bits=True, has_19_0a=False,
                             **overrides)
        cfg = load_config(Path(tempfile.mkdtemp()) / "t.db")
        with patch.dict(mock_bus.MODULES, {"sedan-i4-map": modules}):
            transport = MockTransport(profile="sedan-i4-map")
            transport.open()
            elm = ELM327(transport, cfg.serial)
            elm.initialize()
            try:
                entry = ModuleDTCScanner(elm).read_module("7D2", "7DA", "Airbag (SRS)", make="HYUNDAI")
            finally:
                elm.close()
        assert entry is not None
        return entry

    def test_single_bit_masks_find_what_ff_hides(self) -> None:
        srs = self._srs()
        self.assertEqual(srs.protocol, "UDS")
        self.assertEqual([(d.label, d.state, d.lamp) for d in srs.dtcs],
                         [("B1620", "active", True), ("B1404-13", "stored", False)])
        self.assertIn("19 02 FF → 59 02 89", srs.trace)
        self.assertIn("19 0A → NRC 0x12 el módulo no acepta esa variante del servicio", srs.trace)
        self.assertTrue(any(t.startswith("19 01 89 → 59 01 89 01 00 01") for t in srs.trace))
        self.assertTrue(any(t.startswith("19 02 08 → 59 02 89") for t in srs.trace))
        self.assertTrue(srs.trace[-1].startswith("10 01 → 50 01"))
        self.assertNotIn("14 ", " ".join(srs.trace))

    def test_pending_reply_shows_the_real_answer_in_the_trace(self) -> None:
        srs = self._srs(pending_19_masks=(0x08,))
        self.assertIn(("B1404-13", "stored"), [(d.label, d.state) for d in srs.dtcs])
        line = next(t for t in srs.trace if t.startswith("19 02 08"))
        self.assertTrue(line.startswith("19 02 08 → 59 02 89"), line)

    def test_kwp_in_extended_session_when_uds_is_empty(self) -> None:
        srs = self._srs(uds_dtcs=[], kwp_dtcs=[("B1650", 0x60)])
        self.assertEqual(srs.protocol, "KWP")
        self.assertEqual([(d.code, d.state) for d in srs.dtcs], [("B1650", "active")])
        self.assertTrue(srs.trace[-1].startswith("10 01 → 50 01"))

    def test_truly_empty_stays_uds_with_zero_codes(self) -> None:
        srs = self._srs(uds_dtcs=[])
        self.assertEqual((srs.protocol, srs.dtcs), ("UDS", []))
        self.assertIn("18 02 FF 00 → NRC 0x11 el módulo no tiene ese servicio", srs.trace)


class SingleMaskTests(unittest.TestCase):
    def test_masks_follow_availability(self) -> None:
        self.assertEqual(_single_masks(0x89), [0x89, 0x09, 0x08, 0x01, 0x80])
        self.assertEqual(_single_masks(0xFF), [0x09, 0x08, 0x01, 0x80, 0x04, 0x20])
        self.assertEqual(_single_masks(0x00), [])
