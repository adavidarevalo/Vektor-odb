"""Tests del servicio NHTSA sin red (httpx.MockTransport) y de la importación de TSBs con un archivo sintético."""

from __future__ import annotations

import tempfile
import unittest
import zipfile
from pathlib import Path
from typing import Any

import httpx
from vektor_obd.services.nhtsa_service import ALL_MAKES, NHTSAService
from vektor_obd.services.obdex_lookup import OBDexLookup
from vektor_obd.storage.database import Database

RECALLS = {"Count": 2, "results": [
    {"NHTSACampaignNumber": "21V215000", "Component": "FUEL SYSTEM, GASOLINE:DELIVERY:FUEL PUMP",
     "Summary": "Acme Motors is recalling certain 2019 Roadster vehicles. The low-pressure fuel pump may fail.",
     "ReportReceivedDate": "25/03/2021", "parkIt": False},
    {"NHTSACampaignNumber": "18V848000", "Component": "STRUCTURE:BODY",
     "Summary": "Acme Motors is recalling certain 2019 Roadster vehicles. A trim clip may detach.",
     "ReportReceivedDate": "28/11/2018", "parkIt": False},
]}
COMPLAINTS = {"count": 4, "results": [
    {"odiNumber": 1, "components": "ENGINE", "summary": "Check engine light flashing, codes P0300 and P0304, rough "
     "idle and misfire at highway speed.", "dateComplaintFiled": "05/02/2024"},
    {"odiNumber": 2, "components": "ENGINE", "summary": "Check engine light flashing, codes P0300 and P0304, rough "
     "idle and misfire at highway speed.", "dateComplaintFiled": "05/03/2024"},
    {"odiNumber": 3, "components": "ELECTRICAL SYSTEM", "summary": "Radio is bad.", "dateComplaintFiled": "01/01/2024"},
    {"odiNumber": 4, "components": "AIR BAGS", "summary": "The passenger airbag warning stays on after the seat was "
     "replaced at the dealer, no engine symptoms at all.", "dateComplaintFiled": "01/02/2024"},
]}


def _tsv_row(nid: int, doc: str, model: str, year: int, component: str, summary: str) -> str:
    return "\t".join([str(nid), "", "20190601", doc, "20190529", "", "Service Bulletin/Repair Instructions", "ACME",
                      model, str(year), component, "", "", summary]) + "\n"


class NHTSAServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.db = Database(self.dir / "t.db")
        self.calls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            self.calls.append(request.url.path)
            if self.outage:
                return httpx.Response(503)
            body: dict[str, Any] = RECALLS if "recalls" in request.url.path else COMPLAINTS
            return httpx.Response(200, json=body)

        self.outage = False
        self.client = httpx.Client(transport=httpx.MockTransport(handler))
        self.service = NHTSAService(self.db, client=self.client, max_retries=0)

    def tearDown(self) -> None:
        self.client.close()
        self.db.close()
        self._tmp.cleanup()

    def test_fetch_caches_and_survives_outage(self) -> None:
        items, result = self.service.fetch("recalls", "acme", "roadster", 2019)
        self.assertEqual((len(items), result.from_cache), (2, False))
        self.assertEqual(items[0]["report_date"], "2021-03-25")
        _, again = self.service.fetch("recalls", "ACME", "Roadster", 2019)
        self.assertTrue(again.from_cache)
        self.assertEqual(len(self.calls), 1)
        self.outage = True
        stale, result = self.service.fetch("recalls", "acme", "roadster", 2019, force=True)
        self.assertEqual(len(stale), 2)
        self.assertTrue(result.stale)
        empty, result = self.service.fetch("complaints", "acme", "roadster", 2019)
        self.assertEqual(empty, [])
        self.assertIsNotNone(result.error)

    def test_offline_never_hits_network(self) -> None:
        offline = NHTSAService(self.db, client=self.client, offline=True)
        items, result = offline.fetch("recalls", "acme", "roadster", 2019)
        self.assertEqual((items, self.calls), ([], []))
        self.assertIn("sin conexión", result.error or "")

    def test_summary_is_bounded_filtered_and_cites_refs(self) -> None:
        # P0171 (mezcla pobre) hace relevante el recall de la bomba de combustible; el de carrocería no.
        ctx = self.service.summarize("acme", "roadster", 2019, ["P0171", "P0300"],
                                     {"P0171": "System Too Lean Bank 1", "P0300": "Random Misfire"}, limit=5)
        self.assertEqual((ctx.recalls_total, ctx.complaints_total), (2, 4))
        self.assertEqual([r.ref for r in ctx.recalls], ["Recall 21V215000"])          # el de carrocería no aplica
        self.assertEqual(ctx.recalls[0].summary, "The low-pressure fuel pump may fail.")  # sin texto de relleno
        refs = [c.ref for c in ctx.complaints_relevant]
        self.assertEqual(len(refs), 1)                    # la duplicada, la corta y la de airbag quedan fuera
        self.assertIn("menciona P0300", ctx.complaints_relevant[0].why or "")
        self.assertIn("hipótesis", ctx.note)
        self.assertIn("tsbs: no importados (vektor nhtsa import-tsbs)", ctx.unavailable)

    def test_tsb_import_merges_components_and_filters_make(self) -> None:
        txt = self.dir / "TSBS_RECEIVED_2015-2019.txt"
        txt.write_text(
            _tsv_row(10, "A18-025", "ROADSTER", 2019, "FUEL SYSTEM", "The MIL comes on with DTC P0300 (random "
                     "misfire detected); replace the fuel injectors.")
            + _tsv_row(10, "A18-025", "ROADSTER", 2019, "ENGINE", "same")
            + _tsv_row(11, "A19-001", "ROADSTER", 2019, "STRUCTURE", "Rattle from the roof trim.")
            + _tsv_row(12, "X-1", "OTHER", 2019, "ENGINE", "Misfire on another model.")
            + "no es una fila válida\n", encoding="latin-1")
        archive = self.dir / "TSBS_RECEIVED_2015-2019.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.write(txt, txt.name)
        rows = self.service.import_tsbs(archive, makes=["acme"], models=["roadster"])
        self.assertEqual(rows, 2)
        self.assertEqual(self.service.import_tsbs(archive, makes=["acme"], models=["roadster"]), 2)  # idempotente
        tsbs = self.service.tsbs("acme", "roadster", 2019)
        self.assertEqual(len(tsbs), 2)
        merged = next(t for t in tsbs if t.document_id == "A18-025")
        self.assertEqual(merged.components, "FUEL SYSTEM | ENGINE")
        ctx = self.service.summarize("acme", "roadster", 2019, ["P0300"], limit=5)
        self.assertEqual([t.ref for t in ctx.tsbs_relevant], ["TSB A18-025"])

    def test_periods_for_model_year(self) -> None:
        self.assertEqual(NHTSAService.periods_for(2016, now=2026), ["2015-2019", "2020-2024", "2025-2029"])
        self.assertEqual(NHTSAService.periods_for(2021, now=2023), ["2020-2024"])
        self.assertEqual(NHTSAService.all_periods(now=2026)[:2], ["1995-1999", "2000-2004"])
        self.assertEqual(NHTSAService.all_periods(now=2026)[-1], "2025-2029")


class ManufacturerSpecificContextTests(unittest.TestCase):
    def test_oem_codes_are_flagged_even_without_a_card(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(Path(tmp) / "t.db")
            context = OBDexLookup(db).dtc_context(["P0171", "P1456", "B1234"])
            self.assertIsNone(context["P0171"].oem)
            self.assertTrue(context["P1456"].oem)
            self.assertTrue(context["B1234"].oem)
            self.assertEqual(context["B1234"].causes, [])
            db.close()


if __name__ == "__main__":
    unittest.main()


class VehiclePreloadTests(unittest.TestCase):
    def test_preload_runs_once_per_vehicle_and_make(self) -> None:
        from vektor_obd.config import load_config
        from vektor_obd.models.vehicle import VehicleProfile
        from vektor_obd.services.vehicle_preload import VehiclePreloader

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data" / "nhtsa").mkdir(parents=True)
            txt = root / "TSBS_RECEIVED_2015-2019.txt"
            txt.write_text(_tsv_row(10, "A18-025", "ROADSTER", 2019, "ENGINE", "Misfire with DTC P0300."),
                           encoding="utf-8")
            with zipfile.ZipFile(root / "data" / "nhtsa" / "TSBS_RECEIVED_2015-2019.zip", "w") as zf:
                zf.write(txt, txt.name)
            db = Database(root / "t.db")
            calls: list[str] = []

            def handler(request: httpx.Request) -> httpx.Response:
                calls.append(request.url.path)
                return httpx.Response(200, json=RECALLS if "recalls" in request.url.path else COMPLAINTS)

            client = httpx.Client(transport=httpx.MockTransport(handler))
            cfg = load_config(db_path=str(root / "t.db"))
            nhtsa = NHTSAService(db, client=client)
            preloader = VehiclePreloader(db, cfg, offline=False, data_dir=root / "data", nhtsa=nhtsa)
            profile = VehicleProfile(vin="1ACME000000000001", year=2019, make="Acme", model="Roadster")
            self.assertEqual(preloader.pending(profile), ["recalls", "complaints", "tsbs"])
            offline = VehiclePreloader(db, cfg, offline=True, data_dir=root / "data", nhtsa=nhtsa)
            self.assertEqual(offline.pending(profile), ["tsbs"])      # sin red: sólo lo local
            nhtsa.download_tsbs = lambda period, target: (_ for _ in ()).throw(  # type: ignore[method-assign]
                AssertionError("no debe descargar"))
            report = offline.preload(profile)
            self.assertEqual([s.name for s in report.steps], ["tsbs"])
            self.assertEqual(len(nhtsa.tsbs("acme", "roadster", 2019)), 1)
            report = preloader.preload(profile)
            self.assertEqual([(s.name, s.status) for s in report.steps], [("recalls", "ok"), ("complaints", "ok")])
            self.assertEqual(preloader.pending(profile), [])           # segunda conexión: nada que hacer
            self.assertEqual(len(calls), 2)
            other = VehicleProfile(vin="2OTHR000000000002", year=2019, make="Other", model="Coupe")
            self.assertIn("tsbs", offline.pending(other))
            db.nhtsa_tsb_make_done(ALL_MAKES, 1, "todas")                # importadas todas las marcas
            self.assertNotIn("tsbs", offline.pending(other))
            client.close()
            db.close()
