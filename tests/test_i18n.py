"""Idiomas: catálogo coherente, traducción de textos con datos y HTML, prompt de la IA y parche de Qt."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import unittest

from vektor_obd import i18n
from vektor_obd.ai.prompts import system_prompt
from vektor_obd.i18n import AI_LANGUAGE_SENTENCE, set_language, tr


class CatalogTests(unittest.TestCase):
    def test_placeholders_match_in_every_language(self) -> None:
        catalog = json.loads(i18n._CATALOG_FILE.read_text(encoding="utf-8"))
        self.assertGreater(len(catalog), 900)
        for key, values in catalog.items():
            expected = sorted(re.findall(r"\{\d+\}", key))
            for value in values:
                self.assertEqual(sorted(re.findall(r"\{\d+\}", value)), expected, key)


class TranslateTests(unittest.TestCase):
    def tearDown(self) -> None:
        set_language("es")

    def test_spanish_is_untouched(self) -> None:
        set_language("es")
        self.assertEqual(tr("Conectado a X por CAN"), "Conectado a X por CAN")

    def test_english_and_portuguese(self) -> None:
        set_language("en")
        self.assertEqual(tr("Conectado a 2016 HYUNDAI Elantra por CAN 11/500"),
                         "Connected to 2016 HYUNDAI Elantra via CAN 11/500")
        self.assertEqual(tr("te toca en 500 km"), "due in 500 km")
        self.assertEqual(tr("MANTENIMIENTO"), "MAINTENANCE")
        self.assertEqual(tr("Motor (ECM) (7E0), Transmisión (TCM) (7E1)"),
                         "Engine (ECM) (7E0), Transmission (TCM) (7E1)")
        set_language("pt")
        self.assertEqual(tr("Batería en buen estado; el alternador carga bien; (3 de 4 pasos medidos)"),
                         "Bateria em bom estado; o alternador carrega bem; (3 de 4 passos medidos)")
        self.assertEqual(tr("1. Reposo (motor apagado)"), "1. Repouso (motor desligado)")

    def test_html_text_nodes_and_unknown_text(self) -> None:
        set_language("en")
        self.assertEqual(tr("<h2>Mantenimiento</h2>"), "<h2>Maintenance</h2>")
        self.assertEqual(tr("<span class='dim'>no disponible</span>"), "<span class='dim'>not available</span>")
        self.assertEqual(tr("1HGCV2F3XLA012345"), "1HGCV2F3XLA012345")
        self.assertEqual(tr("Texto que no está en el catálogo"), "Texto que no está en el catálogo")

    def test_ai_answers_in_the_chosen_language(self) -> None:
        set_language("en")
        self.assertIn(AI_LANGUAGE_SENTENCE["en"], system_prompt(False))
        self.assertNotIn(AI_LANGUAGE_SENTENCE["es"], system_prompt(True))
        set_language("es")
        self.assertIn(AI_LANGUAGE_SENTENCE["es"], system_prompt(False))

    def test_qt_widgets_translate_after_install(self) -> None:
        # En otro proceso: el parche de Qt es global y no debe afectar a las demás pruebas.
        code = (
            "from vektor_obd.i18n import install_qt\n"
            "install_qt('pt')\n"
            "from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QTableWidget, QTableWidgetItem\n"
            "app = QApplication([])\n"
            "t = QTableWidget(1, 2); t.setHorizontalHeaderLabels(['Servicio', 'Estado'])\n"
            "print(QLabel('Sin vehículo').text(), QPushButton('Guardar').text(), QTableWidgetItem('Releer').text(),\n"
            "      t.horizontalHeaderItem(0).text(), sep='|')\n"
        )
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=60, check=False)
        self.assertEqual(out.stdout.strip().splitlines()[-1], "Sem veículo|Salvar|Reler|Serviço", out.stderr)


if __name__ == "__main__":
    unittest.main()
