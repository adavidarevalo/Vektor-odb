"""Contrato común de los proveedores de IA del copiloto (Claude, DeepSeek, Kimi y el simulado).

Cada adaptador implementa sólo `_stream()`: envía el system prompt automotriz, el historial y el
turno nuevo, emite el texto por `on_text` mientras llega (streaming) y devuelve un
`CompletionResult`. Todo lo demás es común y vive aquí:

  analyze()           primer turno: snapshot + pregunta → `DiagnosticCard` validada; crea la
                      conversación (guardando proveedor y modelo).
  ask()               seguimiento en Markdown con el historial guardado.
  stream_diagnosis()  punto de entrada único hacia el proveedor (aplica --simulate-offline).

Historial: cada mensaje se guarda como lista de bloques `{"type": "text", "text": ...}` (Claude
guarda además sus bloques de thinking). Los adaptadores OpenAI-compatibles se quedan sólo con
los bloques de texto, así una conversación puede continuarse con otro proveedor.

Fotos (multimodal): `analyze()` y `ask()` aceptan `attachments` (fotos ya guardadas en el caso por
MediaService). En el historial cada foto queda como un bloque de referencia
`{"type": "vektor_image", "attachment_id": N, "media_type": ...}` —nunca el base64—; al enviar,
`stream_diagnosis()` lo convierte en un bloque neutro `{"type": "image", "media_type", "data"}` que cada
adaptador traduce a su formato. Si el modelo no tiene visión (`supports_vision == False`) o la foto ya
no está en disco, el bloque se reemplaza por una nota de texto y el resultado trae un aviso
(`CompletionResult.notices`): el chat sigue y la foto queda guardada en el caso. Para no gastar tokens,
sólo viajan como imagen las `MAX_CONTEXT_IMAGES` fotos más recientes de la conversación.

Errores normalizados (los tres proveedores lanzan sólo estos):
  AIUnavailableError  el proveedor seleccionado no tiene API key (IA desactivada; nunca afecta al OBD).
  AIOfflineError      sin red / DNS / timeout / 5xx tras reintentos → la consulta va a la cola offline.
  AIRequestError      la API respondió con error definitivo: 401 key inválida, 402/429 sin saldo o
                      cuota, modelo inexistente, respuesta truncada o que no cumple el esquema.
"""

from __future__ import annotations

import base64
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from ..config import PROVIDER_DEFAULTS, AIConfig, AIProviderName, model_supports_vision
from ..models.diagnostics import DiagnosticCard
from ..models.workshop_case import ChatAttachment
from ..storage.database import Database
from .prompts import analysis_request, follow_up_request, image_instructions

if TYPE_CHECKING:
    from ..services.media_service import MediaService

MAX_CONTEXT_IMAGES = 6

TextCallback = Callable[[str], None]
Message = dict[str, Any]


class AIError(Exception):
    pass


class AIUnavailableError(AIError):
    pass


class AIOfflineError(AIError):
    pass


class AIRequestError(AIError):
    pass


@dataclass(frozen=True)
class ProviderInfo:
    """Metadatos del modelo que atiende la consulta (para la UI, el CLI y la base de datos)."""

    provider: AIProviderName
    label: str
    model: str
    base_url: str
    simulated: bool = False

    @property
    def display(self) -> str:
        return f"{self.label} · {self.model}" + (" (simulado)" if self.simulated else "")


@dataclass
class CompletionResult:
    text: str
    content: list[dict[str, Any]]
    model: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    notices: list[str] = field(default_factory=list)   # avisos para el usuario (p. ej. «este modelo no ve fotos»)


@dataclass
class AnalysisResult:
    conversation_id: int
    card: DiagnosticCard
    completion: CompletionResult


@dataclass
class ChatResult:
    conversation_id: int
    text: str
    completion: CompletionResult


def _no_op(_: str) -> None:
    return None


def text_of(content: Any) -> str:
    """Texto plano de un contenido guardado (lista de bloques o string)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(str(b.get("text", "")) for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


def image_reference(attachment: ChatAttachment) -> dict[str, Any]:
    return {"type": "vektor_image", "attachment_id": attachment.id, "media_type": attachment.mime_type}


def attachment_note(attachment_id: Any, reason: str) -> dict[str, str]:
    return {"type": "text", "text": f"[Foto #{attachment_id} adjunta por el técnico: {reason}]"}


def extract_json_object(text: str) -> str:
    """Quita fences de Markdown o texto alrededor si el modelo los agregó pese al JSON mode."""
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = stripped.split("\n", 1)[1] if "\n" in stripped else ""
        stripped = stripped.rsplit("```", 1)[0]
    start, end = stripped.find("{"), stripped.rfind("}")
    return stripped[start:end + 1] if start >= 0 and end > start else stripped


class BaseAIProvider(ABC):
    """Interfaz común `AIProvider`; la subclase sólo define el transporte (`_stream`)."""

    provider: AIProviderName
    model_name: str
    base_url: str
    simulated: bool = False

    def __init__(self, db: Database, config: AIConfig, force_offline: bool = False) -> None:
        self._db = db
        self._config = config
        self.force_offline = force_offline
        self.media: MediaService | None = None     # lo asigna quien tenga la carpeta de fotos (UI / CLI)
        self.case_id: int | None = None            # caso activo: las conversaciones nuevas se cuelgan de él

    @property
    def supports_vision(self) -> bool:
        """¿El modelo configurado acepta imágenes? Ver `config.model_supports_vision`."""
        return model_supports_vision(self.provider, self.model_name)

    def vision_notice(self, count: int) -> str:
        return (f"{self.info.label} · {self.model_name} no puede ver imágenes: {count} foto(s) quedaron guardadas "
                "en el caso, pero la IA respondió sólo con los datos OBD-II. Para que las analice, usa Claude o un "
                "modelo con visión (DeepSeek Flash, Kimi K3).")

    @property
    def info(self) -> ProviderInfo:
        return ProviderInfo(self.provider, PROVIDER_DEFAULTS[self.provider].label, self.model_name, self.base_url,
                            self.simulated)

    @abstractmethod
    def _stream(self, messages: list[Message], structured: bool, on_text: TextCallback) -> CompletionResult:
        """`messages`: [{"role": "user"|"assistant", "content": [bloques]}]. `structured`: análisis JSON."""

    def check_connection(self) -> str:
        """Prueba de estado sin gastar tokens (lista/consulta de modelos). Lanza los errores normalizados."""
        return "Proveedor simulado: no hay conexión que probar."

    def stream_diagnosis(self, messages: list[Message], structured: bool, on_text: TextCallback = _no_op,
                         attachments: Sequence[ChatAttachment] | None = None) -> CompletionResult:
        """Punto de entrada al proveedor. `attachments` se agregan al último turno del usuario (si no venían
        ya como referencia); luego las referencias se expanden según la visión del modelo."""
        if self.force_offline:
            raise AIOfflineError("Sin conexión (simulada con --simulate-offline)")
        if attachments:
            last = dict(messages[-1])
            content = list(last["content"]) if isinstance(last["content"], list) else [
                {"type": "text", "text": str(last["content"])}]
            present = {b.get("attachment_id") for b in content if isinstance(b, dict)}
            content += [image_reference(a) for a in attachments if a.id not in present]
            last["content"] = content
            messages = [*messages[:-1], last]
        expanded, notices = self._expand_images(messages)
        result = self._stream(expanded, structured, on_text)
        result.notices = [*notices, *result.notices]
        return result

    def _expand_images(self, messages: list[Message]) -> tuple[list[Message], list[str]]:
        """Referencias `vektor_image` → bloques `image` con base64 (o notas de texto si no se pueden enviar)."""
        refs = [b.get("attachment_id") for m in messages if isinstance(m["content"], list)
                for b in m["content"] if isinstance(b, dict) and b.get("type") == "vektor_image"]
        if not refs:
            return messages, []
        recent = set(refs[-MAX_CONTEXT_IMAGES:])
        newest = {b.get("attachment_id") for b in messages[-1]["content"]
                  if isinstance(messages[-1]["content"], list) and isinstance(b, dict)
                  and b.get("type") == "vektor_image"}
        ids = [int(i) for i in set(refs) if isinstance(i, int)]
        stored = {a.id: a for a in self._db.get_attachments(ids)}
        vision = self.supports_vision
        notices: list[str] = []
        missing = 0
        out: list[Message] = []
        for message in messages:
            if not isinstance(message["content"], list):
                out.append(message)
                continue
            blocks: list[dict[str, Any]] = []
            for block in message["content"]:
                if not (isinstance(block, dict) and block.get("type") == "vektor_image"):
                    blocks.append(block)
                    continue
                ident = block.get("attachment_id")
                attachment = stored.get(ident) if isinstance(ident, int) else None
                if not vision:
                    blocks.append(attachment_note(ident, "este modelo no puede verla"))
                elif ident not in recent:
                    blocks.append(attachment_note(ident, "enviada antes en la conversación"))
                elif attachment is None or self.media is None:
                    missing += 1
                    blocks.append(attachment_note(ident, "el archivo ya no está disponible"))
                else:
                    try:
                        data = self.media.read(attachment)
                    except (OSError, ValueError):
                        missing += 1
                        blocks.append(attachment_note(ident, "el archivo ya no está disponible"))
                        continue
                    blocks.append({"type": "image", "media_type": attachment.mime_type,
                                   "data": base64.b64encode(data).decode("ascii"), "attachment_id": ident})
            out.append({**message, "content": blocks})
        if not vision and newest:
            notices.append(self.vision_notice(len(newest)))
        if missing:
            notices.append(f"{missing} foto(s) del historial ya no están en disco y no se enviaron.")
        return out, notices

    def _user_content(self, text: str, attachments: Sequence[ChatAttachment]) -> list[dict[str, Any]]:
        content: list[dict[str, Any]] = [{"type": "text", "text": text}]
        if attachments:
            content.append({"type": "text", "text": image_instructions(len(attachments), self.supports_vision)})
            content += [image_reference(a) for a in attachments]
        return content

    # ------------------------------------------------------------------ análisis inicial
    def analyze(
        self,
        snapshot_json: str,
        *,
        session_id: int | None,
        vin: str | None,
        title: str,
        question: str | None = None,
        on_text: TextCallback = _no_op,
        attachments: Sequence[ChatAttachment] = (),
        case_id: int | None = None,
    ) -> AnalysisResult:
        request_text = analysis_request(snapshot_json, question)
        user_content = self._user_content(request_text, attachments)
        completion = self.stream_diagnosis([{"role": "user", "content": user_content}], True, on_text)
        try:
            card = DiagnosticCard.model_validate_json(extract_json_object(completion.text))
        except ValidationError as exc:
            raise AIRequestError(
                f"La respuesta de {self.info.label} no cumple el esquema DiagnosticCard: {exc.error_count()} errores"
            ) from exc
        card.probable_causes.sort(key=lambda c: c.probability_pct, reverse=True)

        conversation_id = self._db.create_conversation(session_id, vin, completion.model, title, snapshot_json,
                                                       provider=self.provider,
                                                       case_id=case_id if case_id is not None else self.case_id)
        message_id = self._db.add_ai_message(conversation_id, "user", "analysis_request",
                                             question or "(análisis inicial)", user_content)
        self._db.link_attachments([a.id for a in attachments], message_id)
        self._db.add_ai_message(conversation_id, "assistant", "analysis", card.model_dump_json(), completion.content,
                                completion.input_tokens, completion.output_tokens)
        self._db.set_conversation_card(conversation_id, card.model_dump_json())
        return AnalysisResult(conversation_id, card, completion)

    # ------------------------------------------------------------------ seguimiento
    def history(self, conversation_id: int) -> list[Message]:
        return [{"role": msg.role, "content": content} for msg, content in self._db.get_ai_messages(conversation_id)]

    def ask(self, conversation_id: int, question: str, on_text: TextCallback = _no_op,
            attachments: Sequence[ChatAttachment] = ()) -> ChatResult:
        if self._db.get_conversation(conversation_id) is None:
            raise AIRequestError(f"La conversación #{conversation_id} no existe")
        user_content = self._user_content(follow_up_request(question), attachments)
        messages = [*self.history(conversation_id), {"role": "user", "content": user_content}]
        completion = self.stream_diagnosis(messages, False, on_text)
        message_id = self._db.add_ai_message(conversation_id, "user", "question", question, user_content)
        self._db.link_attachments([a.id for a in attachments], message_id)
        self._db.add_ai_message(conversation_id, "assistant", "answer", completion.text, completion.content,
                                completion.input_tokens, completion.output_tokens)
        return ChatResult(conversation_id, completion.text, completion)


# Nombre de la Fase 2, usado por la cola offline y la UI.
DiagnosticCopilot = BaseAIProvider
