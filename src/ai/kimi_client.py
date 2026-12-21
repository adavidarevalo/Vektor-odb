"""Kimi / Moonshot AI adapter (OpenAI-compatible API, https://api.moonshot.ai/v1).

- Default model `kimi-k3.1-pro`. Keys from platform.moonshot.ai (international) do not work
  on other regional platforms: if you use one of those, change the endpoint with
  `vektor config --provider kimi --set-base-url <url>`.
- Kimi uses `max_completion_tokens` (`max_tokens` is deprecated) and `reasoning_effort`, whose
  default in the K3 series is "max"; here it is set to "high" so the card does not take minutes.
- Own errors: 429 `exceeded_current_quota_error` = out of balance (not retried);
  `rate_limit_reached_error` / `engine_overloaded_error` = retried honoring Retry-After.
- Vision: the K3 series (and K2.5/K2.6) accepts photos as `image_url` with a base64 data URL.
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
