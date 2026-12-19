"""Topología lógica de la red: los módulos del último escaneo agrupados por bus (HS-CAN, MS-CAN).

No es el cableado real del auto (eso sólo lo sabe el diagrama del fabricante): es quién contestó, por qué
bus y en qué estado. Cada módulo es un nodo:

* verde: contestó y no tiene códigos;
* rojo: tiene códigos activos o que encienden un testigo; ámbar: sólo guardados, pendientes o historial;
* gris: contestó pero sus códigos no se pudieron leer, o es un módulo conocido de la marca que no contestó.

Al hacer clic en un nodo se emite ``module_selected(tx, bus)``; la vista de Módulos muestra el detalle y los
botones para releer o borrar sus códigos.
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QMouseEvent, QPainter, QPen, QResizeEvent
from PySide6.QtWidgets import (
    QGraphicsItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsSimpleTextItem,
    QGraphicsView,
    QWidget,
)

from ...i18n import tr
from ...obd.bus_manager import BUSES, BusName
from ...obd.module_scan import BRAND_11BIT, KNOWN_11BIT, KNOWN_29BIT, ModuleScanEntry, ModuleScanResult
from ..theme import COLORS, Fonts

NODE_W, NODE_H = 190.0, 78.0
GAP_X, GAP_Y = 18.0, 26.0
KEY_ROLE = 0          # QGraphicsItem.data(0) = "tx|bus" en los nodos


@dataclass(frozen=True)
class TopologyNode:
    """Un nodo del diagrama: un módulo del escaneo o uno conocido de la marca que no contestó."""

    tx: str
    bus: BusName
    name: str
    protocol: str
    state: str            # "ok" | "crit" | "warn" | "na" | "missing"
    dtcs: int
    detail: str

    @property
    def key(self) -> str:
        return f"{self.tx}|{self.bus}"


def node_state(entry: ModuleScanEntry) -> str:
    if not entry.read_ok:
        return "na"
    if any(d.state == "active" or d.lamp for d in entry.dtcs):
        return "crit"
    return "warn" if entry.dtcs else "ok"


def build_nodes(result: ModuleScanResult, make: str | None = None) -> dict[BusName, list[TopologyNode]]:
    """Nodos por bus, en el orden de las direcciones. Agrega en gris los módulos conocidos de la marca que no
    contestaron en el HS-CAN (sólo nombres de la tabla: no inventa módulos)."""
    out: dict[BusName, list[TopologyNode]] = {bus: [] for bus in result.buses}
    for m in result.modules:
        state = node_state(m)
        counts = {s: sum(1 for d in m.dtcs if d.state == s) for s in ("active", "stored", "pending", "history")}
        detail = ", ".join(f"{n} {label}" for label, n in (("activo(s)", counts["active"]),
                                                          ("guardado(s)", counts["stored"]),
                                                          ("pendiente(s)", counts["pending"]),
                                                          ("historial", counts["history"])) if n)
        if state == "na":
            detail = "contestó, pero no entregó sus códigos"
        elif not m.dtcs:
            detail = "sin códigos"
        out.setdefault(m.bus, []).append(TopologyNode(m.tx, m.bus, m.name, m.protocol, state, len(m.dtcs), detail))
    if "HS-CAN" in out:
        known = KNOWN_29BIT if result.can_bits == 29 else {**KNOWN_11BIT, **BRAND_11BIT.get((make or "").upper(), {})}
        seen = {n.tx for n in out["HS-CAN"]}
        for address, name in known.items():
            tx = f"18DA{address}F1" if result.can_bits == 29 else address
            if tx not in seen:
                out["HS-CAN"].append(TopologyNode(tx, "HS-CAN", name, "—", "missing", 0, "no contestó"))
    order = {"crit": 0, "warn": 1, "na": 2, "ok": 3, "missing": 4}
    for nodes in out.values():
        nodes.sort(key=lambda n: (order[n.state], n.tx))
    return out


_FILL = {"ok": (COLORS.ok_bg, COLORS.ok), "crit": (COLORS.crit_bg, COLORS.crit), "warn": (COLORS.warn_bg, COLORS.warn),
         "na": (COLORS.na_bg, COLORS.na), "missing": (COLORS.bg, COLORS.border_strong)}


class _NodeItem(QGraphicsRectItem):
    def __init__(self, node: TopologyNode, x: float, y: float) -> None:
        super().__init__(QRectF(0, 0, NODE_W, NODE_H))
        self.node = node
        self.setPos(x, y)
        fill, edge = _FILL[node.state]
        self.setBrush(QBrush(QColor(fill)))
        pen = QPen(QColor(edge), 2.0 if node.state != "missing" else 1.0)
        if node.state in ("na", "missing"):
            pen.setStyle(Qt.PenStyle.DashLine)
        self.setPen(pen)
        self.setData(KEY_ROLE, node.key)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, node.state != "missing")
        title = QGraphicsSimpleTextItem(_elide(tr(node.name), 24), self)
        title.setBrush(QBrush(QColor(COLORS.text if node.state != "missing" else COLORS.text_dim)))
        font = QFont(Fonts.ui, 10)
        font.setBold(True)
        title.setFont(font)
        title.setPos(10, 8)
        address = QGraphicsSimpleTextItem(f"{node.tx} · {node.protocol}" if node.protocol != "—" else node.tx, self)
        address.setFont(QFont(Fonts.mono, 9))
        address.setBrush(QBrush(QColor(COLORS.text_muted)))
        address.setPos(10, 30)
        status = QGraphicsSimpleTextItem(_elide(tr(node.detail), 28), self)
        status.setFont(QFont(Fonts.ui, 9))
        status.setBrush(QBrush(QColor(edge if node.state != "missing" else COLORS.text_dim)))
        status.setPos(10, 52)
        if node.dtcs:
            badge = QGraphicsRectItem(QRectF(NODE_W - 34, 8, 26, 20), self)
            badge.setBrush(QBrush(QColor(edge)))
            badge.setPen(QPen(Qt.PenStyle.NoPen))
            count = QGraphicsSimpleTextItem(str(node.dtcs), badge)
            count.setFont(QFont(Fonts.mono, 9, QFont.Weight.Bold))
            count.setBrush(QBrush(QColor(COLORS.bg)))
            count.setPos(NODE_W - 34 + (26 - count.boundingRect().width()) / 2, 10)
        self.setToolTip(f"{tr(node.name)}\n{node.bus} · {node.tx} · {node.protocol}\n{tr(node.detail)}")


def _elide(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1] + "…"


class TopologyView(QGraphicsView):
    """Diagrama de la red del último escaneo. ``module_selected(tx, bus)`` al hacer clic en un módulo."""

    module_selected = Signal(str, str)

    def __init__(self, parent: QWidget | None = None) -> None:
        self._scene = QGraphicsScene()
        super().__init__(self._scene, parent)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setBackgroundBrush(QBrush(QColor(COLORS.surface)))
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.setMinimumHeight(220)
        self.nodes: dict[str, _NodeItem] = {}
        self._result: tuple[ModuleScanResult, str | None] | None = None
        self._per_row = 0
        self.show_message("Escanea los módulos para ver la red.")

    def _columns(self) -> int:
        return max(2, int((self.viewport().width() - 24) // (NODE_W + GAP_X)))

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if self._result is not None and self._columns() != self._per_row:
            selected = [i.node.key for i in self.nodes.values() if i.isSelected()]
            self.set_result(*self._result)
            for key in selected:
                if key in self.nodes:
                    self.nodes[key].setSelected(True)

    def show_message(self, text: str) -> None:
        self._scene.clear()
        self.nodes = {}
        item = self._scene.addSimpleText(tr(text))
        item.setBrush(QBrush(QColor(COLORS.text_muted)))
        item.setPos(16, 16)

    def set_result(self, result: ModuleScanResult, make: str | None = None) -> None:
        self._scene.clear()
        self.nodes = {}
        self._result = (result, make)
        per_row = self._per_row = self._columns()
        groups = build_nodes(result, make)
        y = 12.0
        self._scene.addRect(QRectF(12, y, 180, 34), QPen(QColor(COLORS.accent), 1.5),
                                      QBrush(QColor(COLORS.info_bg)))
        label = self._scene.addSimpleText(tr("vLinker FS · conector OBD"))
        label.setBrush(QBrush(QColor(COLORS.text)))
        label.setPos(24, y + 9)
        adapter_bottom = QPointF(102, y + 34)
        y += 60
        for bus, nodes in groups.items():
            rows = max(1, (len(nodes) + per_row - 1) // per_row)
            line_y = y + 10
            width = 12 + min(len(nodes), per_row) * (NODE_W + GAP_X)
            bus_pen = QPen(QColor(COLORS.accent if bus == "HS-CAN" else "#C084FC"), 3)
            self._scene.addLine(12, line_y, max(width, 420), line_y, bus_pen)
            self._scene.addLine(adapter_bottom.x(), adapter_bottom.y(), adapter_bottom.x(), line_y,
                                QPen(QColor(COLORS.border_strong), 1.5, Qt.PenStyle.DotLine))
            title = self._scene.addSimpleText(f"{bus} · {tr(BUSES[bus].description)}")
            title.setBrush(QBrush(QColor(COLORS.text_muted)))
            title.setFont(QFont(Fonts.ui, 9))
            title.setPos(212, line_y - 20)
            for i, node in enumerate(nodes):
                col, row = i % per_row, i // per_row
                x = 12 + col * (NODE_W + GAP_X)
                ny = line_y + 22 + row * (NODE_H + GAP_Y)
                if row == 0:
                    self._scene.addLine(x + NODE_W / 2, line_y, x + NODE_W / 2, ny, QPen(bus_pen.color(), 1.5))
                item = _NodeItem(node, x, ny)
                self._scene.addItem(item)
                self.nodes[node.key] = item
            if not nodes:
                empty = self._scene.addSimpleText(tr("Ningún módulo contestó en este bus."))
                empty.setBrush(QBrush(QColor(COLORS.text_dim)))
                empty.setPos(12, line_y + 22)
            y = line_y + 22 + rows * (NODE_H + GAP_Y) + 16
        for note in result.notes:
            text = self._scene.addSimpleText("⚠ " + tr(note))
            text.setBrush(QBrush(QColor(COLORS.warn)))
            text.setPos(12, y)
            y += 22
        self._scene.setSceneRect(self._scene.itemsBoundingRect().adjusted(-8, -8, 8, 8))

    def select(self, tx: str, bus: str) -> None:
        self._scene.clearSelection()
        item = self.nodes.get(f"{tx}|{bus}")
        if item is not None:
            item.setSelected(True)
            self.ensureVisible(item)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        item = self.itemAt(event.position().toPoint())
        while item is not None and not isinstance(item, _NodeItem):
            item = item.parentItem()
        super().mousePressEvent(event)
        if isinstance(item, _NodeItem) and item.node.state != "missing":
            self.module_selected.emit(item.node.tx, item.node.bus)
