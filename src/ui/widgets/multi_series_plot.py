"""Gráficas apiladas con ejes Y independientes por magnitud (pyqtgraph).

Los fuel trims (±25 %) nunca comparten escala con RPM (0–7000) ni con temperaturas: cada
magnitud vive en su propio panel y todos comparten el eje X (segundos), de modo que un
evento se lee alineado verticalmente en todas las señales.
"""

from __future__ import annotations

import bisect
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace

import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QVBoxLayout, QWidget

from ...i18n import tr
from ...obd.decoders import PID_TABLE
from ...services.session_logger import VOLTAGE_KEY
from ..theme import COLORS, SERIES, STATE_FG, Fonts, State

Points = Sequence[tuple[float, float]]


@dataclass(frozen=True)
class SeriesSpec:
    key: str
    label: str
    color: str
    width: float = 1.6
    dashed: bool = False


@dataclass(frozen=True)
class PanelSpec:
    title: str
    unit: str
    series: tuple[SeriesSpec, ...]
    y_range: tuple[float, float] | None = None
    guides: tuple[tuple[float, State], ...] = ()   # líneas horizontales (valor, estado semántico)
    height: int = 1                                # peso relativo de altura


# Claves derivadas calculadas aquí: Total Fuel Trim = STFT + LTFT por banco.
TOTAL_TRIM_KEYS = {"TFT1": ("0106", "0107"), "TFT2": ("0108", "0109")}

FUEL_PANEL = PanelSpec(
    "Fuel trims", "%",
    (
        SeriesSpec("TFT1", "Total B1", SERIES[0], 2.4),
        SeriesSpec("0106", "STFT B1", SERIES[0], 1.0),
        SeriesSpec("0107", "LTFT B1", SERIES[0], 1.2, dashed=True),
        SeriesSpec("TFT2", "Total B2", SERIES[1], 2.4),
        SeriesSpec("0108", "STFT B2", SERIES[1], 1.0),
        SeriesSpec("0109", "LTFT B2", SERIES[1], 1.2, dashed=True),
    ),
    y_range=(-25, 25), guides=((10, "warn"), (-10, "warn"), (0, "na")), height=2,
)
RPM_PANEL = PanelSpec("RPM", "rpm", (SeriesSpec("010C", "RPM", SERIES[2], 1.8),), y_range=(0, 7000))
LOAD_PANEL = PanelSpec(
    "Carga / acelerador / velocidad", "% · km/h",
    (SeriesSpec("0104", "Carga", SERIES[3]), SeriesSpec("0111", "TPS", SERIES[4]),
     SeriesSpec("010D", "Velocidad km/h", SERIES[5], 1.8)),
)
TEMP_PANEL = PanelSpec(
    "Temperaturas", "°C",
    (SeriesSpec("0105", "ECT", "#F87171", 2.0), SeriesSpec("015C", "Aceite", SERIES[6]),
     SeriesSpec("010F", "IAT", SERIES[7])),
    guides=((80, "ok"), (105, "crit")),
)
VOLT_PANEL = PanelSpec(
    "Voltaje", "V",
    (SeriesSpec(VOLTAGE_KEY, "AT RV (pin 16)", SERIES[3], 2.0), SeriesSpec("0142", "Módulo (0142)", SERIES[5])),
    y_range=(10, 16), guides=((13.2, "warn"), (15.0, "crit")),
)
LIVE_PANELS = (FUEL_PANEL, RPM_PANEL, TEMP_PANEL, VOLT_PANEL)
REPLAY_PANELS = (FUEL_PANEL, RPM_PANEL, LOAD_PANEL, TEMP_PANEL, VOLT_PANEL)


# ---------------------------------------------------------------------- señales elegibles
@dataclass(frozen=True)
class SignalInfo:
    key: str
    name: str
    unit: str
    group: str


O2_PIDS = range(0x14, 0x1C)
DEFAULT_SIGNALS: tuple[str, ...] = tuple(s.key for panel in LIVE_PANELS for s in panel.series)
MAX_SIGNALS = 16
_DERIVED = {"TFT1": ("Total fuel trim B1", ("0106", "0107")), "TFT2": ("Total fuel trim B2", ("0108", "0109"))}
_HIDDEN_PIDS = {0x03}          # estado de lazo: es un código, no una magnitud graficable


def _group(pid: int, unit: str) -> str:
    if pid in O2_PIDS:
        return "Sensores de oxígeno"
    if pid in (0x06, 0x07, 0x08, 0x09, 0x44):
        return "Mezcla de combustible"
    if unit == "°C":
        return "Temperaturas"
    if unit in ("kPa", "g/s", "L/h"):
        return "Aire y combustible"
    if pid in (0x04, 0x0C, 0x0D, 0x0E, 0x43):
        return "Motor"
    if unit == "%" and pid in (0x11, 0x45, 0x47, 0x49, 0x4A, 0x4C, 0x5A):
        return "Acelerador"
    if unit == "V":
        return "Eléctrico"
    return "Otros"


def available_signals(supported_pids: Iterable[int] | None, extra: Mapping[str, tuple[str, str]] | None = None
                      ) -> list[SignalInfo]:
    """Señales que se pueden graficar: PIDs Mode 01 que el auto soporta (todos si no se sabe aún),
    totales de fuel trim, voltaje del adaptador y DIDs del perfil ya vistos (`extra`: clave → nombre, unidad)."""
    pids = set(PID_TABLE) if supported_pids is None else set(supported_pids)
    out: list[SignalInfo] = []
    for key, (name, parts) in _DERIVED.items():
        if all(int(k, 16) & 0xFF in pids for k in parts):
            out.append(SignalInfo(key, name, "%", "Mezcla de combustible"))
    for pid in sorted(pids):
        definition = PID_TABLE.get(pid)
        if definition is None or pid in _HIDDEN_PIDS:
            continue
        out.append(SignalInfo(f"01{pid:02X}", definition.name, definition.unit, _group(pid, definition.unit)))
    out.append(SignalInfo(VOLTAGE_KEY, "Voltaje batería (pin 16)", "V", "Eléctrico"))
    for key, (name, unit) in sorted((extra or {}).items()):
        out.append(SignalInfo(key, name, unit, "DIDs del perfil"))
    return out


def _signal_info(key: str, catalog: Mapping[str, SignalInfo]) -> SignalInfo:
    if key in catalog:
        return catalog[key]
    if key in _DERIVED:
        return SignalInfo(key, _DERIVED[key][0], "%", "Mezcla de combustible")
    if len(key) == 4 and key.startswith("01"):
        try:
            definition = PID_TABLE.get(int(key, 16) & 0xFF)
        except ValueError:
            definition = None
        if definition is not None:
            return SignalInfo(key, definition.name, definition.unit, _group(definition.pid, definition.unit))
    return SignalInfo(key, key.removeprefix("X:"), "", "Otros")


def panels_for(keys: Sequence[str], catalog: Mapping[str, SignalInfo] | None = None) -> tuple[PanelSpec, ...]:
    """Paneles para las señales elegidas. Las que encajan en un panel conocido (trims, RPM, temperaturas,
    voltaje…) conservan su escala y sus guías; el resto se agrupa por magnitud y unidad, de modo que nunca
    comparten eje Y dos escalas distintas (los O2 van aparte del voltaje de batería aunque ambos sean V)."""
    catalog = catalog or {}
    chosen = list(dict.fromkeys(keys))
    if not chosen:
        return ()
    panels: list[PanelSpec] = []
    used: set[str] = set()
    for base in (FUEL_PANEL, RPM_PANEL, LOAD_PANEL, TEMP_PANEL, VOLT_PANEL):
        series = tuple(s for s in base.series if s.key in chosen)
        if series:
            panels.append(replace(base, series=series))
            used.update(s.key for s in series)
    groups: dict[tuple[str, str], list[SignalInfo]] = {}
    for key in chosen:
        if key in used:
            continue
        info = _signal_info(key, catalog)
        family = "o2" if info.group == "Sensores de oxígeno" else ("temp" if info.unit == "°C" else info.group)
        groups.setdefault((family, info.unit), []).append(info)
    color = 0
    for (family, unit), infos in groups.items():
        series_list = []
        for info in infos:
            series_list.append(SeriesSpec(info.key, info.name.replace("Sensor ", ""), SERIES[color % len(SERIES)], 1.8))
            color += 1
        if family == "o2":
            panels.append(PanelSpec("Sensores de oxígeno", unit, tuple(series_list), y_range=(0, 1.1),
                                    guides=((0.45, "na"),)))
            continue
        title = infos[0].name if len(infos) == 1 else " · ".join(i.name for i in infos[:3]) + (
            "…" if len(infos) > 3 else "")
        panels.append(PanelSpec(title, unit, tuple(series_list)))
    return tuple(panels)


def total_trim_series(stft: Points, ltft: Points) -> list[tuple[float, float]]:
    """STFT + el LTFT vigente en cada instante de STFT (el LTFT cambia lento)."""
    if not stft or not ltft:
        return []
    lt_x = [p[0] for p in ltft]
    out: list[tuple[float, float]] = []
    for x, value in stft:
        i = bisect.bisect_right(lt_x, x) - 1
        if i >= 0:
            out.append((x, value + ltft[i][1]))
    return out


def with_derived(data: Mapping[str, Points]) -> dict[str, Points]:
    result: dict[str, Points] = dict(data)
    for key, (stft_key, ltft_key) in TOTAL_TRIM_KEYS.items():
        if stft_key in data and ltft_key in data:
            result[key] = total_trim_series(data[stft_key], data[ltft_key])
    return result


@dataclass
class _Panel:
    spec: PanelSpec
    plot: pg.PlotItem
    curves: dict[str, pg.PlotDataItem] = field(default_factory=dict)
    overlay: dict[str, pg.PlotDataItem] = field(default_factory=dict)
    na_text: pg.TextItem | None = None


class MultiSeriesPlot(QWidget):
    def __init__(self, panels: Iterable[PanelSpec] = LIVE_PANELS, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.view = pg.GraphicsLayoutWidget()
        self.view.setBackground(COLORS.surface)
        self.view.ci.setSpacing(2)
        layout.addWidget(self.view)
        self._panels: list[_Panel] = []
        self._markers: list[tuple[pg.PlotItem, pg.InfiniteLine]] = []
        self._cursors: list[pg.InfiniteLine] = []
        self._supported: set[str] | None = None
        self._build(list(panels))

    def set_panels(self, panels: Iterable[PanelSpec]) -> None:
        """Rearma los paneles (p. ej. al elegir otras señales). Los datos se vuelven a pintar en el siguiente
        `update_data`; marcadores y cursor se descartan."""
        self._markers.clear()
        self._cursors.clear()
        self._panels.clear()
        self.view.clear()
        self._build(list(panels))
        self.set_supported(self._supported)

    @property
    def panel_specs(self) -> tuple[PanelSpec, ...]:
        return tuple(p.spec for p in self._panels)

    def _build(self, specs: list[PanelSpec]) -> None:
        axis_pen = pg.mkPen(COLORS.border_strong)
        text_pen = pg.mkPen(COLORS.text_muted)
        if not specs:
            message = self.view.addLabel(tr("Ninguna señal elegida: usa «Señales…» para escoger qué graficar."),
                                         row=0, col=0, color=COLORS.text_dim)
            del message
            return
        for row, spec in enumerate(specs):
            plot = self.view.addPlot(row=row, col=0)
            self.view.ci.layout.setRowStretchFactor(row, spec.height * 10)
            plot.setLabel("left", spec.unit, color=COLORS.text_muted)
            plot.setTitle(f"<span style='color:{COLORS.text_muted}; font-size:9pt; font-family:{Fonts.ui}'>"
                          f"{tr(spec.title).upper()}</span>", justify="left")
            plot.showGrid(x=True, y=True, alpha=0.12)
            plot.setMenuEnabled(False)
            plot.setClipToView(True)
            plot.setDownsampling(auto=True, mode="peak")
            plot.getViewBox().setMouseEnabled(x=True, y=False)
            for axis in ("left", "bottom"):
                plot.getAxis(axis).setPen(axis_pen)
                plot.getAxis(axis).setTextPen(text_pen)
            plot.getAxis("left").setWidth(52)
            if row < len(specs) - 1:
                plot.getAxis("bottom").setStyle(showValues=False)
            else:
                plot.setLabel("bottom", tr("segundos"), color=COLORS.text_muted)
            if spec.y_range is not None:
                plot.setYRange(*spec.y_range, padding=0.02)
                plot.enableAutoRange(axis="y", enable=False)
            for value, state in spec.guides:
                plot.addItem(pg.InfiniteLine(pos=value, angle=0, movable=False,
                                             pen=pg.mkPen(STATE_FG[state], width=1, style=Qt.PenStyle.DashLine)))
            legend = plot.addLegend(offset=(-6, 4), labelTextColor=COLORS.text_muted, labelTextSize="8pt",
                                    colCount=len(spec.series), brush=pg.mkBrush(COLORS.surface + "CC"))
            legend.setParentItem(plot.getViewBox())
            if self._panels:
                plot.setXLink(self._panels[0].plot)
            self._panels.append(_Panel(spec, plot))

    # ------------------------------------------------------------------ capacidades
    def set_supported(self, keys: set[str] | None) -> None:
        """Claves que el vehículo soporta (None = todas). Paneles sin ninguna → 'N/A'.
        Las claves "X:" (DIDs del perfil) se aceptan siempre: llegan sólo si el perfil las lee."""
        self._supported = None if keys is None else keys | {k for k, (s, lt) in TOTAL_TRIM_KEYS.items()
                                                             if s in keys and lt in keys}
        if self._supported is not None:
            self._supported |= {s.key for p in self._panels for s in p.spec.series if s.key.startswith("X:")}
        for panel in self._panels:
            available = [s for s in panel.spec.series if self._supported is None or s.key in self._supported]
            if panel.na_text is not None:
                panel.plot.removeItem(panel.na_text)
                panel.na_text = None
            if not available:
                text = pg.TextItem(tr("N/A — el vehículo no soporta estos PIDs"), color=COLORS.text_dim, anchor=(0.5, 0.5))
                panel.plot.addItem(text, ignoreBounds=True)
                rng = panel.spec.y_range or (0, 1)
                text.setPos(0, sum(rng) / 2)
                panel.na_text = text

    # ------------------------------------------------------------------ datos
    def _curve(self, panel: _Panel, spec: SeriesSpec, overlay: bool) -> pg.PlotDataItem:
        store = panel.overlay if overlay else panel.curves
        curve = store.get(spec.key)
        if curve is None:
            style = Qt.PenStyle.DotLine if overlay else (Qt.PenStyle.DashLine if spec.dashed else Qt.PenStyle.SolidLine)
            color = pg.mkColor(spec.color)
            if overlay:
                color.setAlpha(150)
            pen = pg.mkPen(color, width=spec.width, style=style)
            # Las curvas comparadas no entran en la leyenda: el título del panel explica el punteado.
            curve = panel.plot.plot([], [], pen=pen, name=None if overlay else spec.label)
            store[spec.key] = curve
        return curve

    def update_data(self, data: Mapping[str, Points], x_window: float | None = None, overlay: bool = False) -> None:
        full = with_derived(data)
        last_x = 0.0
        for panel in self._panels:
            for spec in panel.spec.series:
                points = full.get(spec.key)
                if self._supported is not None and spec.key not in self._supported:
                    continue
                if not points:
                    store = panel.overlay if overlay else panel.curves
                    if spec.key in store:
                        store[spec.key].setData([], [])
                    continue
                xs = [p[0] for p in points]
                ys = [p[1] for p in points]
                self._curve(panel, spec, overlay).setData(xs, ys)
                last_x = max(last_x, xs[-1])
        if x_window is not None and last_x > 0:
            self._panels[0].plot.setXRange(max(0.0, last_x - x_window), max(last_x, x_window), padding=0)
        elif x_window is None:
            self._panels[0].plot.enableAutoRange(axis="x", enable=True)
        for panel in self._panels:
            if panel.na_text is not None:
                panel.na_text.setPos(max(0.0, last_x - (x_window or last_x) / 2), sum(panel.spec.y_range or (0, 1)) / 2)

    def clear(self, overlay_only: bool = False) -> None:
        for panel in self._panels:
            stores = [panel.overlay] if overlay_only else [panel.curves, panel.overlay]
            for store in stores:
                for curve in store.values():
                    panel.plot.removeItem(curve)
                    legend = panel.plot.legend
                    if legend is not None:
                        legend.removeItem(curve)
                store.clear()
        if not overlay_only:
            self.clear_markers()
            self.set_cursor(None)

    # ------------------------------------------------------------------ marcadores y cursor
    def add_marker(self, x: float, label: str) -> None:
        pen = pg.mkPen(COLORS.warn, width=1.2, style=Qt.PenStyle.DashLine)
        for i, panel in enumerate(self._panels):
            line = pg.InfiniteLine(pos=x, angle=90, movable=False, pen=pen,
                                   label=f"⚑ {label}" if i == 0 else None,
                                   labelOpts={"position": 0.92, "color": COLORS.warn, "anchors": [(0, 0), (0, 0)],
                                              "fill": pg.mkBrush(COLORS.surface + "DD")})
            panel.plot.addItem(line, ignoreBounds=True)
            self._markers.append((panel.plot, line))

    def clear_markers(self) -> None:
        for plot, line in self._markers:
            plot.removeItem(line)
        self._markers.clear()

    def set_cursor(self, x: float | None) -> None:
        if x is None:
            for line in self._cursors:
                line.hide()
            return
        if not self._cursors:
            pen = pg.mkPen(COLORS.accent, width=1.5)
            for panel in self._panels:
                line = pg.InfiniteLine(pos=x, angle=90, movable=False, pen=pen)
                panel.plot.addItem(line, ignoreBounds=True)
                self._cursors.append(line)
        for line in self._cursors:
            line.setPos(x)
            line.show()
