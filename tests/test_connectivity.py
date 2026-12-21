"""Bloqueo de funciones en línea sin internet: aviso en lugar de la acción, y vuelta a la normalidad."""

from __future__ import annotations

import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton
from vektor_obd.ui import connectivity
from vektor_obd.ui.connectivity import Connectivity, OnlineGate

APP = QApplication.instance() or QApplication([])


class OnlineGateTest(unittest.TestCase):
    def setUp(self) -> None:
        self.net = Connectivity(force_offline=True)
        self.gate = OnlineGate(self.net)
        self.button = QPushButton("Recalls NHTSA")
        self.button.setToolTip("Descarga recalls")
        self.clicks: list[bool] = []
        self.button.clicked.connect(lambda: self.clicks.append(True))
        self.button.show()
        self.gate.register(self.button, "Recalls NHTSA")

    def tearDown(self) -> None:
        self.button.close()

    def test_offline_click_shows_popup_and_skips_action(self) -> None:
        with mock.patch.object(connectivity.QMessageBox, "information") as popup:
            QTest.mouseClick(self.button, Qt.MouseButton.LeftButton, pos=QPoint(5, 5))
            QTest.keyClick(self.button, Qt.Key.Key_Space)
        self.assertEqual(self.clicks, [])
        self.assertEqual(popup.call_count, 2)
        self.assertEqual(popup.call_args.args[1], "Conexión a internet requerida")
        self.assertIn("Recalls NHTSA", popup.call_args.args[2])
        self.assertTrue(self.button.property("needsNet"))
        self.assertTrue(self.button.toolTip().startswith("Requiere conexión a internet"))
        self.assertTrue(self.gate.blocked(self.button))

    def test_back_online_restores_button(self) -> None:
        changes: list[bool] = []
        self.net.changed.connect(changes.append)
        self.net.set_override(True)
        self.assertEqual(changes, [True])
        with mock.patch.object(connectivity.QMessageBox, "information") as popup:
            QTest.mouseClick(self.button, Qt.MouseButton.LeftButton, pos=QPoint(5, 5))
        popup.assert_not_called()
        self.assertEqual(self.clicks, [True])
        self.assertFalse(self.button.property("needsNet"))
        self.assertEqual(self.button.toolTip(), "Descarga recalls")

    def test_disabled_button_stays_silent(self) -> None:
        self.button.setEnabled(False)               # p. ej. «sin vehículo»: ese motivo manda, sin aviso
        with mock.patch.object(connectivity.QMessageBox, "information") as popup:
            QTest.mouseClick(self.button, Qt.MouseButton.LeftButton, pos=QPoint(5, 5))
        popup.assert_not_called()


if __name__ == "__main__":
    unittest.main()
