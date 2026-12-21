"""Diálogo «Descargar perfil de OBDb»: repositorio Marca-Modelo, año, atribución y aviso de uso."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ...i18n import tr
from ...services.obdb_converter import OBDB_CONTACT, OBDB_LICENSE, OBDB_ORG_URL, OBDbError
from ...services.obdb_service import validate_repo
from .common import muted


def attribution_html() -> str:
    """Atribución CC BY-SA 4.0 y aviso comercial de OBDb, con enlaces (también se muestra en la vista)."""
    return tr(
        f"Datos de <a href='{OBDB_ORG_URL}'>OBDb</a> · licencia "
        f"<a href='https://creativecommons.org/licenses/by-sa/4.0/deed.es'>{OBDB_LICENSE}</a>. "
        "Son definiciones <b>comunitarias, sin verificar</b> en tu auto. Si vas a distribuir o vender un "
        f"producto con estos datos, escribe antes a <a href='mailto:{OBDB_CONTACT}'>{OBDB_CONTACT}</a>.")


class OBDbDialog(QDialog):
    def __init__(self, repo: str, year: int | None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Descargar perfil de OBDb"))
        self.setMinimumWidth(560)
        root = QVBoxLayout(self)
        root.addWidget(muted(tr(
            "Descarga desde OBDb las señales extra (Mode 21/22) de tu modelo —presión de cada llanta, velocidad de "
            "cada rueda, temperatura de la transmisión…— y las convierte en un perfil de DIDs. Se guarda en tu "
            "carpeta de datos; no viene dentro de la app.")))

        form = QFormLayout()
        self.repo_edit = QLineEdit(repo)
        self.repo_edit.setPlaceholderText("Hyundai-Elantra")
        self.repo_edit.textChanged.connect(self._validate)
        form.addRow(tr("Repositorio (Marca-Modelo)"), self.repo_edit)
        self.year_spin = QSpinBox()
        self.year_spin.setRange(1996, 2035)
        self.year_spin.setValue(year or 2016)
        form.addRow(tr("Año del auto"), self.year_spin)
        root.addLayout(form)
        root.addWidget(muted(tr("Sólo se importan los comandos que OBDb no excluye para ese año. Lista de "
                                "repositorios: github.com/OBDb."), dim=True))

        notice = QLabel(attribution_html())
        notice.setWordWrap(True)
        notice.setTextFormat(Qt.TextFormat.RichText)
        notice.setOpenExternalLinks(True)
        root.addWidget(notice)
        root.addWidget(muted(tr(
            "Un DID que no exista en tu motor sólo devuelve «no existe» (NRC 0x31) y la app deja de pedirlo. Lo "
            "peligroso es una escala equivocada: compara las lecturas importantes con una medición real (p. ej. "
            "la presión de las llantas con un manómetro)."), dim=True))
        self.accept_check = QCheckBox(tr("Entiendo que son datos comunitarios sin verificar"))
        self.accept_check.toggled.connect(self._validate)
        root.addWidget(self.accept_check)
        self.error_label = muted("", dim=True)
        root.addWidget(self.error_label)

        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.download_button = self.buttons.addButton(tr("Descargar"), QDialogButtonBox.ButtonRole.AcceptRole)
        self.download_button.setObjectName("Primary")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        root.addWidget(self.buttons)
        self._validate()

    @property
    def repo(self) -> str:
        return self.repo_edit.text().strip()

    @property
    def year(self) -> int:
        return self.year_spin.value()

    def _validate(self) -> None:
        message = ""
        try:
            validate_repo(self.repo)
        except OBDbError as exc:
            message = str(exc) if self.repo else ""
            ok = False
        else:
            ok = True
        self.error_label.setText(message)
        self.download_button.setEnabled(ok and self.accept_check.isChecked())
