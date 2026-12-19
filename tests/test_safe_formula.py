"""Tests del evaluador seguro de fórmulas OBDex.

Ejecutar con la biblioteca estándar (no requiere pytest):

    .venv/bin/python -m unittest discover -s tests -v

También funcionan con `pytest tests/` si está instalado.
"""

from __future__ import annotations

import unittest

from vektor_obd.obd.safe_formula import (
    FormulaError,
    UnsafeFormulaError,
    compile_check,
    evaluate_formula_parts,
    evaluate_obdex_formula,
    formula_parts,
    parse_hex_bytes,
)


class RealOBDFormulas(unittest.TestCase):
    def test_rpm(self) -> None:
        # 41 0C 1A F8 → (0x1A*256 + 0xF8) / 4 = 1726 rpm
        self.assertEqual(evaluate_obdex_formula("((A * 256) + B) / 4", [0x1A, 0xF8]), 1726.0)
        self.assertEqual(evaluate_obdex_formula("(256*A + B) / 4", [0x1A, 0xF8]), 1726.0)

    def test_coolant_temperature(self) -> None:
        self.assertEqual(evaluate_obdex_formula("A - 40", [0x7B]), 83.0)
        self.assertEqual(evaluate_obdex_formula("A - 40", [0x00]), -40.0)

    def test_fuel_trim(self) -> None:
        self.assertEqual(evaluate_obdex_formula("(A - 128) * 100 / 128", [0x80]), 0.0)
        self.assertAlmostEqual(evaluate_obdex_formula("(A - 128) * 100 / 128", [0x92]), 14.0625)
        self.assertAlmostEqual(evaluate_obdex_formula("100/128 * A - 100", [0x6E]), -14.0625)

    def test_engine_load_and_maf(self) -> None:
        self.assertAlmostEqual(evaluate_obdex_formula("100/255 * A", [0xFF]), 100.0)
        self.assertEqual(evaluate_obdex_formula("(256*A + B) / 100", [0x01, 0x2C]), 3.0)

    def test_timing_advance_and_signed_offsets(self) -> None:
        self.assertEqual(evaluate_obdex_formula("A/2 - 64", [0x90]), 8.0)
        self.assertEqual(evaluate_obdex_formula("(256*A + B) - 32767", [0x7F, 0xFF]), 0.0)

    def test_odometer_four_bytes(self) -> None:
        formula = "((A * 16777216) + (B * 65536) + (C * 256) + D) / 10"
        self.assertEqual(evaluate_obdex_formula(formula, [0x00, 0x1B, 0x1E, 0xFC]), 177740.4)

    def test_bitwise_operators(self) -> None:
        self.assertEqual(evaluate_obdex_formula("(A << 8) | B", [0x12, 0x34]), 0x1234)
        self.assertEqual(evaluate_obdex_formula("A & 0x0F", [0xAB]), 0x0B)
        self.assertEqual(evaluate_obdex_formula("(A >> 4) ^ 1", [0xF0]), 14)
        self.assertEqual(evaluate_obdex_formula("A // 3 + A % 3", [10]), 4)

    def test_multi_part_formulas_from_obdex(self) -> None:
        formula = "(2/65536) * (256*A + B) (lambda); (8/65536) * (256*C + D) (voltage)"
        self.assertEqual([label for label, _ in formula_parts(formula)], ["lambda", "voltage"])
        parts = evaluate_formula_parts(formula, [0x80, 0x00, 0x40, 0x00])
        self.assertEqual(parts, [("lambda", 1.0), ("voltage", 2.0)])
        self.assertEqual(evaluate_obdex_formula(formula, [0x80, 0x00, 0x40, 0x00]), 1.0)
        sensors = "B - 40 (sensor 1); C - 40 (sensor 2)"
        self.assertEqual(evaluate_formula_parts(sensors, [0x03, 0x64, 0x6E]), [("sensor 1", 60.0), ("sensor 2", 70.0)])

    def test_parenthesised_bytes_are_not_labels(self) -> None:
        self.assertEqual(formula_parts("100/255 * (A + B)"), [(None, "100/255 * (A + B)")])

    def test_parse_hex_bytes(self) -> None:
        self.assertEqual(parse_hex_bytes("1A F8"), [0x1A, 0xF8])
        self.assertEqual(parse_hex_bytes("0x1A,0xF8"), [0x1A, 0xF8])
        with self.assertRaises(FormulaError):
            parse_hex_bytes("1AF")


class RejectsUnsafeFormulas(unittest.TestCase):
    MALICIOUS = (
        "__import__('os').system('rm -rf ~')",
        "open('/etc/passwd').read()",
        "A.__class__",
        "().__class__.__bases__[0].__subclasses__()",
        "[x for x in range(10)]",
        "lambda: 1",
        "A if B else C",
        "A < B",
        "A ** 99999999",
        "x + 1",
        "AB + 1",
        "eval('1')",
        "'texto' + A",
        "True + A",
        "A; import os",
        "A[0]",
        "{1: 2}",
        "1 << 100000000",
        "9" * 300,
    )

    def test_malicious_expressions_raise(self) -> None:
        for formula in self.MALICIOUS:
            with self.subTest(formula=formula), self.assertRaises(UnsafeFormulaError):
                evaluate_obdex_formula(formula, [1, 2, 3, 4])

    def test_compile_check_rejects_without_evaluating(self) -> None:
        with self.assertRaises(UnsafeFormulaError):
            compile_check("__import__('os')")
        compile_check("(256*A + B) / 4")

    def test_runtime_errors(self) -> None:
        with self.assertRaises(FormulaError):
            evaluate_obdex_formula("(256*A + B) / 4", [0x1A])          # falta el byte B
        with self.assertRaises(FormulaError):
            evaluate_obdex_formula("A / (B - B)", [1, 2])               # división por cero
        with self.assertRaises(FormulaError):
            evaluate_obdex_formula("A", [256])                          # no es un byte
        with self.assertRaises(FormulaError):
            evaluate_obdex_formula("(A / 3) << 1", [10])                # bitshift sobre no entero


if __name__ == "__main__":
    unittest.main()
