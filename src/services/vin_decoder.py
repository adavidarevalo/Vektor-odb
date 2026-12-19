"""Decodificación de VIN con NHTSA vPIC + caché persistente en SQLite.

Tras la primera consulta exitosa, el VIN se resuelve 100% offline desde `vin_cache`.
Si no hay red y tampoco caché, se devuelve un perfil con `decoded=False` (nunca lanza).
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from ..models.vehicle import VehicleProfile
from ..obd.decoders import is_valid_vin, vin_check_digit_ok
from ..storage.database import Database

log = logging.getLogger(__name__)


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return None if text in {"", "Not Applicable", "null", "0"} else text


def _to_int(value: Any) -> int | None:
    text = _clean(value)
    try:
        return int(float(text)) if text else None
    except ValueError:
        return None


def _to_float(value: Any) -> float | None:
    text = _clean(value)
    try:
        return round(float(text), 2) if text else None
    except ValueError:
        return None


def parse_vpic_result(result: dict[str, Any]) -> dict[str, Any]:
    """Normaliza un elemento de `Results` de DecodeVinValues."""
    return {
        "year": _to_int(result.get("ModelYear")),
        "make": _clean(result.get("Make")),
        "model": _clean(result.get("Model")),
        "trim": _clean(result.get("Trim")) or _clean(result.get("Series")),
        "displacement_l": _to_float(result.get("DisplacementL")),
        "cylinders": _to_int(result.get("EngineCylinders")),
        "fuel_type": _clean(result.get("FuelTypePrimary")),
        "error_code": _clean(result.get("ErrorCode")),
        "error_text": _clean(result.get("ErrorText")),
    }


class VinDecoderService:
    def __init__(self, db: Database, base_url: str, timeout_s: float, client: httpx.Client | None = None) -> None:
        self._db = db
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout_s
        self._client = client

    def _fetch(self, vin: str) -> dict[str, Any]:
        url = f"{self._base_url}/{vin}"
        params = {"format": "json"}
        if self._client is not None:
            response = self._client.get(url, params=params, timeout=self._timeout)
        else:
            with httpx.Client(timeout=self._timeout, headers={"User-Agent": "vektor-obd/0.1"}) as client:
                response = client.get(url, params=params)
        response.raise_for_status()
        data: dict[str, Any] = response.json()
        return data

    def decode(self, vin: str, allow_network: bool = True) -> VehicleProfile:
        vin = vin.strip().upper()
        if not is_valid_vin(vin):
            raise ValueError(f"VIN inválido: {vin!r}")
        if not vin_check_digit_ok(vin):
            log.info("El dígito verificador del VIN no coincide (normal en VINs fuera de Norteamérica)")

        cached = self._db.get_vin_cache(vin)
        if cached is not None:
            return self._profile(vin, cached, "cache")

        if not allow_network:
            return VehicleProfile(vin=vin, decoded=False, source="offline")

        try:
            raw = self._fetch(vin)
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("NHTSA vPIC no disponible (%s); se continúa sin decodificar", exc)
            return VehicleProfile(vin=vin, decoded=False, source="offline")

        results = raw.get("Results") or []
        if not results or not isinstance(results[0], dict):
            log.warning("Respuesta vPIC sin resultados para %s", vin)
            return VehicleProfile(vin=vin, decoded=False, source="offline")

        decoded = parse_vpic_result(results[0])
        if decoded["make"] is None and decoded["year"] is None:
            log.warning("vPIC no reconoció el VIN %s: %s", vin, decoded.get("error_text"))
            return VehicleProfile(vin=vin, decoded=False, source="offline")
        self._db.put_vin_cache(vin, decoded, raw, decoded.get("error_code"))
        return self._profile(vin, decoded, "nhtsa")

    @staticmethod
    def _profile(vin: str, decoded: dict[str, Any], source: str) -> VehicleProfile:
        return VehicleProfile(
            vin=vin,
            year=decoded.get("year"),
            make=decoded.get("make"),
            model=decoded.get("model"),
            trim=decoded.get("trim"),
            displacement_l=decoded.get("displacement_l"),
            cylinders=decoded.get("cylinders"),
            fuel_type=decoded.get("fuel_type"),
            decoded=True,
            source="cache" if source == "cache" else "nhtsa",
        )
