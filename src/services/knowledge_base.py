"""Local technical knowledge per vehicle: workshop notes, measurements, procedures, own files
and public NHTSA recalls, with FTS5 search ("local RAG" without embeddings or network).

Scope (by VIN or by Year + Make + Model + Engine):
- A note with a VIN applies only to that car.
- A note without a VIN (make + model [+ year]) applies to every car of that family: ideal for
  pinouts, procedures and bulletins.

Selection for Claude (`relevant_context`): pinned + hand-picked + those the search engine
relates to the snapshot's DTCs / trim pattern / findings + recent repairs, within a
character budget so the prompt does not bloat. Nothing is downloaded from commercial sources:
only NHTSA's public recalls endpoint and whatever the user records.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx

from ..models.extended import NoteCategory, NoteContext, VehicleNote
from ..models.vehicle import VehicleProfile, utcnow
from ..storage.database import Database

log = logging.getLogger(__name__)

TEXT_SUFFIXES = {".txt", ".md", ".markdown", ".csv", ".log", ".json", ".yaml", ".yml"}
MAX_INDEXED_TEXT = 20_000  # characters of a text file indexed in FTS

# Search terms per DTC / pattern: they link the snapshot with notes written in natural language.
_DTC_TERMS: dict[str, list[str]] = {
    "P0171": ["vacio", "fuga", "pobre", "maf", "admision", "humo", "inyector", "presion combustible"],
    "P0174": ["vacio", "fuga", "pobre", "maf", "admision", "humo", "banco 2"],
    "P0172": ["rico", "inyector", "presion combustible", "regulador"],
    "P0175": ["rico", "inyector", "banco 2"],
    "P0300": ["misfire", "falla encendido", "bujia", "bobina", "compresion"],
    "P0420": ["catalizador", "o2", "sonda"],
    "P0430": ["catalizador", "banco 2", "sonda"],
    "P0440": ["evap", "canister", "purga"],
    "P0442": ["evap", "fuga", "tapon", "humo", "canister"],
    "P0455": ["evap", "fuga", "tapon"],
    "P0128": ["termostato", "refrigerante"],
    "P0101": ["maf", "admision", "filtro aire"],
    "P0562": ["voltaje", "bateria", "alternador", "masa"],
}
_PATTERN_TERMS: dict[str, list[str]] = {
    "vacuum_leak_suspected": ["vacio", "fuga", "admision", "humo", "pcv", "multiple"],
    "fuel_delivery_suspected": ["bomba", "presion combustible", "filtro combustible", "inyector"],
    "maf_scaling_suspected": ["maf", "limpieza", "sensor maf"],
    "lean_overall": ["pobre", "fuga", "maf"],
    "rich_overall": ["rico", "inyector", "regulador"],
    "bank_imbalance": ["banco", "inyector", "multiple"],
}
_CATEGORY_LABEL: dict[str, str] = {
    "note": "nota", "measurement": "medición", "procedure": "procedimiento", "repair": "reparación",
    "pinout": "pinout", "file": "archivo", "bulletin": "boletín",
}


class KnowledgeError(Exception):
    pass


@dataclass(frozen=True)
class VehicleKey:
    vin: str | None
    year: int | None
    make: str | None
    model: str | None
    engine: str | None = None

    @classmethod
    def from_vehicle(cls, vehicle: VehicleProfile) -> VehicleKey:
        engine = vehicle.engine_summary() if vehicle.decoded else None
        return cls(vehicle.vin, vehicle.year, (vehicle.make or "").upper() or None,
                   (vehicle.model or "").upper() or None, engine)

    def describe(self) -> str:
        family = " ".join(str(p) for p in (self.year, self.make, self.model) if p)
        return f"{family} ({self.vin})" if self.vin and family else (family or self.vin or "vehículo sin identificar")

    @property
    def has_family(self) -> bool:
        return bool(self.make and self.model)


def _fts_query(terms: list[str]) -> str:
    """Build a safe FTS5 query (each term quoted, prefix for single words)."""
    parts = []
    for term in terms:
        cleaned = re.sub(r'["*^():]', " ", term).strip().lower()
        if not cleaned:
            continue
        parts.append(f'"{cleaned}"' if " " in cleaned else f'"{cleaned}"*')
    return " OR ".join(dict.fromkeys(parts))


class KnowledgeBase:
    def __init__(self, db: Database, recalls_url: str, timeout_s: float = 10.0,
                 client: httpx.Client | None = None) -> None:
        self.db = db
        self.recalls_url = recalls_url
        self.timeout_s = timeout_s
        self._client = client

    # --- creation and editing ------------------------------------------------------------
    def add(
        self,
        key: VehicleKey,
        title: str,
        body: str = "",
        category: NoteCategory = "note",
        value: float | None = None,
        unit: str | None = None,
        tags: list[str] | None = None,
        pinned: bool = False,
        scope: str = "vin",
        file_path: str | None = None,
    ) -> VehicleNote:
        """`scope="vin"` ties the note to this car; `scope="model"` to the whole family (year+make+model)."""
        if scope == "model" and not key.has_family:
            raise KnowledgeError("Para una nota de modelo hace falta marca y modelo (decodifica el VIN primero)")
        if scope == "vin" and not key.vin:
            raise KnowledgeError("No hay VIN: usa scope 'model' o identifica el vehículo")
        note = VehicleNote(
            vin=key.vin if scope == "vin" else None, year=key.year, make=key.make, model=key.model,
            engine=key.engine, category=category, title=title.strip(), body=body.strip(), value=value, unit=unit,
            tags=[t.strip().lower() for t in (tags or []) if t.strip()], pinned=pinned, file_path=file_path,
        )
        note.id = self.db.save_note(note)
        return note

    def add_measurement(self, key: VehicleKey, title: str, value: float | None, unit: str | None,
                        body: str = "", tags: list[str] | None = None) -> VehicleNote:
        return self.add(key, title, body, "measurement", value, unit, tags)

    def add_file(self, key: VehicleKey, path: Path, title: str | None = None, body: str = "",
                 scope: str = "vin") -> VehicleNote:
        """Register a local manual/procedure. Text files are indexed (first 20 kB);
        for PDFs and images only the path and description are stored."""
        resolved = path.expanduser().resolve()
        if not resolved.is_file():
            raise KnowledgeError(f"El archivo {resolved} no existe")
        indexed = body
        if resolved.suffix.lower() in TEXT_SUFFIXES:
            try:
                text = resolved.read_text(encoding="utf-8", errors="replace")[:MAX_INDEXED_TEXT]
                indexed = f"{body}\n\n{text}".strip()
            except OSError as exc:
                log.warning("Could not read %s for indexing: %s", resolved, exc)
        return self.add(key, title or resolved.name, indexed, "file", scope=scope, file_path=str(resolved))

    def update(self, note: VehicleNote) -> VehicleNote:
        if note.id is None:
            raise KnowledgeError("La nota no tiene id")
        self.db.save_note(note)
        return note

    def delete(self, note_id: int) -> bool:
        return self.db.delete_note(note_id)

    def pin(self, note_id: int, pinned: bool = True) -> None:
        self.db.set_note_pinned(note_id, pinned)

    # --- lookup --------------------------------------------------------------------------
    def list_notes(self, key: VehicleKey, limit: int = 500) -> list[VehicleNote]:
        return self.db.notes_for_vehicle(key.vin, key.make, key.model, key.year, limit)

    def search(self, key: VehicleKey, text: str, limit: int = 20) -> list[VehicleNote]:
        words = [w for w in re.split(r"\s+", text.strip()) if w]
        if not words:
            return self.list_notes(key, limit)
        query = _fts_query(words)
        return [note for note, _ in self.db.search_notes(query, key.vin, key.make, key.model, key.year, limit)]

    # --- NHTSA ---------------------------------------------------------------------------
    def fetch_recalls(self, key: VehicleKey) -> tuple[int, int]:
        """Download public recalls (api.nhtsa.gov) by year/make/model. Returns (found, new)."""
        if not (key.make and key.model and key.year):
            raise KnowledgeError("Para consultar recalls hace falta año, marca y modelo (decodifica el VIN)")
        params = {"make": key.make, "model": key.model, "modelYear": str(key.year)}
        try:
            if self._client is not None:
                response = self._client.get(self.recalls_url, params=params, timeout=self.timeout_s)
            else:
                with httpx.Client(timeout=self.timeout_s, headers={"User-Agent": "vektor-obd/0.1"}) as client:
                    response = client.get(self.recalls_url, params=params)
            response.raise_for_status()
            payload: dict[str, Any] = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise KnowledgeError(f"No se pudo consultar NHTSA (¿sin conexión?): {exc}") from exc
        results = payload.get("results") or payload.get("Results") or []
        new = 0
        for item in results:
            campaign = str(item.get("NHTSACampaignNumber") or "").strip()
            if not campaign:
                continue
            component = str(item.get("Component") or "").strip()
            sections = [
                ("Resumen", item.get("Summary")), ("Consecuencia", item.get("Consequence")),
                ("Solución", item.get("Remedy")), ("Notas", item.get("Notes")),
            ]
            body = "\n\n".join(f"{label}: {str(text).strip()}" for label, text in sections if text)
            reported = str(item.get("ReportReceivedDate") or "").strip()
            note = VehicleNote(
                vin=None, year=key.year, make=key.make, model=key.model, category="bulletin",
                title=f"Recall {campaign} · {component.title() or 'sin componente'}",
                body=(f"Fecha de reporte: {reported}\n\n" if reported else "") + body,
                source="nhtsa", source_ref=campaign, tags=["recall", "nhtsa"],
            )
            if self.db.insert_bulletin_if_new(note):
                new += 1
        return len(results), new

    # --- selection for the snapshot ------------------------------------------------------
    def relevant_context(
        self,
        key: VehicleKey,
        dtcs: list[str] | None = None,
        fuel_pattern: str | None = None,
        extra_terms: list[str] | None = None,
        selected_ids: list[int] | None = None,
        max_notes: int = 8,
        max_chars: int = 3500,
        mask_vin: str | None = None,
    ) -> list[NoteContext]:
        """Notes to attach to the snapshot, highest to lowest priority, within the budget."""
        chosen: dict[int, tuple[VehicleNote, str]] = {}

        def take(note: VehicleNote, reason: str) -> None:
            if note.id is not None and note.id not in chosen:
                chosen[note.id] = (note, reason)

        for note_id in selected_ids or []:
            note = self.db.get_note(note_id)
            if note is not None:
                take(note, "seleccionada por el técnico")
        all_notes = self.list_notes(key, 300)
        for note in all_notes:
            if note.pinned:
                take(note, "fijada")
        terms: list[str] = []
        reasons: list[str] = []
        for code in dtcs or []:
            terms.append(code.lower())
            terms += _DTC_TERMS.get(code.upper(), [])
            if code.upper().startswith("P030"):
                terms += _DTC_TERMS["P0300"]
            reasons.append(code.upper())
        if fuel_pattern and fuel_pattern in _PATTERN_TERMS:
            terms += _PATTERN_TERMS[fuel_pattern]
            reasons.append(f"patrón {fuel_pattern}")
        terms += extra_terms or []
        if terms:
            query = _fts_query(terms)
            if query:
                for note, _score in self.db.search_notes(query, key.vin, key.make, key.model, key.year, 12):
                    take(note, "relevante a " + ", ".join(reasons[:3]) if reasons else "relevante al análisis")
        recent = utcnow() - timedelta(days=180)
        for note in all_notes:
            if note.category in ("repair", "measurement") and note.created_at >= recent and note.source == "user":
                take(note, "reparación/medición reciente")

        contexts: list[NoteContext] = []
        budget = max_chars
        for note, reason in list(chosen.values())[:max_notes]:
            body = note.body
            if mask_vin and note.vin:
                body = body.replace(note.vin, mask_vin)
            body = re.sub(r"\s+", " ", body).strip()
            limit = min(600, max(120, budget - len(note.title) - 60))
            if len(body) > limit:
                body = body[: limit - 1].rstrip() + "…"
            if budget <= 120:
                break
            budget -= len(note.title) + len(body) + 60
            contexts.append(NoteContext(
                id=note.id or 0, category=note.category, title=note.title, body=body, value=note.value,
                unit=note.unit, date=note.created_at.date().isoformat(),
                source="NHTSA (público)" if note.source == "nhtsa" else "técnico", reason=reason,
            ))
        return contexts


def category_label(category: str) -> str:
    return _CATEGORY_LABEL.get(category, category)
