"""Cliente de las APIs públicas de NHTSA (sin API key): decodificación vPIC del VIN y recalls por vehículo.

- `decode_vin`: ``vpic.nhtsa.dot.gov/api/vehicles/DecodeVinValuesExtended/{vin}`` → identidad y tren motriz
  (año, marca, modelo, motor, combustible, transmisión, tracción…), con el `ErrorCode` de vPIC interpretado.
- `get_recalls` / `recalls`: ``api.nhtsa.gov/recalls/recallsByVehicle`` → campañas de seguridad.

**Alcance de los recalls**: la API consulta por año/marca/modelo. No dice si un VIN concreto está incluido en
la campaña ni si ya se reparó; eso sólo lo confirma la búsqueda por VIN de nhtsa.gov/recalls o el
concesionario. `RECALLS_SCOPE_NOTE` lo dice y viaja en cada resultado para la interfaz y el copiloto.

Caché en SQLite con vencimiento (`nhtsa_vin_cache`, `nhtsa_recalls_cache`), *offline-first*: caché vigente →
red → caché vencida (marcada `stale`) si la red falla. Reintentos con backoff exponencial ante 429/5xx y
errores de transporte, respetando `Retry-After`. Los logs enmascaran el VIN.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Any

import httpx

from .. import __version__
from ..models.knowledge_context import RECALLS_SCOPE_NOTE
from ..models.vehicle import utcnow
from ..obd.decoders import is_valid_vin, vin_check_digit_ok
from ..storage.database import Database

__all__ = [
    "RECALLS_SCOPE_NOTE", "USER_AGENT", "InvalidVINError", "NHTSAClient", "NHTSAClientError",
    "NHTSAUnavailableError", "RecallsResult", "VinDecodeResult", "mask_vin", "normalize_name",
]

log = logging.getLogger(__name__)

VPIC_URL = "https://vpic.nhtsa.dot.gov/api/vehicles/DecodeVinValuesExtended/{vin}"
RECALLS_URL = "https://api.nhtsa.gov/recalls/recallsByVehicle"
USER_AGENT = f"vektor-obd/{__version__} (diagnostico OBD-II; consultas publicas NHTSA)"
VIN_TTL = timedelta(days=90)          # la ficha de un VIN casi nunca cambia
RECALLS_TTL = timedelta(days=7)       # las campañas nuevas sí: una semana
RETRY_STATUS = frozenset({429, 500, 502, 503, 504})
MAX_RETRY_AFTER_S = 10.0


# ErrorCode de vPIC (puede venir «1,5» con varios). 0 = limpio; el resto son avisos o errores.
_VPIC_ERRORS = {
    "1": "el dígito verificador no coincide (normal en VINs fuera de Norteamérica)",
    "2": "un carácter no es válido en esa posición",
    "3": "VIN corregido por vPIC",
    "4": "VIN corregido por vPIC",
    "5": "hay errores en algunas posiciones",
    "6": "VIN incompleto",
    "7": "el fabricante no está registrado en NHTSA",
    "8": "no hay datos detallados para este VIN",
    "11": "el año modelo es inválido",
    "12": "el año modelo no coincide con el indicado",
    "14": "no se pudo decodificar todo el VIN",
    "400": "el VIN tiene caracteres no válidos",
}

# Campo normalizado → clave de vPIC (DecodeVinValuesExtended).
_VPIC_FIELDS: dict[str, str] = {
    "make": "Make", "model": "Model", "trim": "Trim", "series": "Series", "body_class": "BodyClass",
    "vehicle_type": "VehicleType", "doors": "Doors", "manufacturer": "Manufacturer",
    "engine_model": "EngineModel", "engine_configuration": "EngineConfiguration",
    "valve_train": "ValveTrainDesign", "fuel_type": "FuelTypePrimary", "fuel_type_secondary": "FuelTypeSecondary",
    "fuel_injection": "FuelInjectionType", "electrification": "ElectrificationLevel", "turbo": "Turbo",
    "transmission_style": "TransmissionStyle", "drive_type": "DriveType",
    "plant_country": "PlantCountry", "plant_city": "PlantCity",
}
_EMPTY = {"", "not applicable", "null", "none", "n/a"}


class NHTSAClientError(RuntimeError):
    """Error con un mensaje pensado para el usuario."""


class InvalidVINError(NHTSAClientError, ValueError):
    pass


class NHTSAUnavailableError(NHTSAClientError):
    pass


def mask_vin(vin: str) -> str:
    return vin[:11] + "******" if len(vin) == 17 else "***"


def normalize_name(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip().upper()


def _text(value: Any) -> str | None:
    text = str(value).strip() if value is not None else ""
    return None if text.lower() in _EMPTY else text


def _int(value: Any) -> int | None:
    text = _text(value)
    try:
        return int(float(text)) if text else None
    except ValueError:
        return None


def _float(value: Any) -> float | None:
    text = _text(value)
    try:
        return round(float(text), 2) if text else None
    except ValueError:
        return None


def _iso_date(value: Any) -> str | None:
    """recallsByVehicle usa dd/mm/aaaa → aaaa-mm-dd."""
    match = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", str(value or "").strip())
    if not match:
        return _text(value)
    day, month, year = match.groups()
    return f"{year}-{int(month):02d}-{int(day):02d}"


def error_codes(raw: str | None) -> list[str]:
    return [c.strip() for c in (raw or "").split(",") if c.strip()]


def parse_vpic(row: dict[str, Any]) -> dict[str, Any]:
    """Fila de `Results` de vPIC → campos útiles para diagnóstico (texto o número; None si vPIC no lo sabe)."""
    out: dict[str, Any] = {name: _text(row.get(key)) for name, key in _VPIC_FIELDS.items()}
    out.update({
        "year": _int(row.get("ModelYear")),
        "displacement_l": _float(row.get("DisplacementL")),
        "cylinders": _int(row.get("EngineCylinders")),
        "engine_hp": _float(row.get("EngineHP")),
        "transmission_speeds": _int(row.get("TransmissionSpeeds")),
        "error_code": _text(row.get("ErrorCode")),
        "error_text": _text(row.get("ErrorText")),
    })
    return out


def parse_recall(row: dict[str, Any]) -> dict[str, Any] | None:
    campaign = _text(row.get("NHTSACampaignNumber"))
    if campaign is None:
        return None
    return {
        "campaign": campaign,
        "manufacturer": _text(row.get("Manufacturer")),
        "component": _text(row.get("Component")) or "",
        "summary": _text(row.get("Summary")) or "",
        "consequence": _text(row.get("Consequence")),
        "remedy": _text(row.get("Remedy")),
        "notes": _text(row.get("Notes")),
        "report_date": _iso_date(row.get("ReportReceivedDate")),
        "park_it": bool(row.get("parkIt")),
        "park_outside": bool(row.get("parkOutSide")),
        "over_the_air": bool(row.get("overTheAirUpdate")),
    }


@dataclass
class VinDecodeResult:
    vin: str
    decoded: dict[str, Any]
    warnings: list[str] = field(default_factory=list)
    from_cache: bool = False
    stale: bool = False
    fetched_at: datetime | None = None
    error: str | None = None                     # por qué se usó una caché vencida
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    def as_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["fetched_at"] = self.fetched_at.isoformat() if self.fetched_at else None
        return data


@dataclass
class RecallsResult:
    make: str
    model: str
    model_year: int
    items: list[dict[str, Any]]
    from_cache: bool = False
    stale: bool = False
    fetched_at: datetime | None = None
    error: str | None = None
    scope_note: str = RECALLS_SCOPE_NOTE


class NHTSAClient:
    def __init__(self, db: Database | None = None, *, timeout_s: float = 10.0, max_retries: int = 3,
                 backoff_s: float = 0.5, offline: bool = False, client: httpx.Client | None = None,
                 vpic_url: str = VPIC_URL, recalls_url: str = RECALLS_URL,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self._db = db
        self.timeout_s = timeout_s
        self.max_retries = max(0, max_retries)
        self.backoff_s = backoff_s
        self.offline = offline
        self._client = client
        self._vpic_url = vpic_url
        self._recalls_url = recalls_url
        self._sleep = sleep

    # ------------------------------------------------------------------ HTTP con reintentos
    def _retry_delay(self, attempt: int, response: httpx.Response | None) -> float:
        header = response.headers.get("Retry-After") if response is not None else None
        if header and header.strip().isdigit():
            return min(float(header), MAX_RETRY_AFTER_S)
        return float(self.backoff_s * (2 ** attempt))

    def get_json(self, url: str, params: dict[str, str], what: str) -> Any:
        """GET con User-Agent, timeout y reintentos; NHTSAUnavailableError si no hay respuesta útil."""
        if self._client is not None:
            return self._get_with(self._client, url, params, what)
        with httpx.Client(timeout=self.timeout_s, follow_redirects=True,
                          headers={"User-Agent": USER_AGENT, "Accept": "application/json"}) as client:
            return self._get_with(client, url, params, what)

    def _get_with(self, client: httpx.Client, url: str, params: dict[str, str], what: str) -> Any:
        last: str = ""
        for attempt in range(self.max_retries + 1):
            response: httpx.Response | None = None
            try:
                response = client.get(url, params=params, timeout=self.timeout_s,
                                      headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
            except httpx.TransportError as exc:
                last = f"error de red ({type(exc).__name__})"
            else:
                if response.status_code == 200:
                    try:
                        return response.json()
                    except ValueError as exc:
                        raise NHTSAUnavailableError(f"NHTSA devolvió una respuesta que no es JSON para {what}.") from exc
                last = f"HTTP {response.status_code}"
                if response.status_code not in RETRY_STATUS:
                    raise NHTSAUnavailableError(f"NHTSA rechazó la consulta de {what} ({last}).")
            if attempt < self.max_retries:
                delay = self._retry_delay(attempt, response)
                log.info("NHTSA %s: %s; reintento %d/%d en %.1f s", what, last, attempt + 1, self.max_retries, delay)
                self._sleep(delay)
        raise NHTSAUnavailableError(f"NHTSA no respondió a la consulta de {what}: {last}.")

    # ------------------------------------------------------------------ vPIC
    def decode_vin(self, vin: str, model_year: int | None = None, force: bool = False) -> VinDecodeResult:
        """Ficha técnica del VIN. InvalidVINError si el VIN está mal o vPIC no lo reconoce;
        NHTSAUnavailableError si no hay red ni caché."""
        vin = (vin or "").strip().upper()
        if not vin:
            raise InvalidVINError("No hay VIN: conecta el auto o escríbelo.")
        if not is_valid_vin(vin):
            raise InvalidVINError(f"VIN inválido: debe tener 17 caracteres sin I, O ni Q (recibido «{vin}»).")
        cached = self._db.nhtsa_vin_cache_get(vin) if self._db is not None else None
        now = utcnow()
        if cached is not None and not force and (cached[2] > now or self.offline):
            payload, fetched, expires = cached
            return self._vin_result(vin, payload, from_cache=True, stale=expires <= now, fetched_at=fetched)
        if self.offline:
            return self._vin_fallback(vin, cached, "modo sin conexión")
        params = {"format": "json"}
        if model_year:
            params["modelyear"] = str(model_year)
        try:
            data = self.get_json(self._vpic_url.format(vin=vin), params, "decodificación del VIN")
        except NHTSAUnavailableError as exc:
            log.warning("vPIC sin respuesta para %s: %s", mask_vin(vin), exc)
            return self._vin_fallback(vin, cached, str(exc))
        rows = data.get("Results") if isinstance(data, dict) else None
        if not rows or not isinstance(rows[0], dict):
            raise NHTSAUnavailableError("vPIC respondió sin resultados.")
        decoded = parse_vpic(rows[0])
        codes = error_codes(decoded.get("error_code"))
        if decoded["make"] is None and decoded["year"] is None:
            reason = "; ".join(_VPIC_ERRORS.get(c, f"código {c}") for c in codes if c != "0") or "sin datos"
            raise InvalidVINError(f"vPIC no reconoce el VIN {mask_vin(vin)}: {reason}.")
        payload = {"decoded": decoded, "raw": rows[0]}
        if self._db is not None:
            self._db.nhtsa_vin_cache_put(vin, payload, now, now + VIN_TTL)
        log.info("vPIC: VIN %s decodificado (%s %s %s)", mask_vin(vin), decoded["year"], decoded["make"],
                 decoded["model"])
        return self._vin_result(vin, payload, from_cache=False, stale=False, fetched_at=now)

    def _vin_fallback(self, vin: str, cached: tuple[Any, datetime, datetime] | None, reason: str) -> VinDecodeResult:
        if cached is not None:
            return self._vin_result(vin, cached[0], from_cache=True, stale=True, fetched_at=cached[1], error=reason)
        legacy = self._db.get_vin_cache_raw(vin) if self._db is not None else None
        rows = legacy.get("Results") if isinstance(legacy, dict) else None
        if rows and isinstance(rows[0], dict):     # la identificación del auto ya guardó la respuesta de vPIC
            payload = {"decoded": parse_vpic(rows[0]), "raw": rows[0]}
            return self._vin_result(vin, payload, from_cache=True, stale=True, fetched_at=None, error=reason)
        raise NHTSAUnavailableError(f"Sin datos de NHTSA para este VIN ({reason}) y sin copia guardada.")

    @staticmethod
    def _vin_result(vin: str, payload: Any, *, from_cache: bool, stale: bool, fetched_at: datetime | None,
                    error: str | None = None) -> VinDecodeResult:
        decoded = dict(payload.get("decoded") or {}) if isinstance(payload, dict) else {}
        raw = dict(payload.get("raw") or {}) if isinstance(payload, dict) else {}
        warnings = [_VPIC_ERRORS.get(c, f"aviso de vPIC {c}") for c in error_codes(decoded.get("error_code"))
                    if c != "0"]
        if "1" not in error_codes(decoded.get("error_code")) and not vin_check_digit_ok(vin):
            warnings.append(_VPIC_ERRORS["1"])
        return VinDecodeResult(vin, decoded, warnings, from_cache, stale, fetched_at, error, raw)

    # ------------------------------------------------------------------ recalls
    def recalls(self, make: str, model: str, model_year: int, force: bool = False) -> RecallsResult:
        make_n, model_n = normalize_name(make), normalize_name(model)
        if not make_n or not model_n or not model_year:
            raise NHTSAClientError("Faltan año, marca o modelo para consultar recalls.")
        cached = self._db.nhtsa_recalls_cache_get(make_n, model_n, model_year) if self._db is not None else None
        now = utcnow()
        if cached is not None and not force and (cached[2] > now or self.offline):
            return RecallsResult(make_n, model_n, model_year, list(cached[0]), True, cached[2] <= now, cached[1])
        if self.offline:
            if cached is not None:
                return RecallsResult(make_n, model_n, model_year, list(cached[0]), True, True, cached[1],
                                     "modo sin conexión")
            raise NHTSAUnavailableError("Modo sin conexión y sin recalls guardados para este modelo.")
        params = {"make": make_n, "model": model_n, "modelYear": str(model_year)}
        try:
            data = self.get_json(self._recalls_url, params, "recalls")
        except NHTSAUnavailableError as exc:
            log.warning("Recalls NHTSA sin respuesta para %s %s %s: %s", model_year, make_n, model_n, exc)
            if cached is not None:
                return RecallsResult(make_n, model_n, model_year, list(cached[0]), True, True, cached[1], str(exc))
            raise
        rows = (data.get("results") or data.get("Results") or []) if isinstance(data, dict) else []
        items = [r for r in (parse_recall(row) for row in rows if isinstance(row, dict)) if r is not None]
        items.sort(key=lambda r: r.get("report_date") or "", reverse=True)
        if self._db is not None:
            self._db.nhtsa_recalls_cache_put(make_n, model_n, model_year, items, now, now + RECALLS_TTL)
        return RecallsResult(make_n, model_n, model_year, items, False, False, now)

    def get_recalls(self, make: str, model: str, model_year: int) -> list[dict[str, Any]]:
        """Lista de campañas (para usos simples). `recalls()` da además el origen (caché, vencida) y la nota."""
        return self.recalls(make, model, model_year).items

    def invalidate(self, vin: str | None = None, make: str | None = None, model: str | None = None,
                   model_year: int | None = None) -> int:
        if self._db is None:
            return 0
        vehicle = ((normalize_name(make), normalize_name(model), model_year)
                   if make and model and model_year else None)
        if vin is None and vehicle is None:
            return 0
        return self._db.nhtsa_cache_invalidate(vin=vin.strip().upper() if vin else None, vehicle=vehicle)
