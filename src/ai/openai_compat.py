"""Transporte común para APIs con formato OpenAI Chat Completions (DeepSeek y Kimi/Moonshot).

Se habla HTTP directo con `httpx` (ya es dependencia del proyecto) en lugar de agregar el SDK
de OpenAI: sólo se usa `POST {base_url}/chat/completions` con `stream=true` (Server-Sent Events).

- Análisis: `response_format={"type": "json_object"}` + esquema y ejemplo en el system prompt
  (estas APIs exigen la palabra "json" y la forma esperada en el prompt). La salida se valida
  igual que la de Claude contra `DiagnosticCard`.
- Modelos con razonamiento: `delta.reasoning_content` NO se muestra ni se guarda; sólo `content`.
- Reintentos con backoff (respetando `Retry-After`) para 429 transitorio, 5xx y cortes de red.
- Normalización de errores: red/timeout/5xx → `AIOfflineError` (cola offline);
  401/403/404/402/429-de-cuota/400 → `AIRequestError` con un mensaje accionable.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

import httpx

from ..config import PROVIDER_DEFAULTS, AIConfig, AIProviderName
from ..storage.database import Database
from .base_provider import (
    AIOfflineError,
    AIRequestError,
    BaseAIProvider,
    CompletionResult,
    Message,
    TextCallback,
    text_of,
)
from .prompts import system_prompt

log = logging.getLogger(__name__)

MAX_RETRY_AFTER_S = 20.0
# Tipos de error 429 que NO se resuelven esperando (saldo/cuota agotados).
_QUOTA_ERROR_TYPES = {"exceeded_current_quota_error", "insufficient_quota", "insufficient_balance"}


class _Retryable(Exception):
    def __init__(self, error: Exception, wait_s: float) -> None:
        super().__init__(str(error))
        self.error = error
        self.wait_s = wait_s


class _BlankJSON(Exception):
    """DeepSeek documenta que en JSON mode `content` puede llegar vacío: se repite una vez."""


def _retry_after(response: httpx.Response, attempt: int) -> float:
    header = response.headers.get("retry-after")
    try:
        if header is not None:
            return min(MAX_RETRY_AFTER_S, max(0.0, float(header)))
    except ValueError:
        pass
    return min(MAX_RETRY_AFTER_S, 1.5 * float(2 ** attempt))


def _error_body(response: httpx.Response) -> tuple[str, str]:
    """(type, message) del cuerpo `{"error": {"type", "message"}}`; tolera cuerpos no-JSON."""
    try:
        payload = response.json()
    except ValueError:
        return "", response.text.strip()[:300]
    error = payload.get("error") if isinstance(payload, dict) else None
    if isinstance(error, dict):
        return str(error.get("type") or error.get("code") or ""), str(error.get("message") or "")
    if isinstance(payload, dict) and "message" in payload:
        return "", str(payload["message"])
    return "", response.text.strip()[:300]


class OpenAICompatibleClient(BaseAIProvider):
    """Adaptador genérico; DeepSeekClient y KimiClient sólo fijan nombre y parámetros propios."""

    # Nombre del parámetro de tope de salida ("max_tokens" en DeepSeek, "max_completion_tokens" en Kimi).
    max_tokens_param = "max_tokens"

    def __init__(
        self,
        provider: AIProviderName,
        api_key: str,
        db: Database,
        config: AIConfig,
        force_offline: bool = False,
        model: str | None = None,
        base_url: str | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        super().__init__(db, config, force_offline)
        spec = PROVIDER_DEFAULTS[provider]
        self.provider = provider
        self.model_name = model or spec.model
        self.base_url = (base_url or spec.base_url).rstrip("/")
        self._spec = spec
        self._api_key = api_key
        # read = tiempo máximo entre trozos del stream (los modelos con razonamiento lo emiten mientras piensan).
        timeout = httpx.Timeout(connect=15.0, read=config.timeout_s, write=60.0, pool=15.0)
        self._http = httpx.Client(timeout=timeout, transport=transport)

    def close(self) -> None:
        self._http.close()

    # ------------------------------------------------------------------ mensajes y cuerpo
    @staticmethod
    def _to_openai(messages: list[Message], structured: bool) -> list[dict[str, Any]]:
        """Texto plano por turno; los turnos con fotos van como lista de partes `text` + `image_url`
        (data URL en base64, el formato que documentan DeepSeek y Kimi)."""
        out: list[dict[str, Any]] = [{"role": "system", "content": system_prompt(json_mode=structured)}]
        for m in messages:
            text = text_of(m["content"]).strip()
            images = [b for b in m["content"] if isinstance(b, dict) and b.get("type") == "image" and "data" in b] \
                if isinstance(m["content"], list) and m["role"] == "user" else []
            if images:
                parts: list[dict[str, Any]] = [{"type": "text", "text": text}] if text else []
                parts += [{"type": "image_url", "image_url": {"url": f"data:{b['media_type']};base64,{b['data']}"}}
                          for b in images]
                out.append({"role": str(m["role"]), "content": parts})
            elif text:
                out.append({"role": str(m["role"]), "content": text})
        return out

    def _payload(self, messages: list[Message], structured: bool) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model_name,
            "messages": self._to_openai(messages, structured),
            "stream": True,
            "stream_options": {"include_usage": True},
            self.max_tokens_param: self._spec.max_output_tokens,
            "reasoning_effort": self._spec.reasoning_effort,
        }
        if structured:
            payload["response_format"] = {"type": "json_object"}
        return payload

    def check_connection(self) -> str:
        """GET {base_url}/models: valida key y endpoint sin consumir tokens."""
        label = self._spec.label
        try:
            response = self._http.get(f"{self.base_url}/models", headers={"Authorization": f"Bearer {self._api_key}"})
        except httpx.HTTPError as exc:
            raise AIOfflineError(f"Sin conexión con la API de {label}: {exc}") from exc
        if response.status_code != 200:
            error = self._status_error(response)
            raise error.error if isinstance(error, _Retryable) else error
        try:
            ids = [str(m.get("id")) for m in response.json().get("data", []) if isinstance(m, dict)]
        except ValueError:
            ids = []
        if ids and self.model_name not in ids:
            return (f"Key válida, pero «{self.model_name}» no aparece entre los modelos de la cuenta "
                    f"({', '.join(ids[:6])}{'…' if len(ids) > 6 else ''}).")
        return f"Key válida · modelo {self.model_name} disponible" + (f" ({len(ids)} modelos)" if ids else "")

    # ------------------------------------------------------------------ transporte
    def _stream(self, messages: list[Message], structured: bool, on_text: TextCallback) -> CompletionResult:
        payload = self._payload(messages, structured)
        attempts = self._config.max_retries + 1
        blank_retry_used = False
        attempt = 0
        while True:
            try:
                return self._request_once(payload, structured, on_text)
            except _BlankJSON:
                if blank_retry_used:
                    raise AIRequestError(f"{self._spec.label} devolvió una respuesta vacía en modo JSON dos veces; "
                                         "repite la consulta.") from None
                blank_retry_used = True
            except _Retryable as retry:
                attempt += 1
                if attempt >= attempts:
                    raise retry.error from None
                log.info("%s: reintento %d/%d en %.1f s (%s)", self._spec.label, attempt, attempts - 1,
                         retry.wait_s, retry.error)
                time.sleep(retry.wait_s)

    def _request_once(self, payload: dict[str, Any], structured: bool, on_text: TextCallback) -> CompletionResult:
        label = self._spec.label
        url = f"{self.base_url}/chat/completions"
        headers = {"Authorization": f"Bearer {self._api_key}", "Accept": "text/event-stream"}
        try:
            with self._http.stream("POST", url, json=payload, headers=headers) as response:
                if response.status_code != 200:
                    response.read()
                    raise self._status_error(response)
                return self._consume(response, structured, on_text)
        except (_Retryable, _BlankJSON, AIRequestError, AIOfflineError):
            raise
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout, httpx.WriteTimeout, httpx.PoolTimeout,
                httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError) as exc:
            raise _Retryable(AIOfflineError(f"Sin conexión con la API de {label}: {exc}"), 1.5) from exc
        except httpx.HTTPError as exc:
            raise AIOfflineError(f"Error de red con la API de {label}: {exc}") from exc

    def _status_error(self, response: httpx.Response) -> Exception:
        label, provider = self._spec.label, self.provider
        status = response.status_code
        kind, message = _error_body(response)
        detail = f" — {message}" if message else ""
        if status == 401:
            return AIRequestError(f"{label} rechazó la API key (inválida, revocada o de otra región/plataforma). "
                                  f"Actualízala con `vektor config --set-{provider}-key`.{detail}")
        if status == 402:
            return AIRequestError(f"La cuenta de {label} no tiene saldo suficiente (HTTP 402). Recarga créditos "
                                  f"en {self._spec.console_url.split('/api')[0]}.{detail}")
        if status == 403:
            return AIRequestError(f"{label} denegó el acceso (HTTP 403): la key no tiene permiso para "
                                  f"«{self.model_name}» o tu IP no está permitida.{detail}")
        if status == 404:
            return AIRequestError(f"{label} no reconoce el modelo «{self.model_name}» o el endpoint {self.base_url}. "
                                  f"Revisa `vektor config --set-model` / `--set-base-url`.{detail}")
        if status == 429:
            if kind in _QUOTA_ERROR_TYPES or "quota" in message.lower() or "balance" in message.lower():
                return AIRequestError(f"{label}: cuota o saldo agotado (HTTP 429). Revisa tu cuenta.{detail}")
            return _Retryable(AIRequestError(f"{label}: límite de uso alcanzado tras reintentos; espera un momento "
                                             f"y repite.{detail}"), _retry_after(response, 0))
        if status >= 500 or status == 408:
            return _Retryable(AIOfflineError(f"La API de {label} no está disponible ahora (HTTP {status}).{detail}"),
                              _retry_after(response, 0))
        return AIRequestError(f"Error de la API de {label} (HTTP {status}).{detail}")

    def _consume(self, response: httpx.Response, structured: bool, on_text: TextCallback) -> CompletionResult:
        parts: list[str] = []
        finish: str | None = None
        model = self.model_name
        usage: dict[str, Any] = {}
        for line in response.iter_lines():
            if not line or line.startswith(":") or not line.startswith("data:"):
                continue   # líneas vacías y comentarios keep-alive del SSE
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                chunk = json.loads(data)
            except json.JSONDecodeError:
                log.debug("%s: trozo SSE no JSON ignorado: %.80s", self._spec.label, data)
                continue
            if isinstance(chunk.get("error"), dict):
                raise AIRequestError(f"{self._spec.label} cortó la respuesta: {chunk['error'].get('message', '')}")
            model = str(chunk.get("model") or model)
            if isinstance(chunk.get("usage"), dict):
                usage = chunk["usage"]
            for choice in chunk.get("choices") or []:
                delta = choice.get("delta") or {}
                text = delta.get("content")
                if text:   # reasoning_content se descarta a propósito
                    parts.append(text)
                    on_text(text)
                if choice.get("finish_reason"):
                    finish = str(choice["finish_reason"])
                    if isinstance(choice.get("usage"), dict):   # Kimi lo incluye en la elección final
                        usage = choice["usage"]
        text = "".join(parts)
        if finish == "length":
            raise AIRequestError(f"La respuesta de {self._spec.label} se truncó por el límite de tokens; "
                                 "repite la consulta.")
        if finish == "content_filter":
            raise AIRequestError(f"{self._spec.label} declinó responder esta consulta (content_filter).")
        if structured and not text.strip():
            raise _BlankJSON()
        return CompletionResult(
            text=text, content=[{"type": "text", "text": text}], model=model,
            input_tokens=usage.get("prompt_tokens"), output_tokens=usage.get("completion_tokens"),
        )
