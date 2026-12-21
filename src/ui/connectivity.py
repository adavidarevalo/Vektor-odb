"""Is there internet? Network state and blocking of the features that need it.

The whole app works without internet (diagnosis, recording, sessions, knowledge, stored profiles). Only
a few features go out to the network: NHTSA queries, OBDb profile downloads, testing an API key and
syncing the copilot's queue. Those are registered in :class:`OnlineGate`: without internet they look
disabled and, if clicked, show the notice "Conexión a internet requerida" instead of failing.

The state comes from Qt (``QNetworkInformation``: NetworkManager on Ubuntu), which knows it without making any
request. If the system does not report it (missing backend or unknown state) a network is assumed and each
feature keeps handling its own error, as before.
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
    """Internet connection state; emits ``changed(online)`` when it changes."""

    changed = Signal(bool)

    def __init__(self, parent: QObject | None = None, force_offline: bool = False) -> None:
        super().__init__(parent)
        self._override: bool | None = False if force_offline else None
        self._info: QNetworkInformation | None = None
        try:
            if QNetworkInformation.loadBackendByFeatures(QNetworkInformation.Feature.Reachability):
                self._info = QNetworkInformation.instance()
        except (RuntimeError, AttributeError):             # pragma: no cover - depends on the system
            log.info("No network information from the system: assuming there is internet")
        if self._info is not None:
            self._info.reachabilityChanged.connect(lambda _r: self._emit())
        self._last = self.online
        # Safety net in case the system does not announce a change: re-reads the local state (no network traffic).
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
        """Force the state (``--no-internet`` and tests); ``None`` goes back to what the system says."""
        self._override = online
        self._emit()

    def _emit(self) -> None:
        now = self.online
        if now != self._last:
            self._last = now
            log.info("Internet %s", "available" if now else "not available")
            self.changed.emit(now)


def show_offline_popup(parent: QWidget | None, feature: str) -> None:
    QMessageBox.information(
        parent, tr("Conexión a internet requerida"),
        tr("«{0}» necesita conexión a internet.").format(tr(feature)) + "\n\n" + tr(
            "Conéctate a una red y vuelve a intentarlo. Mientras tanto la app sigue funcionando sin internet: "
            "diagnóstico, grabación, sesiones, módulos, conocimiento y todo lo guardado."))


class OnlineGate(QObject):
    """Disables (visually) the controls that need internet and, if clicked while offline, shows the
    notice instead of running the action. It does not use ``setEnabled(False)``: a disabled button gets no
    click and could not explain why it does not work; besides, each view keeps control of its own
    ``enabled`` (e.g. "no car connected") without clashing with this block."""

    def __init__(self, connectivity: Connectivity, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.connectivity = connectivity
        self._widgets: dict[QWidget, tuple[str, str]] = {}      # widget → (feature, original tooltip)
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
            return True                                    # no visual "pressed" effect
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
