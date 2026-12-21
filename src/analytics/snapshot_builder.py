"""Constructor del `TelemetrySnapshot`: JSON compacto y bajo en tokens para Claude.

Incluye sólo lo que el vehículo realmente soporta y declara explícitamente qué sensores
clave faltan, para que el modelo no pida datos imposibles de obtener en ese auto.
El VIN se anonimiza por defecto (últimos 6 caracteres = número de serie).
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import datetime

from ..models.diagnostics import (
    CapabilityInfo,
    CaptureInfo,
    DerivedMetrics,
    DiagnosticsInfo,
    DTCEntry,
    TelemetrySnapshot,
    VehicleIdentity,
)
from ..models.extended import (
    CanCaptureSummary,
    DIDDefinition,
    ExtendedReading,
    ExtendedSummary,
    NoteContext,
    SessionComparison,
)
from ..models.obdex import DTCContext
from ..models.telemetry import DTCCode, FreezeFrame, PIDReading, ReadinessStatus
from ..models.vehicle import ECUCapabilities, OdometerReading, VehicleProfile
from ..obd.decoders import PID_TABLE
from ..services.nhtsa_service import NHTSAService
from ..services.obdex_lookup import OBDexLookup
from ..storage.database import Database
from .derived_metrics import compute_derived_metrics

# Sensores cuya ausencia cambia el diagnóstico (se reportan como "missing" si el auto no los anuncia).
KEY_SENSORS: dict[int, str] = {
    0x03: "0103 Estado del lazo de combustible",
    0x06: "0106 STFT banco 1",
    0x07: "0107 LTFT banco 1",
    0x0A: "010A Presión de combustible (manométrica)",
    0x0B: "010B Presión del colector (MAP)",
    0x10: "0110 Flujo de aire (MAF)",
    0x14: "0114 Sensor O2 B1S1",
    0x15: "0115 Sensor O2 B1S2 (post-catalizador)",
    0x22: "0122 Presión de riel relativa al vacío",
    0x23: "0123 Presión de riel (inyección directa/diésel)",
    0x2F: "012F Nivel de combustible",
    0x42: "0142 Voltaje del módulo de control",
    0x44: "0144 Lambda comandada",
    0x46: "0146 Temperatura ambiente",
    0x5C: "015C Temperatura de aceite",
    0xA6: "01A6 Odómetro",
}
_BANK2_SENSORS = {0x08: "0108 STFT banco 2", 0x09: "0109 LTFT banco 2", 0x18: "0118 Sensor O2 B2S1"}


def anonymize_vin(vin: str) -> str:
    """Conserva WMI + VDS + año/planta (11 caracteres) y enmascara el número de serie."""
    return vin[:11] + "*" * (len(vin) - 11) if len(vin) == 17 else "*" * len(vin)


def capability_info(caps: ECUCapabilities) -> CapabilityInfo:
    supported: dict[str, str] = {}
    for pid in sorted(caps.mode01):
        definition = PID_TABLE.get(pid)
        if pid == 0x01:
            supported["0101"] = "Estado MIL y monitores"
        elif definition is not None:
            supported[f"01{pid:02X}"] = definition.name
        else:
            supported[f"01{pid:02X}"] = "soportado (sin decodificar)"
    missing = [label for pid, label in KEY_SENSORS.items() if pid not in caps.mode01]
    # MAF/MAP: es normal tener sólo uno de los dos.
    if caps.has_map and not caps.has_maf:
        missing = [m for m in missing if not m.startswith("0110")] + ["0110 MAF (no equipado: motor speed-density con MAP)"]
    elif caps.has_maf and not caps.has_map:
        missing = [m for m in missing if not m.startswith("010B")] + ["010B MAP (no equipado: carga calculada por MAF)"]
    if caps.has_bank2:
        missing += [label for pid, label in _BANK2_SENSORS.items() if pid not in caps.mode01]
    return CapabilityInfo(
        air_metering=caps.air_metering, has_bank2=caps.has_bank2, supported_pids=supported,
        missing_key_sensors=missing,
    )


def pid_means(samples: Sequence[PIDReading], window_s: float | None = None) -> dict[str, float]:
    """Promedio por PID Mode 01 ('0106' → 4.7) de la ventana analizada, para compararlo con el rango normal."""
    if not samples:
        return {}
    cutoff = samples[-1].timestamp.timestamp() - window_s if window_s else None
    sums: dict[str, list[float]] = {}
    for s in samples:
        if s.pid is None or (cutoff is not None and s.timestamp.timestamp() < cutoff):
            continue
        acc = sums.setdefault(s.key, [0.0, 0.0])
        acc[0] += s.value
        acc[1] += 1
    return {key: total / count for key, (total, count) in sums.items() if count}


def diagnostics_info(
    dtcs: list[DTCCode], mil_on: bool | None, readiness: ReadinessStatus | None, freeze_frame: FreezeFrame | None,
    obdex: OBDexLookup | None = None, pid_values: Mapping[str, float] | None = None,
) -> DiagnosticsInfo:
    seen: set[tuple[str, str]] = set()
    entries: list[DTCEntry] = []
    # Una sola consulta para todo el escaneo; el contexto se adjunta a la primera aparición de cada código
    # (si el mismo código está almacenado y permanente, no se repite el texto: menos tokens).
    context: dict[str, DTCContext] = obdex.dtc_context(dtcs) if obdex is not None and dtcs else {}
    described: set[str] = set()
    for d in dtcs:
        if (d.code, d.kind) in seen:
            continue
        seen.add((d.code, d.kind))
        entry = DTCEntry(code=d.code, kind=d.kind, description=d.description)
        if d.code in context and d.code not in described:
            entry.obdex = context[d.code]
            described.add(d.code)
        entries.append(entry)
    info = DiagnosticsInfo(mil_on=readiness.mil_on if readiness else mil_on, dtcs=entries)
    if readiness is not None:
        info.monitors_ready = [m.name for m in readiness.ready]
        info.monitors_incomplete = [m.name for m in readiness.incomplete]
    if freeze_frame is not None:
        ff = {"trigger": freeze_frame.trigger_dtc or "—"}
        for r in freeze_frame.readings:
            ff[r.name] = f"{r.value:g} {r.unit}".strip()
        info.freeze_frame = ff
    if obdex is not None and pid_values:
        info.pid_alerts = [a.compact() for a in obdex.pid_alerts(pid_values)]
    return info


def build_snapshot(
    *,
    profile: VehicleProfile | None,
    vin: str | None,
    caps: ECUCapabilities,
    metrics: DerivedMetrics,
    source: str,
    session_id: int | None,
    duration_s: float,
    protocol: str | None,
    dtcs: list[DTCCode],
    mil_on: bool | None,
    readiness: ReadinessStatus | None,
    freeze_frame: FreezeFrame | None,
    odometer: OdometerReading | None,
    anonymize: bool = True,
    extended: list[ExtendedSummary] | None = None,
    extended_unavailable: list[str] | None = None,
    can: CanCaptureSummary | None = None,
    knowledge: list[NoteContext] | None = None,
    comparison: SessionComparison | None = None,
    obdex: OBDexLookup | None = None,
    pid_values: Mapping[str, float] | None = None,
) -> TelemetrySnapshot:
    identity = VehicleIdentity(vin=(anonymize_vin(vin) if anonymize else vin) if vin else None, vin_anonymized=anonymize)
    if profile is not None:
        identity.year, identity.make, identity.model, identity.trim = profile.year, profile.make, profile.model, profile.trim
        identity.engine = profile.engine_summary() if profile.decoded else None
        identity.fuel_type = profile.fuel_type
    if odometer is not None and odometer.value_km is not None:
        identity.odometer_km = round(odometer.value_km, 1)
        identity.odometer_source = odometer.source
    return TelemetrySnapshot(
        vehicle=identity,
        capture=CaptureInfo(
            source="live" if source == "live" else "session", session_id=session_id, mode=metrics.mode,
            duration_s=round(duration_s, 1), analyzed_window_s=metrics.window_s, protocol=protocol,
            sample_count=metrics.sample_count,
        ),
        capabilities=capability_info(caps),
        diagnostics=diagnostics_info(dtcs, mil_on, readiness, freeze_frame, obdex, pid_values),
        metrics=metrics,
        extended=extended or [],
        extended_unavailable=extended_unavailable or [],
        can=can,
        knowledge=knowledge or [],
        comparison=comparison,
    )


# ---------------------------------------------------------------------------- Fase 4
def summarize_extended(
    samples: Sequence[PIDReading],
    specs: Mapping[str, DIDDefinition] | None = None,
    meta: Mapping[str, tuple[str, str]] | None = None,
    window_s: float | None = None,
    verifications: Mapping[str, str] | None = None,
) -> list[ExtendedSummary]:
    """Resume las lecturas "X:<key>" (DIDs Mode 22) con min/max/prom/último y rango esperado.

    `verifications`: key → resumen de la calibración del técnico en este auto. Una señal calibrada cuenta
    como verificada aunque su definición sea comunitaria (su valor ya viene corregido)."""
    ext = sorted((s for s in samples if s.key.startswith("X:")), key=lambda s: s.timestamp)
    if window_s and ext:
        end = ext[-1].timestamp
        ext = [s for s in ext if (end - s.timestamp).total_seconds() <= window_s]
    grouped: dict[str, list[PIDReading]] = {}
    for s in ext:
        grouped.setdefault(s.key[2:], []).append(s)
    result: list[ExtendedSummary] = []
    for key, rows in grouped.items():
        values = [r.value for r in rows]
        spec = (specs or {}).get(key)
        module, did = (meta or {}).get(key, (rows[-1].ecu or "?", "?"))
        if spec is not None:
            module, did = spec.target_module, spec.did
        lo = spec.expected_min if spec else None
        hi = spec.expected_max if spec else None
        out = any((lo is not None and v < lo) or (hi is not None and v > hi) for v in values)
        result.append(ExtendedSummary(
            key=key, name=rows[-1].name, module=module, did=did, unit=rows[-1].unit, n=len(values),
            min=round(min(values), 2), max=round(max(values), 2), avg=round(sum(values) / len(values), 2),
            last=round(values[-1], 2), expected_min=lo, expected_max=hi, out_of_range=out,
            source=spec.source if spec else None,
            verified=(spec.verified if spec else True) or key in (verifications or {}),
            verification=(verifications or {}).get(key)))
    return sorted(result, key=lambda s: (s.module, s.key))


def unavailable_from_readings(readings: Sequence[ExtendedReading]) -> list[str]:
    """DIDs que nunca respondieron bien: 'TCM 1104 Adaptación de cambios: NRC 0x33 …'."""
    ok = {r.key for r in readings if r.status == "ok"}
    out: dict[str, str] = {}
    for r in readings:
        if r.key not in ok and r.status != "ok":
            out[r.key] = f"{r.module} {r.mode}{r.did} {r.name}: {r.detail or r.status}"
    return list(out.values())[:20]


def extended_meta(readings: Sequence[ExtendedReading]) -> dict[str, tuple[str, str]]:
    return {r.key: (r.module, r.did) for r in readings}


def odometer_from_samples(samples: list[PIDReading], profile: VehicleProfile | None) -> OdometerReading | None:
    """Odómetro al final de una sesión grabada: 01A6 si se registró, si no base + último 0131."""
    official = [s for s in samples if s.key == "01A6"]
    if official:
        return OdometerReading(value_km=official[-1].value, source="ecu", read_at=official[-1].timestamp)
    distance = [s for s in samples if s.key == "0131"]
    if distance and profile is not None and profile.odometer_base_km is not None:
        return OdometerReading(
            value_km=profile.odometer_base_km + distance[-1].value, source="estimated",
            base_km=profile.odometer_base_km, distance_since_clear_km=distance[-1].value,
            read_at=distance[-1].timestamp,
        )
    return None


class SnapshotError(ValueError):
    pass


def snapshot_from_session(
    db: Database,
    session_id: int,
    window_s: float | None = None,
    anonymize: bool = True,
    source: str = "session",
    did_specs: Mapping[str, DIDDefinition] | None = None,
    verifications: Mapping[str, str] | None = None,
) -> TelemetrySnapshot:
    session = db.get_session(session_id)
    if session is None:
        raise SnapshotError(f"La sesión #{session_id} no existe")
    samples = db.get_session_samples(session_id)
    if not samples:
        raise SnapshotError(f"La sesión #{session_id} no tiene muestras de telemetría")
    profile = db.get_vehicle(session.vin) if session.vin else None
    caps = profile.capabilities if profile and profile.capabilities else ECUCapabilities(
        mode01={s.pid for s in samples if s.pid is not None}
    )
    readiness: ReadinessStatus | None = None
    freeze_frame: FreezeFrame | None = None
    raw_diag = db.get_session_diagnostic_json(session_id)
    if raw_diag:
        data = json.loads(raw_diag)
        if data.get("readiness"):
            readiness = ReadinessStatus.model_validate(data["readiness"])
        if data.get("freeze_frame"):
            freeze_frame = FreezeFrame.model_validate(data["freeze_frame"])
    dtcs, mil_on = db.get_session_dtcs(session_id)
    metrics = compute_derived_metrics(samples, session.mode, window_s)
    end: datetime = session.ended_at or samples[-1].timestamp
    ext_readings = db.get_extended_readings(session_id)
    return build_snapshot(
        extended=summarize_extended(samples, did_specs, extended_meta(ext_readings), window_s, verifications),
        extended_unavailable=unavailable_from_readings(ext_readings),
        can=db.latest_can_summary(session_id=session_id),
        profile=profile, vin=session.vin, caps=caps, metrics=metrics, source=source, session_id=session_id,
        duration_s=(end - session.started_at).total_seconds(), protocol=session.protocol, dtcs=dtcs, mil_on=mil_on,
        readiness=readiness, freeze_frame=freeze_frame, odometer=odometer_from_samples(samples, profile),
        anonymize=anonymize, obdex=OBDexLookup(db), pid_values=pid_means(samples, window_s),
    )


def attach_safety(snapshot: TelemetrySnapshot, nhtsa: NHTSAService, profile: VehicleProfile | None,
                  limit: int = 5) -> TelemetrySnapshot:
    """Agrega el bloque NHTSA acotado (si el auto tiene año/marca/modelo) priorizado por los DTC del snapshot.

    Los recalls ya vienen en `safety`: se quitan de `knowledge` las notas que son copia de recalls NHTSA
    para no mandar lo mismo dos veces.
    """
    if profile is None:
        return snapshot
    spec = nhtsa.vin_spec(profile.vin)
    if spec:
        speeds = spec.get("transmission_speeds")
        transmission = " ".join(str(x) for x in (spec.get("transmission_style"),
                                                  f"{speeds} vel." if speeds else None) if x)
        snapshot.vehicle.transmission = transmission or None
        snapshot.vehicle.drive_type = spec.get("drive_type")
        detail = ", ".join(str(x) for x in (spec.get("engine_model"),
                                             f"{spec['engine_hp']:g} hp" if spec.get("engine_hp") else None,
                                             spec.get("turbo") and f"turbo: {spec['turbo']}") if x)
        if detail:
            snapshot.vehicle.engine = f"{snapshot.vehicle.engine} ({detail})" if snapshot.vehicle.engine else detail
    if not (profile.year and profile.make and profile.model):
        return snapshot
    codes = sorted({d.code for d in snapshot.diagnostics.dtcs})
    titles = {d.code: d.obdex.title for d in snapshot.diagnostics.dtcs if d.obdex is not None}
    snapshot.safety = nhtsa.summarize(profile.make, profile.model, profile.year, codes, titles, limit=limit)
    snapshot.knowledge = [k for k in snapshot.knowledge if not k.source.startswith("NHTSA")]
    return snapshot


def to_compact_json(snapshot: TelemetrySnapshot) -> str:
    """JSON sin espacios, sin nulos ni listas vacías: menos tokens."""
    data = snapshot.model_dump(mode="json", exclude_none=True)
    return json.dumps(_prune(data), ensure_ascii=False, separators=(",", ":"))


def _prune(value: object) -> object:
    if isinstance(value, dict):
        return {k: _prune(v) for k, v in value.items() if v not in ([], {}, None)}
    if isinstance(value, list):
        return [_prune(v) for v in value]
    return value
