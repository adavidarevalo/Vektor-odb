"""Lecturas pedidas por la IA: lista blanca, bloque en Markdown y ejecución contra el simulador."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from vektor_obd.ai.obd_requests import parse_block, results_message, validate, validate_all
from vektor_obd.config import load_config
from vektor_obd.models.diagnostics import DiagnosticCard, OBDCommandRequest
from vektor_obd.obd.mock_transport import MockTransport
from vektor_obd.obd.protocol import ELM327
from vektor_obd.services.ai_obd_executor import AIOBDExecutor


def req(command: str, module: str | None = None) -> OBDCommandRequest:
    return OBDCommandRequest(command=command, reason="prueba", module=module)


class ValidationTests(unittest.TestCase):
    def test_reads_are_allowed(self) -> None:
        for command in ("0106", "01 0c", "ATRV", "03", "07", "0A", "0601", "0904", "020C"):
            self.assertTrue(validate(req(command)).allowed, command)
        self.assertEqual(validate(req("020C")).command, "020C00")
        uds = validate(req("221101", "7E1"))
        self.assertEqual((uds.allowed, uds.response_header), (True, "7E9"))
        self.assertEqual(validate(req("22F40D", "18DA18F1")).response_header, "18DAF118")

    def test_writes_clears_and_actuators_are_always_blocked(self) -> None:
        for command, module in (("04", None), ("14FFFFFF", "7E0"), ("2F123403", "7E0"), ("3101FF00", "7E0"),
                                ("2E1101AA", "7E0"), ("1003", "7E0"), ("1101", "7E0"), ("2701", "7E0"),
                                ("0801", None), ("ATZ", None), ("ATSP0", None), ("0902", None),
                                ("22F190", "7E0"), ("221101", None), ("0106", "7E0"), ("XYZ", None)):
            self.assertFalse(validate(req(command, module)).allowed, command)

    def test_limit_counts_only_allowed(self) -> None:
        validated = validate_all([req("04")] + [req(f"01{p:02X}") for p in range(4, 14)])
        self.assertIn("borra", validated[0].blocked_reason or "")
        self.assertEqual(sum(v.allowed for v in validated), 8)

    def test_parse_block_and_card_field(self) -> None:
        text, requests = parse_block('Necesito un dato.\n\n```vektor-obd\n{"requests": [{"command": "0106", '
                                     '"reason": "trim"}]}\n```')
        self.assertEqual((text, [r.command for r in requests]), ("Necesito un dato.", ["0106"]))
        self.assertEqual(parse_block("```vektor-obd\n{roto\n```")[1], [])
        old_card = DiagnosticCard.model_validate({"summary": "s", "severity": "low", "safe_to_drive": "yes",
                                                  "probable_causes": [], "measured_evidence": [],
                                                  "missing_data": [], "physical_tests": []})
        self.assertEqual(old_card.obd_requests, [])        # tarjetas guardadas antes de la función

    def test_results_message_reports_declined_and_blocked(self) -> None:
        validated = validate_all([req("0106"), req("04")])
        message = results_message([], [validated[0]], [validated[1]])
        self.assertIn("NO autorizó: 0106", message)
        self.assertIn("Bloqueados por Vektor", message)


class ExecutorTests(unittest.TestCase):
    def test_runs_authorized_reads_on_the_simulator(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = load_config(db_path=str(Path(tmp) / "t.db"))
            transport = MockTransport(profile="suv-v6-maf")
            transport.open()
            elm = ELM327(transport, cfg.serial)
            elm.initialize()
            try:
                results = AIOBDExecutor(elm).run(validate_all([req("010C"), req("ATRV"), req("03"), req("04")]))
            finally:
                elm.close()
        self.assertEqual([r.command for r in results], ["010C", "ATRV", "03"])   # el 04 nunca se envía
        self.assertTrue(all(r.ok for r in results))
        self.assertIn("rpm", results[0].lines[0])
        self.assertIn("P0171", results[2].lines[0])


if __name__ == "__main__":
    unittest.main()
