"""Configuración general de Vektor OBD.

Todos los valores tienen defaults sensatos para un vLinker FS USB en Ubuntu y pueden
sobrescribirse con variables de entorno o argumentos del CLI.

Variables de entorno reconocidas:
    VEKTOR_PROFILES_DIR  Perfiles de DIDs del usuario (default: <config>/profiles)
    VEKTOR_DATA_DIR   Directorio de datos (default: <datos>)

Carpetas por sistema (``user_config_dir`` / ``user_data_dir``):
    Linux    ~/.config/vektor-obd           ~/.local/share/vektor-obd   (respeta XDG_CONFIG_HOME / XDG_DATA_HOME)
    macOS    ~/Library/Application Support/vektor-obd   (configuración y datos en la misma carpeta)
    Windows  %APPDATA%\vektor-obd           %LOCALAPPDATA%\vektor-obd
    VEKTOR_DB         Ruta explícita del archivo SQLite
    VEKTOR_BAUDRATE   Baudrate del puerto serie (default 115200)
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

# Ubuntu: symlink creado por la regla udev opcional (ver README) y patrones de puertos USB-serie.
VLINKER_SYMLINK = "/dev/vlinker"
SERIAL_BY_ID_DIR = "/dev/serial/by-id"
LINUX_PORT_GLOBS: tuple[str, ...] = ("/dev/ttyUSB*", "/dev/ttyACM*")

NHTSA_DECODE_URL = "https://vpic.nhtsa.dot.gov/api/vehicles/DecodeVinValues"
NHTSA_RECALLS_URL = "https://api.nhtsa.gov/recalls/recallsByVehicle"
# Perfiles de DIDs incluidos en el repositorio (plantillas y perfiles del simulador).
BUNDLED_PROFILES_DIR = Path(__file__).resolve().parent.parent / "profiles"
# Logo e icono SVG de la aplicación (cabecera, ventana y lanzador .desktop).
ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"
ICON_SVG = ASSETS_DIR / "vektor-obd-icon.svg"
LOGO_SVG = ASSETS_DIR / "vektor-obd-logo.svg"
DESKTOP_APP_ID = "vektor-obd"   # nombre del .desktop y app_id de Wayland (agrupa la ventana con su icono)

# ============================================================================ proveedores de IA
AIProviderName = Literal["claude", "deepseek", "kimi"]
AI_PROVIDERS: tuple[AIProviderName, ...] = ("claude", "deepseek", "kimi")
DEFAULT_AI_PROVIDER: AIProviderName = "claude"


@dataclass(frozen=True)
class ProviderDefaults:
    """Endpoint y modelo por defecto de cada proveedor (ajustables en SettingsService)."""

    name: AIProviderName
    label: str
    key_name: str            # nombre de la credencial en keyring / tabla settings
    base_url: str
    model: str
    key_prefix: str          # prefijo esperado de la key (sólo para avisar de keys cruzadas)
    console_url: str         # dónde crear la key
    api_style: Literal["anthropic", "openai"]
    max_output_tokens: int
    # Esfuerzo de razonamiento; DeepSeek y Kimi K3 aceptan "low" | "high" | "max" (Kimi usa "max" por defecto,
    # que es lento y caro para una tarjeta de diagnóstico).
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
    """¿El modelo configurado acepta imágenes? Según la documentación de cada proveedor (dic. 2026):
    * Claude: todos los modelos actuales.
    * DeepSeek: sólo la línea Flash (`deepseek-flash`, `deepseek-v4-flash-vision-exp`…); `deepseek-v4-pro` no.
    * Kimi: la serie K3 (`kimi-k3`, `kimi-k3.1-pro`…), K2.5/K2.6 y los `*-vision-preview`.
    Un modelo desconocido se trata como sin visión: la foto se guarda en el caso y se avisa."""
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
    """Carpeta de configuración del usuario (perfiles, tablas de códigos de marca)."""
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        return Path(xdg).expanduser() / APP_NAME
    if sys.platform == "win32":
        return _windows_dir("APPDATA", "Roaming") / APP_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    return Path.home() / ".config" / APP_NAME


def user_data_dir() -> Path:
    """Carpeta de datos del usuario (base SQLite, fotos de los casos, caché)."""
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
    """Carpeta `data/` del proyecto con los archivos públicos descargados (OBDex, TSBs de NHTSA).

    Se puede cambiar con VEKTOR_STATIC_DATA_DIR. Si el paquete no se instaló desde el repo y la carpeta no
    existe, quien la use crea la que necesite (o recurre al directorio de datos del usuario).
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
    """Tiempos y parámetros del enlace serie con el ELM327/vLinker."""

    baudrate: int = DEFAULT_BAUDRATE
    read_timeout_s: float = 0.05          # timeout de cada read() de pyserial (sondeo del prompt)
    write_timeout_s: float = 2.0
    command_timeout_s: float = 5.0        # espera máxima del prompt '>' para un comando OBD normal
    reset_timeout_s: float = 4.0          # ATZ reinicia el intérprete; tarda más
    protocol_search_timeout_s: float = 20.0  # primer 0100 con ATSP0 (búsqueda automática)
    vin_timeout_s: float = 8.0            # 0902 es multiframe y algunas ECUs tardan


@dataclass(frozen=True)
class LoggerConfig:
    """Frecuencias de muestreo de SessionLogger por modo."""

    driving_fast_interval_s: float = 0.25
    driving_slow_interval_s: float = 5.0
    parked_fast_interval_s: float = 2.0
    parked_slow_interval_s: float = 15.0
    # Ciclos consecutivos sin ninguna respuesta válida antes de cerrar la sesión (motor apagado).
    max_failed_cycles: int = 4
    # Fallos NO DATA seguidos de un PID (mientras otros sí responden) antes de excluirlo de la sesión.
    pid_failure_limit: int = 3
    writer_batch_size: int = 50
    writer_flush_interval_s: float = 1.0


@dataclass(frozen=True)
class AIConfig:
    """Copiloto de diagnóstico (Fase 2). Los endpoints y modelos de cada proveedor están en
    PROVIDER_DEFAULTS; aquí van los parámetros comunes."""

    model: str = PROVIDER_DEFAULTS["claude"].model
    max_tokens: int = 64000       # streaming: margen amplio sin riesgo de timeout HTTP
    effort: str = "high"          # diagnóstico = trabajo sensible a la calidad del razonamiento
    max_retries: int = 2          # reintentos ante 429 transitorio, 5xx y cortes de red (con backoff)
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
        """Grabaciones del modo banco (contienen el VIN: sólo locales)."""
        return self.data_dir / "bench"

    @property
    def obdb_profiles_dir(self) -> Path:
        """Perfiles descargados de OBDb (datos del usuario, nunca dentro del paquete)."""
        return self.data_dir / "obdb"


def load_config(db_path: str | os.PathLike[str] | None = None, baudrate: int | None = None) -> AppConfig:
    """Construye la configuración efectiva combinando argumentos > entorno > defaults."""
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
