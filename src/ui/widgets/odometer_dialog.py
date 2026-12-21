"""Dialog to edit the odometer with the dashboard reading (km or miles).

The edit calibrates the base of the estimate (`base = dashboard − 0131`), so the value keeps
moving on its own while you drive. If the ECU reports 01A6, the direct reading rules and the edit only
adjusts the fallback estimate.
"""

from __future__ import annotations

from typing import Literal

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from ...models.vehicle import OdometerReading

OdometerUnit = Literal["km", "mi"]
ODOMETER_UNIT_SETTING = "odometer_unit"     # unit preference for showing the odometer
MILES_TO_KM = 1.609344
UNIT_LABELS: dict[OdometerUnit, str] = {"km": "km", "mi": "millas"}


def parse_unit(value: str | None) -> OdometerUnit:
    return "mi" if value == "mi" else "km"


def km_to_unit(km: float, unit: OdometerUnit) -> float:
    return km / MILES_TO_KM if unit == "mi" else km


def format_odometer(km: float, unit: OdometerUnit) -> str:
    return f"{km_to_unit(km, unit):,.1f} {unit}"


class OdometerDialog(QDialog):
    """Asks for the current dashboard reading. `value_km()` and `unit()` after an accepted `exec()`."""

    def __init__(self, reading: OdometerReading | None, vin: str | None, unit: OdometerUnit,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Editar odómetro")
        self.setMinimumWidth(420)
        layout = QVBoxLayout(self)

        intro = QLabel(self._explain(reading, vin))
        intro.setWordWrap(True)
        layout.addWidget(intro)

        row = QHBoxLayout()
        row.addWidget(QLabel("Lectura del tablero"))
        self.value = QDoubleSpinBox()
        self.value.setRange(0, 2_000_000)
        self.value.setDecimals(1)
        self.value.setSingleStep(100)
        self.value.setGroupSeparatorShown(True)
        row.addWidget(self.value, 1)
        self.unit_combo = QComboBox()
        for key, label in UNIT_LABELS.items():
            self.unit_combo.addItem(label, key)
        row.addWidget(self.unit_combo)
        layout.addLayout(row)

        hint = QLabel("Elige «millas» si tu tablero marca mi (autos de EE. UU.). La app recordará la unidad "
                      "para mostrar el odómetro.")
        hint.setObjectName("Dim")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Guardar odómetro")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Cancelar")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._current_km = reading.value_km if reading is not None else None
        self.unit_combo.setCurrentIndex(max(0, self.unit_combo.findData(unit)))
        self._shown_unit: OdometerUnit = unit
        if self._current_km is not None:
            self.value.setValue(km_to_unit(self._current_km, unit))
        self.unit_combo.currentIndexChanged.connect(self._unit_changed)
        self.value.selectAll()
        self.value.setFocus()

    @staticmethod
    def _explain(reading: OdometerReading | None, vin: str | None) -> str:
        who = f"VIN {vin}" if vin else "Este vehículo"
        if reading is not None and reading.source == "ecu":
            return (f"{who} reporta el odómetro oficial (PID 01A6) y ese valor es el que se muestra. Lo que "
                    "guardes aquí sólo ajusta la estimación de respaldo.")
        return (f"{who} no transmite el odómetro por OBD-II. Escribe lo que marca el tablero: Vektor lo "
                "guarda como base y le suma la distancia que reporta la ECU (0131), así que se actualiza solo "
                "mientras manejas.")

    def _unit_changed(self, _index: int) -> None:
        """Convert the typed number when the unit changes, so what was already entered is not lost."""
        new = self.unit()
        km = self.value.value() * (MILES_TO_KM if self._shown_unit == "mi" else 1.0)
        self.value.setValue(km_to_unit(km, new))
        self._shown_unit = new

    def unit(self) -> OdometerUnit:
        return parse_unit(str(self.unit_combo.currentData()))

    def value_km(self) -> float:
        return self.value.value() * (MILES_TO_KM if self.unit() == "mi" else 1.0)
