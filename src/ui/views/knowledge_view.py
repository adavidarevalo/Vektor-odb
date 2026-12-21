"""Conocimiento técnico del vehículo (Fase 4): notas, mediciones, archivos locales y recalls NHTSA.

La columna «IA» marca notas que viajan sí o sí en el próximo snapshot; además, con
«Adjuntar notas relevantes» el buscador FTS5 agrega las que coinciden con los DTCs y el patrón de
trims del análisis. Las fijadas (📌) se adjuntan siempre.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ...i18n import tr
from ...models.extended import NoteCategory, VehicleNote
from ...models.vehicle import VehicleProfile
from ...services.knowledge_base import KnowledgeBase, KnowledgeError, VehicleKey, category_label
from ...storage.database import Database
from ..state_bridge import SnapshotExtras, TaskRunner
from ..widgets.common import Badge, Card, muted

CATEGORIES: tuple[tuple[NoteCategory, str], ...] = (
    ("note", "Nota"), ("measurement", "Medición"), ("repair", "Reparación"), ("procedure", "Procedimiento"),
    ("pinout", "Pinout"), ("file", "Archivo / manual"), ("bulletin", "Boletín"),
)
COLUMNS = ("IA", "📌", "Tipo", "Título", "Valor", "Alcance", "Fecha", "Fuente")


class KnowledgeView(QWidget):
    status = Signal(str)

    def __init__(self, db: Database, kb: KnowledgeBase, runner: TaskRunner, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Root")
        self._db = db
        self._kb = kb
        self._runner = runner
        self._key: VehicleKey | None = None
        self._notes: list[VehicleNote] = []
        self._selected_for_ai: set[int] = set()
        self._editing: VehicleNote | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(12)
        layout.addWidget(self._build_top())
        # Lista arriba y detalle abajo: así ninguna de las dos se corta a la derecha con el copiloto abierto.
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self._build_list())
        splitter.addWidget(self._build_editor())
        splitter.setSizes([280, 460])
        layout.addWidget(splitter, 1)
        self._set_enabled(False)

    # ------------------------------------------------------------------ construcción
    def _build_top(self) -> Card:
        card = Card("Vehículo")
        self.vehicle_badge = Badge("sin vehículo", "na")
        card.header.addWidget(self.vehicle_badge)
        row = QHBoxLayout()
        self.vehicle_combo = QComboBox()
        self.vehicle_combo.setMinimumWidth(240)
        self.vehicle_combo.currentIndexChanged.connect(self._vehicle_changed)
        row.addWidget(self.vehicle_combo, 1)
        self.recalls_button = QPushButton("Recalls NHTSA")
        self.recalls_button.setToolTip("Descarga los recalls públicos de api.nhtsa.gov por año/marca/modelo")
        self.recalls_button.clicked.connect(self._fetch_recalls)
        row.addWidget(self.recalls_button)
        card.body.addLayout(row)
        row = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Buscar en notas, archivos y boletines (FTS5)…")
        self.search_edit.returnPressed.connect(self.reload)
        row.addWidget(self.search_edit, 1)
        search = QPushButton("Buscar")
        search.clicked.connect(self.reload)
        row.addWidget(search)
        card.body.addLayout(row)
        row2 = QHBoxLayout()
        self.auto_check = QCheckBox("Adjuntar notas relevantes a DTCs/patrón al analizar con IA")
        self.auto_check.setChecked(True)
        row2.addWidget(self.auto_check)
        row2.addStretch(1)
        self.ai_count = muted("", dim=True)
        row2.addWidget(self.ai_count)
        card.body.addLayout(row2)
        return card

    def _build_list(self) -> Card:
        card = Card("Notas, mediciones y boletines")
        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self._selection_changed)
        self.table.cellClicked.connect(lambda _r, _c: self._selection_changed())   # también la fila ya elegida
        self.table.itemChanged.connect(self._item_changed)
        card.body.addWidget(self.table, 1)
        return card

    def _build_editor(self) -> Card:
        card = Card("Detalle")
        form = QFormLayout()
        self.category_combo = QComboBox()
        for value, label in CATEGORIES:
            self.category_combo.addItem(label, value)
        form.addRow("Tipo", self.category_combo)
        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText("p.ej. Compresión cilindros 1-6")
        form.addRow("Título", self.title_edit)
        value_row = QHBoxLayout()
        self.value_spin = QDoubleSpinBox()
        self.value_spin.setRange(-1e9, 1e9)
        self.value_spin.setDecimals(3)
        self.value_spin.setSpecialValueText(" ")
        self.has_value = QCheckBox("valor")
        self.unit_edit = QLineEdit()
        self.unit_edit.setPlaceholderText("psi, V, Ω…")
        self.unit_edit.setMaximumWidth(90)
        value_row.addWidget(self.has_value)
        value_row.addWidget(self.value_spin, 1)
        value_row.addWidget(self.unit_edit)
        form.addRow("Medición", value_row)
        self.tags_edit = QLineEdit()
        self.tags_edit.setPlaceholderText("compresion, vacio, maf")
        form.addRow("Etiquetas", self.tags_edit)
        self.scope_combo = QComboBox()
        self.scope_combo.addItem("Sólo este VIN", "vin")
        self.scope_combo.addItem("Toda la familia (año + marca + modelo)", "model")
        form.addRow("Alcance", self.scope_combo)
        self.pin_check = QCheckBox("Fijar (siempre se adjunta al análisis)")
        form.addRow("", self.pin_check)
        card.body.addLayout(form)
        self.body_edit = QPlainTextEdit()
        self.body_edit.setPlaceholderText("Procedimiento, resultado de la prueba, valores de referencia…")
        card.body.addWidget(self.body_edit, 1)
        self.file_label = QLabel("")
        self.file_label.setObjectName("Dim")
        self.file_label.setWordWrap(True)
        card.body.addWidget(self.file_label)
        buttons = QHBoxLayout()
        self.new_button = QPushButton("Nueva")
        self.new_button.clicked.connect(self._new)
        self.save_button = QPushButton("Guardar")
        self.save_button.setObjectName("Primary")
        self.save_button.clicked.connect(self._save)
        self.file_button = QPushButton("Adjuntar archivo…")
        self.file_button.clicked.connect(self._attach_file)
        self.open_button = QPushButton("Abrir archivo")
        self.open_button.clicked.connect(self._open_file)
        self.delete_button = QPushButton("Eliminar")
        self.delete_button.setObjectName("Danger")
        self.delete_button.clicked.connect(self._delete)
        for b in (self.new_button, self.file_button, self.open_button):
            buttons.addWidget(b)
        buttons.addStretch(1)
        buttons.addWidget(self.delete_button)
        buttons.addWidget(self.save_button)
        card.body.addLayout(buttons)
        card.body.addWidget(muted("Los archivos .txt/.md se indexan para la búsqueda; PDFs e imágenes guardan sólo la "
                                  "ruta. Nada se sube a internet salvo lo que adjuntes a un análisis con IA.",
                                  dim=True))
        return card

    # ------------------------------------------------------------------ vehículo
    def set_vehicles(self, vehicles: list[VehicleProfile], current_vin: str | None) -> None:
        self.vehicle_combo.blockSignals(True)
        self.vehicle_combo.clear()
        for v in vehicles:
            self.vehicle_combo.addItem(f"{v.display_name()}  ·  {v.vin}", v.vin)
        index = self.vehicle_combo.findData(current_vin) if current_vin else (0 if vehicles else -1)
        self.vehicle_combo.setCurrentIndex(max(index, 0) if vehicles else -1)
        self.vehicle_combo.blockSignals(False)
        self._vehicle_changed()

    def refresh_vehicles(self, current_vin: str | None = None) -> None:
        self._runner.run(self._db.list_vehicles,
                         on_done=lambda vs: self.set_vehicles(vs, current_vin or (self._key.vin if self._key else None)))

    def _vehicle_changed(self, _index: int = 0) -> None:
        vin = self.vehicle_combo.currentData()
        vehicle = self._db.get_vehicle(str(vin)) if vin else None
        self._key = VehicleKey.from_vehicle(vehicle) if vehicle else None
        self._selected_for_ai.clear()
        if self._key is None:
            self.vehicle_badge.set_state("na", "sin vehículo")
        else:
            self.vehicle_badge.set_state("info", self._key.describe())
        self._set_enabled(self._key is not None)
        self._new()
        self.reload()

    def _set_enabled(self, enabled: bool) -> None:
        for w in (self.save_button, self.file_button, self.new_button, self.recalls_button, self.search_edit):
            w.setEnabled(enabled)

    # ------------------------------------------------------------------ lista
    def reload(self) -> None:
        key = self._key
        if key is None:
            self._fill([])
            return
        text = self.search_edit.text().strip()

        def work() -> list[VehicleNote]:
            return self._kb.search(key, text, 200) if text else self._kb.list_notes(key)

        self._runner.run(work, on_done=self._fill, on_error=lambda exc: self.status.emit(f"Búsqueda: {exc}"))

    def _fill(self, notes: list[VehicleNote]) -> None:
        self._notes = notes
        self.table.blockSignals(True)
        self.table.clearSelection()                       # la lista cambió: ninguna fila queda «pegada»
        self.table.setCurrentCell(-1, -1)
        self.table.setRowCount(len(notes))
        for row, n in enumerate(notes):
            check = QTableWidgetItem()
            check.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            check.setCheckState(Qt.CheckState.Checked if n.id in self._selected_for_ai else Qt.CheckState.Unchecked)
            check.setToolTip("Adjuntar al próximo análisis con IA")
            self.table.setItem(row, 0, check)
            value = "" if n.value is None else f"{n.value:g} {n.unit or ''}".strip()
            scope = "este VIN" if n.vin else f"{n.year or ''} {n.make or ''} {n.model or ''}".strip()
            texts = ["📌" if n.pinned else "", category_label(n.category), n.title, value, scope,
                     n.created_at.astimezone().strftime("%Y-%m-%d"), "NHTSA" if n.source == "nhtsa" else "técnico"]
            for col, text in enumerate(texts, 1):
                self.table.setItem(row, col, QTableWidgetItem(text))
        self.table.blockSignals(False)
        self._update_ai_count()

    def _item_changed(self, item: QTableWidgetItem) -> None:
        if item.column() != 0 or item.row() >= len(self._notes):
            return
        note_id = self._notes[item.row()].id
        if note_id is None:
            return
        if item.checkState() == Qt.CheckState.Checked:
            self._selected_for_ai.add(note_id)
        else:
            self._selected_for_ai.discard(note_id)
        self._update_ai_count()

    def _update_ai_count(self) -> None:
        pinned = sum(1 for n in self._notes if n.pinned)
        self.ai_count.setText(f"Para la IA: {len(self._selected_for_ai)} seleccionadas · {pinned} fijadas"
                              + (" · + relevantes automáticas" if self.auto_check.isChecked() else ""))

    def _selection_changed(self) -> None:
        row = self.table.currentRow()
        if 0 <= row < len(self._notes):
            self._load(self._notes[row])

    # ------------------------------------------------------------------ editor
    def _new(self) -> None:
        self._editing = None
        self.title_edit.clear()
        self.body_edit.clear()
        self.unit_edit.clear()
        self.tags_edit.clear()
        self.has_value.setChecked(False)
        self.value_spin.setValue(0.0)
        self.pin_check.setChecked(False)
        self.category_combo.setCurrentIndex(0)
        self.scope_combo.setCurrentIndex(0)
        self.file_label.setText("")
        self.delete_button.setEnabled(False)
        self.open_button.setEnabled(False)

    def _load(self, note: VehicleNote) -> None:
        self._editing = note
        self.category_combo.setCurrentIndex(max(0, self.category_combo.findData(note.category)))
        self.title_edit.setText(note.title)
        self.body_edit.setPlainText(note.body)
        self.has_value.setChecked(note.value is not None)
        self.value_spin.setValue(note.value or 0.0)
        self.unit_edit.setText(note.unit or "")
        self.tags_edit.setText(", ".join(note.tags))
        self.scope_combo.setCurrentIndex(0 if note.vin else 1)
        self.pin_check.setChecked(note.pinned)
        self.file_label.setText(f"Archivo: {note.file_path}" if note.file_path else "")
        self.delete_button.setEnabled(True)
        self.open_button.setEnabled(bool(note.file_path))

    def _save(self) -> None:
        key = self._key
        if key is None:
            return
        title = self.title_edit.text().strip()
        if not title:
            self.status.emit("La nota necesita un título")
            return
        category: NoteCategory = self.category_combo.currentData()
        value = self.value_spin.value() if self.has_value.isChecked() else None
        unit = self.unit_edit.text().strip() or None
        tags = [t.strip() for t in self.tags_edit.text().split(",") if t.strip()]
        scope = str(self.scope_combo.currentData())
        body = self.body_edit.toPlainText()
        pinned = self.pin_check.isChecked()
        editing = self._editing

        def work() -> VehicleNote:
            if editing is None:
                return self._kb.add(key, title, body, category, value, unit, tags, pinned, scope)
            updated = editing.model_copy(update={
                "title": title, "body": body, "category": category, "value": value, "unit": unit,
                "tags": [t.lower() for t in tags], "pinned": pinned,
                "vin": key.vin if scope == "vin" else None})
            return self._kb.update(updated)

        def done(note: VehicleNote) -> None:
            self.status.emit(tr("Nota #{0} guardada").format(note.id))
            self._new()                                   # formulario limpio para la siguiente nota
            self.reload()

        self._runner.run(work, on_done=done, on_error=lambda exc: self._warn("No se pudo guardar", str(exc)))

    def _delete(self) -> None:
        note = self._editing
        if note is None or note.id is None:
            return
        answer = QMessageBox.question(self, "Eliminar nota", f"¿Eliminar «{note.title}»? No se puede deshacer.")
        if answer != QMessageBox.StandardButton.Yes:
            return
        note_id = note.id
        self._selected_for_ai.discard(note_id)
        def done(_deleted: bool) -> None:
            self.status.emit(tr("Nota eliminada"))
            self._new()
            self.reload()

        self._runner.run(lambda: self._kb.delete(note_id), on_done=done,
                         on_error=lambda exc: self._warn("No se pudo eliminar", str(exc)))

    def _attach_file(self) -> None:
        key = self._key
        if key is None:
            return
        path, _ = QFileDialog.getOpenFileName(self, "Adjuntar manual / procedimiento", str(Path.home()),
                                              "Documentos (*.pdf *.txt *.md *.png *.jpg *.csv);;Todos (*)")
        if not path:
            return
        scope = str(self.scope_combo.currentData())
        title = self.title_edit.text().strip() or None
        body = self.body_edit.toPlainText()
        def done(note: VehicleNote) -> None:
            self.status.emit(f"Archivo registrado como nota #{note.id}")
            self.reload()

        self._runner.run(lambda: self._kb.add_file(key, Path(path), title, body, scope), on_done=done,
                         on_error=lambda exc: self._warn("No se pudo adjuntar", str(exc)))

    def _open_file(self) -> None:
        if self._editing and self._editing.file_path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(self._editing.file_path))

    def _fetch_recalls(self) -> None:
        key = self._key
        if key is None:
            return
        self.recalls_button.setEnabled(False)
        self.status.emit("Consultando recalls públicos de NHTSA…")

        def done(result: tuple[int, int]) -> None:
            self.recalls_button.setEnabled(True)
            self.status.emit(f"NHTSA: {result[0]} recalls, {result[1]} nuevos guardados como boletines")
            self.reload()

        def failed(exc: BaseException) -> None:
            self.recalls_button.setEnabled(True)
            self._warn("Recalls NHTSA", str(exc) if isinstance(exc, KnowledgeError) else f"Error: {exc}")

        self._runner.run(lambda: self._kb.fetch_recalls(key), on_done=done, on_error=failed)

    def _warn(self, title: str, text: str) -> None:
        self.status.emit(f"{title}: {text}")
        QMessageBox.warning(self, title, text)

    # ------------------------------------------------------------------ para el snapshot
    def extras(self) -> SnapshotExtras:
        return SnapshotExtras(note_ids=sorted(self._selected_for_ai), auto_notes=self.auto_check.isChecked())
