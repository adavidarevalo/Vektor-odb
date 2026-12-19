"""Adaptador de Anthropic Claude para el copiloto (SDK oficial `anthropic`, streaming).

Usa salida estructurada con JSON Schema (`output_config.format`) para la `DiagnosticCard`,
caché de prompt y el fallback del lado del servidor ante rechazos de los clasificadores.
El historial se re-envía con los bloques exactos que devolvió la API (incluido thinking).
"""

from __future__ import annotations

from typing import Any, cast

import anthropic

from ..config import PROVIDER_DEFAULTS, AIConfig, AIProviderName
from ..storage.database import Database
from .base_provider import (
    AIOfflineError,
    AIRequestError,
    BaseAIProvider,
    CompletionResult,
    Message,
    TextCallback,
)
from .prompts import DIAGNOSTIC_CARD_SCHEMA, SYSTEM_PROMPT, localized

_REPLAY_DROP_BEFORE_FALLBACK = {"thinking", "redacted_thinking", "tool_use", "server_tool_use"}


def sanitize_for_replay(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Tras un fallback a mitad de respuesta, la API pide omitir thinking/tool_use previos al
    último bloque `fallback` (que se conserva en su posición). Sin fallback, todo queda igual."""
    last_fallback = max((i for i, b in enumerate(blocks) if b.get("type") == "fallback"), default=-1)
    if last_fallback < 0:
        return blocks
    return [b for i, b in enumerate(blocks) if i >= last_fallback or b.get("type") not in _REPLAY_DROP_BEFORE_FALLBACK]



def _for_claude(messages: list[Message]) -> list[Message]:
    """Los turnos escritos por otros proveedores son bloques de texto: Claude los acepta tal cual.
    Sólo se descartan bloques vacíos (la API rechaza `text` vacío)."""
    out: list[Message] = []
    for m in messages:
        blocks = m["content"] if isinstance(m["content"], list) else [{"type": "text", "text": str(m["content"])}]
        blocks = [b for b in blocks if not (b.get("type") == "text" and not str(b.get("text", "")).strip())]
        # Fotos: bloque neutro {"type": "image", "media_type", "data"} → bloque image de la API de Anthropic.
        blocks = [{"type": "image", "source": {"type": "base64", "media_type": b["media_type"], "data": b["data"]}}
                  if b.get("type") == "image" and "data" in b else b for b in blocks]
        out.append({"role": m["role"], "content": sanitize_for_replay(blocks) or [{"type": "text", "text": "…"}]})
    return out


# ============================================================================ Claude real
class ClaudeClient(BaseAIProvider):
    provider: AIProviderName = "claude"

    def __init__(self, api_key: str, db: Database, config: AIConfig, force_offline: bool = False,
                 model: str | None = None, base_url: str | None = None) -> None:
        super().__init__(db, config, force_offline)
        self.model_name = model or config.model
        self.base_url = (base_url or PROVIDER_DEFAULTS["claude"].base_url).rstrip("/")
        self._client = anthropic.Anthropic(api_key=api_key, base_url=self.base_url, max_retries=config.max_retries,
                                           timeout=config.timeout_s)

    def check_connection(self) -> str:
        try:
            model = self._client.models.retrieve(self.model_name)
        except anthropic.APIConnectionError as exc:
            raise AIOfflineError(f"Sin conexión con la API de Anthropic: {exc}") from exc
        except anthropic.AuthenticationError as exc:
            raise AIRequestError("Anthropic rechazó la API key (inválida o revocada).") from exc
        except anthropic.NotFoundError as exc:
            raise AIRequestError(f"Anthropic no reconoce el modelo «{self.model_name}».") from exc
        except anthropic.APIStatusError as exc:
            raise AIRequestError(f"Error de la API de Anthropic (HTTP {exc.status_code}): {exc.message}") from exc
        return f"Key válida · modelo {model.id} disponible"

    def _stream(self, messages: list[Message], structured: bool, on_text: TextCallback) -> CompletionResult:
        output_config: dict[str, Any] = {"effort": self._config.effort}
        if structured:
            output_config["format"] = {"type": "json_schema", "schema": DIAGNOSTIC_CARD_SCHEMA}
        try:
            # Fallback del lado del servidor: si un clasificador de seguridad rechaza la petición
            # (falso positivo), la API la re-ejecuta en el modelo adecuado dentro de la misma llamada.
            with self._client.beta.messages.stream(
                model=self.model_name,
                max_tokens=self._config.max_tokens,
                system=localized(SYSTEM_PROMPT),
                messages=cast(Any, _for_claude(messages)),
                output_config=cast(Any, output_config),
                cache_control={"type": "ephemeral"},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            ) as stream:
                for text in stream.text_stream:
                    on_text(text)
                final = stream.get_final_message()
        except anthropic.APIConnectionError as exc:  # incluye APITimeoutError (DNS, sin red, timeout)
            raise AIOfflineError(f"Sin conexión con la API de Anthropic: {exc}") from exc
        except anthropic.AuthenticationError as exc:
            raise AIRequestError(
                "Anthropic rechazó la API key (inválida o revocada). Actualízala con `vektor config --set-claude-key`."
            ) from exc
        except anthropic.PermissionDeniedError as exc:
            raise AIRequestError(f"La API key no tiene permiso para este modelo: {exc.message}") from exc
        except anthropic.RateLimitError as exc:
            raise AIRequestError("Claude: límite de uso o cuota alcanzado tras reintentos; espera un momento o revisa el saldo de la cuenta.") from exc
        except anthropic.APIStatusError as exc:
            if exc.status_code >= 500:
                raise AIOfflineError(f"La API de Anthropic no está disponible ahora (HTTP {exc.status_code})") from exc
            raise AIRequestError(f"Error de la API de Anthropic (HTTP {exc.status_code}): {exc.message}") from exc

        if final.stop_reason == "refusal":
            raise AIRequestError("El modelo declinó responder esta consulta (stop_reason=refusal).")
        if final.stop_reason == "max_tokens":
            raise AIRequestError("La respuesta se truncó por max_tokens; repite la consulta.")
        blocks = [cast(dict[str, Any], b.to_dict()) for b in final.content]
        text = "".join(b.text for b in final.content if b.type == "text")
        return CompletionResult(
            text=text, content=sanitize_for_replay(blocks), model=final.model,
            input_tokens=final.usage.input_tokens, output_tokens=final.usage.output_tokens,
        )
