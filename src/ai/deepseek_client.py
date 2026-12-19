"""Adaptador de DeepSeek (API compatible con OpenAI, https://api.deepseek.com).

- Modelos: `deepseek-v4-pro` por defecto; `deepseek-flash` es la opción rápida y barata
  (se cambia con `vektor config --provider deepseek --set-model deepseek-flash`).
- JSON mode con `response_format={"type": "json_object"}`; DeepSeek documenta que el contenido
  puede llegar vacío en ese modo: el transporte común lo repite una vez.
- Errores propios: 402 = saldo insuficiente (no se reintenta); 429 = ritmo/concurrencia
  (se reintenta con backoff); 500/503 = servidor ocupado (reintento y luego cola offline).
- Visión: sólo los modelos Flash (`deepseek-flash`) aceptan fotos; con `deepseek-v4-pro` las fotos se
  guardan en el caso y la consulta se envía sólo con texto y un aviso.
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
