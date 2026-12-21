"""Right panel of the AI copilot (Claude, DeepSeek or Kimi).

Activation rule: if the SELECTED provider does not have its API key
(`SettingsService.is_ai_enabled() == False`), the chat and the send button are disabled
with a notice saying which key is missing and an "Ir a Configuración" button; nothing in OBD-II or
recording depends on this panel. The provider selector in the header changes the stored
provider and re-evaluates the rule right away. `--mock-ai` enables it without a key.

Photos: "📎 Foto" button, drag and drop on the panel, or Ctrl+V with an image in the clipboard.
Each photo is saved right away in the active case (MediaService) and stays "pending" until it is
sent with the next question; if the AI has no vision or fails, the photo remains in the case. When a
case is opened, `restore_case()` redraws its chat with the thumbnails.

AI calls run in a TaskRunner; streamed text arrives from that thread into
a locked buffer that a QTimer flushes to the UI every 80 ms.
"""

from __future__ import annotations

import html
import math
import re
import threading
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QDragEnterEvent,
    QDropEvent,
    QFont,
    QGuiApplication,
    QIcon,
    QImage,
    QKeyEvent,
    QKeySequence,
    QPixmap,
    QResizeEvent,
    QTextBlockFormat,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QTextBrowser,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ...ai.base_provider import (
    AIOfflineError,
    AIRequestError,
    AIUnavailableError,
    AnalysisResult,
    BaseAIProvider,
    ChatResult,
)
from ...ai.obd_requests import MAX_ROUNDS, CommandResult, ValidatedRequest, parse_block, results_message, validate_all
from ...ai.offline_queue import FlushReport, OfflineQueue, conversation_title
from ...ai.provider_factory import ProviderFactory, create_provider
from ...analytics.snapshot_builder import to_compact_json
from ...config import AI_PROVIDERS, PROVIDER_DEFAULTS, AIConfig
from ...i18n import tr
from ...models.diagnostics import DiagnosticCard, OBDCommandRequest, TelemetrySnapshot
from ...models.workshop_case import CASE_STATUS_LABELS, CaseState, ChatAttachment
from ...services.case_manager import CaseManager
from ...services.media_service import MediaError, MediaService
from ...services.settings_service import AIStatus, SettingsService
from ...storage.database import Database
from ..connectivity import show_offline_popup
from ..state_bridge import TaskRunner
from ..theme import CHAT_LINE_HEIGHT, CHAT_POINT_SIZE, COLORS, STATE_BG, STATE_FG, State, chat_font
from .common import Badge, Card, muted
from .obd_request_dialog import OBDRequestDialog

# (authorized readings, on finish, on failure): implemented by ObdController.run_ai_requests.
OBDRunner = Callable[[list[ValidatedRequest], Callable[[list[CommandResult]], None],
                      Callable[[BaseException], None]], None]

QUICK_PROMPTS: dict[str, str] = {
    "Analyze Fuel Trims": (
        "Analiza los fuel trims: STFT, LTFT y total por banco, ralentí frente a carga y diferencia entre bancos. "
        "¿Qué patrón indican y qué lo confirmaría?"
    ),
    "Explain Freeze Frame": (
        "Explica el freeze frame: en qué condiciones de operación se registró el DTC y qué sugieren esos valores "
        "sobre la causa."
    ),
    "Pre-Purchase Check": (
        "Evaluación pre-compra: monitores de readiness (¿borrado reciente de códigos?), DTCs permanentes y "
        "pendientes, distancia desde el borrado, salud eléctrica, térmica y de mezcla. Indica riesgos y qué "
        "inspeccionar antes de comprar."
    ),
}

SEVERITY_STATE: dict[str, State] = {"low": "ok", "medium": "warn", "high": "crit", "critical": "crit"}
SEVERITY_TEXT = {"low": "Baja", "medium": "Media", "high": "Alta", "critical": "Crítica"}
SAFE_TEXT: dict[str, tuple[str, State]] = {
    "yes": ("Se puede conducir", "ok"),
    "with_caution": ("Conducir con precaución", "warn"),
    "no": ("No conducir", "crit"),
}
_SUMMARY_RE = re.compile(r'"summary"\s*:\s*"((?:[^"\\]|\\.)*)')


def _e(text: str) -> str:
    return html.escape(text)


def card_html(card: DiagnosticCard) -> str:
    """Structured card → HTML (subset supported by QTextBrowser)."""
    c = COLORS
    sev = SEVERITY_STATE[card.severity]
    safe_text, safe_state = SAFE_TEXT[card.safe_to_drive]

    def chip(text: str, state: State) -> str:
        return (f"<span style='background:{STATE_BG[state]}; color:{STATE_FG[state]}; font-weight:700;'>"
                f"&nbsp;{_e(text)}&nbsp;</span>")

    def section(title: str) -> str:
        return (f"<p style='margin:12px 0 4px 0; color:{c.text_muted}; font-size:8pt; font-weight:700;'>"
                f"{_e(title.upper())}</p>")

    parts = [
        f"<p style='margin:0 0 6px 0; font-size:10.5pt; font-weight:600;'>{_e(card.summary)}</p>",
        (f"<p style='margin:0'>{chip('Severidad ' + SEVERITY_TEXT[card.severity], sev)}&nbsp;&nbsp;"
         f"{chip(safe_text, safe_state)}</p>"),
        section("Causas probables"),
        "<table width='100%' cellspacing='0' cellpadding='4'>",
    ]
    for cause in card.probable_causes:
        pct = max(0, min(100, cause.probability_pct))
        color = c.crit if pct >= 50 else c.warn if pct >= 25 else c.info
        bar = (f"<table cellspacing='0' cellpadding='0' width='100%'><tr>"
               f"<td width='{max(pct, 1)}%' style='background:{color};' height='4'></td>"
               f"<td width='{max(100 - pct, 0)}%' style='background:{c.border};' height='4'></td></tr></table>")
        evidence = "; ".join(cause.supporting_evidence)
        parts.append(
            f"<tr><td width='46' valign='top' style='color:{color}; font-weight:700; font-size:12pt;'>{pct}%</td>"
            f"<td valign='top'><b>{_e(cause.title)}</b>{bar}"
            f"<span style='color:{c.text_muted};'>{_e(cause.technical_justification)}</span>"
            + (f"<br><span style='color:{c.text_dim}; font-size:8.5pt;'>Evidencia: {_e(evidence)}</span>"
               if evidence else "")
            + "</td></tr>"
        )
    parts.append("</table>")

    parts.append(section("Evidencia medida"))
    parts.append("<table width='100%' cellspacing='0' cellpadding='3'>")
    for ev in card.measured_evidence:
        parts.append(
            f"<tr><td valign='top' style='color:{c.ok}; font-family:monospace;'>✓&nbsp;{_e(ev.pid)}</td>"
            f"<td valign='top'>{_e(ev.observation)}<br><span style='color:{c.text_muted};'>"
            f"{_e(ev.interpretation)}</span></td></tr>"
        )
    parts.append("</table>")

    if card.missing_data:
        parts.append(section("Datos faltantes (no disponibles en este auto/captura)"))
        parts.append("<table width='100%' cellspacing='0' cellpadding='3'>")
        for md in card.missing_data:
            parts.append(
                f"<tr><td valign='top' style='color:{c.warn};'>?&nbsp;</td><td valign='top'>"
                f"<b style='color:{c.warn};'>{_e(md.sensor)}</b> — {_e(md.why_it_matters)}<br>"
                f"<span style='color:{c.text_muted};'>Cómo obtenerlo: {_e(md.how_to_obtain)}</span></td></tr>"
            )
        parts.append("</table>")

    parts.append(section("Pruebas físicas recomendadas"))
    for i, test in enumerate(card.physical_tests, 1):
        tools = ", ".join(test.tools)
        parts.append(
            f"<p style='margin:0 0 6px 0;'><b style='color:{c.info};'>{i}. {_e(test.name)}</b><br>"
            f"{_e(test.procedure)}<br><span style='color:{c.ok};'>Esperado:</span> {_e(test.expected_result)}"
            + (f"<br><span style='color:{c.text_dim}; font-size:8.5pt;'>Herramientas: {_e(tools)}</span>"
               if tools else "")
            + "</p>"
        )
    return "".join(parts)


class AutoHeightBrowser(QTextBrowser):
    """QTextBrowser that grows with its content (to stack messages in a QScrollArea).

    With `shrink_to_content` (user bubble) it also shrinks to the width of the text, up to `max_width`.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setOpenExternalLinks(True)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.document().setDocumentMargin(2)
        self.document().contentsChanged.connect(self._fit)
        self.shrink_to_content = False
        self.max_width = 0
        self._fitting = False

    def set_chat_font(self, font: QFont) -> None:
        self.setFont(font)
        self.document().setDefaultFont(font)

    def show_text(self, text: str, is_html: bool = False) -> None:
        if is_html:
            self.setHtml(text)
        else:
            self.setMarkdown(text)
        # Generous line spacing as in Claude Desktop (the Markdown/HTML import does not bring it).
        cursor = QTextCursor(self.document())
        cursor.select(QTextCursor.SelectionType.Document)
        block = QTextBlockFormat()
        block.setLineHeight(CHAT_LINE_HEIGHT, QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
        cursor.mergeBlockFormat(block)
        self._fit()

    def _fit(self) -> None:
        if self._fitting:
            return
        self._fitting = True
        try:
            doc = self.document()
            if self.shrink_to_content and self.max_width > 0:
                doc.setTextWidth(self.max_width)
                width = min(self.max_width, math.ceil(doc.idealWidth() + 2 * doc.documentMargin()) + 2)
                doc.setTextWidth(width)
                self.setFixedWidth(width + 2 * self.frameWidth())
            else:
                doc.setTextWidth(self.viewport().width())
            self.setFixedHeight(int(doc.size().height()) + 6)
        finally:
            self._fitting = False

    def resizeEvent(self, event: object) -> None:
        super().resizeEvent(event)  # type: ignore[arg-type]
        self._fit()


IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
PHOTO_QUESTION = "Revisa la(s) foto(s) adjunta(s) y relaciónalas con los datos del auto."


def _image_paths(urls: list[QUrl]) -> list[str]:
    return [u.toLocalFile() for u in urls if u.isLocalFile() and Path(u.toLocalFile()).suffix.lower() in IMAGE_SUFFIXES]


class ImageViewer(QDialog):
    """Enlarged view of a case photo."""

    def __init__(self, attachment: ChatAttachment, path: Path, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Foto #{attachment.id}" + (f" · {attachment.original_name}" if attachment.original_name
                                                         else ""))
        layout = QVBoxLayout(self)
        image = QLabel()
        image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pixmap = QPixmap(str(path))
        screen = self.screen().availableGeometry() if self.screen() else None
        limit = QSize(int(screen.width() * 0.8), int(screen.height() * 0.75)) if screen else QSize(1200, 800)
        if not pixmap.isNull() and (pixmap.width() > limit.width() or pixmap.height() > limit.height()):
            pixmap = pixmap.scaled(limit, Qt.AspectRatioMode.KeepAspectRatio,
                                   Qt.TransformationMode.SmoothTransformation)
        image.setPixmap(pixmap) if not pixmap.isNull() else image.setText(tr("No se pudo abrir la foto."))
        layout.addWidget(image, 1)
        details = muted(f"{attachment.width}×{attachment.height} px · {attachment.size_bytes / 1024:,.0f} KB · "
                        f"{attachment.mime_type}" + (f"\n{attachment.caption}" if attachment.caption else ""), dim=True)
        layout.addWidget(details)
        close = QPushButton("Cerrar")
        close.clicked.connect(self.accept)
        layout.addWidget(close, 0, Qt.AlignmentFlag.AlignRight)


class Thumbnail(QToolButton):
    """Clickable thumbnail (opens ImageViewer). With `removable`, it shows a ✕ to remove it before sending."""

    removed = Signal(int)

    def __init__(self, attachment: ChatAttachment, media: MediaService | None, size: int = 72,
                 removable: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.attachment = attachment
        self._media = media
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setIconSize(QSize(size, size))
        self.setFixedSize(size + 8, size + 8)
        self.setToolTip(tr(f"Foto #{attachment.id}: clic para ampliar") + (tr(" · clic derecho para quitarla")
                                                                          if removable else ""))
        self._path: Path | None = None
        if media is not None:
            try:
                self._path = media.resolve(attachment.file_path)
            except MediaError:
                self._path = None
        pixmap = QPixmap(str(self._path)) if self._path is not None and self._path.exists() else QPixmap()
        if pixmap.isNull():
            self.setText("🖼")
        else:
            self.setIcon(QIcon(pixmap.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio,
                                             Qt.TransformationMode.SmoothTransformation)))
        self.setStyleSheet(f"QToolButton {{ background:{COLORS.surface}; border:1px solid {COLORS.border}; "
                           "border-radius:6px; }")
        self.clicked.connect(self._open)
        if removable:
            self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            self.customContextMenuRequested.connect(lambda _pos: self.removed.emit(attachment.id))

    def _open(self) -> None:
        if self._path is not None and self._path.exists():
            ImageViewer(self.attachment, self._path, self).exec()


class MessageBubble(QFrame):
    """A chat message with Claude Desktop's format.

    * User: rounded bubble aligned to the right, in sans, up to 85 % of the width.
    * AI: running text without a box, in serif, with the provider and model in a faint line below.
    * Notices, errors and diagnoses (`state` other than "neutral"): card with a colored border and a title.
    """

    USER_WIDTH = 0.85

    def __init__(self, role: str, state: State = "neutral", title: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.role = role
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(4)
        self.browser = AutoHeightBrowser()
        self._user_bubble = role == "user" and state == "neutral"
        if self._user_bubble:
            self.setStyleSheet("MessageBubble { background: transparent; border: none; }")
            if title:
                outer.addWidget(self._caption(title), 0, Qt.AlignmentFlag.AlignRight)
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.addStretch(1)
            bubble = QFrame()
            bubble.setObjectName("UserBubble")
            self._content = QVBoxLayout(bubble)
            self._content.setContentsMargins(14, 8, 14, 8)
            self._content.setSpacing(6)
            self.browser.set_chat_font(chat_font(serif=False))
            self.browser.shrink_to_content = True
            self.browser.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            self._content.addWidget(self.browser, 0, Qt.AlignmentFlag.AlignRight)
            row.addWidget(bubble)
            outer.addLayout(row)
        elif state == "neutral":
            self.setStyleSheet("MessageBubble { background: transparent; border: none; }")
            self._content = outer
            self.browser.set_chat_font(chat_font(serif=True))
            outer.addWidget(self.browser)
            if title:
                outer.addWidget(self._caption(title))
        else:
            border = STATE_FG[state] + "55"
            self.setStyleSheet(f"MessageBubble {{ background:{STATE_BG[state]}; border:1px solid {border}; "
                               "border-radius:12px; }")
            outer.setContentsMargins(14, 10, 14, 10)
            self._content = outer
            head = QLabel(title or ("Tú" if role == "user" else "IA"))
            head.setStyleSheet(f"color:{STATE_FG[state]}; font-size:9pt; font-weight:700; "
                               "background:transparent; border:none;")
            outer.addWidget(head)
            self.browser.set_chat_font(chat_font(serif=False, point_size=CHAT_POINT_SIZE - 1))
            outer.addWidget(self.browser)

    @staticmethod
    def _caption(text: str) -> QLabel:
        label = QLabel(text)
        label.setStyleSheet(f"color:{COLORS.text_dim}; font-size:8.5pt; background:transparent; border:none;")
        return label

    def set_markdown(self, text: str) -> None:
        self.browser.show_text(text)

    def set_html(self, text: str) -> None:
        self.browser.show_text(text, is_html=True)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if self._user_bubble:
            self.browser.max_width = max(120, int(self.width() * self.USER_WIDTH) - 28)
            self.browser._fit()

    def add_attachments(self, attachments: list[ChatAttachment], media: MediaService | None) -> None:
        if not attachments:
            return
        row = QHBoxLayout()
        row.setSpacing(6)
        if self._user_bubble:
            row.addStretch(1)
        for attachment in attachments:
            row.addWidget(Thumbnail(attachment, media))
        if not self._user_bubble:
            row.addStretch(1)
        self._content.addLayout(row)


class CopilotPanel(QFrame):
    READING_WIDTH = 860                   # maximum width of the conversation column (px)
    open_settings = Signal()
    snapshot_requested = Signal(str)      # pending question ("" = attach only)
    queue_changed = Signal(int)           # pending jobs in the offline queue
    provider_changed = Signal(str)        # the user changed provider from the panel
    hide_requested = Signal()             # hide the copilot side bar
    expand_requested = Signal(bool)       # True: the copilot takes the whole window
    case_changed = Signal()               # a case was opened when attaching a photo without an active case

    def __init__(
        self,
        db: Database,
        settings: SettingsService,
        ai_config: AIConfig,
        runner: TaskRunner,
        mock_ai: bool = False,
        simulate_offline: bool = False,
        provider_override: str | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("CopilotPanel")
        self.setMinimumWidth(380)
        self._db = db
        self._settings = settings
        self._ai_config = ai_config
        self._runner = runner
        self._queue = OfflineQueue(db)
        self.mock_ai = mock_ai
        self.simulate_offline = simulate_offline
        # `vektor ui --provider X`: valid for this session until the user chooses another provider.
        self.provider_override = provider_override
        self._status: AIStatus | None = None
        self._copilot: BaseAIProvider | None = None
        self._snapshot: TelemetrySnapshot | None = None
        self._snapshot_json: str | None = None
        self._snapshot_used = False
        self._conversation_id: int | None = None
        self._busy = False
        # Readings requested by the AI: run by the ObdController only if the user authorizes them.
        self._obd_runner: OBDRunner | None = None
        self._obd_connected: Callable[[], bool] = lambda: False
        self._obd_rounds = 0
        self._stream_lock = threading.Lock()
        self._stream_chunks: list[str] = []
        self._stream_text = ""
        self._stream_target: MessageBubble | None = None
        self._stream_structured = False
        self._stream_timer = QTimer(self)
        self._stream_timer.setInterval(80)
        self._stream_timer.timeout.connect(self._flush_stream)
        # Cases and photos: connected by the window through set_case_services().
        self._cases: CaseManager | None = None
        self._media: MediaService | None = None
        self._vin: Callable[[], str | None] = lambda: None
        self._pending: list[ChatAttachment] = []
        self._generation = 0          # goes up when switching car: late answers from the previous case are ignored
        self.setAcceptDrops(True)

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(10)
        head = QHBoxLayout()
        title = QLabel("Copiloto IA")
        title.setStyleSheet("font-size:12pt; font-weight:700;")
        head.addWidget(title)
        self.provider_combo = QComboBox()
        self.provider_combo.setToolTip("Proveedor de IA del copiloto (cada uno usa su propia API key)")
        for name in AI_PROVIDERS:
            self.provider_combo.addItem(PROVIDER_DEFAULTS[name].label, name)
        self.provider_combo.currentIndexChanged.connect(self._provider_selected)
        head.addWidget(self.provider_combo)
        head.addStretch(1)
        self.status_badge = Badge("—", "na")
        head.addWidget(self.status_badge)
        self.expand_button = QPushButton("⇔")
        self.expand_button.setCheckable(True)
        self.expand_button.setFixedWidth(34)
        self.expand_button.setToolTip("Expandir el copiloto a toda la ventana (Ctrl+Shift+E). "
                                      "También puedes arrastrar su borde izquierdo.")
        self.expand_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.expand_button.toggled.connect(self._expand_toggled)
        head.addWidget(self.expand_button)
        hide = QPushButton("✕")
        hide.setFixedWidth(30)
        hide.setToolTip("Ocultar el copiloto (Ctrl+Shift+A lo vuelve a mostrar)")
        hide.setCursor(Qt.CursorShape.PointingHandCursor)
        hide.clicked.connect(self.hide_requested)
        head.addWidget(hide)
        root.addLayout(head)
        self.model_badge = Badge("—", "na")
        model_row = QHBoxLayout()
        model_row.addWidget(self.model_badge)
        model_row.addStretch(1)
        root.addLayout(model_row)

        self.pages = QStackedWidget()
        root.addWidget(self.pages, 1)
        self.pages.addWidget(self._build_disabled_page())
        self.pages.addWidget(self._build_chat_page())
        self.refresh_ai_state()

    def _expand_toggled(self, expanded: bool) -> None:
        self.expand_button.setText("⇥" if expanded else "⇔")
        self.expand_button.setToolTip("Volver al tamaño de barra lateral (Ctrl+Shift+E)" if expanded else
                                      "Expandir el copiloto a toda la ventana (Ctrl+Shift+E). "
                                      "También puedes arrastrar su borde izquierdo.")
        self.expand_requested.emit(expanded)

    def set_expanded(self, expanded: bool) -> None:
        """Reflects the state without emitting again (the window changes it when hiding the copilot)."""
        self.expand_button.blockSignals(True)
        self.expand_button.setChecked(expanded)
        self.expand_button.blockSignals(False)
        self.expand_button.setText("⇥" if expanded else "⇔")

    # ------------------------------------------------------------------ construction
    def _build_disabled_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 24, 0, 0)
        card = Card("IA desactivada")
        self.disabled_text = muted("")
        self.disabled_text.setTextFormat(Qt.TextFormat.RichText)
        card.body.addWidget(self.disabled_text)
        self.go_settings = QPushButton("Ir a Configuración")
        self.go_settings.setObjectName("Primary")
        self.go_settings.clicked.connect(self.open_settings)
        card.body.addWidget(self.go_settings)
        self.other_providers = muted("", dim=True)
        card.body.addWidget(self.other_providers)
        card.body.addWidget(muted("Para probar el flujo sin key ni tokens, abre la app con:\n"
                                  "vektor ui --mock --mock-ai --provider deepseek", dim=True))
        layout.addWidget(card)
        photo = QPushButton("📎 Guardar foto en el caso…")
        photo.setToolTip("Sin IA también puedes guardar fotos en el caso del vehículo; se podrán enviar después.")
        photo.clicked.connect(self._choose_files)
        layout.addWidget(photo, 0, Qt.AlignmentFlag.AlignLeft)
        self.disabled_photo_info = muted("", dim=True)
        layout.addWidget(self.disabled_photo_info)
        disabled_input = QPlainTextEdit()
        self.disabled_input = disabled_input
        disabled_input.setPlaceholderText("Chat desactivado: falta la API key del proveedor seleccionado")
        disabled_input.setEnabled(False)
        disabled_input.setMaximumHeight(70)
        disabled_send = QPushButton("Enviar")
        disabled_send.setEnabled(False)
        layout.addStretch(1)
        layout.addWidget(disabled_input)
        layout.addWidget(disabled_send, 0, Qt.AlignmentFlag.AlignRight)
        return page

    def _build_chat_page(self) -> QWidget:
        # The whole chat (snapshot, conversation and input box) goes in a centered column with a fixed maximum
        # width, as in Claude Desktop: when the copilot is expanded it does not stretch from edge to edge.
        page = QWidget()
        centered = QHBoxLayout(page)
        centered.setContentsMargins(0, 0, 0, 0)
        centered.addStretch(1)
        column = QWidget()
        column.setMaximumWidth(self.READING_WIDTH + 40)
        column.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        centered.addWidget(column, 100)
        centered.addStretch(1)
        layout = QVBoxLayout(column)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        self.snapshot_card = Card("Snapshot adjunto")
        self.snapshot_info = QLabel("")
        self.snapshot_info.setWordWrap(True)
        self.snapshot_info.setObjectName("Muted")
        self.snapshot_card.body.addWidget(self.snapshot_info)
        remove = QPushButton("Quitar")
        remove.clicked.connect(self.clear_snapshot)
        self.snapshot_card.header.addWidget(remove)
        self.snapshot_card.hide()
        layout.addWidget(self.snapshot_card)

        chips = QGridLayout()
        chips.setSpacing(6)
        self.chip_buttons: list[QPushButton] = []
        for index, (label, prompt) in enumerate(QUICK_PROMPTS.items()):
            chip = QPushButton(label)
            chip.setObjectName("Chip")
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setToolTip(prompt)
            chip.clicked.connect(lambda _=False, p=prompt: self.submit(p))
            chips.addWidget(chip, index // 2, index % 2)
            self.chip_buttons.append(chip)
        layout.addLayout(chips)

        self.transcript = QScrollArea()
        self.transcript.setWidgetResizable(True)
        self.transcript.setFrameShape(QFrame.Shape.NoFrame)
        # As in Claude Desktop, the conversation is a centered reading column: when the panel is expanded the
        # text does not stretch from edge to edge.
        holder = QWidget()
        centered = QHBoxLayout(holder)
        centered.setContentsMargins(0, 0, 4, 0)
        centered.addStretch(1)
        column = QWidget()
        column.setMaximumWidth(self.READING_WIDTH)
        column.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.messages = QVBoxLayout(column)
        self.messages.setContentsMargins(4, 4, 4, 4)
        self.messages.setSpacing(18)
        self.messages.addStretch(1)
        centered.addWidget(column, 100)
        centered.addStretch(1)
        self.transcript.setWidget(holder)
        self.transcript.verticalScrollBar().rangeChanged.connect(
            lambda _min, maximum: self.transcript.verticalScrollBar().setValue(maximum))
        layout.addWidget(self.transcript, 1)
        self.empty_hint = muted("Pulsa «Capture Snapshot & Ask AI» o un chip para analizar la telemetría actual. "
                                "Después puedes hacer preguntas de seguimiento.", dim=True)
        self.messages.insertWidget(0, self.empty_hint)

        self.pending_box = QWidget()
        pending_layout = QVBoxLayout(self.pending_box)
        pending_layout.setContentsMargins(0, 0, 0, 0)
        pending_layout.setSpacing(2)
        self.pending_info = muted("", dim=True)
        pending_layout.addWidget(self.pending_info)
        self.pending_row = QHBoxLayout()
        self.pending_row.setSpacing(6)
        pending_layout.addLayout(self.pending_row)
        self.pending_box.hide()
        layout.addWidget(self.pending_box)

        # Rounded input box with the buttons inside, like Claude Desktop's.
        composer = QFrame()
        composer.setObjectName("Composer")
        composer_layout = QVBoxLayout(composer)
        composer_layout.setContentsMargins(12, 10, 10, 8)
        composer_layout.setSpacing(6)
        self.input = QPlainTextEdit()
        self.input.setPlaceholderText("Pregunta sobre el snapshot… (Enter envía · Shift+Enter nueva línea · Ctrl+V pega una foto)")
        self.input.setFont(chat_font(serif=False))
        self.input.setFixedHeight(64)
        self.input.setAcceptDrops(False)          # photos dropped on it are received by the panel
        self.input.installEventFilter(self)
        composer_layout.addWidget(self.input)
        actions = QHBoxLayout()
        self.photo_button = QPushButton("📎 Foto")
        self.photo_button.setToolTip("Adjuntar fotos (JPEG, PNG o WebP). También puedes arrastrarlas aquí o pegarlas "
                                     "con Ctrl+V. Se guardan en el caso del vehículo.")
        self.photo_button.clicked.connect(self._choose_files)
        actions.addWidget(self.photo_button)
        self.queue_label = QLabel("")
        self.queue_label.setObjectName("Dim")
        # The queue text gives up its space to the buttons when the panel is narrow.
        self.queue_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        actions.addWidget(self.queue_label, 1)
        self.sync_button = QPushButton("Sincronizar cola")
        self.sync_button.clicked.connect(self.flush_queue)
        actions.addWidget(self.sync_button)
        self.new_button = QPushButton("Nueva")
        self.new_button.setToolTip("Empezar una conversación nueva")
        self.new_button.clicked.connect(self.new_conversation)
        actions.addWidget(self.new_button)
        self.send_button = QPushButton("Enviar")
        self.send_button.setObjectName("Primary")
        self.send_button.clicked.connect(self._send_clicked)
        actions.addWidget(self.send_button)
        composer_layout.addLayout(actions)
        layout.addWidget(composer)
        return page

    # ------------------------------------------------------------------ AI state
    @property
    def busy(self) -> bool:
        return self._busy

    @property
    def conversation_id(self) -> int | None:
        return self._conversation_id

    @property
    def snapshot_json(self) -> str | None:
        return self._snapshot_json

    @property
    def ai_available(self) -> bool:
        return self._copilot is not None

    @property
    def provider_label(self) -> str:
        return self._copilot.info.label if self._copilot else (self._status.label if self._status else "IA")

    def _provider_selected(self, _index: int) -> None:
        name = self.provider_combo.currentData()
        if not name or self._busy:
            return
        self.provider_override = None

        def done(chosen: str) -> None:
            self.refresh_ai_state()
            self.provider_changed.emit(chosen)

        self._runner.run(lambda: self._settings.set_provider(str(name)), on_done=done)

    def refresh_ai_state(self) -> None:
        """Re-evaluate the selected provider's activation rule (on startup, or when the provider
        or key changes in Settings). Never raises: without a key, the panel is just disabled."""
        self.status_badge.set_state("na", "verificando…")
        override = self.provider_override

        def build() -> tuple[AIStatus, BaseAIProvider | None, list[AIStatus]]:
            status = self._settings.ai_status(override)
            try:
                copilot: BaseAIProvider | None = create_provider(
                    self._settings, self._db, self._ai_config, status.provider, mock=self.mock_ai,
                    force_offline=self.simulate_offline)
            except AIUnavailableError:
                copilot = None
            return status, copilot, self._settings.all_statuses()

        self._runner.run(build, on_done=lambda result: self._set_copilot(*result))

    def _set_copilot(self, status: AIStatus, copilot: BaseAIProvider | None, statuses: list[AIStatus]) -> None:
        self._status = status
        self._copilot = copilot
        self.provider_combo.blockSignals(True)
        self.provider_combo.setCurrentIndex(max(0, self.provider_combo.findData(status.provider)))
        for i, st in enumerate(statuses):
            self.provider_combo.setItemText(i, st.label + ("" if st.enabled or self.mock_ai else "  (sin key)"))
        self.provider_combo.blockSignals(False)
        if copilot is None:
            self.pages.setCurrentIndex(0)
            self.model_badge.set_state("na", f"{status.label}: sin API key")
            self.status_badge.set_state("na", "desactivado")
            self.disabled_text.setText(
                f"El copiloto está desactivado: el proveedor seleccionado es <b>{html.escape(status.label)}</b> y "
                f"falta su API key (<code>{html.escape(PROVIDER_DEFAULTS[status.provider].key_name)}</code>).<br><br>"
                "Todo lo demás funciona igual: conexión con el vLinker FS, lectura de DTCs, gráficas y "
                "grabación de sesiones en SQLite.")
            self.go_settings.setText(f"Configurar key de {status.label}")
            ready = [st.label for st in statuses if st.enabled and st.provider != status.provider]
            self.other_providers.setText(
                f"Ya tienes key de {', '.join(ready)}: elígelo arriba para usarlo." if ready else "")
            self.disabled_input.setPlaceholderText(f"Chat desactivado: configura la API key de {status.label}")
            return
        self.pages.setCurrentIndex(1)
        info = copilot.info
        self.model_badge.set_state("warn" if info.simulated else "info",
                                   f"{info.label} · SIMULADO (--mock-ai)" if info.simulated else info.display)
        self.model_badge.setToolTip(f"{info.base_url} · modelo {info.model}")
        self._set_status("Listo", "ok")
        self.refresh_queue_count()

    def set_internet(self, online: bool) -> None:
        """Without internet the AI cannot be asked (except the simulated one): the buttons look disabled and
        trying to use them shows the notice "Conexión a internet requerida"."""
        self.internet_online = online
        if self.status_badge.text() in ("Listo", "sin internet"):
            self._set_status("Listo", "ok")

    def _blocked_offline(self) -> bool:
        if getattr(self, "internet_online", True) or self.mock_ai:
            return False
        show_offline_popup(self.window(), "Análisis con IA")
        return True

    def _set_status(self, text: str, state: State) -> None:
        if self.simulate_offline and state == "ok":
            text, state = "offline simulado", "warn"
        elif not getattr(self, "internet_online", True) and not self.mock_ai and state == "ok":
            text, state = "sin internet", "warn"
        self.status_badge.set_state(state, text)

    def refresh_queue_count(self) -> None:
        self._runner.run(lambda: len(self._queue.pending()), on_done=self._show_queue_count)

    def _show_queue_count(self, count: int) -> None:
        self.queue_label.setText(f"⏳ {count} consulta(s) en cola offline" if count else "Cola offline vacía")
        self.queue_label.setStyleSheet(f"color:{COLORS.warn if count else COLORS.text_dim};")
        self.sync_button.setEnabled(count > 0 and not self._busy)
        self.queue_changed.emit(count)

    # ------------------------------------------------------------------ snapshot
    def attach_snapshot(self, snapshot: TelemetrySnapshot, question: str = "") -> None:
        self._snapshot = snapshot
        self._snapshot_json = to_compact_json(snapshot)
        self._snapshot_used = False
        v, cap, m = snapshot.vehicle, snapshot.capture, snapshot.metrics
        name = " ".join(str(x) for x in (v.year, v.make, v.model) if x) or "Vehículo"
        dtcs = ", ".join(d.code for d in snapshot.diagnostics.dtcs) or "sin DTCs"
        origin = f"sesión #{cap.session_id}" if cap.source == "session" else "en vivo"
        self.snapshot_info.setText(
            f"<b style='color:{COLORS.text}'>{html.escape(name)}</b> · VIN {html.escape(v.vin or '—')}<br>"
            f"{origin} · {cap.mode} · ventana {m.window_s:,.0f}s · {cap.sample_count} muestras<br>"
            f"Patrón trims: <b>{m.fuel.pattern}</b> · {html.escape(dtcs)} · ≈{len(self._snapshot_json) // 4:,} tokens"
            + self._phase4_line(snapshot)
        )
        self.snapshot_card.show()
        self.input.setFocus()
        if question:
            self.submit(question)

    @staticmethod
    def _phase4_line(snapshot: TelemetrySnapshot) -> str:
        extras = []
        if snapshot.extended:
            extras.append(f"{len(snapshot.extended)} DIDs")
        if snapshot.knowledge:
            extras.append(f"{len(snapshot.knowledge)} notas")
        if snapshot.can is not None:
            extras.append(f"captura CAN ({snapshot.can.frames:,} tramas)")
        if snapshot.comparison is not None:
            c = snapshot.comparison
            extras.append(f"comparación #{c.baseline.session_id}→#{c.test.session_id} ({c.verdict})")
        return f"<br>Contexto: {html.escape(' · '.join(extras))}" if extras else ""

    def clear_snapshot(self) -> None:
        self._snapshot = None
        self._snapshot_json = None
        self.snapshot_card.hide()

    def new_conversation(self) -> None:
        self._conversation_id = None
        self._snapshot_used = False
        while self.messages.count() > 1:
            item = self.messages.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None and widget is not self.empty_hint:
                widget.deleteLater()
        self.messages.insertWidget(0, self.empty_hint)
        self.empty_hint.show()

    # ------------------------------------------------------------------ cases and photos
    def set_case_services(self, cases: CaseManager, media: MediaService, vin: Callable[[], str | None]) -> None:
        self._cases, self._media, self._vin = cases, media, vin

    def _case_id(self) -> int | None:
        """Active case; if there is none, one is opened (with the connected VIN if known)."""
        if self._cases is None:
            return None
        had = self._cases.active_case_id
        case = self._cases.ensure_active(self._vin())
        if had != case.id:
            self.case_changed.emit()
        return case.id

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        # As in Claude Desktop: Enter sends and Shift+Enter inserts a line break (Ctrl+Enter also sends).
        if watched is self.input and event.type() == QEvent.Type.KeyPress and isinstance(event, QKeyEvent) \
                and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                return super().eventFilter(watched, event)
            self._send_clicked()
            return True
        if watched is self.input and event.type() == QEvent.Type.KeyPress and isinstance(event, QKeyEvent) \
                and event.matches(QKeySequence.StandardKey.Paste):
            mime = QGuiApplication.clipboard().mimeData()
            if mime is not None and mime.hasImage():
                image = QGuiApplication.clipboard().image()
                self._store(lambda case_id: [self._require_media().store_qimage(case_id, image)])
                return True
            if mime is not None and mime.hasUrls() and _image_paths(mime.urls()):
                self.attach_files(_image_paths(mime.urls()))
                return True
        return super().eventFilter(watched, event)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        mime = event.mimeData()
        if mime.hasImage() or (mime.hasUrls() and _image_paths(mime.urls())):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        mime = event.mimeData()
        paths = _image_paths(mime.urls()) if mime.hasUrls() else []
        if paths:
            self.attach_files(paths)
        elif mime.hasImage():
            image = QImage(mime.imageData())
            self._store(lambda case_id: [self._require_media().store_qimage(case_id, image)])
        event.acceptProposedAction()

    def _choose_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, tr("Adjuntar fotos"), str(Path.home()),
                                                tr("Imágenes (*.jpg *.jpeg *.png *.webp)"))
        if paths:
            self.attach_files(paths)

    def _require_media(self) -> MediaService:
        if self._media is None:
            raise MediaError("Las fotos no están disponibles en esta ventana.")
        return self._media

    def attach_files(self, paths: list[str]) -> None:
        self._store(lambda case_id: [self._require_media().store_file(case_id, path) for path in paths])

    def _store(self, work: Callable[[int], list[ChatAttachment]]) -> None:
        """Save photos in the active case (worker thread) and leave them pending for the next message."""
        case_id = self._case_id()
        if case_id is None:
            self._photo_error(tr("No hay caso activo para guardar la foto."))
            return

        def run() -> tuple[list[ChatAttachment], list[str]]:
            try:
                return work(case_id), []
            except (MediaError, OSError) as exc:
                return [], [str(exc)]

        self._runner.run(run, on_done=lambda result: self._stored(case_id, *result))

    def _stored(self, case_id: int, attachments: list[ChatAttachment], errors: list[str]) -> None:
        for error in errors:
            self._photo_error(error)
        if not attachments:
            return
        self._pending.extend(attachments)
        self._refresh_pending()
        message = tr(f"{len(attachments)} foto(s) guardada(s) en el caso #{case_id}.")
        if self._copilot is None:
            self.disabled_photo_info.setText(
                message + " " + tr("Se podrán enviar a la IA cuando configures su API key."))
        elif not self._copilot.supports_vision:
            self._set_status(tr("este modelo no ve fotos"), "warn")
            self.pending_info.setText(tr(self._copilot.vision_notice(len(self._pending))))

    def _photo_error(self, text: str) -> None:
        if self._copilot is None:
            self.disabled_photo_info.setText(tr(text))
            return
        self._add_bubble(MessageBubble("assistant", "warn", "No se adjuntó la foto")).set_markdown(text)

    def _refresh_pending(self) -> None:
        while self.pending_row.count():
            item = self.pending_row.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.deleteLater()
        for attachment in self._pending:
            thumb = Thumbnail(attachment, self._media, 48, removable=True)
            thumb.removed.connect(self._discard_pending)
            self.pending_row.addWidget(thumb)
        self.pending_row.addStretch(1)
        vision = self._copilot is None or self._copilot.supports_vision
        self.pending_info.setText(
            tr(f"{len(self._pending)} foto(s) para la próxima pregunta (clic derecho en una para quitarla)")
            if vision or self._copilot is None else tr(self._copilot.vision_notice(len(self._pending))))
        self.pending_box.setVisible(bool(self._pending))

    def _discard_pending(self, attachment_id: int) -> None:
        self._pending = [a for a in self._pending if a.id != attachment_id]
        if self._media is not None:
            media = self._media
            self._runner.run(lambda: media.discard(attachment_id))
        self._refresh_pending()

    def clear_for_switch(self) -> None:
        """Empty the chat when switching car: nothing from the previous car stays in sight or pending."""
        self._generation += 1
        self.new_conversation()
        self.clear_snapshot()
        self._pending = []
        self._refresh_pending()
        self.disabled_photo_info.setText("")

    def restore_case(self, state: CaseState) -> None:
        """Redraw the case's chat (with its photos) to continue where it was left."""
        self.clear_for_switch()
        case = state.case
        info = self._add_bubble(MessageBubble("assistant", "info", case.label))
        lines = [tr(f"Estado: {CASE_STATUS_LABELS[case.status]} · {len(state.session_ids)} sesión(es) · "
                    f"{len(state.conversations)} conversación(es)")]
        checkpoint = case.checkpoint
        if checkpoint is not None and checkpoint.dtcs:
            lines.append(tr(f"Códigos al pausar: {', '.join(checkpoint.dtcs)}"))
        if checkpoint is not None and checkpoint.module_dtcs:
            lines.append(tr("Códigos de otros módulos al pausar:") + "\n\n"
                         + "\n".join(f"- {line}" for line in checkpoint.module_dtcs))
        if checkpoint is not None and checkpoint.session_id is not None:
            count = f" ({checkpoint.sample_count:,} lecturas)" if checkpoint.sample_count else ""
            lines.append(tr(f"Lecturas guardadas en la sesión #{checkpoint.session_id}{count}: ábrela en «Sesiones» "
                            "para ver las gráficas o analizarla."))
        if case.notes.strip():
            lines.append(tr("Notas del taller:") + "\n\n" + case.notes.strip())
        if not state.conversations:
            lines.append(tr("Este caso todavía no tiene chat con la IA."))
        info.set_markdown("\n\n".join(line for line in lines if line) or tr("Caso restaurado."))
        conversation = state.active_conversation
        if conversation is not None:
            self._conversation_id = conversation.conversation.id
            self._snapshot_used = True
            for message in conversation.messages:
                self._render_stored(message.role, message.kind, message.text,
                                    conversation.attachments.get(message.id or -1, []))
        elif checkpoint is not None and checkpoint.snapshot_json:
            try:
                self.attach_snapshot(TelemetrySnapshot.model_validate_json(checkpoint.snapshot_json))
            except ValueError:
                pass
        self._pending = list(state.pending_attachments)
        self._refresh_pending()

    def _render_stored(self, role: str, kind: str, text: str, attachments: list[ChatAttachment]) -> None:
        if role == "user":
            bubble = self._add_bubble(MessageBubble("user"))
            bubble.set_markdown(text)
            bubble.add_attachments(attachments, self._media)
            return
        if kind == "analysis":
            try:
                card = DiagnosticCard.model_validate_json(text)
            except ValueError:
                self._add_bubble(MessageBubble("assistant")).set_markdown(text)
                return
            bubble = MessageBubble("assistant", SEVERITY_STATE[card.severity], tr("Diagnóstico guardado"))
            bubble.set_html(card_html(card))
            self._add_bubble(bubble)
            return
        shown, _requests = parse_block(text)
        self._add_bubble(MessageBubble("assistant")).set_markdown(shown or text)

    def _show_notices(self, notices: list[str]) -> None:
        for notice in notices:
            self._add_bubble(MessageBubble("assistant", "warn", "Aviso")).set_markdown(notice)

    # ------------------------------------------------------------------ sending
    def _send_clicked(self) -> None:
        if self._busy or self._copilot is None:
            return            # the AI is answering: the text stays in the box to be sent later
        if self._blocked_offline():
            return            # no internet: the text stays in the box for when the network is back
        text = self.input.toPlainText().strip()
        if not text and self._pending:
            text = PHOTO_QUESTION
        if text:
            self.input.clear()
            self.submit(text)

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        for widget in (self.send_button, self.sync_button, self.new_button, self.provider_combo, self.photo_button,
                       *self.chip_buttons):
            widget.setEnabled(not busy)
        if not busy:
            self.refresh_queue_count()

    def _add_bubble(self, bubble: MessageBubble) -> MessageBubble:
        self.empty_hint.hide()
        self.messages.insertWidget(self.messages.count() - 1, bubble)
        return bubble

    def _user(self, text: str, attachments: list[ChatAttachment] | None = None) -> None:
        bubble = self._add_bubble(MessageBubble("user"))
        bubble.set_markdown(text)
        bubble.add_attachments(attachments or [], self._media)

    def set_obd_access(self, runner: OBDRunner, is_connected: Callable[[], bool]) -> None:
        self._obd_runner, self._obd_connected = runner, is_connected

    def submit(self, question: str) -> None:
        question = tr(question)          # predefined questions are written in the chosen language
        if self._copilot is None or self._busy or self._blocked_offline():
            return
        self._obd_rounds = 0
        needs_analysis = self._snapshot_json is not None and not self._snapshot_used
        if not needs_analysis and self._conversation_id is None:
            self.snapshot_requested.emit(question)       # the window captures and calls attach_snapshot()
            return
        copilot = self._copilot
        provider = copilot.provider
        photos, self._pending = list(self._pending), []
        self._refresh_pending()
        case_id = self._case_id()
        copilot.media, copilot.case_id = self._media, case_id
        if needs_analysis:
            assert self._snapshot is not None and self._snapshot_json is not None
            snapshot, snapshot_json = self._snapshot, self._snapshot_json
            self._snapshot_used = True
            self._user(question or "Análisis del snapshot adjunto", photos)
            session_id = snapshot.capture.session_id
            session = self._db.get_session(session_id) if session_id else None
            title = conversation_title(snapshot.vehicle.model_dump(), session_id)
            self._start_stream(structured=True)
            self._runner.run(
                lambda: copilot.analyze(snapshot_json, session_id=session_id, vin=session.vin if session else None,
                                        title=title, question=question or None, on_text=self._on_chunk,
                                        attachments=photos, case_id=case_id),
                on_done=self._analysis_done,
                on_error=lambda exc: self._failed(exc, lambda err: self._queue.enqueue_analysis(
                    snapshot_json, session_id, question or None, err, provider, case_id, photos), photos),
            )
        else:
            conversation_id = self._conversation_id
            assert conversation_id is not None
            self._user(question, photos)
            self._start_stream(structured=False)
            session_id = self._snapshot.capture.session_id if self._snapshot else None
            self._runner.run(
                lambda: copilot.ask(conversation_id, question, self._on_chunk, attachments=photos),
                on_done=self._chat_done,
                on_error=lambda exc: self._failed(exc, lambda err: self._queue.enqueue_question(
                    conversation_id, session_id, question, err, provider, case_id, photos), photos),
            )

    # ------------------------------------------------------------------ streaming
    def _start_stream(self, structured: bool) -> None:
        self._set_busy(True)
        self._set_status("analizando…" if structured else "respondiendo…", "info")
        with self._stream_lock:
            self._stream_chunks.clear()
        self._stream_text = ""
        self._stream_structured = structured
        self._stream_target = self._add_bubble(MessageBubble("assistant", title=f"{self.provider_label} · streaming"))
        self._stream_target.set_markdown("_Esperando respuesta…_")
        self._stream_timer.start()

    def _on_chunk(self, chunk: str) -> None:          # TaskRunner thread
        with self._stream_lock:
            self._stream_chunks.append(chunk)

    def _flush_stream(self) -> None:
        with self._stream_lock:
            chunks, self._stream_chunks = self._stream_chunks, []
        if not chunks or self._stream_target is None:
            return
        self._stream_text += "".join(chunks)
        if self._stream_structured:
            match = _SUMMARY_RE.search(self._stream_text)
            summary = match.group(1).replace('\\"', '"') if match else ""
            causes = self._stream_text.count('"probability_pct"')
            self._stream_target.set_markdown(
                f"_Recibiendo tarjeta estructurada… {len(self._stream_text):,} caracteres · {causes} causa(s)_"
                + (f"\n\n**{summary}**" if summary else ""))
        else:
            self._stream_target.set_markdown(self._stream_text)

    def _end_stream(self) -> MessageBubble | None:
        self._stream_timer.stop()
        self._flush_stream()
        target, self._stream_target = self._stream_target, None
        return target

    def _replace_stream(self, bubble: MessageBubble) -> None:
        target = self._end_stream()
        if target is not None:
            index = self.messages.indexOf(target)
            target.deleteLater()
            self.messages.insertWidget(index, bubble)
        else:
            self._add_bubble(bubble)

    def _analysis_done(self, result: AnalysisResult) -> None:
        self._conversation_id = result.conversation_id
        if self._cases is not None:
            self._cases.link_conversation(result.conversation_id)
        bubble = MessageBubble("assistant", SEVERITY_STATE[result.card.severity],
                               f"Diagnóstico · {self.provider_label} · {result.completion.model} · "
                               f"conversación #{result.conversation_id}")
        bubble.set_html(card_html(result.card))
        self._replace_stream(bubble)
        self._show_notices(result.completion.notices)
        self._set_status("Listo", "ok")
        self._set_busy(False)
        self._handle_obd_requests(result.card.obd_requests)

    def _chat_done(self, result: ChatResult) -> None:
        text, requests = parse_block(result.text)
        bubble = MessageBubble("assistant", title=f"{self.provider_label} · {result.completion.model}")
        bubble.set_markdown(text or "_(la IA sólo pidió lecturas)_")
        self._replace_stream(bubble)
        self._show_notices(result.completion.notices)
        self._set_status("Listo", "ok")
        self._set_busy(False)
        self._handle_obd_requests(requests)

    # ------------------------------------------------------------------ readings requested by the AI
    def _authorize(self, requests: list[ValidatedRequest], connected: bool) -> list[ValidatedRequest] | None:
        """Modal dialog: None = "No autorizar"; otherwise the ticked readings (may be an empty list)."""
        dialog = OBDRequestDialog(requests, self.provider_label, connected, self)
        return dialog.authorized() if dialog.exec() == OBDRequestDialog.DialogCode.Accepted else None

    def _handle_obd_requests(self, requests: list[OBDCommandRequest]) -> None:
        if not requests or self._conversation_id is None:
            return
        validated = validate_all(requests)
        blocked = [v for v in validated if not v.allowed]
        listing = "\n".join(f"- `{v.command}`{' @ ' + v.module if v.module else ''} — {v.request.reason}"
                             + ("" if v.allowed else f" _(bloqueado: {v.blocked_reason})_") for v in validated)
        note = self._add_bubble(MessageBubble("assistant", "info", "La IA pide leer el auto"))
        note.set_markdown(listing)
        if self._obd_rounds >= MAX_ROUNDS:
            note.set_markdown(listing + f"\n\n_Se alcanzó el máximo de {MAX_ROUNDS} rondas de lecturas automáticas "
                              "para esta pregunta: pregunta de nuevo si quieres seguir._")
            return
        if not any(v.allowed for v in validated):
            note.set_markdown(listing + "\n\n_Ninguna es una lectura permitida: no se ejecutó nada._")
            return
        connected = self._obd_runner is not None and self._obd_connected()
        generation = self._generation
        authorized = self._authorize(validated, connected)
        if generation != self._generation:          # the car was switched with the dialog open
            return
        if not authorized:
            note.set_markdown(listing + "\n\n**No autorizaste las lecturas:** no se ejecutó nada ni se envió nada "
                              "a la IA." if connected else listing + "\n\n_Adaptador desconectado: no se ejecutó "
                              "nada. Conéctalo y vuelve a preguntar._")
            return
        declined = [v for v in validated if v.allowed and v not in authorized]
        note.set_markdown(listing + f"\n\n**Autorizaste {len(authorized)} lectura(s).** Leyendo el auto…")
        self._set_busy(True)
        self._set_status("leyendo el auto…", "info")
        assert self._obd_runner is not None
        self._obd_runner(authorized, lambda results: self._obd_done(results, declined, blocked), self._obd_failed)

    def _obd_failed(self, exc: BaseException) -> None:
        bubble = self._add_bubble(MessageBubble("assistant", "warn", "No se pudieron leer los datos"))
        bubble.set_markdown(f"{exc}\n\nNo se envió nada a la IA.")
        self._set_status("Listo", "ok")
        self._set_busy(False)

    def _obd_done(self, results: list[CommandResult], declined: list[ValidatedRequest],
                  blocked: list[ValidatedRequest]) -> None:
        self._obd_rounds += 1
        message = results_message(results, declined, blocked)
        shown = "\n".join(f"- `{r.command}`{' @ ' + r.module if r.module else ''}: "
                           + ("; ".join(r.lines) if r.ok else f"_sin dato ({r.error})_") for r in results)
        self._add_bubble(MessageBubble("user", title="Lecturas autorizadas (enviadas a la IA)")).set_markdown(shown)
        copilot, conversation_id = self._copilot, self._conversation_id
        if copilot is None or conversation_id is None:
            self._set_busy(False)
            return
        provider = copilot.provider
        session_id = self._snapshot.capture.session_id if self._snapshot else None
        self._start_stream(structured=False)
        self._runner.run(
            lambda: copilot.ask(conversation_id, message, self._on_chunk),
            on_done=self._chat_done,
            on_error=lambda exc: self._failed(exc, lambda err: self._queue.enqueue_question(
                conversation_id, session_id, message, err, provider)),
        )

    def _failed(self, exc: BaseException, enqueue: Callable[[str], int],
                photos: list[ChatAttachment] | None = None) -> None:
        if isinstance(exc, AIOfflineError):
            error = str(exc)
            self._runner.run(lambda: enqueue(error), on_done=lambda job_id: self._queued(job_id, error))
            return
        if photos:
            # The query was not stored: the photos become pending again (they remain in the case).
            self._pending = photos + [a for a in self._pending if a not in photos]
            self._refresh_pending()
        self._end_stream_with_error(exc)

    def _queued(self, job_id: int, error: str) -> None:
        bubble = MessageBubble("assistant", "warn", "Sin conexión — consulta en cola offline")
        bubble.set_markdown(f"{error}\n\nLa consulta quedó guardada como trabajo **#{job_id}** (pending). "
                            "Se enviará con **Sincronizar cola** cuando vuelva la red.")
        self._replace_stream(bubble)
        self._set_status("offline", "warn")
        self._set_busy(False)

    def _end_stream_with_error(self, exc: BaseException) -> None:
        bubble = MessageBubble("assistant", "crit", "Error del copiloto")
        detail = str(exc) if isinstance(exc, AIRequestError) else f"{exc.__class__.__name__}: {exc}"
        bubble.set_markdown(detail)
        self._replace_stream(bubble)
        self._set_status("error", "crit")
        self._set_busy(False)

    # ------------------------------------------------------------------ offline queue
    def flush_queue(self) -> None:
        if self._busy:
            return
        factory = ProviderFactory(self._settings, self._db, self._ai_config, mock=self.mock_ai,
                                  force_offline=self.simulate_offline)
        self._set_busy(True)
        self._set_status("sincronizando…", "info")
        media = self._media
        self._runner.run(lambda: self._queue.flush(factory, media=media), on_done=self._flushed,
                         on_error=self._end_stream_with_error)

    def _flushed(self, report: FlushReport) -> None:
        for job, result in report.done:
            label = PROVIDER_DEFAULTS[job.provider].label if job.provider in PROVIDER_DEFAULTS else job.provider
            if isinstance(result, AnalysisResult):
                bubble = MessageBubble("assistant", SEVERITY_STATE[result.card.severity],
                                       f"Cola #{job.id} procesada con {label} · conversación #{result.conversation_id}")
                bubble.set_html(card_html(result.card))
                self._conversation_id = result.conversation_id
            else:
                bubble = MessageBubble("assistant", title=f"Cola #{job.id}: {job.question or ''}"[:80])
                bubble.set_markdown(result.text)
            self._add_bubble(bubble)
        for job, error in report.failed:
            self._add_bubble(MessageBubble("assistant", "crit", f"Cola #{job.id} falló")).set_markdown(error)
        for provider, message in report.unavailable.items():
            label = PROVIDER_DEFAULTS[provider].label if provider in PROVIDER_DEFAULTS else provider
            self._add_bubble(MessageBubble("assistant", "warn", f"Trabajos de {label} en espera")).set_markdown(
                message.replace("\n", "  \n"))
        if report.stopped_offline:
            self._set_status("offline", "warn")
            self._add_bubble(MessageBubble("assistant", "warn", "Sigue sin conexión")).set_markdown(
                f"{report.still_pending} trabajo(s) continúan pendientes.")
        else:
            self._set_status("Listo", "ok")
        self._set_busy(False)
