"""Caja del copiloto: Enter envía, Shift+Enter hace salto de línea (como en Claude Desktop)."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("PYTHON_KEYRING_BACKEND", "keyring.backends.fail.Keyring")

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from vektor_obd.config import AIConfig
from vektor_obd.services.settings_service import SettingsService
from vektor_obd.storage.database import Database
from vektor_obd.ui.state_bridge import StateBridge, TaskRunner
from vektor_obd.ui.widgets.claude_copilot_panel import CopilotPanel


class CopilotInputTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        db = Database(Path(self.tmp.name) / "t.db")
        self.runner = TaskRunner(StateBridge())
        self.panel = CopilotPanel(db, SettingsService(db, "vektor-obd-test"), AIConfig(), self.runner, mock_ai=True)
        self.sent: list[str] = []
        self.panel.submit = self.sent.append  # type: ignore[method-assign]
        self._wait_ready()

    def tearDown(self) -> None:
        self.runner.shutdown()
        self.tmp.cleanup()

    def _wait_ready(self) -> None:
        for _ in range(200):
            self.app.processEvents()
            if self.panel.ai_available:
                return
            QTest.qWait(10)
        self.fail("el copiloto simulado no quedó listo")

    def test_enter_sends_and_clears(self) -> None:
        QTest.keyClicks(self.panel.input, "Como esta el O2")
        QTest.keyClick(self.panel.input, Qt.Key.Key_Return)
        self.assertEqual(self.sent, ["Como esta el O2"])
        self.assertEqual(self.panel.input.toPlainText(), "")

    def test_shift_enter_adds_new_line(self) -> None:
        QTest.keyClicks(self.panel.input, "linea 1")
        QTest.keyClick(self.panel.input, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
        QTest.keyClicks(self.panel.input, "linea 2")
        self.assertEqual(self.sent, [])
        self.assertEqual(self.panel.input.toPlainText(), "linea 1\nlinea 2")

    def test_enter_while_busy_keeps_text(self) -> None:
        self.panel._busy = True
        QTest.keyClicks(self.panel.input, "espera")
        QTest.keyClick(self.panel.input, Qt.Key.Key_Return)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.panel.input.toPlainText(), "espera")

    def test_empty_enter_sends_nothing(self) -> None:
        QTest.keyClick(self.panel.input, Qt.Key.Key_Enter)
        self.assertEqual(self.sent, [])


if __name__ == "__main__":
    unittest.main()
