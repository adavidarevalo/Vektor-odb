"""Selector de señales de la telemetría: catálogo, agrupación en paneles y el diálogo."""

from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication
from vektor_obd.services.session_logger import VOLTAGE_KEY
from vektor_obd.ui.widgets.multi_series_plot import (
    DEFAULT_SIGNALS,
    LIVE_PANELS,
    MultiSeriesPlot,
    available_signals,
    panels_for,
)
from vektor_obd.ui.widgets.signal_picker import O2_PRESET, SignalPickerDialog

APP = QApplication.instance() or QApplication([])


class CatalogTests(unittest.TestCase):
    def test_only_supported_pids_plus_derived_and_voltage(self) -> None:
        keys = [s.key for s in available_signals({0x06, 0x07, 0x0C, 0x14, 0x03}, {"X:oil": ("Aceite ATF", "°C")})]
        self.assertEqual(keys, ["TFT1", "0106", "0107", "010C", "0114", VOLTAGE_KEY, "X:oil"])   # 0103 es un código
        o2 = next(s for s in available_signals({0x14}) if s.key == "0114")
        self.assertEqual((o2.unit, o2.group), ("V", "Sensores de oxígeno"))

    def test_unknown_car_lists_every_pid(self) -> None:
        self.assertGreater(len(available_signals(None)), 40)


class PanelTests(unittest.TestCase):
    def test_defaults_match_original_layout(self) -> None:
        self.assertEqual(panels_for(DEFAULT_SIGNALS), LIVE_PANELS)

    def test_o2_gets_own_panel_apart_from_battery_voltage(self) -> None:
        panels = panels_for(["0114", "0115", VOLTAGE_KEY, "010E"])
        titles = [p.title for p in panels]
        self.assertIn("Sensores de oxígeno", titles)
        o2 = panels[titles.index("Sensores de oxígeno")]
        self.assertEqual([s.key for s in o2.series], ["0114", "0115"])
        self.assertEqual(o2.y_range, (0, 1.1))
        volt = next(p for p in panels if p.title == "Voltaje")
        self.assertEqual([s.key for s in volt.series], [VOLTAGE_KEY])
        self.assertIn("Avance de encendido", titles)

    def test_temperatures_join_known_panel_and_nothing_selected(self) -> None:
        panels = panels_for(["0105", "0146"])
        self.assertEqual([p.title for p in panels], ["Temperaturas", "Temperatura ambiente"])
        self.assertEqual(panels_for([]), ())

    def test_plot_rebuilds_and_draws(self) -> None:
        plot = MultiSeriesPlot(panels_for(DEFAULT_SIGNALS))
        plot.set_panels(panels_for(["0114", "010C"]))
        self.assertEqual([p.title for p in plot.panel_specs], ["RPM", "Sensores de oxígeno"])
        plot.update_data({"0114": [(0.0, 0.2), (1.0, 0.8)], "010C": [(0.0, 800.0)]}, x_window=120)
        o2_panel = plot._panels[1]
        self.assertEqual(list(o2_panel.curves["0114"].getData()[1]), [0.2, 0.8])
        plot.set_panels(())
        self.assertEqual(plot.panel_specs, ())


class DialogTests(unittest.TestCase):
    def test_presets_limit_and_kept_hidden_keys(self) -> None:
        signals = available_signals({0x06, 0x07, 0x0C, 0x14, 0x15})
        dialog = SignalPickerDialog(signals, ["010C", "011B"], connected=True)   # 011B: no está en este auto
        self.assertEqual(dialog.selection(), ["010C", "011B"])
        dialog.set_selection(O2_PRESET)
        self.assertEqual(dialog.selection(), ["0106", "0107", "0114", "0115"])
        dialog.search.setText("o2")
        shown = [k for k, item in dialog._items.items() if not item.isHidden()]
        self.assertEqual(shown, ["0114", "0115"])
        dialog.close()


if __name__ == "__main__":
    unittest.main()
