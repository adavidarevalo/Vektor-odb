"""Identificación del vehículo conectado, compartida por el CLI y la app de escritorio.

VIN (0902) → perfil guardado con capacidades en caché, o interrogación de bitmaps → NHTSA/caché.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..config import AppConfig
from ..models.vehicle import ECUCapabilities, ProtocolInfo, VehicleProfile
from ..obd.discovery import discover_capabilities, read_vin
from ..obd.protocol import ELM327
from ..storage.database import Database
from .vin_decoder import VinDecoderService


@dataclass
class ResolvedVehicle:
    vin: str | None
    profile: VehicleProfile | None
    caps: ECUCapabilities
    caps_from_cache: bool


def identify_vehicle(
    elm: ELM327,
    protocol: ProtocolInfo,
    db: Database,
    cfg: AppConfig,
    force_discovery: bool = False,
    allow_network: bool = True,
) -> ResolvedVehicle:
    from_cache = False
    if force_discovery:
        caps = discover_capabilities(elm)
        vin = read_vin(elm, caps)
    else:
        vin = read_vin(elm, None)
        stored = db.get_vehicle(vin) if vin else None
        if stored is not None and stored.capabilities is not None:
            caps, from_cache = stored.capabilities, True
        else:
            caps = discover_capabilities(elm)

    if vin is None:
        return ResolvedVehicle(None, None, caps, from_cache)

    if not from_cache:
        db.save_capabilities(vin, caps, protocol.description)
    decoded = VinDecoderService(db, cfg.nhtsa_url, cfg.http_timeout_s).decode(vin, allow_network=allow_network)
    decoded.protocol = protocol.description
    db.upsert_vehicle(decoded)
    merged = db.get_vehicle(vin)
    profile = merged.model_copy(update={"source": decoded.source}) if merged else decoded
    return ResolvedVehicle(vin, profile, caps, from_cache)
