"""Modelos de la capa local OBDex (dataset abierto CC0 de DTCs y PIDs genéricos OBD-II).

OBDex: https://github.com/foerbsnavi/OBDex — «OBD-II code data: obdex, CC0-1.0».
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

DTCCategory = Literal["Powertrain", "Chassis", "Body", "Network"]
Severity = Literal["low", "medium", "high"]
Likelihood = Literal["low", "medium", "high"]
RelationType = Literal["related", "co-occurring", "root-cause"]
PIDHealth = Literal["normal", "low", "high", "unknown"]

OEM_WARNING = ("Código específico del fabricante: su significado exacto varía según marca, año y módulo. "
               "Confírmalo con el manual de servicio y crúzalo con el freeze frame, los fuel trims (STFT/LTFT) y "
               "las pruebas de monitores (Mode 06 / readiness) antes de reparar.")
CATEGORY_BY_LETTER: dict[str, DTCCategory] = {"P": "Powertrain", "C": "Chassis", "B": "Body", "U": "Network"}
LIKELIHOOD_RANK: dict[str, int] = {"high": 0, "medium": 1, "low": 2}


class OBDexCause(BaseModel):
    id: str
    likelihood: Likelihood = "medium"
    label: str


class OBDexDTCInfo(BaseModel):
    code: str = Field(pattern=r"^[PCBU][0-3][0-9A-F]{3}$")
    category: DTCCategory
    is_generic: bool
    title: str
    description: str | None = None
    symptoms: list[str] = Field(default_factory=list)
    causes: list[OBDexCause] = Field(default_factory=list, description="Ordenadas por probabilidad (high → low)")
    severity: Severity = "medium"
    mil: bool | None = None
    emissions_relevant: bool | None = None
    limp_mode_possible: bool | None = None
    repair_difficulty: str | None = None
    related_codes: list[str] = Field(default_factory=list)
    source: Literal["seed", "obdex", "csv"] = "obdex"

    @property
    def manufacturer_specific(self) -> bool:
        return not self.is_generic

    def top_causes(self, n: int = 3) -> list[str]:
        return [c.label for c in self.causes[:n]]


class DTCRelation(BaseModel):
    dtc_code: str
    related_code: str
    relation_type: RelationType = "related"


class OBDexPIDSpec(BaseModel):
    pid_hex: str = Field(pattern=r"^[0-9A-F]{4,6}$", description="Modo + PID, p. ej. '010C'")
    mode: str
    pid: str
    name: str
    short_name: str | None = None
    unit: str | None = None
    min_value: float | None = None
    max_value: float | None = None
    normal_min: float | None = None
    normal_max: float | None = None
    formula: str | None = None
    bytes_expected: int | None = None
    description: str | None = None


class EnrichedDTCReport(BaseModel):
    """Un DTC del escaneo con su ficha OBDex y los otros códigos del mismo escaneo vinculados a él."""

    code: str
    kinds: list[str] = Field(default_factory=list, description="stored / pending / permanent")
    info: OBDexDTCInfo | None = None
    manufacturer_specific: bool = False
    related_active: list[str] = Field(default_factory=list)
    relation_types: dict[str, str] = Field(default_factory=dict, description="código activo → tipo de vínculo")
    cluster: int | None = Field(default=None, description="Grupo de códigos vinculados entre sí (1, 2…)")
    root_cause_candidates: list[str] = Field(
        default_factory=list, description="Códigos activos que OBDex/la semilla señalan como posible causa raíz")


class DTCContext(BaseModel):
    """Resumen compacto por DTC para el snapshot de IA (pocos tokens)."""

    title: str
    causes: list[str] = Field(default_factory=list, description="Top 3 causas probables")
    related_active: list[str] = Field(default_factory=list, description="Otros DTC del escaneo vinculados")
    severity: Severity | None = None
    oem: bool | None = Field(default=None, description="True = código del fabricante: significado según marca/año")
