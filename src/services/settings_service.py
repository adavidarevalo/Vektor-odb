"""Application settings: active AI provider and one API key per provider.

Providers: Claude (`anthropic_api_key`), DeepSeek (`deepseek_api_key`) and Kimi (`kimi_api_key`).
Storage order of each key:
  1. system keyring (GNOME Keyring / KWallet through Secret Service on Ubuntu).
  2. Fallback: SQLite `settings` table (file with 0600 permissions) if there is no active backend
     (e.g. server without a graphical session, container, SSH).

`ai_provider` (not a secret) lives in the `settings` table. Activation rule: the copilot is only
enabled if the SELECTED provider has its own key. `is_ai_enabled()` and `ai_status()`
never raise, so no OBD-II feature depends on this service.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

import keyring
from keyring.errors import KeyringError, NoKeyringError, PasswordDeleteError

from ..config import AI_PROVIDERS, DEFAULT_AI_PROVIDER, PROVIDER_DEFAULTS, AIProviderName, parse_provider
from ..storage.database import Database

log = logging.getLogger(__name__)

PROVIDER_SETTING = "ai_provider"
API_KEY_NAME = PROVIDER_DEFAULTS["claude"].key_name   # compatibility with Phase 2
SECRET_NAMES = frozenset(spec.key_name for spec in PROVIDER_DEFAULTS.values())
KeyBackend = Literal["keyring", "sqlite"]
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


@dataclass(frozen=True)
class AIStatus:
    provider: AIProviderName
    label: str
    enabled: bool
    backend: KeyBackend | None
    masked_key: str | None
    keyring_backend: str
    keyring_usable: bool
    model: str
    base_url: str
    active: bool                  # it is the selected provider
    reason: str                   # text for the notice when it is disabled

    @property
    def set_key_command(self) -> str:
        return f"vektor config --set-{self.provider}-key"


def mask_key(key: str) -> str:
    if len(key) <= 12:
        return "*" * len(key)
    return f"{key[:7]}…{key[-4:]}"


def validate_api_key(key: str) -> str:
    cleaned = key.strip()
    if not cleaned:
        raise ValueError("La API key está vacía")
    if any(ch.isspace() for ch in cleaned):
        raise ValueError("La API key no puede contener espacios")
    if len(cleaned) < 20:
        raise ValueError("La API key es demasiado corta")
    return cleaned


def key_warning(provider: AIProviderName, key: str) -> str | None:
    """(Non-blocking) notice when the key looks like another provider's, e.g. an Anthropic one pasted in DeepSeek."""
    spec = PROVIDER_DEFAULTS[provider]
    cleaned = key.strip()
    if provider != "claude" and cleaned.startswith(PROVIDER_DEFAULTS["claude"].key_prefix):
        return f"Esa key parece de Anthropic (sk-ant-…), no de {spec.label}."
    if not cleaned.startswith(spec.key_prefix):
        return f"Las keys de {spec.label} suelen empezar con «{spec.key_prefix}»; verifica que sea la correcta."
    return None


def is_safe_base_url(url: str) -> bool:
    """https:// with any host, or http:// only if the host is exactly this machine.

    The full host is compared: "http://localhost.othersite.com" is not local and would receive the API key unencrypted."""
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        return False
    return bool(host) and (parts.scheme == "https" or (parts.scheme == "http" and host in LOCAL_HOSTS))


def _model_setting(provider: AIProviderName) -> str:
    return f"ai_model.{provider}"


def _base_url_setting(provider: AIProviderName) -> str:
    return f"ai_base_url.{provider}"


class SettingsService:
    def __init__(self, db: Database, keyring_service: str) -> None:
        self._db = db
        self._service = keyring_service

    # --- generic settings -------------------------------------------------------------
    def get(self, key: str, default: str | None = None) -> str | None:
        if key in SECRET_NAMES:
            raise ValueError("Usa get_api_key() para leer una API key")
        value = self._db.get_setting(key)
        return default if value is None else value

    def set(self, key: str, value: str) -> None:
        if key in SECRET_NAMES:
            raise ValueError("Usa set_api_key() para guardar una API key")
        self._db.set_setting(key, value)

    # --- active provider ----------------------------------------------------------------
    def get_provider(self) -> AIProviderName:
        try:
            stored = self._db.get_setting(PROVIDER_SETTING)
            return parse_provider(stored) if stored else DEFAULT_AI_PROVIDER
        except (ValueError, Exception) as exc:  # noqa: BLE001 - a corrupt value must not break the app
            log.debug("invalid ai_provider (%s); using %s", exc, DEFAULT_AI_PROVIDER)
            return DEFAULT_AI_PROVIDER

    def set_provider(self, provider: str) -> AIProviderName:
        name = parse_provider(provider)
        self._db.set_setting(PROVIDER_SETTING, name)
        return name

    def resolve_provider(self, override: str | None = None) -> AIProviderName:
        """The CLI's `--provider` (if given) or the stored provider."""
        return parse_provider(override) if override else self.get_provider()

    # --- model / base_url per provider ----------------------------------------------------
    def get_model(self, provider: AIProviderName) -> str:
        return self._db.get_setting(_model_setting(provider)) or PROVIDER_DEFAULTS[provider].model

    def get_base_url(self, provider: AIProviderName) -> str:
        default = PROVIDER_DEFAULTS[provider].base_url.rstrip("/")
        stored = (self._db.get_setting(_base_url_setting(provider)) or "").rstrip("/")
        if stored and not is_safe_base_url(stored):      # stored by an earlier, less strict version
            log.warning("Stored endpoint for %s is not secure; using the official one", provider)
            return default
        return stored or default

    def set_model(self, provider: AIProviderName, model: str | None) -> None:
        """`None` or empty goes back to the default model in config.py."""
        if model and model.strip():
            if any(ch.isspace() for ch in model.strip()):
                raise ValueError("El nombre del modelo no puede contener espacios")
            self._db.set_setting(_model_setting(provider), model.strip())
        else:
            self._db.delete_setting(_model_setting(provider))

    def set_base_url(self, provider: AIProviderName, base_url: str | None) -> None:
        if base_url and base_url.strip():
            cleaned = base_url.strip().rstrip("/")
            if not is_safe_base_url(cleaned):
                raise ValueError("El base_url debe usar https:// (http sólo se acepta para localhost)")
            self._db.set_setting(_base_url_setting(provider), cleaned)
        else:
            self._db.delete_setting(_base_url_setting(provider))

    # --- keyring ----------------------------------------------------------------------
    @staticmethod
    def keyring_backend_name() -> str:
        try:
            backend = keyring.get_keyring()
        except Exception as exc:  # noqa: BLE001 - keyring may fail when importing backends
            return f"error: {exc}"
        return f"{type(backend).__module__}.{type(backend).__name__}"

    @staticmethod
    def keyring_usable() -> bool:
        try:
            backend = keyring.get_keyring()
        except Exception:  # noqa: BLE001
            return False
        module = type(backend).__module__
        if module.startswith(("keyring.backends.fail", "keyring.backends.null")):
            return False
        priority = getattr(backend, "priority", 1)
        try:
            return float(priority) > 0
        except (TypeError, ValueError):
            return True

    def _keyring_get(self, name: str) -> str | None:
        if not self.keyring_usable():
            return None
        try:
            return keyring.get_password(self._service, name)
        except (KeyringError, NoKeyringError, RuntimeError) as exc:
            log.debug("keyring not available when reading: %s", exc)
            return None

    # --- API keys per provider ------------------------------------------------------------
    def set_api_key(self, provider: AIProviderName, key: str) -> KeyBackend:
        cleaned = validate_api_key(key)
        name = PROVIDER_DEFAULTS[provider].key_name
        if self.keyring_usable():
            try:
                keyring.set_password(self._service, name, cleaned)
                # Avoid outdated copies in SQLite.
                self._db.delete_setting(name)
                return "keyring"
            except (KeyringError, NoKeyringError, RuntimeError) as exc:
                log.warning("keyring failed (%s); using the SQLite fallback", exc)
        self._db.set_setting(name, cleaned)
        return "sqlite"

    def get_api_key(self, provider: AIProviderName) -> tuple[str, KeyBackend] | None:
        name = PROVIDER_DEFAULTS[provider].key_name
        from_keyring = self._keyring_get(name)
        if from_keyring and from_keyring.strip():
            return from_keyring.strip(), "keyring"
        from_db = self._db.get_setting(name)
        if from_db and from_db.strip():
            return from_db.strip(), "sqlite"
        return None

    def clear_api_key(self, provider: AIProviderName) -> list[KeyBackend]:
        name = PROVIDER_DEFAULTS[provider].key_name
        removed: list[KeyBackend] = []
        if self.keyring_usable():
            try:
                if keyring.get_password(self._service, name) is not None:
                    keyring.delete_password(self._service, name)
                    removed.append("keyring")
            except (PasswordDeleteError, KeyringError, NoKeyringError, RuntimeError) as exc:
                log.debug("Could not delete from keyring: %s", exc)
        if self._db.delete_setting(name):
            removed.append("sqlite")
        return removed

    # Phase 2 aliases (Claude).
    def set_claude_key(self, key: str) -> KeyBackend:
        return self.set_api_key("claude", key)

    def get_claude_key(self) -> tuple[str, KeyBackend] | None:
        return self.get_api_key("claude")

    def clear_claude_key(self) -> list[KeyBackend]:
        return self.clear_api_key("claude")

    # --- activation rule ----------------------------------------------------------------
    def is_ai_enabled(self, provider: str | None = None) -> bool:
        """True only if the provider (the selected one by default) has its own key."""
        try:
            name = parse_provider(provider) if provider else self.get_provider()
            return self.get_api_key(name) is not None
        except Exception as exc:  # noqa: BLE001 - the AI must never break the OBD flow
            log.debug("is_ai_enabled() -> False due to an error: %s", exc)
            return False

    def ai_status(self, provider: str | None = None) -> AIStatus:
        active = self.get_provider()
        try:
            name = parse_provider(provider) if provider else active
        except ValueError:
            name = active
        spec = PROVIDER_DEFAULTS[name]
        try:
            found = self.get_api_key(name)
        except Exception:  # noqa: BLE001
            found = None
        try:
            model, base_url = self.get_model(name), self.get_base_url(name)
        except Exception:  # noqa: BLE001
            model, base_url = spec.model, spec.base_url
        reason = "" if found else (
            f"Falta la API key de {spec.label} ({spec.key_name}). Configúrala en Configuración o con "
            f"`vektor config --set-{name}-key`, o elige otro proveedor que ya tenga key."
        )
        return AIStatus(
            provider=name, label=spec.label, enabled=found is not None,
            backend=found[1] if found else None, masked_key=mask_key(found[0]) if found else None,
            keyring_backend=self.keyring_backend_name(), keyring_usable=self.keyring_usable(),
            model=model, base_url=base_url, active=name == active, reason=reason,
        )

    def all_statuses(self) -> list[AIStatus]:
        return [self.ai_status(name) for name in AI_PROVIDERS]
