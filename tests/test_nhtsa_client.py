"""NHTSA client (vPIC + recalls) with httpx.MockTransport: no real network. Made-up VINs and responses."""

from __future__ import annotations

import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
from vektor_obd.ai.prompts import SYSTEM_PROMPT
from vektor_obd.integrations.nhtsa_client import (
    RECALLS_SCOPE_NOTE,
    USER_AGENT,
    InvalidVINError,
    NHTSAClient,
    NHTSAUnavailableError,
    mask_vin,
)
from vektor_obd.models.vehicle import utcnow
from vektor_obd.services.nhtsa_service import NHTSAService
from vektor_obd.storage.database import Database

VIN = "1HGCV2F3XLA012345"
VPIC_OK = {"Count": 1, "Results": [{
    "ModelYear": "2020", "Make": "HONDA", "Model": "Accord", "Trim": "Sport", "Series": "", "BodyClass": "Sedan/Saloon",
    "Doors": "4", "DisplacementL": "1.5", "EngineCylinders": "4", "EngineModel": "L15BE", "EngineHP": "192",
    "EngineConfiguration": "In-Line", "FuelTypePrimary": "Gasoline", "FuelInjectionType": "Direct Injection",
    "Turbo": "Yes", "TransmissionStyle": "Continuously Variable Transmission (CVT)", "TransmissionSpeeds": "",
    "DriveType": "FWD/Front-Wheel Drive", "PlantCity": "MARYSVILLE", "PlantCountry": "UNITED STATES (USA)",
    "Manufacturer": "HONDA OF AMERICA MFG., INC.", "ErrorCode": "0", "ErrorText": "0 - VIN decoded clean."}]}
VPIC_BAD = {"Count": 1, "Results": [{"ModelYear": "", "Make": "", "Model": "", "ErrorCode": "7,11",
                                     "ErrorText": "7 - Manufacturer is not registered…"}]}
RECALLS = {"Count": 2, "Message": "Results returned successfully", "results": [
    {"NHTSACampaignNumber": "20V001000", "Manufacturer": "Honda", "Component": "FUEL SYSTEM:PUMP",
     "Summary": "The fuel pump may fail.", "Consequence": "Engine stall.", "Remedy": "Replace the pump.",
     "ReportReceivedDate": "15/01/2020", "parkIt": False, "parkOutSide": False, "overTheAirUpdate": False},
    {"NHTSACampaignNumber": "22V500000", "Manufacturer": "Honda", "Component": "ELECTRICAL",
     "Summary": "A short circuit may cause a fire.", "ReportReceivedDate": "03/07/2022", "parkIt": False,
     "parkOutSide": True},
]}


class ClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "t.db")
        self.requests: list[httpx.Request] = []
        self.responses: list[httpx.Response | Exception] = []
        self.sleeps: list[float] = []

        def handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            reply = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
            if isinstance(reply, Exception):
                raise reply
            return reply

        self.http = httpx.Client(transport=httpx.MockTransport(handler))

    def tearDown(self) -> None:
        self.http.close()
        self.db.close()
        self._tmp.cleanup()

    def client(self, **kwargs: Any) -> NHTSAClient:
        return NHTSAClient(self.db, client=self.http, sleep=self.sleeps.append, **kwargs)

    # ------------------------------------------------------------------ vPIC
    def test_valid_vin_returns_engine_and_drivetrain(self) -> None:
        self.responses = [httpx.Response(200, json=VPIC_OK)]
        result = self.client().decode_vin(VIN, 2020)
        d = result.decoded
        self.assertEqual((d["year"], d["make"], d["model"], d["trim"]), (2020, "HONDA", "Accord", "Sport"))
        self.assertEqual((d["displacement_l"], d["cylinders"], d["engine_hp"]), (1.5, 4, 192.0))
        self.assertEqual(d["transmission_style"], "Continuously Variable Transmission (CVT)")
        self.assertEqual(d["drive_type"], "FWD/Front-Wheel Drive")
        self.assertIsNone(d["series"])                         # empty → None
        self.assertIsNone(d["transmission_speeds"])
        self.assertFalse(result.from_cache)
        self.assertEqual(result.raw["EngineModel"], "L15BE")   # the raw data stays for debugging
        request = self.requests[0]
        self.assertIn("/DecodeVinValuesExtended/" + VIN, request.url.path)
        self.assertEqual(request.url.params["modelyear"], "2020")
        self.assertEqual(request.headers["User-Agent"], USER_AGENT)
        self.assertNotIn("@", USER_AGENT)

    def test_invalid_vins_fail_without_or_after_network(self) -> None:
        self.responses = [httpx.Response(200, json=VPIC_BAD)]
        for bad in ("", "   ", "ABC", "1HGCV2F3XLA01234O"):
            with self.assertRaises(InvalidVINError):
                self.client().decode_vin(bad)
        self.assertEqual(self.requests, [])                    # never reached the network
        with self.assertRaisesRegex(InvalidVINError, "no está registrado"):
            self.client().decode_vin(VIN)
        self.assertIsNone(self.db.nhtsa_vin_cache_get(VIN))    # invalid data is not stored

    def test_error_code_with_data_is_a_warning(self) -> None:
        row = dict(VPIC_OK["Results"][0], ErrorCode="1", ErrorText="1 - Check Digit (9th position) does not calculate")
        self.responses = [httpx.Response(200, json={"Results": [row]})]
        result = self.client().decode_vin(VIN)
        self.assertEqual(result.decoded["make"], "HONDA")
        self.assertTrue(any("dígito verificador" in w for w in result.warnings))

    def test_vin_cache_hit_expiry_and_network_fallback(self) -> None:
        self.responses = [httpx.Response(200, json=VPIC_OK)]
        self.client().decode_vin(VIN)
        hit = self.client().decode_vin(VIN)
        self.assertTrue(hit.from_cache and not hit.stale)
        self.assertEqual(len(self.requests), 1)
        payload, fetched, _ = self.db.nhtsa_vin_cache_get(VIN) or (None, None, None)
        assert fetched is not None
        self.db.nhtsa_vin_cache_put(VIN, payload, fetched, utcnow() - timedelta(days=1))   # expired
        self.responses = [httpx.ConnectError("sin red")]
        stale = self.client(max_retries=1).decode_vin(VIN)
        self.assertTrue(stale.from_cache and stale.stale)
        self.assertIn("error de red", stale.error or "")
        self.assertEqual(stale.decoded["model"], "Accord")
        self.assertEqual(len(self.sleeps), 1)
        offline = NHTSAClient(self.db, client=self.http, offline=True).decode_vin(VIN)
        self.assertTrue(offline.stale)
        self.assertEqual(len(self.requests), 3)                # offline requested nothing
        self.assertEqual(self.client().invalidate(vin=VIN), 1)
        self.assertIsNone(self.db.nhtsa_vin_cache_get(VIN))

    def test_no_cache_and_no_network_raises_but_legacy_cache_helps(self) -> None:
        self.responses = [httpx.Response(503)]
        with self.assertRaisesRegex(NHTSAUnavailableError, "Sin datos"):
            self.client(max_retries=2).decode_vin(VIN)
        self.assertEqual(self.sleeps, [0.5, 1.0])              # exponential backoff
        self.db.put_vin_cache(VIN, {"make": "HONDA"}, VPIC_OK, "0")   # the one stored by the car identification
        legacy = self.client(max_retries=0).decode_vin(VIN)
        self.assertTrue(legacy.stale)
        self.assertEqual(legacy.decoded["drive_type"], "FWD/Front-Wheel Drive")

    def test_retry_after_is_honored_and_capped(self) -> None:
        self.responses = [httpx.Response(429, headers={"Retry-After": "3"}),
                          httpx.Response(429, headers={"Retry-After": "120"}),
                          httpx.Response(200, json=VPIC_OK)]
        self.client(max_retries=3).decode_vin(VIN)
        self.assertEqual(self.sleeps, [3.0, 10.0])
        self.responses = [httpx.Response(404)]
        fallback = self.client(max_retries=3).decode_vin(VIN, force=True)   # there is a copy: used, marked as expired
        self.assertTrue(fallback.stale)
        self.assertIn("HTTP 404", fallback.error or "")
        self.assertEqual(len(self.sleeps), 2)                  # a 404 is not retried

    # ------------------------------------------------------------------ recalls
    def test_recalls_empty_list(self) -> None:
        self.responses = [httpx.Response(200, json={"Count": 0, "Message": "Results returned successfully",
                                                    "results": []})]
        result = self.client().recalls("honda", " accord ", 2020)
        self.assertEqual(result.items, [])
        self.assertEqual((result.make, result.model), ("HONDA", "ACCORD"))
        self.assertEqual(result.scope_note, RECALLS_SCOPE_NOTE)
        params = self.requests[0].url.params
        self.assertEqual((params["make"], params["model"], params["modelYear"]), ("HONDA", "ACCORD", "2020"))

    def test_multiple_recalls_are_normalized_newest_first(self) -> None:
        self.responses = [httpx.Response(200, json=RECALLS)]
        items = self.client().get_recalls("Honda", "Accord", 2020)
        self.assertEqual([r["campaign"] for r in items], ["22V500000", "20V001000"])
        self.assertEqual(items[0]["report_date"], "2022-07-03")
        self.assertTrue(items[0]["park_outside"])
        self.assertEqual(items[1]["consequence"], "Engine stall.")
        self.assertIn("año/marca/modelo", RECALLS_SCOPE_NOTE)

    def test_recalls_cache_and_fallback(self) -> None:
        self.responses = [httpx.Response(200, json=RECALLS)]
        self.client().recalls("Honda", "Accord", 2020)
        hit = self.client().recalls("HONDA", "ACCORD", 2020)
        self.assertTrue(hit.from_cache and not hit.stale)
        self.assertEqual(len(self.requests), 1)
        self.responses = [httpx.Response(500)]
        stale = self.client(max_retries=0).recalls("Honda", "Accord", 2020, force=True)
        self.assertTrue(stale.stale)
        self.assertEqual(len(stale.items), 2)
        self.assertIn("HTTP 500", stale.error or "")
        with self.assertRaises(NHTSAUnavailableError):
            NHTSAClient(self.db, client=self.http, offline=True).recalls("Honda", "Civic", 2020)

    def test_copilot_gets_powertrain_and_scope_note(self) -> None:
        self.responses = [httpx.Response(200, json=VPIC_OK)]
        self.client().decode_vin(VIN)
        self.responses = [httpx.Response(200, json=RECALLS)]
        service = NHTSAService(self.db, client=self.http, max_retries=0)
        spec = service.vin_spec(VIN.lower())
        assert spec is not None
        self.assertEqual(spec["drive_type"], "FWD/Front-Wheel Drive")
        self.assertIsNone(service.vin_spec(None))
        context = service.summarize("Honda", "Accord", 2020, [], limit=5)
        self.assertEqual(context.recalls_total, 2)
        self.assertEqual(context.recalls_scope, RECALLS_SCOPE_NOTE)
        self.assertIn("recalls_scope", SYSTEM_PROMPT)

    def test_vin_is_masked_in_logs(self) -> None:
        self.assertEqual(mask_vin(VIN), "1HGCV2F3XLA******")
        self.responses = [httpx.Response(200, json=VPIC_OK)]
        with self.assertLogs("vektor_obd.integrations.nhtsa_client", "INFO") as logs:
            self.client().decode_vin(VIN)
        self.assertNotIn(VIN, "\n".join(logs.output))


if __name__ == "__main__":
    unittest.main()
