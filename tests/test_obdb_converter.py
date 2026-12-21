"""Importación de perfiles OBDb: filtrado por año, headers, fórmulas, casos inválidos, descarga y NRC 0x31.

El fixture tiene la ESTRUCTURA de un signalset v3 de OBDb con valores inventados: el repositorio no
redistribuye datos de OBDb.
"""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
from vektor_obd.config import load_config
from vektor_obd.models.extended import check_formula
from vektor_obd.models.vehicle import VehicleProfile
from vektor_obd.obd.mock_transport import MockTransport
from vektor_obd.obd.protocol import ELM327
from vektor_obd.obd.uds_client import ExtendedPoller, Formula, UDSClient
from vektor_obd.services.obdb_converter import (
    OBDbError,
    applies_to_year,
    build_extraction,
    convert_signalset,
    response_header,
)
from vektor_obd.services.obdb_service import OBDbService, git_blob_sha, suggest_repo, validate_repo
from vektor_obd.services.profile_loader import ProfileLibrary

FIXTURE = Path(__file__).parent / "fixtures" / "obdb_signalset_sample.json"


def _doc() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return data


def _value(fmt: dict[str, Any], payload: bytes) -> float:
    """Evalúa la fórmula traducida sobre los datos que siguen al eco del DID, como hace UDSClient."""
    ex = build_extraction(fmt)
    return Formula(ex.formula).evaluate(payload[ex.start_byte: ex.start_byte + ex.length])


class YearFilterTests(unittest.TestCase):
    def test_union_of_to_from_and_years(self) -> None:
        self.assertTrue(applies_to_year(None, 2016))
        self.assertTrue(applies_to_year({}, 2016))
        self.assertTrue(applies_to_year({"to": 2016}, 2016))
        self.assertFalse(applies_to_year({"to": 2015}, 2016))
        self.assertTrue(applies_to_year({"from": 2016}, 2016))
        self.assertFalse(applies_to_year({"from": 2021}, 2016))
        self.assertTrue(applies_to_year({"to": 2010, "years": [2016], "from": 2030}, 2016))
        self.assertFalse(applies_to_year({"to": 2010, "years": [2017], "from": 2030}, 2016))

    def test_conversion_keeps_only_commands_for_the_year(self) -> None:
        result = convert_signalset(_doc(), repo="Hyundai-Elantra", year=2016, make="HYUNDAI", model="ELANTRA")
        names = {d.name for d in result.profile.dids}
        self.assertIn("Listed year signal", names)          # años en lista
        self.assertNotIn("Old RPM", names)                  # to 2015
        self.assertNotIn("New gear", names)                 # from 2021
        self.assertEqual(result.excluded_by_year, 2)
        old = convert_signalset(_doc(), repo="Hyundai-Elantra", year=2014)
        self.assertIn("Old RPM", {d.name for d in old.profile.dids})
        self.assertNotIn("Listed year signal", {d.name for d in old.profile.dids})


class HeaderTests(unittest.TestCase):
    def test_modules_and_response_headers(self) -> None:
        result = convert_signalset(_doc(), repo="Hyundai-Elantra", year=2016)
        modules = {(m.tx_header, m.rx_header): m.id for m in result.profile.modules}
        self.assertEqual(modules[("7E1", "7E9")], "TCM_7E1")          # tipo de `ecu`
        self.assertEqual(modules[("7C6", "7CE")], "IPC_7C6")
        self.assertEqual(modules[("7E0", "7E8")], "ECM_7E0")
        self.assertEqual(modules[("18DA28F1", "18DAF128")], "BMS_18DA28F1")  # sin rax: convención 29 bits
        self.assertNotIn(("7A0", "7A8"), modules)                     # su único comando usa fcm1
        self.assertEqual(response_header("7E1", None), "7E9")
        self.assertEqual(response_header("7A0", "7A8"), "7A8")
        with self.assertRaises(ValueError):
            response_header("12345678", None)

    def test_profile_metadata(self) -> None:
        profile = convert_signalset(_doc(), repo="Hyundai-Elantra", year=2016, make="HYUNDAI",
                                    model="ELANTRA").profile
        self.assertEqual(profile.name, "obdb-hyundai-elantra-2016")
        self.assertEqual((profile.vehicle_match.makes, profile.vehicle_match.models), (["HYUNDAI"], ["ELANTRA"]))
        self.assertEqual((profile.vehicle_match.year_min, profile.vehicle_match.year_max), (2016, 2016))
        assert profile.source is not None and profile.author is not None
        self.assertIn("CC BY-SA 4.0", profile.source)
        self.assertIn("obdb@clutch.engineering", profile.source)
        for did in profile.dids:
            self.assertEqual((did.source, did.verified, did.rate), ("obdb", False, "slow"))
            self.assertIn("sin verificar", did.description or "")


class FormulaTests(unittest.TestCase):
    def test_byte_aligned_scale_and_offset(self) -> None:
        self.assertEqual(_value({"bix": 0, "len": 8, "add": -40}, bytes([130])), 90.0)
        self.assertEqual(_value({"bix": 48, "len": 24}, bytes(6) + (123456).to_bytes(3, "big")), 123456.0)
        self.assertAlmostEqual(_value({"bix": 8, "len": 8, "mul": 100, "div": 255}, bytes([0, 255])), 100.0)

    def test_bit_fields_msb_first(self) -> None:
        # bix 0 len 4 = nibble alto; bix 4 len 4 = nibble bajo; bix 1 len 7 = 7 bits bajos (como 0101 en OBDb).
        self.assertEqual(_value({"bix": 0, "len": 4}, bytes([0xA5])), 0xA)
        self.assertEqual(_value({"bix": 4, "len": 4}, bytes([0xA5])), 0x5)
        self.assertEqual(_value({"bix": 1, "len": 7}, bytes([0x83])), 3)
        self.assertEqual(_value({"bix": 104, "len": 2}, bytes(13) + bytes([0b11000000])), 3)
        self.assertEqual(_value({"bix": 6, "len": 4}, bytes([0b00000010, 0b11000000])), 0b1011)

    def test_signed_and_little_endian(self) -> None:
        self.assertEqual(_value({"bix": 0, "len": 16, "sign": True, "div": 10}, (-123).to_bytes(2, "big", signed=True)),
                         -12.3)
        self.assertEqual(_value({"bix": 0, "len": 16, "sign": True}, (321).to_bytes(2, "big")), 321)
        self.assertEqual(_value({"bix": 8, "len": 16, "blsb": True, "mul": 0.25}, bytes([0, 0x40, 0x1F])), 2000.0)
        self.assertEqual(_value({"bix": 0, "len": 8, "blsb": True}, bytes([7])), 7)

    def test_formulas_pass_the_safe_ast_checker(self) -> None:
        for did in convert_signalset(_doc(), repo="Hyundai-Elantra", year=2016).profile.dids:
            check_formula(did.formula)
            self.assertNotIn("__", did.formula)

    def test_invalid_formats_are_rejected(self) -> None:
        for bad in ({"bix": 4, "len": 64}, {"bix": 3, "len": 12, "blsb": True}, {"bix": 0, "len": 0},
                    {"bix": 0}, {"bix": 0, "len": 8, "div": 0}, {"bix": 0, "len": 8, "mul": "x"},
                    {"bix": 2100, "len": 8}):
            with self.assertRaises(ValueError, msg=bad):
                build_extraction(bad)


class InvalidInputTests(unittest.TestCase):
    def test_skipped_signals_are_reported_not_guessed(self) -> None:
        result = convert_signalset(_doc(), repo="Hyundai-Elantra", year=2016)
        reasons = {s.signal_id: s.reason for s in result.skipped}
        self.assertIn("fcm1", reasons["TEST_FCM"])
        self.assertIn("Mode 21/22", reasons["TEST_MODE01"])
        self.assertIn("8", reasons["TEST_TOO_LONG"])
        self.assertIn("little-endian", reasons["TEST_ODD_LSB"])
        self.assertIn("fmt", reasons["TEST_NO_FMT"])
        keys = [d.key for d in result.profile.dids]
        self.assertEqual(len(keys), len(set(keys)))

    def test_not_a_signalset(self) -> None:
        for document in ({}, {"commands": "x"}, [], {"commands": []}):
            with self.assertRaises(OBDbError):
                convert_signalset(document, repo="X-Y", year=2016)  # type: ignore[arg-type]
        with self.assertRaises(OBDbError):
            convert_signalset(_doc(), repo="X-Y", year=1800)

    def test_repo_names(self) -> None:
        self.assertEqual(suggest_repo("HYUNDAI", "Elantra"), "Hyundai-Elantra")
        self.assertEqual(suggest_repo("FORD", "F-150"), "Ford-F-150")
        self.assertEqual(suggest_repo("KIA", "Niro EV"), "Kia-Niro-EV")
        self.assertEqual(suggest_repo("BMW", "X5"), "BMW-X5")
        self.assertEqual(suggest_repo("MERCEDES-BENZ", "C-Class"), "Mercedes-Benz-C-Class")
        self.assertEqual(suggest_repo(None, "Elantra"), "")
        self.assertEqual(validate_repo(" Hyundai-Elantra "), "Hyundai-Elantra")
        for bad in ("../etc", "Hyundai/Elantra", "", "a b", "x?y=1"):
            with self.assertRaises(OBDbError, msg=bad):
                validate_repo(bad)


class DownloadTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.urls: list[str] = []

    COMMIT = "a" * 40

    def _client(self, status: int = 200, body: bytes | None = None, api: bool = True,
                blob: str | None = None) -> httpx.Client:
        content = FIXTURE.read_bytes() if body is None else body

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            self.urls.append(url)
            if url.startswith("https://api.github.com/"):
                if not api:
                    return httpx.Response(403, json={"message": "API rate limit exceeded"})
                if "/commits?" in url:
                    return httpx.Response(200, json=[{"sha": self.COMMIT,
                                                      "commit": {"committer": {"date": "2026-10-02T12:00:00Z"}}}])
                return httpx.Response(200, json={"sha": blob or git_blob_sha(content)})
            return httpx.Response(status, content=content)
        return httpx.Client(transport=httpx.MockTransport(handler))

    def _raw(self) -> list[str]:
        return [u for u in self.urls if u.startswith("https://raw.githubusercontent.com/")]

    def test_download_saves_outside_the_package_and_library_matches(self) -> None:
        service = OBDbService(self.tmp / "obdb", client=self._client())
        result = service.download("Hyundai-Elantra", 2016)
        self.assertEqual(self._raw(), [(f"https://raw.githubusercontent.com/OBDb/Hyundai-Elantra/{self.COMMIT}/"
                                        "signalsets/v3/default.json")])
        self.assertTrue(result.verified)
        self.assertEqual(result.sha256, hashlib.sha256(FIXTURE.read_bytes()).hexdigest())
        self.assertEqual(result.path, self.tmp / "obdb" / "obdb-hyundai-elantra-2016.json")
        saved = json.loads(result.path.read_text(encoding="utf-8"))
        self.assertIn("CC BY-SA 4.0", saved["_attribution"])
        library = ProfileLibrary(self.tmp / "user", self.tmp / "bundled", obdb_dir=self.tmp / "obdb")
        loaded = library.reload()
        self.assertEqual([(p.origin, p.error) for p in loaded], [("obdb", None)])
        elantra = VehicleProfile(vin="KMHDH4AE0GU000001", make="HYUNDAI", model="Elantra", year=2016, decoded=True)
        matches = library.best_for(elantra, None, "6")
        self.assertEqual([m.spec.name for m in matches], ["obdb-hyundai-elantra-2016"])
        other_year = VehicleProfile(vin="KMHDH4AE0HU000001", make="HYUNDAI", model="Elantra", year=2017, decoded=True)
        self.assertEqual(library.best_for(other_year, None, "6"), [])
        kia = VehicleProfile(vin="KNADH4AE0GU000001", make="KIA", model="Forte", year=2016, decoded=True)
        self.assertEqual(library.best_for(kia, None, "6"), [])

    def test_ensure_downloads_once_and_skips_incomplete_vehicles(self) -> None:
        service = OBDbService(self.tmp / "obdb", client=self._client())
        first = service.ensure("HYUNDAI", "Elantra", 2016)
        assert first is not None
        self.assertEqual(first.repo, "Hyundai-Elantra")
        self.assertIsNone(service.ensure("HYUNDAI", "Elantra", 2016))       # ya guardado: no vuelve a pedirlo
        self.assertEqual(len(self._raw()), 1)
        self.assertIsNone(service.ensure("HYUNDAI", None, 2016))
        self.assertIsNone(service.ensure("HYUNDAI", "Elantra", None))
        self.assertEqual(len(self._raw()), 1)
        missing = OBDbService(self.tmp / "otro", client=self._client(404, b""))
        with self.assertRaises(OBDbError):
            missing.ensure("HYUNDAI", "Nope", 2016)

    def test_commit_and_checksum_are_saved_and_compared(self) -> None:
        service = OBDbService(self.tmp / "obdb", client=self._client())
        first = service.download("Hyundai-Elantra", 2016)
        saved = json.loads(first.path.read_text(encoding="utf-8"))
        self.assertEqual(saved["_obdb_commit"], self.COMMIT)
        self.assertEqual(saved["_obdb_sha256"], first.sha256)
        self.assertTrue(saved["_obdb_checksum_verified"])
        self.assertIn("commit aaaaaaa · 2026-10-02 · checksum verificado", saved["revision"])
        self.assertFalse(first.unchanged)
        again = service.download("Hyundai-Elantra", 2016)
        self.assertTrue(again.unchanged)
        self.assertEqual(again.previous_commit, self.COMMIT)
        library = ProfileLibrary(self.tmp / "user", self.tmp / "bundled", obdb_dir=self.tmp / "obdb")
        self.assertEqual([p.error for p in library.reload()], [None])

    def test_checksum_mismatch_is_rejected_and_api_outage_falls_back_to_main(self) -> None:
        bad = OBDbService(self.tmp / "malo", client=self._client(blob="b" * 40))
        with self.assertRaisesRegex(OBDbError, "no coincide con el checksum"):
            bad.download("Hyundai-Elantra", 2016)
        self.assertFalse((self.tmp / "malo").exists())
        self.urls.clear()
        limited = OBDbService(self.tmp / "sinapi", client=self._client(api=False))
        result = limited.download("Hyundai-Elantra", 2016)
        self.assertIsNone(result.commit)
        self.assertFalse(result.verified)
        self.assertIn("límite", result.warning or "")
        self.assertEqual(self._raw(), [("https://raw.githubusercontent.com/OBDb/Hyundai-Elantra/main/"
                                        "signalsets/v3/default.json")])

    def test_errors_are_user_messages(self) -> None:
        with self.assertRaisesRegex(OBDbError, "no tiene el repositorio"):
            OBDbService(self.tmp, client=self._client(404, b"")).download("Hyundai-Nope", 2016)
        with self.assertRaisesRegex(OBDbError, "JSON"):
            OBDbService(self.tmp, client=self._client(200, b"<html>")).download("Hyundai-Elantra", 2016)
        with self.assertRaisesRegex(OBDbError, "sin red"):
            OBDbService(self.tmp, offline=True, client=self._client()).download("Hyundai-Elantra", 2016)
        self.assertEqual(OBDbService(self.tmp / "nada").installed(), [])


@contextmanager
def _elm() -> Iterator[ELM327]:
    cfg = load_config(Path(tempfile.mkdtemp()) / "t.db")
    transport = MockTransport(profile="sedan-i4-map", latency_s=0.0)
    transport.open()
    elm = ELM327(transport, cfg.serial)
    elm.initialize()
    try:
        yield elm
    finally:
        elm.close()


class LiveReadTests(unittest.TestCase):
    """Contra el simulador: TCM 7E1 tiene el DID 1101 (ATF + 40); el ECM 7E0 contesta NRC 0x31 al 1230."""

    def test_one_request_per_command_and_nrc31_blacklist(self) -> None:
        profile = convert_signalset(_doc(), repo="Hyundai-Elantra", year=2016).profile
        wanted = [d for d in profile.dids if d.did in ("1101", "1230")]
        with _elm() as elm:
            sent: list[str] = []
            original = elm.request

            def counting(command: str, timeout: float | None = None) -> Any:
                sent.append(command)
                return original(command, timeout=timeout)

            elm.request = counting  # type: ignore[method-assign]
            client = UDSClient(elm, profile.name)
            first = {r.key: r for r in client.read_dids(profile, wanted)}
            self.assertEqual(sorted(sent), ["221101", "221230"])        # 4 señales, 2 peticiones
            atf = first["test_atf_t"]
            self.assertEqual(atf.status, "ok")
            assert atf.value is not None
            self.assertTrue(-40 <= atf.value <= 150)
            self.assertEqual({first["test_turbo"].status, first["test_wastegate"].status}, {"nrc"})
            self.assertIn("31", first["test_turbo"].detail or "")

            sent.clear()
            second = {r.key: r for r in client.read_dids(profile, wanted)}
            self.assertEqual(sent, ["221101"])                         # el DID inexistente ya no se pide
            self.assertEqual(second["test_turbo"].status, "disabled")

            sent.clear()
            manual = {r.key: r for r in client.read_dids(profile, wanted, include_skipped=True)}
            self.assertEqual(sent, ["221101"])                         # «Leer ahora» tampoco lo reintenta
            self.assertEqual(manual["test_turbo"].status, "disabled")

            poller = ExtendedPoller(client, profile, wanted)
            poller.poll()
            self.assertEqual({d.did for d in poller.fast + poller.slow}, {"1101"})


if __name__ == "__main__":
    unittest.main()
