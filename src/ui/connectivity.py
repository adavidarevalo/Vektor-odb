"""¿Hay internet? Estado de la red y bloqueo de las funciones que lo necesitan.

La app funciona entera sin internet (diagnóstico, grabación, sesiones, conocimiento, perfiles guardados). Sólo
unas pocas funciones salen a la red: consultas a NHTSA, descarga de perfiles de OBDb, probar una API key y
sincronizar la cola del copiloto. Esas se registran en :class:`OnlineGate`: sin internet se ven
desactivadas y, si se pulsan, muestran el aviso «Conexión a internet requerida» en vez de fallar.

El estado viene de Qt (``QNetworkInformation``: NetworkManager en Ubuntu), que lo sabe sin hacer ninguna
petición. Si el sistema no informa (backend ausente o estado desconocido) se asume que hay red y cada
función sigue manejando su propio error, como antes.
"""

from __future__ import annotations

import logging

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtNetwork import QNetworkInformation
from PySide6.QtWidgets import QAbstractButton, QMessageBox, QWidget

from ..i18n import tr

log = logging.getLogger(__name__)

OFFLINE_TOOLTIP = "Requiere conexión a internet"


class Connectivity(QObject):
    """Estado de la conexión a internet; emite ``changed(online)`` cuando cambia."""

    changed = Signal(bool)

    def __init__(self, parent: QObject | None = None, force_offline: bool = False) -> None:
        super().__init__(parent)
        self._override: bool | None = False if force_offline else None
        self._info: QNetworkInformation | None = None
        try:
            if QNetworkInformation.loadBackendByFeatures(QNetworkInformation.Feature.Reachability):
                self._info = QNetworkInformation.instance()
        except (RuntimeError, AttributeError):             # pragma: no cover - depende del sistema
            log.info("Sin información de red del sistema: se asume que hay internet")
        if self._info is not None:
            self._info.reachabilityChanged.connect(lambda _r: self._emit())
        self._last = self.online
        # Red de seguridad por si el sistema no avisa un cambio: relee el estado local (sin tráfico de red).
        self._poll = QTimer(self)
        self._poll.setInterval(2000)
        self._poll.timeout.connect(self._emit)
        self._poll.start()

    @property
    def online(self) -> bool:
        if self._override is not None:
            return self._override
        if self._info is None:
            return True
        reach = self._info.reachability()
        if reach == QNetworkInformation.Reachability.Unknown:
            return True
        return reach == QNetworkInformation.Reachability.Online

    @property
    def backend(self) -> str:
        return self._info.backendName() if self._info is not None else "ninguno"

    def set_override(self, online: bool | None) -> None:
        """Fuerza el estado (``--no-internet`` y pruebas); ``None`` vuelve a lo que diga el sistema."""
        self._override = online
        self._emit()

    def _emit(self) -> None:
        now = self.online
        if now != self._last:
            self._last = now
            log.info("Internet %s", "disponible" if now else "no disponible")
            self.changed.emit(now)


def show_offline_popup(parent: QWidget | None, feature: str) -> None:
    QMessageBox.information(
        parent, tr("Conexión a internet requerida"),
        tr("«{0}» necesita conexión a internet.").format(tr(feature)) + "\n\n" + tr(
            "Conéctate a una red y vuelve a intentarlo. Mientras tanto la app sigue funcionando sin internet: "
            "diagnóstico, grabación, sesiones, módulos, conocimiento y todo lo guardado."))


class OnlineGate(QObject):
    """Desactiva (a la vista) los controles que necesitan internet y, si se pulsan sin conexión, muestra el
    aviso en lugar de ejecutar la acción. No usa ``setEnabled(False)``: un botón desactivado no recibe el
    clic y no podría explicar por qué no funciona; además, cada vista sigue controlando su propio
    ``enabled`` (p. ej. «sin auto conectado») sin pisarse con este bloqueo."""

    def __init__(self, connectivity: Connectivity, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.connectivity = connectivity
        self._widgets: dict[QWidget, tuple[str, str]] = {}      # widget → (función, tooltip original)
        connectivity.changed.connect(lambda _online: self.refresh())

    def register(self, widget: QWidget, feature: str) -> None:
        self._widgets[widget] = (feature, widget.toolTip())
        widget.installEventFilter(self)
        widget.destroyed.connect(lambda _=None, w=widget: self._widgets.pop(w, None))
        self._apply(widget)

    def blocked(self, widget: QWidget) -> bool:
        return widget in self._widgets and not self.connectivity.online

    def refresh(self) -> None:
        for widget in list(self._widgets):
            self._apply(widget)

    def _apply(self, widget: QWidget) -> None:
        _feature, tooltip = self._widgets[widget]
        offline = not self.connectivity.online
        widget.setProperty("needsNet", offline)
        widget.setToolTip(tr(OFFLINE_TOOLTIP) + (f" · {tooltip}" if tooltip else "") if offline else tooltip)
        if isinstance(widget, QAbstractButton):
            widget.setCursor(Qt.CursorShape.ForbiddenCursor if offline else Qt.CursorShape.PointingHandCursor)
        style = widget.style()
        style.unpolish(widget)
        style.polish(widget)
        widget.update()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if not isinstance(watched, QWidget) or watched not in self._widgets or self.connectivity.online:
            return False
        kind = event.type()
        if kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
            return True                                    # sin efecto visual de «presionado»
        if kind == QEvent.Type.MouseButtonRelease and watched.isEnabled():
            show_offline_popup(watched.window(), self._widgets[watched][0])
            return True
        if kind == QEvent.Type.KeyPress and isinstance(event, QKeyEvent) and event.key() in (
                Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if watched.isEnabled():
                show_offline_popup(watched.window(), self._widgets[watched][0])
            return True
        return kind == QEvent.Type.KeyRelease and isinstance(event, QKeyEvent) and event.key() in (
            Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter)
