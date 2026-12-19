"""Significado de códigos del FABRICANTE (B1xxx, C1xxx, U1xxx…) por marca.

Los códigos con segundo carácter 1 o 3 los define cada fabricante, y a veces cambian entre modelos y
años. Esta tabla es deliberadamente corta: sólo incluye códigos con una fuente pública verificable
(boletines técnicos de Hyundai publicados por NHTSA, documentos de investigaciones de NHTSA). Cuando
las fuentes no coinciden se dice así en la descripción, en vez de elegir una al azar.

Se puede ampliar sin tocar código con ``~/.config/vektor-obd/brand_dtcs.json``::

    {"HYUNDAI": {"B1234": "Descripción según el manual de servicio"}}
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

from ..config import user_config_dir

log = logging.getLogger(__name__)

Confidence = Literal["boletín", "orientativo"]


@dataclass(frozen=True)
class BrandDTC:
    code: str
    description: str
    confidence: Confidence
    source: str

    @property
    def text(self) -> str:
        suffix = "" if self.confidence == "boletín" else " (orientativo: confírmalo en el manual de servicio)"
        return self.description + suffix


_NHTSA_SRS = "Documentos de la investigación NHTSA EA19-001 (módulos de airbag Hyundai/Kia)"
_TSB_SRS = "Boletines técnicos Hyundai publicados por NHTSA"
_TSB_TPMS = "Boletín técnico Hyundai de TPMS (C1312–C1315) publicado por NHTSA"

_HYUNDAI_KIA: dict[str, BrandDTC] = {d.code: d for d in (
    # Airbag (SRS)
    BrandDTC("B1620", "Airbag: falla interna del módulo de control del airbag (SRSCM). Un voltaje de batería bajo o "
                      "inestable durante el autodiagnóstico también puede generarlo: revisa batería y carga antes "
                      "de cambiar el módulo. Algunas listas genéricas lo describen como sensor de impacto lateral.",
             "boletín", _TSB_SRS),
    BrandDTC("B1650", "Airbag: choque frontal registrado en el módulo (guardó un evento de choque, no es una falla de "
                      "circuito). Un taller debe revisar el sistema y el módulo.", "boletín", _NHTSA_SRS),
    BrandDTC("B1346", "Airbag del conductor (1ª etapa): resistencia del circuito demasiado ALTA. Suele ser el "
                      "conector o el resorte de reloj (clockspring) del volante.", "boletín", _NHTSA_SRS),
    BrandDTC("B1347", "Airbag del conductor (1ª etapa): resistencia del circuito demasiado BAJA (posible corto).",
             "boletín", _NHTSA_SRS),
    # Presión de llantas (TPMS)
    BrandDTC("C1312", "TPMS: falla del canal de radio del sensor delantero IZQUIERDO (no se recibe su señal).",
             "boletín", _TSB_TPMS),
    BrandDTC("C1313", "TPMS: falla del canal de radio del sensor delantero DERECHO (no se recibe su señal).",
             "boletín", _TSB_TPMS),
    BrandDTC("C1314", "TPMS: falla del canal de radio del sensor trasero IZQUIERDO (no se recibe su señal).",
             "boletín", _TSB_TPMS),
    BrandDTC("C1315", "TPMS: falla del canal de radio del sensor trasero DERECHO (no se recibe su señal).",
             "orientativo", _TSB_TPMS),
    BrandDTC("C1334", "TPMS: falla interna de un sensor de llanta (con frecuencia la batería del sensor agotada).",
             "orientativo", "Listas de códigos Hyundai/Kia de sitios de refacciones"),
)}

BUILTIN: dict[str, dict[str, BrandDTC]] = {"HYUNDAI": _HYUNDAI_KIA, "KIA": _HYUNDAI_KIA, "GENESIS": _HYUNDAI_KIA}


def _user_file() -> Path:
    return user_config_dir() / "brand_dtcs.json"


@lru_cache(maxsize=1)
def _user_table() -> dict[str, dict[str, BrandDTC]]:
    path = _user_file()
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return {make.upper(): {code.upper(): BrandDTC(code.upper(), str(text), "boletín", f"Tu archivo {path}")
                               for code, text in codes.items()}
                for make, codes in raw.items() if isinstance(codes, dict)}
    except (OSError, ValueError, AttributeError) as exc:
        log.warning("No se pudo leer %s: %s", path, exc)
        return {}


def lookup_brand_dtc(make: str | None, code: str) -> BrandDTC | None:
    """Significado del código ``code`` para la marca ``make`` (tu archivo tiene prioridad)."""
    if not make:
        return None
    key = make.upper()
    return _user_table().get(key, {}).get(code.upper()) or BUILTIN.get(key, {}).get(code.upper())
