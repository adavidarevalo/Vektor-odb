"""Adaptador de Kimi / Moonshot AI (API compatible con OpenAI, https://api.moonshot.ai/v1).

- Modelo por defecto `kimi-k3.1-pro`. Las keys de platform.moonshot.ai (internacional) no sirven
  en otras plataformas regionales: si usas una de ellas cambia el endpoint con
  `vektor config --provider kimi --set-base-url <url>`.
- Kimi usa `max_completion_tokens` (`max_tokens` está obsoleto) y `reasoning_effort`, cuyo
  default en la serie K3 es "max"; aquí se fija "high" para que la tarjeta no tarde minutos.
- Errores propios: 429 `exceeded_current_quota_error` = sin saldo (no se reintenta);
  `rate_limit_reached_error` / `engine_overloaded_error` = se reintenta respetando Retry-After.
- Visión: la serie K3 (y K2.5/K2.6) acepta fotos como `image_url` con data URL en base64.
"""

from __future__ import annotations

import httpx

from ..config import AIConfig, model_supports_vision
from ..storage.database import Database
from .openai_compat import OpenAICompatibleClient


class KimiClient(OpenAICompatibleClient):
    max_tokens_param = "max_completion_tokens"

    def __init__(self, api_key: str, db: Database, config: AIConfig, force_offline: bool = False,
                 model: str | None = None, base_url: str | None = None,
                 transport: httpx.BaseTransport | None = None) -> None:
        super().__init__("kimi", api_key, db, config, force_offline, model, base_url, transport)

    @property
    def supports_vision(self) -> bool:
        return model_supports_vision("kimi", self.model_name)
