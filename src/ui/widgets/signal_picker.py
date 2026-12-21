"""Diálogo «Señales de la gráfica»: elegir qué sensores se grafican en la telemetría en vivo."""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ...i18n import tr
from .multi_series_plot import DEFAULT_SIGNALS, MAX_SIGNALS, O2_PIDS, SignalInfo

GROUP_ORDER = ("Motor", "Mezcla de combustible", "Sensores de oxígeno", "Aire y combustible", "Acelerador",
               "Temperaturas", "Eléctrico", "DIDs del perfil", "Otros")
O2_PRESET = tuple(f"01{pid:02X}" for pid in O2_PIDS) + ("0106", "0107", "0108", "0109")


class SignalPickerDialog(QDialog):
    """Lista agrupada con casillas. Sin conexión muestra todos los PIDs conocidos (el auto dirá cuáles tiene)."""

    def __init__(self, signals: Sequence[SignalInfo], selected: Sequence[str], connected: bool,
                 parent: QWidget | None = None, *, title: str = "Señales de la gráfica",
                 intro: str | None = None, max_count: int = MAX_SIGNALS,
                 presets: Sequence[tuple[str, Sequence[str]]] | None = None) -> None:
        super().__init__(parent)
        self.max_count = max_count
        self.setWindowTitle(tr(title))
        self.resize(520, 640)
        self._signals = list(signals)
        self._items: dict[str, QTreeWidgetItem] = {}
        layout = QVBoxLayout(self)

        intro_label = QLabel(tr(intro or "Elige qué sensores ver en la telemetría en vivo. Cada magnitud se dibuja en su "
                                   "propia escala; los sensores de oxígeno van juntos en un panel de 0 a 1.1 V."))
        intro_label.setWordWrap(True)
        layout.addWidget(intro_label)
        if not connected:
            note = QLabel(tr("Sin auto conectado: se listan todos los PIDs conocidos. Los que el auto no soporte "
                             "aparecerán como N/A."))
            note.setObjectName("Dim")
            note.setWordWrap(True)
            layout.addWidget(note)

        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("Buscar sensor (p. ej. O2, MAF, 010C)"))
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        layout.addWidget(self.search)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels([tr("Señal"), tr("Unidad"), "PID"])
        self.tree.setRootIsDecorated(True)
        self.tree.setUniformRowHeights(True)
        groups: dict[str, QTreeWidgetItem] = {}
        order = {g: i for i, g in enumerate(GROUP_ORDER)}
        chosen = set(selected)
        for info in sorted(self._signals, key=lambda s: (order.get(s.group, 99), s.key)):
            parent_item = groups.get(info.group)
            if parent_item is None:
                parent_item = QTreeWidgetItem([tr(info.group)])
                parent_item.setFlags(Qt.ItemFlag.ItemIsEnabled)
                groups[info.group] = parent_item
                self.tree.addTopLevelItem(parent_item)
            item = QTreeWidgetItem([tr(info.name), info.unit, info.key.removeprefix("X:")])
            item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsSelectable)
            item.setCheckState(0, Qt.CheckState.Checked if info.key in chosen else Qt.CheckState.Unchecked)
            item.setData(0, Qt.ItemDataRole.UserRole, info.key)
            parent_item.addChild(item)
            self._items[info.key] = item
        self.tree.expandAll()
        self.tree.resizeColumnToContents(0)
        self.tree.itemChanged.connect(self._changed)
        layout.addWidget(self.tree, 1)

        preset_row = QHBoxLayout()
        choices: Sequence[tuple[str, Sequence[str]]] = presets if presets is not None else (
            ("Predeterminadas", DEFAULT_SIGNALS), ("Sensores O2 y trims", O2_PRESET), ("Ninguna", ()))
        for label, keys in choices:
            button = QPushButton(tr(label))
            button.clicked.connect(lambda _=False, k=keys: self.set_selection(k))
            preset_row.addWidget(button)
        preset_row.addStretch(1)
        layout.addLayout(preset_row)

        self.count = QLabel()
        self.count.setObjectName("Dim")
        layout.addWidget(self.count)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        # Las elegidas que este auto no tiene se conservan (por si se vuelve a otro auto).
        self._hidden = [k for k in selected if k not in self._items]
        self._changed()

    # ------------------------------------------------------------------
    def set_selection(self, keys: Sequence[str]) -> None:
        wanted = set(keys)
        self.tree.blockSignals(True)
        for key, item in self._items.items():
            item.setCheckState(0, Qt.CheckState.Checked if key in wanted else Qt.CheckState.Unchecked)
        self.tree.blockSignals(False)
        self._hidden = []
        self._changed()

    def selection(self) -> list[str]:
        order = [s.key for s in self._signals]
        checked = [k for k in order if self._items[k].checkState(0) == Qt.CheckState.Checked]
        return checked + [k for k in self._hidden if k not in checked]

    def _changed(self, *_: object) -> None:
        visible = [k for k in self.selection() if k in self._items]
        too_many = len(visible) > self.max_count
        self.count.setText(tr("{0} señal(es) elegida(s)").format(len(visible)) + (
            " — " + tr("máximo {0}: quita algunas").format(self.max_count) if too_many else ""))
        ok = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        if ok is not None:
            ok.setEnabled(not too_many)

    def _filter(self, text: str) -> None:
        needle = text.strip().lower()
        for i in range(self.tree.topLevelItemCount()):
            group = self.tree.topLevelItem(i)
            if group is None:
                continue
            shown = 0
            for j in range(group.childCount()):
                item = group.child(j)
                if item is None:
                    continue
                match = not needle or any(needle in item.text(c).lower() for c in range(3)) or \
                    needle in str(item.data(0, Qt.ItemDataRole.UserRole)).lower()
                item.setHidden(not match)
                shown += match
            group.setHidden(shown == 0)
