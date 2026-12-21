"""App languages: Spanish (original), Portuguese and English.

The texts in the code are in Spanish. For the other languages, ``catalog.json`` stores the translation
of each text, keyed by the Spanish one. Texts with variable data use ``{0}``, ``{1}``…:
the key ``"Conectado a {0} por {1}"`` also translates "Conectado a 2016 HYUNDAI Elantra por CAN".

``install_qt(lang)`` makes Qt widgets translate on the fly whatever they are given (labels,
buttons, tooltips, titles, table headers, dialogs…), so the views need no changes.
A language change takes effect when the app restarts.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

LANGUAGES: dict[str, str] = {"es": "Español", "pt": "Português", "en": "English"}
DEFAULT_LANGUAGE = "es"
LANGUAGE_SETTING = "ui.language"
_INDEX = {"en": 0, "pt": 1}
_CATALOG_FILE = Path(__file__).with_name("catalog.json")

# Copilot prompt sentence that sets the language of the answers.
AI_LANGUAGE_SENTENCE = {
    "es": "Respondes en español.",
    "pt": "Respondes SEMPRE em português do Brasil (todas as respostas, títulos e campos de texto).",
    "en": "You ALWAYS answer in English (every reply, heading and text field), even though these instructions "
          "are written in Spanish.",
}

_current = DEFAULT_LANGUAGE


def normalize(lang: str | None) -> str:
    code = (lang or "").strip().lower()[:2]
    return code if code in LANGUAGES else DEFAULT_LANGUAGE


def current_language() -> str:
    return _current


def set_language(lang: str | None) -> str:
    global _current
    _current = normalize(lang)
    return _current


@dataclass(frozen=True)
class _Pattern:
    regex: re.Pattern[str]
    greedy: re.Pattern[str]     # another way to split "Transmisión (TCM) (7E1)" if the first one does not translate
    key: str
    prefix: str


@lru_cache(maxsize=1)
def _raw_catalog() -> dict[str, list[str]]:
    try:
        data: dict[str, list[str]] = json.loads(_CATALOG_FILE.read_text(encoding="utf-8"))
        return data
    except (OSError, ValueError):
        return {}


@lru_cache(maxsize=4)
def _tables(lang: str) -> tuple[dict[str, str], list[_Pattern], list[_Pattern]]:
    index = _INDEX[lang]
    exact: dict[str, str] = {}
    upper: dict[str, str] = {}
    patterns: list[_Pattern] = []
    pairs: list[tuple[str, str]] = []
    derived: list[tuple[str, str]] = []
    for key, values in _raw_catalog().items():
        if index >= len(values) or not values[index]:
            continue
        pairs.append((key, values[index]))
        # "<h2>Mantenimiento</h2>" also yields "Mantenimiento": the loose text of each tag.
        if "<" in key:
            src_nodes, dst_nodes = _TAG_SPLIT.split(key), _TAG_SPLIT.split(values[index])
            if len(src_nodes) == len(dst_nodes):
                derived.extend((a.strip(), b.strip()) for a, b in zip(src_nodes, dst_nodes, strict=True)
                               if a.strip() and not a.startswith(("<", "&")) and _LETTERS.search(a))
    explicit = {key for key, _ in pairs}
    pairs.extend((k, v) for k, v in derived if k not in explicit)
    for key, value in pairs:
        if key in exact:
            continue
        exact[key] = value
        upper.setdefault(key.upper(), value.upper())
        if re.search(r"\{\d+\}", key):
            pieces = re.split(r"(\{\d+\})", key)
            regex = "".join("(.+?)" if re.fullmatch(r"\{\d+\}", p) else re.escape(p.replace("{{", "{")
                                                                                   .replace("}}", "}"))
                            for p in pieces)
            prefix = pieces[0].replace("{{", "{")
            patterns.append(_Pattern(re.compile(f"^{regex}$", re.DOTALL),
                                     re.compile(f"^{regex.replace('(.+?)', '(.+)')}$", re.DOTALL), key, prefix))
    # Patterns with more fixed text first (more specific).
    patterns.sort(key=lambda p: -len(re.sub(r"\{\d+\}", "", p.key)))
    for key, value in upper.items():          # titles in UPPERCASE (.upper() in the code)
        exact.setdefault(key, value)
    # "specific" ones have text of their own; "generic" ones (e.g. "{0} ({1})") come after splitting lists.
    specific = [p for p in patterns if _LETTERS.search(re.sub(r"\{\d+\}", "", p.key))]
    generic = [p for p in patterns if not _LETTERS.search(re.sub(r"\{\d+\}", "", p.key))]
    generic.sort(key=lambda p: p.key != "{0}. {1}")    # split sentences first, then parentheses
    return exact, specific, generic


_LETTERS = re.compile(r"[A-Za-zÁÉÍÓÚáéíóúÑñ]{2}")
_TAG_SPLIT = re.compile(r"(<[^>]+>|&[a-z]+;)")


@lru_cache(maxsize=8192)
def _translate_plain(text: str, lang: str, depth: int = 0) -> str:
    if not text or not _LETTERS.search(text):
        return text
    exact, specific, generic = _tables(lang)
    hit = exact.get(text)
    if hit is not None:
        return hit
    stripped = text.strip()
    if stripped != text and stripped:
        inner = _translate_plain(stripped, lang, depth)
        if inner != stripped:
            return text.replace(stripped, inner, 1)
    if depth < 12:
        hit = _match_patterns(text, lang, depth, specific, exact)
        if hit is not None:
            return hit
        if "<" in text and ">" in text:
            return text                     # HTML: the rest is translated node by node (_translate_any / tr)
        # Lists and joined sentences ("A; B", "A, B", "A · B"): translate each piece.
        for sep in ("; ", ", ", " · "):
            if sep in text:
                pieces = text.split(sep)
                translated = [_translate_any(piece, lang, depth + 1) for piece in pieces]
                if translated != pieces:
                    return sep.join(translated)
        hit = _match_patterns(text, lang, depth, generic, exact)
        if hit is not None:
            return hit
    if "\n" in text:
        lines = text.split("\n")
        translated = [_translate_plain(line, lang, depth) for line in lines]
        if translated != lines:
            return "\n".join(translated)
    return text


def _match_patterns(text: str, lang: str, depth: int, patterns: list[_Pattern], exact: dict[str, str]) -> str | None:
    for p in patterns:
        if not text.startswith(p.prefix):
            continue
        for regex in (p.regex, p.greedy):
            m = regex.match(text)
            if m is None:
                continue
            groups = m.groups()
            values = [_translate_any(g, lang, depth + 1) for g in groups]
            if values == list(groups) and _fixed_text_same(p.key, exact[p.key]):
                continue                    # nothing changed: try the other split or the next pattern
            target = exact[p.key]
            for i, v in enumerate(values):
                target = target.replace("{" + str(i) + "}", v)
            return target.replace("{{", "{").replace("}}", "}")
    return None


def _fixed_text_same(key: str, value: str) -> bool:
    return re.sub(r"\{\d+\}", "", key) == re.sub(r"\{\d+\}", "", value)


def _translate_any(text: str, lang: str, depth: int) -> str:
    """Like _translate_plain, but if the value carries HTML tags it also translates its text nodes."""
    out = _translate_plain(text, lang, depth)
    if out == text and "<" in text and ">" in text:
        parts = _TAG_SPLIT.split(text)
        out = "".join(p if p.startswith(("<", "&")) else _translate_plain(p, lang, depth) for p in parts)
    return out


def tr(text: str, lang: str | None = None) -> str:
    """Translate ``text`` (written in Spanish) to the active language; without a translation, leave it as is."""
    lang = normalize(lang) if lang else _current
    if lang == DEFAULT_LANGUAGE or not isinstance(text, str):
        return text
    if "<" in text and ">" in text:
        whole = _translate_plain(text, lang)
        if whole != text:
            return whole
        return translate_html(text, lang)
    return _translate_plain(text, lang)


def translate_html(html_text: str, lang: str | None = None) -> str:
    """Translate the text nodes of an HTML (and whole sentences that cross simple tags)."""
    lang = normalize(lang) if lang else _current
    if lang == DEFAULT_LANGUAGE:
        return html_text
    parts = _TAG_SPLIT.split(html_text)
    return "".join(p if p.startswith(("<", "&")) else _translate_plain(p, lang) for p in parts)


def tr_list(items: Iterable[str]) -> list[str]:
    return [tr(i) for i in items]


# ---------------------------------------------------------------------------- Qt
def _wrap_args(fn: Callable[..., Any], positions: tuple[int, ...]) -> Callable[..., Any]:
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        args_l = list(args)
        for i in positions:
            if i < len(args_l) and isinstance(args_l[i], str):
                args_l[i] = tr(args_l[i])
        for key in ("text", "title", "toolTip", "placeholderText"):
            if isinstance(kwargs.get(key), str):
                kwargs[key] = tr(kwargs[key])
        return fn(*args_l, **kwargs)

    wrapper.__wrapped__ = fn  # type: ignore[attr-defined]
    return wrapper


def _wrap_list_arg(fn: Callable[..., Any], position: int) -> Callable[..., Any]:
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        args_l = list(args)
        if position < len(args_l) and isinstance(args_l[position], (list, tuple)):
            args_l[position] = [tr(x) if isinstance(x, str) else x for x in args_l[position]]
        return fn(*args_l, **kwargs)

    return wrapper


_installed = False


def install_qt(lang: str | None) -> str:
    """Activate the language and, if it is not Spanish, make Qt translate the texts it receives."""
    global _installed
    lang = set_language(lang)
    if lang == DEFAULT_LANGUAGE or _installed:
        return lang
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import (
        QAbstractButton,
        QCheckBox,
        QComboBox,
        QDialog,
        QDialogButtonBox,
        QDoubleSpinBox,
        QFileDialog,
        QFormLayout,
        QGroupBox,
        QLabel,
        QLineEdit,
        QMessageBox,
        QPlainTextEdit,
        QPushButton,
        QRadioButton,
        QSpinBox,
        QTableWidget,
        QTableWidgetItem,
        QTabWidget,
        QTextEdit,
        QWidget,
    )

    # (class, method, positions of the text arguments; 0 is self)
    targets: list[tuple[type, str, tuple[int, ...]]] = [
        (QLabel, "__init__", (1,)), (QLabel, "setText", (1,)),
        (QPushButton, "__init__", (1, 2)), (QCheckBox, "__init__", (1,)), (QRadioButton, "__init__", (1,)),
        (QAbstractButton, "setText", (1,)), (QWidget, "setToolTip", (1,)), (QWidget, "setWindowTitle", (1,)),
        (QWidget, "setStatusTip", (1,)),
        (QLineEdit, "setPlaceholderText", (1,)), (QPlainTextEdit, "setPlaceholderText", (1,)),
        (QTextEdit, "setPlaceholderText", (1,)),
        (QTableWidgetItem, "__init__", (1,)), (QTableWidgetItem, "setText", (1,)),
        (QTableWidgetItem, "setToolTip", (1,)),
        (QComboBox, "addItem", (1, 2)), (QComboBox, "insertItem", (2, 3)), (QComboBox, "setItemText", (2,)),
        (QGroupBox, "__init__", (1,)), (QGroupBox, "setTitle", (1,)),
        (QTabWidget, "addTab", (2, 3)), (QTabWidget, "setTabText", (2,)),
        (QFormLayout, "addRow", (1,)),
        (QSpinBox, "setSuffix", (1,)), (QSpinBox, "setPrefix", (1,)), (QSpinBox, "setSpecialValueText", (1,)),
        (QDoubleSpinBox, "setSuffix", (1,)), (QDoubleSpinBox, "setPrefix", (1,)),
        (QDoubleSpinBox, "setSpecialValueText", (1,)),
        (QMessageBox, "__init__", (2, 3)), (QMessageBox, "setText", (1,)),
        (QMessageBox, "setInformativeText", (1,)), (QMessageBox, "setDetailedText", (1,)),
        (QAction, "setText", (1,)), (QDialog, "setWindowTitle", (1,)),
        (QDialogButtonBox, "addButton", (1,)),
    ]
    for cls, name, positions in targets:
        original = cls.__dict__.get(name) or getattr(cls, name)
        setattr(cls, name, _wrap_args(original, positions))
    # Static functions: (parent, title, text, …)
    for name in ("information", "warning", "question", "critical"):
        original = getattr(QMessageBox, name)
        setattr(QMessageBox, name, staticmethod(_wrap_args(original, (1, 2))))
    for name in ("getSaveFileName", "getOpenFileName", "getExistingDirectory"):
        original = getattr(QFileDialog, name)
        setattr(QFileDialog, name, staticmethod(_wrap_args(original, (1,))))
    for cls, name in ((QTableWidget, "setHorizontalHeaderLabels"), (QTableWidget, "setVerticalHeaderLabels"),
                      (QComboBox, "addItems")):
        setattr(cls, name, _wrap_list_arg(getattr(cls, name), 1))
    _installed = True
    return lang


def language_from_env_or(saved: str | None) -> str:
    """VEKTOR_LANG (es/pt/en) takes priority over what is stored in Settings."""
    return normalize(os.environ.get("VEKTOR_LANG") or saved)
