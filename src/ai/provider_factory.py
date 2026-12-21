"""Resolves the active AI provider and builds its adapter.

Order: CLI `--provider` (or the one passed by the UI) > `ai_provider` stored in SettingsService.
Activation rule: if the resolved provider does not have ITS own API key, `AIUnavailableError` is
raised saying which key is missing; nothing in the OBD-II flow depends on this.
`--mock-ai` builds the simulated provider of the same name (no network or key).
"""

from __future__ import annotations

from ..config import PROVIDER_DEFAULTS, AIConfig, AIProviderName
from ..services.settings_service import SettingsService
from ..storage.database import Database
from .base_provider import AIUnavailableError, BaseAIProvider
from .claude_client import ClaudeClient
from .deepseek_client import DeepSeekClient
from .kimi_client import KimiClient
from .mock_provider import MockAIProvider


def unavailable_message(provider: AIProviderName) -> str:
    spec = PROVIDER_DEFAULTS[provider]
    return (
        f"Falta la API key de {spec.label} ({spec.key_name}): sin ella, el copiloto IA no puede usar "
        f"{spec.label}.\n"
        f"Configúrala con:  vektor config --set-{provider}-key   (créala en {spec.console_url})\n"
        f"Cambia de proveedor con:  vektor config --set-provider claude|deepseek|kimi   o  --provider <nombre>\n"
        f"O prueba el flujo completo sin gastar tokens con:  --mock-ai"
    )


def create_provider(
    settings: SettingsService,
    db: Database,
    config: AIConfig,
    provider: str | None = None,
    mock: bool = False,
    force_offline: bool = False,
) -> BaseAIProvider:
    name = settings.resolve_provider(provider)
    if mock:
        return MockAIProvider(db, config, force_offline, provider=name)
    found = settings.get_api_key(name) if settings.is_ai_enabled(name) else None
    if found is None:
        raise AIUnavailableError(unavailable_message(name))
    key = found[0]
    model, base_url = settings.get_model(name), settings.get_base_url(name)
    if name == "claude":
        return ClaudeClient(key, db, config, force_offline, model=model, base_url=base_url)
    if name == "deepseek":
        return DeepSeekClient(key, db, config, force_offline, model=model, base_url=base_url)
    return KimiClient(key, db, config, force_offline, model=model, base_url=base_url)


class ProviderFactory:
    """Creates (and reuses) one adapter per provider; the offline queue uses it to retry each
    query with the provider it was made with."""

    def __init__(self, settings: SettingsService, db: Database, config: AIConfig, mock: bool = False,
                 force_offline: bool = False) -> None:
        self._settings, self._db, self._config = settings, db, config
        self.mock, self.force_offline = mock, force_offline
        self._cache: dict[AIProviderName, BaseAIProvider] = {}

    def active(self, override: str | None = None) -> BaseAIProvider:
        return self.get(self._settings.resolve_provider(override))

    def get(self, provider: str) -> BaseAIProvider:
        name = self._settings.resolve_provider(provider)
        if name not in self._cache:
            self._cache[name] = create_provider(self._settings, self._db, self._config, name, self.mock,
                                                self.force_offline)
        return self._cache[name]


# Phase 2 name.
def create_copilot(settings: SettingsService, db: Database, config: AIConfig, mock: bool = False,
                   force_offline: bool = False, provider: str | None = None) -> BaseAIProvider:
    return create_provider(settings, db, config, provider, mock, force_offline)
