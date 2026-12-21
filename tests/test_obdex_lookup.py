"""Tests of the local OBDex layer with the bundled seed (no network). `python -m unittest discover -s tests`."""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from vektor_obd.models.telemetry import DTCCode
from vektor_obd.services.obdex_importer import derive_severity, import_seed, is_generic_code
from vektor_obd.services.obdex_lookup import OBDexLookup, cluster_summaries
from vektor_obd.storage.database import Database


class OBDexLookupTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "t.db")
        self.lookup = OBDexLookup(self.db)

    def tearDown(self) -> None:
        self.db.close()
        self._tmp.cleanup()

    def test_seed_is_loaded_and_idempotent(self) -> None:
        before = self.db.obdex_stats()
        import_seed(self.db)
        after = self.db.obdex_stats()
        self.assertEqual((before["dtcs"], before["relations"], before["pids"]),
                         (after["dtcs"], after["relations"], after["pids"]))
        self.assertGreaterEqual(int(after["dtcs"]), 50)

    def test_lookup_dtc_is_fast_and_complete(self) -> None:
        started = time.perf_counter()
        info = self.lookup.lookup_dtc("p0171")
        self.assertLess((time.perf_counter() - started) * 1000, 5.0)
        assert info is not None
        self.assertEqual(info.category, "Powertrain")
        self.assertTrue(info.is_generic)
        self.assertEqual(len(info.top_causes()), 3)
        self.assertIn("P0174", info.related_codes)
        self.assertIsNone(self.lookup.lookup_dtc("P1234"))

    def test_clusters_and_root_causes(self) -> None:
        scan = [DTCCode(code="P0171", kind="stored"), DTCCode(code="P0174", kind="stored"),
                DTCCode(code="P0300", kind="pending"), DTCCode(code="P0171", kind="permanent"),
                DTCCode(code="P0442", kind="pending")]
        reports = {r.code: r for r in self.lookup.analyze_dtc_set(scan)}
        self.assertEqual(reports["P0171"].kinds, ["stored", "permanent"])
        self.assertEqual(reports["P0171"].relation_types["P0174"], "co-occurring")
        self.assertEqual(reports["P0300"].root_cause_candidates, ["P0171", "P0174"])
        self.assertIsNone(reports["P0442"].cluster)
        self.assertEqual(self.lookup.find_related_clusters(["P0171", "P0174", "P0300", "P0442"]),
                         [["P0171", "P0174", "P0300"]])
        summary = cluster_summaries(list(reports.values()))
        self.assertEqual(len(summary), 1)
        self.assertIn("Empieza por P0171, P0174", summary[0])

    def test_dtc_context_is_compact(self) -> None:
        context = self.lookup.dtc_context(["P0171", "P0174"])
        self.assertEqual(context["P0171"].related_active, ["P0174"])
        self.assertLessEqual(len(context["P0171"].causes), 3)

    def test_pid_health_and_formula(self) -> None:
        self.assertEqual(self.lookup.evaluate_pid_health("0106", 14.5), "high")
        self.assertEqual(self.lookup.evaluate_pid_health("0105", 90), "normal")
        self.assertEqual(self.lookup.evaluate_pid_health("0105", 40), "low")
        self.assertEqual(self.lookup.evaluate_pid_health("010C", 800), "unknown")
        self.assertEqual(self.lookup.decode_pid("0C", [0x1A, 0xF8]), [(None, 1726.0)])
        alerts = self.lookup.pid_alerts({"0106": 14.2, "010C": 900})
        self.assertEqual([a.pid_hex for a in alerts], ["0106"])

    def test_code_classification(self) -> None:
        self.assertTrue(is_generic_code("P0171"))
        self.assertTrue(is_generic_code("P2187"))
        self.assertFalse(is_generic_code("P1456"))
        self.assertFalse(is_generic_code("P3000"))
        self.assertTrue(is_generic_code("P3400"))
        self.assertTrue(is_generic_code("U3000"))
        self.assertEqual(derive_severity({"limp_mode_possible": True}), "high")
        self.assertEqual(derive_severity({"mil": True}), "medium")
        self.assertEqual(derive_severity({}), "low")


if __name__ == "__main__":
    unittest.main()
