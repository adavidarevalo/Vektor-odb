"""Safe evaluator for OBDex scaling formulas (e.g. ``(256*A + B) / 4``).

It never uses ``eval()``: the formula is turned into a tree with ``ast.parse(..., mode="eval")`` and walked
by hand accepting only a closed list of nodes:

- numbers (int/float) and the byte variables ``A``, ``B``, ``C``… (A = first data byte);
- ``+ - * / // %``, ``& | ^ << >>`` and the unary signs ``+``/``-``/``~``.

Anything else (calls, attributes, subscripts, comparisons, powers, lambdas, names other than a
byte letter…) raises `UnsafeFormulaError`. The formula length, the size of the constants and the bit
shifts are also limited, so a hostile formula cannot hang the app.

Some OBDex PIDs carry several magnitudes in a single string, annotated like this::

    "(2/65536) * (256*A + B) (lambda); (8/65536) * (256*C + D) (voltage)"

`formula_parts` splits them into ``[("lambda", expr), ("voltage", expr)]`` and `evaluate_formula_parts`
evaluates them all; `evaluate_obdex_formula` returns the first one.
"""

from __future__ import annotations

import ast
import operator
import re
from collections.abc import Callable, Sequence

MAX_FORMULA_LEN = 200
MAX_CONSTANT = 1 << 32
MAX_SHIFT = 32
MAX_BYTES = 26                     # A … Z

_ANNOTATION = re.compile(r"\s*\(([A-Za-z][^()]*)\)\s*$")


class FormulaError(ValueError):
    """The formula is valid but cannot be evaluated with these bytes (missing byte, division by zero…)."""


class UnsafeFormulaError(FormulaError):
    """The formula contains constructs that are not allowed or exceeds the limits."""


_BINARY: dict[type[ast.operator], Callable[[float, float], float]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
}
_BITWISE: dict[type[ast.operator], Callable[[int, int], int]] = {
    ast.BitAnd: operator.and_,
    ast.BitOr: operator.or_,
    ast.BitXor: operator.xor,
    ast.LShift: operator.lshift,
    ast.RShift: operator.rshift,
}


def _byte_index(name: str) -> int:
    if len(name) != 1 or not "A" <= name <= "Z":
        raise UnsafeFormulaError(f"Nombre no permitido en la fórmula: {name!r} (sólo bytes A, B, C…)")
    return ord(name) - ord("A")


def _parse(expression: str) -> ast.Expression:
    if len(expression) > MAX_FORMULA_LEN:
        raise UnsafeFormulaError(f"Fórmula demasiado larga ({len(expression)} > {MAX_FORMULA_LEN} caracteres)")
    try:
        tree = ast.parse(expression.strip(), mode="eval")
    except SyntaxError as exc:
        raise UnsafeFormulaError(f"Fórmula con sintaxis inválida: {expression!r}") from exc
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Expression, ast.BinOp, ast.UnaryOp, ast.Name, ast.Constant, ast.Load,
                                 ast.UAdd, ast.USub, ast.Invert, *_BINARY, *_BITWISE)):
            raise UnsafeFormulaError(f"Construcción no permitida en la fórmula: {type(node).__name__}")
        if isinstance(node, ast.Name):
            _byte_index(node.id)
        if isinstance(node, ast.Constant):
            value = node.value
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise UnsafeFormulaError(f"Constante no numérica en la fórmula: {value!r}")
            if abs(value) > MAX_CONSTANT:
                raise UnsafeFormulaError(f"Constante demasiado grande: {value}")
    return tree


def _eval(node: ast.AST, data: Sequence[int]) -> float:
    if isinstance(node, ast.Expression):
        return _eval(node.body, data)
    if isinstance(node, ast.Constant):
        value = node.value
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return value
        raise UnsafeFormulaError(f"Constante no numérica en la fórmula: {value!r}")
    if isinstance(node, ast.Name):
        index = _byte_index(node.id)
        if index >= len(data):
            raise FormulaError(f"La fórmula usa el byte {node.id} pero la respuesta trae {len(data)} byte(s)")
        return data[index]
    if isinstance(node, ast.UnaryOp):
        operand = _eval(node.operand, data)
        if isinstance(node.op, ast.USub):
            return -operand
        if isinstance(node.op, ast.UAdd):
            return operand
        if isinstance(node.op, ast.Invert):
            return ~_as_int(operand, "~")
    if isinstance(node, ast.BinOp):
        left, right = _eval(node.left, data), _eval(node.right, data)
        op_type = type(node.op)
        if op_type in _BINARY:
            try:
                return _BINARY[op_type](left, right)
            except ZeroDivisionError as exc:
                raise FormulaError("División por cero al evaluar la fórmula") from exc
        if op_type in _BITWISE:
            a, b = _as_int(left, "bit a bit"), _as_int(right, "bit a bit")
            if op_type in (ast.LShift, ast.RShift) and not 0 <= b <= MAX_SHIFT:
                raise UnsafeFormulaError(f"Desplazamiento de bits fuera de rango: {b} (0…{MAX_SHIFT})")
            return _BITWISE[op_type](a, b)
    raise UnsafeFormulaError(f"Construcción no permitida en la fórmula: {type(node).__name__}")


def _as_int(value: float, what: str) -> int:
    if isinstance(value, int):
        return value
    if float(value).is_integer():
        return int(value)
    raise FormulaError(f"Operación {what} sobre un valor no entero ({value})")


def _check_bytes(raw_bytes: Sequence[int]) -> list[int]:
    if len(raw_bytes) > MAX_BYTES:
        raise FormulaError(f"Demasiados bytes ({len(raw_bytes)} > {MAX_BYTES})")
    for b in raw_bytes:
        if not isinstance(b, int) or isinstance(b, bool) or not 0 <= b <= 0xFF:
            raise FormulaError(f"Byte fuera de rango: {b!r}")
    return list(raw_bytes)


def formula_parts(formula: str) -> list[tuple[str | None, str]]:
    """Split a compound OBDex formula into (label, expression). The label goes in parentheses at the end."""
    parts: list[tuple[str | None, str]] = []
    for chunk in formula.split(";"):
        chunk = chunk.strip()
        if not chunk:
            continue
        label: str | None = None
        match = _ANNOTATION.search(chunk)
        if match and not re.fullmatch(r"[A-Z0-9*/+\-\s.]+", match.group(1)):
            label, chunk = match.group(1).strip(), chunk[: match.start()].strip()
        parts.append((label, chunk))
    if not parts:
        raise UnsafeFormulaError("Fórmula vacía")
    return parts


def compile_check(formula: str) -> None:
    """Validate that every part of the formula is safe (without evaluating them). Raises `UnsafeFormulaError`."""
    for _, expression in formula_parts(formula):
        _parse(expression)


def evaluate_formula_parts(formula: str, raw_bytes: Sequence[int]) -> list[tuple[str | None, float]]:
    data = _check_bytes(raw_bytes)
    return [(label, float(_eval(_parse(expression), data))) for label, expression in formula_parts(formula)]


def evaluate_obdex_formula(formula: str, raw_bytes: Sequence[int]) -> float:
    """Evaluate the (first) expression of an OBDex formula over the data bytes (A = first byte).

    >>> evaluate_obdex_formula("(256*A + B) / 4", [0x1A, 0xF8])
    1726.0
    """
    return evaluate_formula_parts(formula, raw_bytes)[0][1]


def parse_hex_bytes(text: str) -> list[int]:
    """'1A F8', '1AF8' or '0x1A,0xF8' → [0x1A, 0xF8]."""
    cleaned = re.sub(r"0x", "", text, flags=re.IGNORECASE)
    cleaned = re.sub(r"[\s,:;-]", "", cleaned)
    if not cleaned or len(cleaned) % 2 or not re.fullmatch(r"[0-9A-Fa-f]+", cleaned):
        raise FormulaError(f"Bytes hexadecimales inválidos: {text!r}")
    return list(bytes.fromhex(cleaned))
