"""Design System de Vektor OBD: tokens de color, tipografía y hoja de estilo Qt (modo oscuro).

Estética de instrumentación automotriz: fondos casi negros, bordes sutiles, valores en
monoespaciada y un semáforo semántico con contraste AA sobre los fondos oscuros:

    ok    esmeralda  #34D399  (≈ 9.6:1 sobre #0F1115)
    warn  ámbar      #FBBF24  (≈ 11:1)
    crit  crimson    #F87171  (≈ 6.6:1)  — fallas críticas y "Active MIL"
    info  cian       #38BDF8
    na    gris       #6B7280  — sensor no soportado
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette
from PySide6.QtWidgets import QApplication

State = Literal["ok", "warn", "crit", "info", "na", "neutral"]


@dataclass(frozen=True)
class Colors:
    bg: str = "#0F1115"            # fondo de la ventana
    surface: str = "#161A22"       # tarjetas y paneles
    surface_alt: str = "#1C212B"   # filas alternas, inputs
    surface_hover: str = "#232937"
    border: str = "#262C38"
    border_strong: str = "#343B4A"
    text: str = "#E6E8EB"
    text_muted: str = "#9AA3AF"
    text_dim: str = "#6B7280"
    accent: str = "#38BDF8"        # acción primaria / foco
    accent_text: str = "#06121C"
    ok: str = "#34D399"
    ok_bg: str = "#0B2A20"
    warn: str = "#FBBF24"
    warn_bg: str = "#2E2408"
    crit: str = "#F87171"
    crit_bg: str = "#3A1216"
    crit_strong: str = "#DC2626"   # fondo sólido de "Active MIL" y de grabación
    info: str = "#38BDF8"
    info_bg: str = "#0B2433"
    na: str = "#6B7280"
    na_bg: str = "#1A1E26"


COLORS = Colors()

# Paleta categórica para series de gráficas (distinguible sobre fondo oscuro).
SERIES = ["#38BDF8", "#F472B6", "#A3E635", "#FBBF24", "#C084FC", "#2DD4BF", "#FB923C", "#94A3B8"]

STATE_FG: dict[State, str] = {
    "ok": COLORS.ok, "warn": COLORS.warn, "crit": COLORS.crit, "info": COLORS.info,
    "na": COLORS.na, "neutral": COLORS.text_muted,
}
STATE_BG: dict[State, str] = {
    "ok": COLORS.ok_bg, "warn": COLORS.warn_bg, "crit": COLORS.crit_bg, "info": COLORS.info_bg,
    "na": COLORS.na_bg, "neutral": COLORS.surface_alt,
}

UI_FAMILIES = ["Archivo", "Inter", "Ubuntu", "Cantarell", "Noto Sans", "DejaVu Sans"]
MONO_FAMILIES = ["Spline Sans Mono", "JetBrains Mono", "Ubuntu Mono", "Noto Sans Mono", "DejaVu Sans Mono"]
# Chat del copiloto con el formato de Claude Desktop: respuestas en serif y mensajes del usuario en sans, a 16 px
# (12 pt). Las fuentes de Anthropic no son libres: se usan las equivalentes libres o del sistema más parecidas.
CHAT_SERIF_FAMILIES = ["Source Serif 4", "Source Serif Pro", "Noto Serif", "Georgia", "Charter", "Cambria",
                       "Liberation Serif", "DejaVu Serif"]
CHAT_SANS_FAMILIES = ["Inter", "Noto Sans", "Segoe UI", "SF Pro Text", "Helvetica Neue", "Ubuntu", "Cantarell",
                      "DejaVu Sans"]
CHAT_POINT_SIZE = 12.0      # 16 px a 96 dpi, el tamaño del texto del chat de Claude Desktop
CHAT_LINE_HEIGHT = 135      # interlineado (%) de QTextDocument; equivale al ~1.6 de CSS de Claude Desktop
FONTS_DIR = Path(__file__).parent / "assets" / "fonts"


class Fonts:
    """Familias resueltas tras cargar las fuentes opcionales de `ui/assets/fonts/`."""

    ui: str = "DejaVu Sans"
    mono: str = "DejaVu Sans Mono"
    chat_serif: str = "DejaVu Serif"
    chat_sans: str = "DejaVu Sans"


def _first_available(candidates: list[str], available: set[str]) -> str:
    return next((f for f in candidates if f in available), candidates[-1])


def load_fonts() -> None:
    if FONTS_DIR.is_dir():
        for path in sorted(FONTS_DIR.glob("*.[ot]tf")):
            QFontDatabase.addApplicationFont(str(path))
    available = set(QFontDatabase.families())
    Fonts.ui = _first_available(UI_FAMILIES, available)
    Fonts.mono = _first_available(MONO_FAMILIES, available)
    Fonts.chat_serif = _first_available(CHAT_SERIF_FAMILIES, available)
    Fonts.chat_sans = _first_available(CHAT_SANS_FAMILIES, available)


def mono_font(point_size: float = 10.0, bold: bool = False) -> QFont:
    font = QFont(Fonts.mono)
    font.setPointSizeF(point_size)
    font.setStyleHint(QFont.StyleHint.Monospace)
    font.setBold(bold)
    return font


def chat_font(serif: bool, point_size: float = CHAT_POINT_SIZE) -> QFont:
    """Fuente del chat del copiloto: serif para la IA, sans para el usuario."""
    font = QFont(Fonts.chat_serif if serif else Fonts.chat_sans)
    font.setPointSizeF(point_size)
    font.setStyleHint(QFont.StyleHint.Serif if serif else QFont.StyleHint.SansSerif)
    return font


def badge_css(state: State, solid: bool = False) -> str:
    """Estilo de badge consistente para tablas, tarjetas y cabeceras."""
    if solid:
        bg = COLORS.crit_strong if state == "crit" else STATE_FG[state]
        return (f"background:{bg}; color:{'#FFFFFF' if state == 'crit' else COLORS.accent_text};"
                "border-radius:4px; padding:2px 8px; font-weight:700;")
    return (f"background:{STATE_BG[state]}; color:{STATE_FG[state]}; border:1px solid {STATE_FG[state]}55;"
            "border-radius:4px; padding:2px 8px; font-weight:600;")


def qcolor(state: State) -> QColor:
    return QColor(STATE_FG[state])


def stylesheet() -> str:
    c = COLORS
    return f"""
* {{ color: {c.text}; }}
QMainWindow, QWidget#Root, QStackedWidget, QScrollArea, QScrollArea > QWidget > QWidget {{ background: {c.bg}; }}
QToolTip {{ background: {c.surface_alt}; color: {c.text}; border: 1px solid {c.border_strong}; padding: 4px; }}
QFrame#Card, QFrame#HeaderBar, QFrame#CopilotPanel, QFrame#NavRail {{
    background: {c.surface}; border: 1px solid {c.border}; border-radius: 8px;
}}
QFrame#HeaderBar {{ border-radius: 0; border-width: 0 0 1px 0; }}
QFrame#NavRail {{ border-radius: 0; border-width: 0 1px 0 0; }}
QFrame#CopilotPanel {{ border-radius: 0; border-width: 0 0 0 1px; }}
QLabel#Muted {{ color: {c.text_muted}; }}
QLabel#Dim {{ color: {c.text_dim}; font-size: 9pt; }}
QLabel#SectionTitle {{ color: {c.text_muted}; font-size: 9pt; font-weight: 700; letter-spacing: 1px; }}
QLabel#H1 {{ font-size: 15pt; font-weight: 700; }}
QLabel#Mono {{ font-family: "{Fonts.mono}"; }}
QPushButton {{
    background: {c.surface_alt}; border: 1px solid {c.border_strong}; border-radius: 6px; padding: 6px 12px;
}}
QPushButton:hover {{ background: {c.surface_hover}; }}
QPushButton:disabled {{ color: {c.text_dim}; border-color: {c.border}; }}
QPushButton#Primary {{ background: {c.accent}; color: {c.accent_text}; border: none; font-weight: 700; }}
QPushButton#Primary:hover {{ background: #7DD3FC; }}
QPushButton#Primary:disabled {{ background: {c.border_strong}; color: {c.text_dim}; }}
QPushButton#Danger {{ background: {c.crit_bg}; color: {c.crit}; border: 1px solid {c.crit}66; font-weight: 700; }}
QPushButton#Chip {{
    background: {c.info_bg}; color: {c.info}; border: 1px solid {c.info}55; border-radius: 12px; padding: 4px 10px;
}}
QPushButton#Chip:disabled {{ color: {c.text_dim}; background: {c.surface_alt}; border-color: {c.border}; }}
QPushButton#Lamp {{
    background: {c.surface_alt}; color: {c.text_muted}; border: 1px solid {c.border}; border-radius: 12px; padding: 4px 10px;
}}
QPushButton#Lamp:checked {{ background: {c.warn_bg}; color: {c.warn}; border-color: {c.warn}; font-weight: 700; }}
QPushButton#Segment {{ border-radius: 0; padding: 6px 14px; }}
QPushButton#Segment:checked {{ background: {c.accent}; color: {c.accent_text}; font-weight: 700; border-color: {c.accent}; }}
QPushButton#Nav {{
    text-align: left; border: none; border-radius: 6px; padding: 9px 12px; background: transparent; color: {c.text_muted};
}}
QPushButton#Nav:checked {{ background: {c.surface_hover}; color: {c.text}; font-weight: 700; }}
QPushButton[needsNet="true"], QPushButton[needsNet="true"]:hover {{
    background: {c.surface_alt}; color: {c.text_dim}; border: 1px dashed {c.border_strong};
}}
QPushButton#Nav[rail="true"] {{ text-align: center; padding: 9px 0; font-size: 12pt; }}
QPushButton#NavToggle {{
    border: none; border-radius: 6px; padding: 6px 10px; background: transparent; color: {c.text_muted}; font-size: 12pt;
}}
QPushButton#NavToggle:hover, QPushButton#Nav:hover {{ background: {c.surface_hover}; color: {c.text}; }}
QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {{
    background: {c.surface_alt}; border: 1px solid {c.border_strong}; border-radius: 6px; padding: 5px 8px;
    selection-background-color: {c.accent}; selection-color: {c.accent_text};
}}
QLineEdit:focus, QPlainTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{ border-color: {c.accent}; }}
QLineEdit:disabled, QPlainTextEdit:disabled {{ color: {c.text_dim}; background: {c.bg}; }}
QFrame#Composer {{ background: {c.surface_alt}; border: 1px solid {c.border_strong}; border-radius: 16px; }}
QFrame#Composer QPlainTextEdit {{ background: transparent; border: none; padding: 2px 4px; }}
QFrame#UserBubble {{ background: {c.surface_hover}; border: none; border-radius: 14px; }}
QComboBox QAbstractItemView {{ background: {c.surface_alt}; border: 1px solid {c.border_strong}; }}
QTextBrowser {{ background: transparent; border: none; }}
QTableWidget, QTableView {{
    background: {c.surface}; alternate-background-color: {c.surface_alt}; gridline-color: {c.border};
    border: 1px solid {c.border}; border-radius: 6px; selection-background-color: {c.surface_hover};
    selection-color: {c.text};
}}
QHeaderView::section {{
    background: {c.surface_alt}; color: {c.text_muted}; border: none; border-bottom: 1px solid {c.border};
    padding: 5px 8px; font-weight: 700; font-size: 9pt;
}}
QTabWidget::pane {{ border: 1px solid {c.border}; border-radius: 6px; top: -1px; background: {c.surface}; }}
QTabBar::tab {{
    background: transparent; color: {c.text_muted}; padding: 7px 14px; border: none;
    border-bottom: 2px solid transparent;
}}
QTabBar::tab:selected {{ color: {c.text}; border-bottom: 2px solid {c.accent}; font-weight: 700; }}
QTabWidget#SectionTabs::pane {{ border: none; border-radius: 0; background: transparent; top: 0; padding-top: 8px; }}
QTabWidget#SectionTabs > QTabBar {{ border-bottom: 1px solid {c.border}; }}
QTabWidget#SectionTabs > QTabBar::tab {{ padding: 8px 16px; font-size: 10.5pt; }}
QGroupBox {{
    background: {c.surface}; border: 1px solid {c.border}; border-radius: 8px; margin-top: 16px; padding: 14px 12px 10px;
}}
QGroupBox::title {{ subcontrol-origin: margin; left: 12px; padding: 0 4px; color: {c.text_muted}; font-weight: 700; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border: 1px solid {c.border_strong}; border-radius: 4px;
    background: {c.surface_alt}; }}
QCheckBox::indicator:checked {{ background: {c.accent}; border-color: {c.accent}; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 0; }}
QScrollBar::handle:vertical {{ background: {c.border_strong}; border-radius: 5px; min-height: 24px; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 0; }}
QScrollBar::handle:horizontal {{ background: {c.border_strong}; border-radius: 5px; min-width: 24px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QSplitter::handle {{ background: transparent; }}
QSplitter::handle:vertical {{ height: 12px; }}
QSplitter::handle:horizontal {{ width: 12px; }}
QSplitter::handle:hover {{ background: {c.border}; border-radius: 3px; }}
QStatusBar {{ background: {c.surface}; color: {c.text_muted}; border-top: 1px solid {c.border}; }}
QSlider::groove:horizontal {{ height: 4px; background: {c.border_strong}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: {c.accent}; width: 14px; margin: -6px 0; border-radius: 7px; }}
QMessageBox {{ background: {c.surface}; }}
"""


def apply_theme(app: QApplication) -> None:
    load_fonts()
    app.setStyle("Fusion")
    palette = QPalette()
    c = COLORS
    for role, color in (
        (QPalette.ColorRole.Window, c.bg), (QPalette.ColorRole.WindowText, c.text),
        (QPalette.ColorRole.Base, c.surface_alt), (QPalette.ColorRole.AlternateBase, c.surface),
        (QPalette.ColorRole.Text, c.text), (QPalette.ColorRole.Button, c.surface_alt),
        (QPalette.ColorRole.ButtonText, c.text), (QPalette.ColorRole.Highlight, c.accent),
        (QPalette.ColorRole.HighlightedText, c.accent_text), (QPalette.ColorRole.ToolTipBase, c.surface_alt),
        (QPalette.ColorRole.ToolTipText, c.text), (QPalette.ColorRole.PlaceholderText, c.text_dim),
        (QPalette.ColorRole.Link, c.accent),
    ):
        palette.setColor(role, QColor(color))
    app.setPalette(palette)
    # La fuente base va por QApplication.setFont (no por QSS) para que setFont() de cada widget
    # —valores grandes en monoespaciada— no quede anulado por una regla global de la hoja de estilo.
    base = QFont(Fonts.ui)
    base.setPointSizeF(10)
    app.setFont(base)
    app.setStyleSheet(stylesheet())
