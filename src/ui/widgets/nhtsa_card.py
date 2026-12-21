"""Tarjeta «Ficha técnica y recalls (NHTSA)» de «Mi auto».

Ficha del VIN (vPIC) y campañas de seguridad por año/marca/modelo, siempre con la aclaración de que los
recalls de la API pública no confirman el estado de ESE VIN. Se carga desde la caché; consulta la red sólo si
la caché venció (o con «Actualizar desde NHTSA») y nunca con --offline ni con el simulador.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QGridLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
)

from ...integrations.nhtsa_client import (
    NHTSAClient,
    NHTSAClientError,
    RecallsResult,
    VinDecodeResult,
)
from ...models.knowledge_context import RECALLS_SCOPE_NOTE
from ...models.vehicle import VehicleProfile
from ...storage.database import Database
from ..state_bridge import TaskRunner
from ..theme import COLORS, STATE_FG, State
from .common import Badge, Card, muted

RECALLS_URL = "https://www.nhtsa.gov/recalls"


@dataclass
class NHTSAData:
    vin: VinDecodeResult | None = None
    vin_error: str | None = None
    recalls: RecallsResult | None = None
    recalls_error: str | None = None


def _join(*parts: Any, sep: str = " · ") -> str:
    return sep.join(str(p) for p in parts if p not in (None, "", []))


def spec_rows(d: dict[str, Any]) -> list[tuple[str, str]]:
    """Ficha vPIC → filas (etiqueta, valor) legibles; sólo las que vPIC conoce."""
    engine = _join(f"{d['displacement_l']:g} L" if d.get("displacement_l") else None,
                   f"{d['cylinders']} cil." if d.get("cylinders") else None, d.get("engine_configuration"),
                   d.get("engine_model"), f"{d['engine_hp']:g} hp" if d.get("engine_hp") else None)
    transmission = _join(d.get("transmission_style"),
                         f"{d['transmission_speeds']} velocidades" if d.get("transmission_speeds") else None)
    rows = [
        ("Vehículo", _join(d.get("year"), d.get("make"), d.get("model"), sep=" ")),
        ("Versión", _join(d.get("trim"), d.get("series"))),
        ("Carrocería", _join(d.get("body_class"), f"{d['doors']} puertas" if d.get("doors") else None)),
        ("Motor", engine),
        ("Combustible", _join(d.get("fuel_type"), d.get("fuel_type_secondary"), d.get("fuel_injection"))),
        ("Turbo / electrificación", _join(d.get("turbo"), d.get("electrification"))),
        ("Transmisión", transmission),
        ("Tracción", d.get("drive_type") or ""),
        ("Planta", _join(d.get("plant_city"), d.get("plant_country"), sep=", ")),
        ("Fabricante", d.get("manufacturer") or ""),
    ]
    return [(k, v) for k, v in rows if v]


def source_text(from_cache: bool, stale: bool, fetched_at: datetime | None, error: str | None) -> tuple[str, State]:
    when = fetched_at.astimezone().strftime("%Y-%m-%d") if fetched_at else "fecha desconocida"
    if not from_cache:
        return f"NHTSA, consultado {when}", "ok"
    if stale:
        return f"copia guardada del {when}, vencida" + (f" ({error})" if error else ""), "warn"
    return f"copia guardada del {when}", "ok"


class NHTSACard(Card):
    status = Signal(str)

    def __init__(self, db: Database, runner: TaskRunner, offline: bool = False,
                 parent: QWidget | None = None) -> None:
        super().__init__("Ficha técnica y recalls (NHTSA)", parent)
        self._db = db
        self._runner = runner
        self.offline = offline            # --offline: nunca a la red
        self.no_internet = False          # sin conexión ahora: se usa la copia; el botón avisa al pulsarlo
        self.simulated = False            # VIN del simulador: sólo caché (salvo «Actualizar»)
        self._vin: str | None = None
        self._profile: VehicleProfile | None = None
        self._loading = False
        self.data = NHTSAData()

        self.badge = Badge("—", "na")
        self.card_header_button = QPushButton("Actualizar desde NHTSA")
        self.card_header_button.setToolTip("Vuelve a consultar vPIC y los recalls aunque la copia guardada esté vigente")
        self.card_header_button.clicked.connect(lambda: self.load(force=True))
        self.header.addWidget(self.badge)
        self.header.addWidget(self.card_header_button)

        self.spec_grid = QGridLayout()
        self.spec_grid.setHorizontalSpacing(18)
        self.spec_grid.setVerticalSpacing(4)
        self.body.addLayout(self.spec_grid)
        self.spec_source = muted("", dim=True)
        self.spec_source.setWordWrap(True)
        self.body.addWidget(self.spec_source)

        self.recalls_title = QLabel("Recalls")
        self.recalls_title.setStyleSheet("font-weight:600;")
        self.body.addWidget(self.recalls_title)
        self.scope_note = QLabel(f"⚠ {RECALLS_SCOPE_NOTE} <a href='{RECALLS_URL}'>nhtsa.gov/recalls</a>")
        self.scope_note.setWordWrap(True)
        self.scope_note.setTextFormat(Qt.TextFormat.RichText)
        self.scope_note.setOpenExternalLinks(True)
        self.scope_note.setStyleSheet(f"color: {COLORS.warn};")
        self.body.addWidget(self.scope_note)
        self.recalls_table = QTableWidget(0, 4)
        self.recalls_table.setHorizontalHeaderLabels(["Campaña", "Fecha", "Componente", "Resumen"])
        self.recalls_table.verticalHeader().hide()
        self.recalls_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.recalls_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        # Texto completo, sin «…»: cada fila mide lo que necesita su resumen con el ancho real de la tabla
        # (ResizeToContents se recalcula cuando cambia el ancho de las columnas).
        self.recalls_table.setWordWrap(True)
        self.recalls_table.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.recalls_table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.recalls_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        rows = self.recalls_table.verticalHeader()
        rows.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        rows.setMinimumSectionSize(30)
        rows.sectionResized.connect(lambda *_: self._fit_table_height())
        header = self.recalls_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        header.setMaximumSectionSize(300)
        header.sectionResized.connect(lambda *_: self._fit_table_height())
        self.body.addWidget(self.recalls_table)
        self.recalls_source = muted("", dim=True)
        self.recalls_source.setWordWrap(True)
        self.body.addWidget(self.recalls_source)
        self._render()

    # ------------------------------------------------------------------ carga
    def set_vehicle(self, vin: str | None, profile: VehicleProfile | None) -> None:
        if vin == self._vin and (profile is None or profile == self._profile):
            return
        self._vin, self._profile = vin, profile
        self.data = NHTSAData()
        self.load()

    def _client(self, network: bool) -> NHTSAClient:
        return NHTSAClient(self._db, offline=not network)

    def load(self, force: bool = False) -> None:
        vin, profile = self._vin, self._profile
        if vin is None or self._loading:
            self._render()
            return
        network = not self.offline and not self.no_internet and (force or not self.simulated)
        self._loading = True
        self.card_header_button.setEnabled(False)
        self.badge.set_state("neutral", "consultando…" if network else "cargando…")

        def work() -> NHTSAData:
            client = self._client(network)
            data = NHTSAData()
            try:
                data.vin = client.decode_vin(vin, profile.year if profile else None, force=force)
            except NHTSAClientError as exc:
                data.vin_error = str(exc)
            decoded = data.vin.decoded if data.vin else {}
            make = decoded.get("make") or (profile.make if profile else None)
            model = decoded.get("model") or (profile.model if profile else None)
            year = decoded.get("year") or (profile.year if profile else None)
            if make and model and year:
                try:
                    data.recalls = client.recalls(make, model, int(year), force=force)
                except NHTSAClientError as exc:
                    data.recalls_error = str(exc)
            else:
                data.recalls_error = "Faltan año, marca o modelo para consultar recalls."
            return data

        def done(data: NHTSAData) -> None:
            self._loading = False
            self.data = data
            self._render()
            if force:
                count = len(data.recalls.items) if data.recalls else 0
                self.status.emit(f"NHTSA: ficha {'actualizada' if data.vin else 'no disponible'}, {count} recall(s)")

        def failed(exc: BaseException) -> None:
            self._loading = False
            self.data = NHTSAData(vin_error=str(exc))
            self._render()

        self._runner.run(work, on_done=done, on_error=failed)

    # ------------------------------------------------------------------ pintar
    def _fit_table_height(self, max_height: int = 420) -> None:
        """Alto justo para que se vean todas las campañas completas (hasta ``max_height``; con más, desplazamiento)."""
        table = self.recalls_table
        rows = sum(table.rowHeight(r) for r in range(table.rowCount())) or table.verticalHeader().minimumSectionSize()
        height = table.horizontalHeader().sizeHint().height() + rows + 2 * table.frameWidth() + 2
        table.setFixedHeight(min(height, max_height))

    def _render(self) -> None:
        self.card_header_button.setEnabled(self._vin is not None and not self.offline and not self._loading)
        if self.offline:
            self.card_header_button.setToolTip("Modo sin conexión (--offline): sólo se muestra la copia guardada")
        while self.spec_grid.count():
            item = self.spec_grid.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.deleteLater()
        data = self.data
        if self._vin is None:
            self.badge.set_state("na", "sin auto")
            self.spec_source.setText("Conecta el auto una vez para ver su ficha técnica.")
        elif data.vin is not None:
            rows = spec_rows(data.vin.decoded)
            for i, (label, value) in enumerate(rows):
                row, col = divmod(i, 2)
                key = QLabel(label)
                key.setStyleSheet(f"color: {COLORS.text_dim};")
                val = QLabel(value)
                val.setWordWrap(True)
                val.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                self.spec_grid.addWidget(key, row, col * 2)
                self.spec_grid.addWidget(val, row, col * 2 + 1)
            text, _state = source_text(data.vin.from_cache, data.vin.stale, data.vin.fetched_at, data.vin.error)
            warnings = f"  ·  Avisos de vPIC: {'; '.join(data.vin.warnings)}" if data.vin.warnings else ""
            self.spec_source.setText(f"vPIC: {text}{warnings}")
        else:
            self.spec_source.setText(f"Ficha no disponible: {data.vin_error or 'sin consultar todavía'}")
        self._render_recalls()

    def _render_recalls(self) -> None:
        result = self.data.recalls
        table = self.recalls_table
        items: list[dict[str, Any]] = result.items if result else []
        table.setRowCount(len(items))
        for r, rec in enumerate(items):
            danger = rec.get("park_it") or rec.get("park_outside")
            summary = rec.get("summary") or ""
            if danger:
                summary = ("⚠ NO CONDUCIR / estacionar afuera según NHTSA. " if rec.get("park_outside") else
                           "⚠ NO CONDUCIR según NHTSA. ") + summary
            cells = [rec.get("campaign") or "", rec.get("report_date") or "", rec.get("component") or "", summary]
            tip = "\n\n".join(x for x in (
                summary,
                f"Consecuencia: {rec['consequence']}" if rec.get("consequence") else "",
                f"Remedio: {rec['remedy']}" if rec.get("remedy") else "",
                "Se repara con actualización remota (OTA)." if rec.get("over_the_air") else "") if x)
            for c, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setToolTip(tip)
                if danger:
                    item.setForeground(QColor(STATE_FG["crit"]))
                table.setItem(r, c, item)
        self._fit_table_height()
        if result is not None:
            self.recalls_title.setText(f"Recalls de {result.model_year} {result.make} {result.model}: {len(items)}")
            text, state = source_text(result.from_cache, result.stale, result.fetched_at, result.error)
            self.recalls_source.setText(f"recallsByVehicle: {text}. Pasa el mouse sobre una campaña para ver la "
                                        "consecuencia y el remedio.")
            badge_state: State = "crit" if any(r.get("park_it") or r.get("park_outside") for r in items) else (
                "warn" if items else "ok")
            self.badge.set_state(badge_state if state == "ok" else "warn",
                                 f"{len(items)} recall(s)" + (" · copia vencida" if result.stale else ""))
        else:
            self.recalls_title.setText("Recalls")
            self.recalls_source.setText(self.data.recalls_error or "")
            if self._vin is not None and not self._loading:
                self.badge.set_state("na", "sin datos")
