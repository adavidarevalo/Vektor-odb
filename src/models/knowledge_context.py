"""Public NHTSA background (recalls, complaints, manufacturer communications/TSBs) in compact form.

They are **leads** about the model, never the cause of this car's problem: a public complaint may be badly
described or mix engines, and a TSB/recall applies only if the VIN and the condition match. Everything
that reaches the AI carries that warning and is bounded (few items, trimmed texts).
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

NHTSAKind = Literal["recalls", "complaints"]

SAFETY_DISCLAIMER = ("Antecedentes públicos de NHTSA para año/marca/modelo: son hipótesis a verificar con pruebas "
                     "físicas y con la telemetría de este auto, no la causa confirmada.")


RECALLS_SCOPE_NOTE = (
    "Los recalls de NHTSA se consultan por año/marca/modelo: no confirman si ESTE VIN está incluido en la campaña "
    "ni si ya se reparó. Verifícalo con el VIN en nhtsa.gov/recalls o en un concesionario.")


class NHTSARecall(BaseModel):
    campaign: str
    component: str
    summary: str
    remedy: str | None = None
    report_date: str | None = None
    park_it: bool = False


class NHTSAComplaint(BaseModel):
    odi_number: int
    date: str | None = None
    components: list[str] = Field(default_factory=list)
    summary: str
    crash: bool = False
    fire: bool = False
    injuries: int = 0
    deaths: int = 0


class NHTSATSB(BaseModel):
    nhtsa_id: int
    document_id: str
    date: str | None = None
    comm_type: str | None = None
    components: str | None = None
    summary: str


class SafetyItem(BaseModel):
    """Summarized item for the AI: citable reference + short text + why it was chosen."""

    ref: str = Field(description="Campaña NHTSA, ODI de la queja o ID del TSB: para citarlo")
    component: str | None = None
    date: str | None = None
    summary: str
    why: str | None = Field(default=None, description="Motivo de relevancia (p. ej. 'menciona P0171')")


class ComponentCount(BaseModel):
    component: str
    count: int


class VehicleSafetyContext(BaseModel):
    """Compact NHTSA block for the snapshot (5–8 items per category at most)."""

    note: str = SAFETY_DISCLAIMER
    vehicle: str = Field(description="'2019 HONDA PILOT'")
    recalls_total: int = 0
    recalls_scope: str = Field(default=RECALLS_SCOPE_NOTE, description="Alcance de recallsByVehicle (no es por VIN)")
    recalls: list[SafetyItem] = Field(default_factory=list)
    complaints_total: int = 0
    complaints_top_components: list[ComponentCount] = Field(default_factory=list)
    complaints_relevant: list[SafetyItem] = Field(default_factory=list)
    tsbs_total: int = 0
    tsbs_relevant: list[SafetyItem] = Field(default_factory=list)
    data_age: dict[str, str] = Field(default_factory=dict, description="Fecha de la caché por fuente")
    unavailable: list[str] = Field(default_factory=list, description="Fuentes sin datos (sin red, sin importar…)")


class NHTSAFetchResult(BaseModel):
    kind: NHTSAKind
    items: int
    from_cache: bool
    stale: bool = False
    fetched_at: datetime | None = None
    error: str | None = None
