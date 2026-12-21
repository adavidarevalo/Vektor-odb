"""General configuration of Vektor OBD.

Every value has sensible defaults for a vLinker FS USB on Ubuntu and can be
overridden with environment variables or CLI arguments.

Recognized environment variables:
    VEKTOR_PROFILES_DIR  User DID profiles (default: <config>/profiles)
    VEKTOR_DATA_DIR   Data directory (default: <data>)
    VEKTOR_DB         Explicit path of the SQLite file
    VEKTOR_BAUDRATE   Serial port baud rate (default 115200)

Folders per system (``user_config_dir`` / ``user_data_dir``):
    Linux    ~/.config/vektor-obd           ~/.local/share/vektor-obd   (honors XDG_CONFIG_HOME / XDG_DATA_HOME)
    macOS    ~/Library/Application Support/vektor-obd   (configuration and data in the same folder)
    Windows  %APPDATA%\vektor-obd           %LOCALAPPDATA%\vektor-obd
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

APP_NAME = "vektor-obd"
KEYRING_SERVICE = "vektor-obd"

DEFAULT_BAUDRATE = 115200
SUPPORTED_BAUDRATES: tuple[int, ...] = (9600, 38400, 57600, 115200, 230400, 500000)

# Ubuntu: symlink created by the optional udev rule (see README) and USB-serial port patterns.
VLINKER_SYMLINK = "/dev/vlinker"
SERIAL_BY_ID_DIR = "/dev/serial/by-id"
LINUX_PORT_GLOBS: tuple[str, ...] = ("/dev/ttyUSB*", "/dev/ttyACM*")

NHTSA_DECODE_URL = "https://vpic.nhtsa.dot.gov/api/vehicles/DecodeVinValues"
NHTSA_RECALLS_URL = "https://api.nhtsa.gov/recalls/recallsByVehicle"
# DID profiles included in the repository (templates and simulator profiles).
BUNDLED_PROFILES_DIR = Path(__file__).resolve().parent.parent / "profiles"
# Application SVG logo and icon (header, window and .desktop launcher).
ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"
ICON_SVG = ASSETS_DIR / "vektor-obd-icon.svg"
LOGO_SVG = ASSETS_DIR / "vektor-obd-logo.svg"
DESKTOP_APP_ID = "vektor-obd"   # .desktop name and Wayland app_id (groups the window with its icon)

# ============================================================================ AI providers
AIProviderName = Literal["claude", "deepseek", "kimi"]
AI_PROVIDERS: tuple[AIProviderName, ...] = ("claude", "deepseek", "kimi")
DEFAULT_AI_PROVIDER: AIProviderName = "claude"


@dataclass(frozen=True)
class ProviderDefaults:
    """Default endpoint and model of each provider (adjustable in SettingsService)."""

    name: AIProviderName
    label: str
    key_name: str            # credential name in keyring / settings table
    base_url: str
    model: str
    key_prefix: str          # expected key prefix (only used to warn about swapped keys)
    console_url: str         # where to create the key
    api_style: Literal["anthropic", "openai"]
    max_output_tokens: int
    # Reasoning effort; DeepSeek and Kimi K3 accept "low" | "high" | "max" (Kimi defaults to "max",
    # which is slow and expensive for a diagnostic card).
    reasoning_effort: str


PROVIDER_DEFAULTS: dict[AIProviderName, ProviderDefaults] = {
    "claude": ProviderDefaults(
        name="claude", label="Claude", key_name="anthropic_api_key", base_url="https://api.anthropic.com",
        model="claude-opus-5-5", key_prefix="sk-ant-", console_url="https://console.anthropic.com/settings/keys",
        api_style="anthropic", max_output_tokens=64000, reasoning_effort="high",
    ),
    "deepseek": ProviderDefaults(
        name="deepseek", label="DeepSeek", key_name="deepseek_api_key", base_url="https://api.deepseek.com",
        model="deepseek-v4-pro", key_prefix="sk-", console_url="https://platform.deepseek.com/api_keys",
        api_style="openai", max_output_tokens=32000, reasoning_effort="high",
    ),
    "kimi": ProviderDefaults(
        name="kimi", label="Kimi", key_name="kimi_api_key", base_url="https://api.moonshot.ai/v1",
        model="kimi-k3.1-pro", key_prefix="sk-", console_url="https://platform.moonshot.ai/console/api-keys",
        api_style="openai", max_output_tokens=32000, reasoning_effort="high",
    ),
}


def model_supports_vision(provider: str, model: str) -> bool:
    """Does the configured model accept images? From each provider's documentation (Dec 2026):
    * Claude: every current model.
    * DeepSeek: only the Flash line (`deepseek-flash`, `deepseek-v4-flash-vision-exp`…); not `deepseek-v4-pro`.
    * Kimi: the K3 series (`kimi-k3`, `kimi-k3.1-pro`…), K2.5/K2.6 and the `*-vision-preview` models.
    An unknown model is treated as having no vision: the photo is saved in the case and a notice is shown."""
    name = model.strip().lower()
    if provider == "claude":
        return name.startswith("claude")
    if provider == "deepseek":
        return "flash" in name or "vision" in name or "-vl" in name
    if provider == "kimi":
        return (name.startswith(("kimi-k3", "kimi-k2.5", "kimi-k2.6", "kimi-latest")) or "vision" in name)
    return False


def provider_label(name: str) -> str:
    spec = PROVIDER_DEFAULTS.get(name)  # type: ignore[call-overload]
    return spec.label if spec is not None else name


def parse_provider(value: str) -> AIProviderName:
    cleaned = value.strip().lower()
    aliases: dict[str, AIProviderName] = {"anthropic": "claude", "moonshot": "kimi"}
    cleaned = aliases.get(cleaned, cleaned)
    for name in AI_PROVIDERS:
        if cleaned == name:
            return name
    raise ValueError(f"Proveedor de IA desconocido: {value!r}. Opciones: {', '.join(AI_PROVIDERS)}")


def _windows_dir(variable: str, fallback: str) -> Path:
    value = os.environ.get(variable)
    return Path(value) if value else Path.home() / "AppData" / fallback


def user_config_dir() -> Path:
    """User configuration folder (profiles, brand code tables)."""
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        return Path(xdg).expanduser() / APP_NAME
    if sys.platform == "win32":
        return _windows_dir("APPDATA", "Roaming") / APP_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    return Path.home() / ".config" / APP_NAME


def user_data_dir() -> Path:
    """User data folder (SQLite database, case photos, cache)."""
    xdg = os.environ.get("XDG_DATA_HOME")
    if xdg:
        return Path(xdg).expanduser() / APP_NAME
    if sys.platform == "win32":
        return _windows_dir("LOCALAPPDATA", "Local") / APP_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    return Path.home() / ".local" / "share" / APP_NAME


def _default_profiles_dir() -> Path:
    explicit = os.environ.get("VEKTOR_PROFILES_DIR")
    if explicit:
        return Path(explicit).expanduser()
    return user_config_dir() / "profiles"


def static_data_dir() -> Path:
    """Project `data/` folder with the downloaded public files (OBDex, NHTSA TSBs).

    Can be changed with VEKTOR_STATIC_DATA_DIR. If the package was not installed from the repo and the folder
    does not exist, whoever uses it creates what it needs (or falls back to the user data directory).
    """
    explicit = os.environ.get("VEKTOR_STATIC_DATA_DIR")
    if explicit:
        return Path(explicit).expanduser()
    return Path(__file__).resolve().parent.parent / "data"


def _default_data_dir() -> Path:
    explicit = os.environ.get("VEKTOR_DATA_DIR")
    if explicit:
        return Path(explicit).expanduser()
    return user_data_dir()


@dataclass(frozen=True)
class SerialConfig:
    """Timings and parameters of the serial link with the ELM327/vLinker."""

    baudrate: int = DEFAULT_BAUDRATE
    read_timeout_s: float = 0.05          # timeout of each pyserial read() (prompt polling)
    write_timeout_s: float = 2.0
    command_timeout_s: float = 5.0        # maximum wait for the '>' prompt for a normal OBD command
    reset_timeout_s: float = 4.0          # ATZ restarts the interpreter; it takes longer
    protocol_search_timeout_s: float = 20.0  # first 0100 with ATSP0 (automatic search)
    vin_timeout_s: float = 8.0            # 0902 is multiframe and some ECUs are slow


@dataclass(frozen=True)
class LoggerConfig:
    """SessionLogger sampling rates per mode."""

    driving_fast_interval_s: float = 0.25
    driving_slow_interval_s: float = 5.0
    parked_fast_interval_s: float = 2.0
    parked_slow_interval_s: float = 15.0
    # Consecutive cycles without any valid response before closing the session (engine off).
    max_failed_cycles: int = 4
    # Consecutive NO DATA failures of a PID (while others do answer) before excluding it from the session.
    pid_failure_limit: int = 3
    writer_batch_size: int = 50
    writer_flush_interval_s: float = 1.0


@dataclass(frozen=True)
class AIConfig:
    """Diagnostic copilot (Phase 2). Each provider's endpoints and models are in
    PROVIDER_DEFAULTS; the shared parameters go here."""

    model: str = PROVIDER_DEFAULTS["claude"].model
    max_tokens: int = 64000       # streaming: wide margin with no risk of an HTTP timeout
    effort: str = "high"          # diagnosis = work sensitive to reasoning quality
    max_retries: int = 2          # retries on transient 429, 5xx and network drops (with backoff)
    timeout_s: float = 300.0
    anonymize_vin: bool = True


@dataclass(frozen=True)
class AppConfig:
    data_dir: Path
    db_path: Path
    serial: SerialConfig = field(default_factory=SerialConfig)
    logger: LoggerConfig = field(default_factory=LoggerConfig)
    ai: AIConfig = field(default_factory=AIConfig)
    nhtsa_url: str = NHTSA_DECODE_URL
    nhtsa_recalls_url: str = NHTSA_RECALLS_URL
    profiles_dir: Path = field(default_factory=_default_profiles_dir)
    bundled_profiles_dir: Path = BUNDLED_PROFILES_DIR
    http_timeout_s: float = 10.0
    keyring_service: str = KEYRING_SERVICE

    @property
    def bench_dir(self) -> Path:
        """Bench mode recordings (they contain the VIN: local only)."""
        return self.data_dir / "bench"

    @property
    def obdb_profiles_dir(self) -> Path:
        """Profiles downloaded from OBDb (user data, never inside the package)."""
        return self.data_dir / "obdb"


def load_config(db_path: str | os.PathLike[str] | None = None, baudrate: int | None = None) -> AppConfig:
    """Build the effective configuration combining arguments > environment > defaults."""
    data_dir = _default_data_dir()
    env_db = os.environ.get("VEKTOR_DB")
    resolved_db = Path(db_path).expanduser() if db_path else (Path(env_db).expanduser() if env_db else data_dir / "vektor.db")

    env_baud = os.environ.get("VEKTOR_BAUDRATE")
    effective_baud = baudrate or (int(env_baud) if env_baud and env_baud.isdigit() else DEFAULT_BAUDRATE)
    if effective_baud not in SUPPORTED_BAUDRATES:
        raise ValueError(f"Baudrate no soportado: {effective_baud}. Opciones: {', '.join(map(str, SUPPORTED_BAUDRATES))}")

    return AppConfig(
        data_dir=resolved_db.parent,
        db_path=resolved_db,
        serial=SerialConfig(baudrate=effective_baud),
    )
