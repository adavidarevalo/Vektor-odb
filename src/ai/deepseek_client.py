"""DeepSeek adapter (OpenAI-compatible API, https://api.deepseek.com).

- Models: `deepseek-v4-pro` by default; `deepseek-flash` is the fast, cheap option
  (switch with `vektor config --provider deepseek --set-model deepseek-flash`).
- JSON mode with `response_format={"type": "json_object"}`; DeepSeek documents that the content
  may arrive empty in that mode: the shared transport retries once.
- Own errors: 402 = insufficient balance (not retried); 429 = rate/concurrency
  (retried with backoff); 500/503 = server busy (retry, then offline queue).
- Vision: only the Flash models (`deepseek-flash`) accept photos; with `deepseek-v4-pro` photos are
  saved in the case and the query is sent as text only, with a notice.
"""

from __future__ import annotations

import httpx

from ..config import AIConfig, model_supports_vision
from ..storage.database import Database
from .openai_compat import OpenAICompatibleClient


class DeepSeekClient(OpenAICompatibleClient):
    max_tokens_param = "max_tokens"

    def __init__(self, api_key: str, db: Database, config: AIConfig, force_offline: bool = False,
                 model: str | None = None, base_url: str | None = None,
                 transport: httpx.BaseTransport | None = None) -> None:
        super().__init__("deepseek", api_key, db, config, force_offline, model, base_url, transport)

    @property
    def supports_vision(self) -> bool:
        return model_supports_vision("deepseek", self.model_name)
