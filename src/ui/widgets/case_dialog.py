"""Workshop case dialog: data and notes of the active case, and "Guardar y cambiar carro".

Notes, plate, customer and title are saved on their own (600 ms after the last change), so
nothing is lost if the technician closes the dialog. In "switch" mode, the technician chooses how to leave
the current case (paused or resolved) and where to go: a case from the list (searchable by number, VIN, plate
or customer) or a new case, whose car is identified on its own when the vLinker connects.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ...i18n import tr
from ...models.workshop_case import CASE_STATUS_LABELS, CaseStatus
from ...services.case_manager import CaseManager
from .common import Card, muted


@dataclass(frozen=True)
class CaseChoice:
    action: Literal["open", "new"]
    leave_status: CaseStatus = "paused"
    case_id: int | None = None
    plate: str = ""
    customer: str = ""


class CaseDialog(QDialog):
    def __init__(self, cases: CaseManager, switching: bool, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._cases = cases
        self._active = cases.active_case()
        self.choice: CaseChoice | None = None
        self.setWindowTitle(tr("Guardar y cambiar carro") if switching else tr("Caso de taller"))
        self.resize(820, 640 if switching else 460)
        root = QVBoxLayout(self)

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(600)
        self._save_timer.timeout.connect(self._save_details)

        current = Card(tr(f"Caso actual #{self._active.id}") if self._active else tr("Sin caso activo"))
        if self._active is not None:
            form = QFormLayout()
            self.plate = QLineEdit(self._active.plate or "")
            self.customer = QLineEdit(self._active.customer or "")
            self.title_edit = QLineEdit(self._active.title)
            self.title_edit.setPlaceholderText(tr("p. ej. «ruido al frenar», «check engine intermitente»"))
            self.notes = QPlainTextEdit(self._active.notes)
            self.notes.setPlaceholderText(tr("Notas del taller: lo que dijo el cliente, pruebas hechas, piezas…"))
            self.notes.setMinimumHeight(110)
            for edit in (self.plate, self.customer, self.title_edit):
                edit.textChanged.connect(lambda _t: self._save_timer.start())
            self.notes.textChanged.connect(self._save_timer.start)
            vehicle = self._active.vehicle_name or (f"VIN {self._active.vin}" if self._active.vin
                                                    else tr("auto sin identificar (se lee al conectar)"))
            form.addRow(tr("Vehículo"), QLabel(vehicle))
            form.addRow(tr("Placa"), self.plate)
            form.addRow(tr("Cliente"), self.customer)
            form.addRow(tr("Motivo"), self.title_edit)
            form.addRow(tr("Notas"), self.notes)
            current.body.addLayout(form)
            self.saved_label = muted(tr("Se guarda solo."), dim=True)
            current.body.addWidget(self.saved_label)
        else:
            current.body.addWidget(muted(tr("No hay un caso abierto. Al conectar un auto se abre uno para su VIN.")))
        root.addWidget(current)

        self.leave_group = QButtonGroup(self)
        if not switching:
            close = QPushButton(tr("Cerrar"))
            close.clicked.connect(self.accept)
            root.addWidget(close, 0, Qt.AlignmentFlag.AlignRight)
            return

        if self._active is not None:
            leave = QHBoxLayout()
            leave.addWidget(QLabel(tr("Dejar el caso actual:")))
            for status, text in (("paused", tr("en pausa (vuelvo luego)")), ("resolved", tr("resuelto"))):
                radio = QRadioButton(text)
                radio.setProperty("status", status)
                radio.setChecked(status == "paused")
                self.leave_group.addButton(radio)
                leave.addWidget(radio)
            leave.addStretch(1)
            root.addLayout(leave)
            root.addWidget(muted(tr("Al cambiar se detiene la lectura del vLinker y se guarda todo: lecturas de las "
                                    "gráficas (como sesión), métricas, códigos del motor y de módulos, snapshot y "
                                    "chat. La pantalla queda limpia para el otro auto."), dim=True))

        target = Card(tr("Cambiar a"))
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("Buscar por número de caso, VIN, placa o cliente"))
        self.search.textChanged.connect(self._reload)
        target.body.addWidget(self.search)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels([tr("Caso"), tr("Vehículo"), tr("Placa"), tr("Cliente"), tr("Estado"),
                                              tr("Actualizado")])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.doubleClicked.connect(lambda _i: self._open_selected())
        self.table.itemSelectionChanged.connect(self._selection_changed)
        target.body.addWidget(self.table, 1)
        row = QHBoxLayout()
        self.open_button = QPushButton(tr("Abrir caso seleccionado"))
        self.open_button.setObjectName("Primary")
        self.open_button.setEnabled(False)
        self.open_button.clicked.connect(self._open_selected)
        row.addStretch(1)
        row.addWidget(self.open_button)
        target.body.addLayout(row)
        root.addWidget(target, 1)

        new = Card(tr("Nuevo caso"))
        new_row = QHBoxLayout()
        self.new_plate = QLineEdit()
        self.new_plate.setPlaceholderText(tr("Placa (opcional)"))
        self.new_customer = QLineEdit()
        self.new_customer.setPlaceholderText(tr("Cliente o alias (opcional)"))
        new_button = QPushButton(tr("Guardar y empezar caso nuevo"))
        new_button.clicked.connect(self._new_case)
        new_row.addWidget(self.new_plate)
        new_row.addWidget(self.new_customer)
        new_row.addWidget(new_button)
        new.body.addLayout(new_row)
        new.body.addWidget(muted(tr("El VIN se lee solo al conectar el vLinker. Si esa placa o ese VIN ya tienen un caso abierto o en "
                                    "pausa, se retoma ese en vez de duplicarlo."), dim=True))
        root.addWidget(new)

        cancel = QPushButton(tr("Cancelar"))
        cancel.clicked.connect(self.reject)
        root.addWidget(cancel, 0, Qt.AlignmentFlag.AlignRight)
        self._reload()

    # ------------------------------------------------------------------ current case data
    def _save_details(self) -> None:
        if self._active is None:
            return
        self._cases.update_details(self._active.id, plate=self.plate.text(), customer=self.customer.text(),
                                   title=self.title_edit.text())
        self._cases.update_notes(self._active.id, self.notes.toPlainText())
        self.saved_label.setText(tr("Guardado."))

    def done(self, result: int) -> None:
        if self._save_timer.isActive():
            self._save_timer.stop()
            self._save_details()
        super().done(result)

    # ------------------------------------------------------------------ switch
    def _reload(self) -> None:
        query = self.search.text().strip()
        found = self._cases.find(query) if query else self._cases.list_recent_cases(50)
        rows = [c for c in found if self._active is None or c.id != self._active.id]
        self.table.setRowCount(len(rows))
        for i, case in enumerate(rows):
            values = [f"#{case.id}", case.vehicle_name or case.title or (case.vin or tr("sin identificar")),
                      case.plate or "", case.customer or "", tr(CASE_STATUS_LABELS[case.status]),
                      case.updated_at.astimezone().strftime("%Y-%m-%d %H:%M")]
            for j, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setData(Qt.ItemDataRole.UserRole, case.id)
                if j == 1 and case.vin:
                    item.setToolTip(case.vin)
                self.table.setItem(i, j, item)
        self.table.resizeColumnsToContents()
        self._selection_changed()

    def _selection_changed(self) -> None:
        self.open_button.setEnabled(bool(self.table.selectedItems()))

    def _leave_status(self) -> CaseStatus:
        checked = self.leave_group.checkedButton()
        return "resolved" if checked is not None and checked.property("status") == "resolved" else "paused"

    def _open_selected(self) -> None:
        items = self.table.selectedItems()
        if not items:
            return
        self.choice = CaseChoice("open", self._leave_status(), case_id=int(items[0].data(Qt.ItemDataRole.UserRole)))
        self.accept()

    def _new_case(self) -> None:
        self.choice = CaseChoice("new", self._leave_status(), plate=self.new_plate.text(),
                                 customer=self.new_customer.text())
        self.accept()

