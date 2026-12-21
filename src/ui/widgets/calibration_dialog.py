""""Calibrar con una medición" dialog: the technician enters what their instrument showed for a DID.

The correction is valid only for the connected VIN and does not touch the profile (OBDb's or the user's)."""

from __future__ import annotations

from datetime import UTC, datetime

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ...i18n import tr
from ...services.did_knowledge import (
    MODE_LABELS,
    CalibrationMode,
    CalibrationPoint,
    SignalCalibration,
    fit_correction,
    sanity_warning,
)
from ..theme import COLORS
from .common import muted

REMOVE_RESULT = 2          # exec() code when the technician removes the calibration


def parse_number(text: str) -> float | None:
    cleaned = text.strip().replace(" ", "").replace(",", ".")
    try:
        return float(cleaned) if cleaned else None
    except ValueError:
        return None


class CalibrationDialog(QDialog):
    def __init__(self, name: str, module: str, unit: str, app_value: float,
                 existing: SignalCalibration | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Calibrar con una medición"))
        self.setMinimumWidth(520)
        self._unit, self._app_value, self._existing = unit, app_value, existing
        layout = QVBoxLayout(self)
        title = QLabel(f"<b>{name}</b> · {module}")
        title.setWordWrap(True)
        layout.addWidget(title)
        layout.addWidget(muted(
            "Mide con un instrumento en el mismo momento y en las mismas condiciones que la lectura (motor, "
            "temperatura, auto detenido…). La corrección se aplica sólo a este auto (VIN): el perfil no cambia y "
            "la señal pasa a «verificada en este auto». Con dos mediciones a valores distintos se ajusta también "
            "la pendiente.", dim=True))
        if existing is not None:
            layout.addWidget(muted(f"Ya calibrada: {existing.summary()}"))

        form = QFormLayout()
        unit_text = f" {unit}" if unit else ""
        self.app_label = QLabel(f"{app_value:g}{unit_text}  (sin corrección)")
        form.addRow(tr("Lectura de la app"), self.app_label)
        self.reference_edit = QLineEdit()
        self.reference_edit.setPlaceholderText(tr("lo que marcó el instrumento") + unit_text)
        form.addRow(tr("Medición real"), self.reference_edit)
        self.instrument_edit = QLineEdit()
        self.instrument_edit.setPlaceholderText(tr("manómetro, termómetro IR, multímetro…"))
        form.addRow(tr("Instrumento"), self.instrument_edit)
        self.mode_combo = QComboBox()
        for mode, label in MODE_LABELS.items():
            self.mode_combo.addItem(tr(label), mode)
        self.mode_combo.setToolTip(tr("Automático: desplazamiento para temperaturas, factor para lo demás; con dos o "
                                      "más mediciones distintas, una recta."))
        form.addRow(tr("Tipo de corrección"), self.mode_combo)
        self.note_edit = QLineEdit()
        self.note_edit.setPlaceholderText(tr("opcional: condiciones, llanta, etc."))
        form.addRow(tr("Nota"), self.note_edit)
        layout.addLayout(form)

        self.preview = QLabel("")
        self.preview.setWordWrap(True)
        layout.addWidget(self.preview)
        self.warning = QLabel("")
        self.warning.setWordWrap(True)
        self.warning.setStyleSheet(f"color: {COLORS.warn};")
        self.warning.setVisible(False)
        layout.addWidget(self.warning)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.save_button = QPushButton(tr("Guardar calibración"))
        self.save_button.setObjectName("Primary")
        self.save_button.setEnabled(False)
        buttons.addButton(self.save_button, QDialogButtonBox.ButtonRole.AcceptRole)
        if existing is not None:
            remove = QPushButton(tr("Quitar calibración"))
            remove.clicked.connect(lambda: self.done(REMOVE_RESULT))
            buttons.addButton(remove, QDialogButtonBox.ButtonRole.DestructiveRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.reference_edit.textChanged.connect(self._update)
        self.mode_combo.currentIndexChanged.connect(self._update)
        self._update()

    # ------------------------------------------------------------------ values
    @property
    def reference_value(self) -> float | None:
        return parse_number(self.reference_edit.text())

    @property
    def mode(self) -> CalibrationMode:
        value = self.mode_combo.currentData()
        return value if value in ("auto", "offset", "factor") else "auto"

    @property
    def instrument(self) -> str:
        return self.instrument_edit.text().strip()

    @property
    def note(self) -> str:
        return self.note_edit.text().strip()

    def _update(self) -> None:
        reference = self.reference_value
        self.save_button.setEnabled(reference is not None)
        if reference is None:
            self.save_button.setText(tr("Guardar calibración"))
            self.preview.setText(tr("Escribe la medición para ver la corrección."))
            self.warning.setVisible(False)
            return
        points = list(self._existing.points) if self._existing else []
        points.append(CalibrationPoint(self._app_value, reference, self.mode, None, None, datetime.now(UTC)))
        correction = fit_correction(points, self.mode, self._unit)
        corrected = correction.apply(self._app_value)
        unit = f" {self._unit}" if self._unit else ""
        self.preview.setText(f"{tr('Corrección')}: {correction.describe(self._unit)}  →  "
                             f"{self._app_value:g}{unit} {tr('se mostrará como')} {corrected:.4g}{unit}")
        warning = sanity_warning(self._app_value, reference, self._unit)
        self.warning.setText(tr(warning) if warning else "")
        self.warning.setVisible(warning is not None)
        self.save_button.setText(tr("Guardar de todos modos") if warning else tr("Guardar calibración"))
        self.save_button.setObjectName("" if warning else "Primary")
        self.save_button.style().unpolish(self.save_button)
        self.save_button.style().polish(self.save_button)
