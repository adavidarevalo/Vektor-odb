"""Loads, validates and matches declarative DID profiles (YAML/JSON) with the connected vehicle.

Search order: `~/.config/vektor-obd/profiles` (the user's, wins on repeated names),
those downloaded from OBDb (`<data>/obdb/`) and then the repository's `profiles/`. An invalid file does
not prevent the others from loading: it is reported with its path and the exact location of the error.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from ..models.extended import DIDDefinition, VehicleProfileSpec
from ..models.vehicle import ECUCapabilities, VehicleProfile

log = logging.getLogger(__name__)

PROFILE_SUFFIXES = (".yaml", ".yml", ".json")


class ProfileError(Exception):
    pass


@dataclass
class LoadedProfile:
    path: Path
    spec: VehicleProfileSpec | None
    error: str | None = None
    origin: str = "user"


@dataclass
class ProfileMatch:
    spec: VehicleProfileSpec
    path: Path
    score: int
    reasons: list[str] = field(default_factory=list)
    usable_dids: list[DIDDefinition] = field(default_factory=list)
    redundant_dids: list[tuple[DIDDefinition, str]] = field(default_factory=list)
    incompatible_dids: list[tuple[DIDDefinition, str]] = field(default_factory=list)

    @property
    def compatible(self) -> bool:
        return bool(self.usable_dids)


def _read_document(path: Path) -> Any:
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        return json.loads(text)
    try:
        import yaml
    except ImportError as exc:  # pragma: no cover - pyyaml is a declared dependency
        raise ProfileError("Para perfiles YAML instala pyyaml (pip install pyyaml) o usa JSON") from exc
    return yaml.safe_load(text)  # safe_load: never builds arbitrary Python objects


def _format_validation(exc: ValidationError) -> str:
    lines = []
    for err in exc.errors()[:8]:
        location = ".".join(str(p) for p in err["loc"]) or "(raíz)"
        lines.append(f"  · {location}: {err['msg']}")
    extra = f"\n  … y {exc.error_count() - 8} errores más" if exc.error_count() > 8 else ""
    return "\n".join(lines) + extra


def load_profile_file(path: Path) -> VehicleProfileSpec:
    try:
        document = _read_document(path)
    except (OSError, json.JSONDecodeError) as exc:
        raise ProfileError(f"{path}: no se pudo leer: {exc}") from exc
    except Exception as exc:  # yaml.YAMLError without importing yaml in the module
        raise ProfileError(f"{path}: YAML inválido: {exc}") from exc
    if not isinstance(document, dict):
        raise ProfileError(f"{path}: el perfil debe ser un objeto con name, modules y dids")
    try:
        return VehicleProfileSpec.model_validate(document)
    except ValidationError as exc:
        raise ProfileError(f"{path}: perfil inválido\n{_format_validation(exc)}") from exc


def discover_profiles(directories: list[Path], origins: list[str] | None = None) -> list[LoadedProfile]:
    """Load every profile from the given directories. The first one with a given `name` wins."""
    result: list[LoadedProfile] = []
    seen: set[str] = set()
    for index, directory in enumerate(directories):
        if not directory.is_dir():
            continue
        if origins is not None:
            origin = origins[index]
        else:
            origin = "user" if index == 0 and len(directories) > 1 else "bundled"
        for path in sorted(p for p in directory.iterdir() if p.suffix.lower() in PROFILE_SUFFIXES):
            try:
                spec = load_profile_file(path)
            except ProfileError as exc:
                log.warning("%s", exc)
                result.append(LoadedProfile(path, None, str(exc), origin))
                continue
            if spec.name in seen:
                log.info("Profile %r in %s ignored: one with that name already exists", spec.name, path)
                continue
            seen.add(spec.name)
            result.append(LoadedProfile(path, spec, None, origin))
    return result


def engine_label(vehicle: VehicleProfile) -> str:
    parts = []
    if vehicle.displacement_l:
        parts.append(f"{vehicle.displacement_l:.1f} L")
    if vehicle.cylinders:
        parts.append(f"{vehicle.cylinders} cil")
    return " ".join(parts)


def _bus_bits(protocol_number: str | None) -> int | None:
    if not protocol_number:
        return None
    number = protocol_number.upper()
    if number in {"7", "9", "A"}:
        return 29
    if number in {"6", "8", "B", "C"}:
        return 11
    return None


def match_profile(
    loaded: LoadedProfile, vehicle: VehicleProfile | None, caps: ECUCapabilities | None, protocol_number: str | None
) -> ProfileMatch | None:
    """Score a profile against the vehicle and cross it with what the ECU already exposes in Mode 01.

    Returns None if the profile explicitly excludes this vehicle."""
    spec = loaded.spec
    if spec is None:
        return None
    crit = spec.vehicle_match
    score = 0
    reasons: list[str] = []
    if vehicle is not None:
        vin = vehicle.vin.upper()
        if crit.vin_prefixes:
            hit = next((p for p in crit.vin_prefixes if vin.startswith(p)), None)
            if hit is None:
                return None
            score += 40 + len(hit)
            reasons.append(f"VIN empieza por {hit}")
        if crit.makes:
            if (vehicle.make or "").upper() not in crit.makes:
                return None
            score += 10
            reasons.append(f"marca {vehicle.make}")
        if crit.models:
            if (vehicle.model or "").upper() not in crit.models:
                return None
            score += 15
            reasons.append(f"modelo {vehicle.model}")
        if crit.year_min is not None or crit.year_max is not None:
            if vehicle.year is None:
                reasons.append("año desconocido (no verificado)")
            elif not ((crit.year_min or 0) <= vehicle.year <= (crit.year_max or 9999)):
                return None
            else:
                score += 5
                reasons.append(f"año {vehicle.year}")
        if crit.engine_contains:
            label = engine_label(vehicle)
            if label and crit.engine_contains.lower() not in label.lower():
                return None
            score += 5 if label else 0
        if crit.cylinders is not None and vehicle.cylinders is not None:
            if vehicle.cylinders != crit.cylinders:
                return None
            score += 5
    bits = _bus_bits(protocol_number)
    if crit.can_bits is not None and bits is not None:
        if crit.can_bits != bits:
            return None
        score += 5
        reasons.append(f"bus CAN {bits} bits")
    if not reasons:
        reasons.append("perfil genérico (sin criterio de vehículo)")

    match = ProfileMatch(spec=spec, path=loaded.path, score=score, reasons=reasons)
    for did in spec.dids:
        module = spec.module(did.target_module)
        tx = did.tx_header or module.tx_header
        width = 29 if len(tx) == 8 else 11
        if bits is not None and width != bits:
            match.incompatible_dids.append((did, f"header de {width} bits en un bus de {bits} bits"))
            continue
        if bits is None and protocol_number is not None:
            match.incompatible_dids.append((did, "el protocolo del vehículo no es CAN (ISO 15765)"))
            continue
        if did.mode01_pid and caps is not None and caps.supports(int(did.mode01_pid, 16)):
            match.redundant_dids.append((did, f"la ECU ya expone el PID 01{did.mode01_pid.upper()} en Mode 01"))
        match.usable_dids.append(did)
    return match


def match_profiles(
    loaded: list[LoadedProfile], vehicle: VehicleProfile | None, caps: ECUCapabilities | None,
    protocol_number: str | None,
) -> list[ProfileMatch]:
    matches = [m for m in (match_profile(p, vehicle, caps, protocol_number) for p in loaded) if m is not None]
    return sorted(matches, key=lambda m: (-m.score, m.spec.name))


@dataclass
class ProfileLibrary:
    """Facade used by the CLI and the UI."""

    user_dir: Path
    bundled_dir: Path
    loaded: list[LoadedProfile] = field(default_factory=list)
    obdb_dir: Path | None = None          # profiles downloaded from OBDb (community, unverified)

    def reload(self) -> list[LoadedProfile]:
        directories = [self.user_dir] + ([self.obdb_dir] if self.obdb_dir else []) + [self.bundled_dir]
        origins = ["user"] + (["obdb"] if self.obdb_dir else []) + ["bundled"]
        self.loaded = discover_profiles(directories, origins)
        return self.loaded

    @property
    def errors(self) -> list[LoadedProfile]:
        return [p for p in self.loaded if p.error]

    def by_name(self, name: str) -> LoadedProfile | None:
        lowered = name.lower()
        return next((p for p in self.loaded if p.spec and (p.spec.name.lower() == lowered
                                                          or p.path.stem.lower() == lowered)), None)

    def best_for(
        self, vehicle: VehicleProfile | None, caps: ECUCapabilities | None, protocol_number: str | None
    ) -> list[ProfileMatch]:
        if not self.loaded:
            self.reload()
        return [m for m in match_profiles(self.loaded, vehicle, caps, protocol_number) if m.compatible]

    def install(self, source: Path) -> Path:
        """Validate and copy a profile to the user's directory."""
        spec = load_profile_file(source)
        self.user_dir.mkdir(parents=True, exist_ok=True)
        target = self.user_dir / source.name
        target.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
        log.info("Profile %r installed in %s", spec.name, target)
        self.reload()
        return target
