"""Importador idempotente de OBDex (https://github.com/foerbsnavi/OBDex, datos CC0) hacia SQLite.

Fuentes aceptadas:

- **Semilla incluida** (`obdex_seed.json`, ~60 DTCs frecuentes + 132 PIDs de Mode 01/09): `ensure_seeded()`
  la carga en la primera apertura, sin red. Así `vektor obdex dtc P0171` funciona desde el primer segundo.
- **Carpeta o archivo local** (`--path`):
  - el bundle JSON de GitHub Pages (`all.json` / `all.min.json` = DTCs + PIDs; `generic.json`; `pids/mode01.json`);
  - un clon del repositorio (`data/generic/*.yaml`, `data/pids/*.yaml`);
  - un CSV propio de DTCs con columnas `code,title,description,causes,symptoms,related_codes`
    (listas separadas por `|`).
- **URL** (`--url`): se descarga con httpx (por defecto el bundle `all.min.json`, ~32 MB) a la carpeta de
  datos y se importa igual que un archivo local.

Todo va en una transacción con `executemany`; reimportar deja el mismo estado. OBDex no publica rangos
normales de PIDs: los rangos curados de la semilla se conservan al importar el dataset completo.
"""

from __future__ import annotations

import csv
import json
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import yaml

from ..models.obdex import (
    CATEGORY_BY_LETTER,
    LIKELIHOOD_RANK,
    DTCRelation,
    OBDexCause,
    OBDexDTCInfo,
    OBDexPIDSpec,
    Severity,
)
from ..obd.safe_formula import UnsafeFormulaError, compile_check
from ..storage.database import Database

SEED_PATH = Path(__file__).with_name("obdex_seed.json")
DEFAULT_URL = "https://foerbsnavi.github.io/OBDex/all.min.json"
ATTRIBUTION = "OBD-II code data: obdex (https://github.com/foerbsnavi/obdex), CC0-1.0"
LANG_FALLBACK = ("en", "de")
_RELATION_TYPES = {"related", "co-occurring", "root-cause"}


class OBDexImportError(RuntimeError):
    pass


@dataclass
class ImportResult:
    source: str
    dtcs: int = 0
    relations: int = 0
    pids: int = 0
    files: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    seconds: float = 0.0

    def summary(self) -> str:
        return (f"{self.dtcs:,} DTCs · {self.relations:,} vínculos · {self.pids} PIDs en {self.seconds:.2f} s "
                f"({len(self.files)} archivo(s))")


@dataclass
class _Bundle:
    dtcs: dict[str, OBDexDTCInfo] = field(default_factory=dict)
    relations: dict[tuple[str, str], DTCRelation] = field(default_factory=dict)
    pids: dict[str, OBDexPIDSpec] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------- normalización
def is_generic_code(code: str) -> bool:
    """SAE J2012: P0/P2/P34-P39 y B/C/U 0 y 3 son genéricos; P1, P30-P33 y B/C/U 1-2 son del fabricante."""
    letter, digit = code[0], code[1]
    if digit in "02":
        return digit == "0" or letter == "P"
    if digit == "3":
        return letter != "P" or code[2] in "456789"
    return False


def derive_severity(flags: Mapping[str, Any]) -> Severity:
    """OBDex no trae «severidad»: se deriva de sus flags (modo de emergencia → alta; MIL/emisiones → media)."""
    if flags.get("limp_mode_possible"):
        return "high"
    if flags.get("mil") or flags.get("emissions_relevant"):
        return "medium"
    return "low"


def _text(value: Any, lang: str) -> str | None:
    if isinstance(value, str):
        return value
    if isinstance(value, Mapping):
        for key in (lang, *LANG_FALLBACK, "es"):
            if isinstance(value.get(key), str):
                return str(value[key])
        for item in value.values():
            if isinstance(item, str):
                return item
    return None


def _num(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def parse_dtc(entry: Mapping[str, Any], lang: str = "en", source: str = "obdex") -> OBDexDTCInfo:
    code = str(entry["code"]).strip().upper()
    title = _text(entry.get("title"), lang) or code
    flags = entry.get("flags") or {}
    causes = [OBDexCause(id=str(c.get("id") or f"cause_{i}"),
                         likelihood=c.get("likelihood") if c.get("likelihood") in LIKELIHOOD_RANK else "medium",
                         label=_text(c.get("label"), lang) or str(c.get("id")))
              for i, c in enumerate(entry.get("common_causes") or [])]
    causes.sort(key=lambda c: LIKELIHOOD_RANK[c.likelihood])
    related = [str(r).upper() for r in entry.get("related_codes") or [] if str(r).upper() != code]
    return OBDexDTCInfo(
        code=code, category=CATEGORY_BY_LETTER[code[0]], is_generic=is_generic_code(code), title=title,
        description=_text(entry.get("description"), lang),
        symptoms=[s for s in (_text(x, lang) for x in entry.get("symptoms") or []) if s],
        causes=causes, severity=entry.get("severity") or derive_severity(flags), mil=flags.get("mil"),
        emissions_relevant=flags.get("emissions_relevant"), limp_mode_possible=flags.get("limp_mode_possible"),
        repair_difficulty=(entry.get("repair") or {}).get("difficulty"), related_codes=related,
        source=source)


def parse_pid(entry: Mapping[str, Any], lang: str = "en") -> tuple[OBDexPIDSpec, str | None]:
    """Devuelve la PID y, si su fórmula no pasa el validador seguro, un aviso (la fórmula se descarta)."""
    mode = str(entry["mode"]).upper().zfill(2)
    pid = str(entry["pid"]).upper().zfill(2)
    formula = entry.get("formula")
    warning = None
    if isinstance(formula, str):
        try:
            compile_check(formula)
        except UnsafeFormulaError as exc:
            warning, formula = f"PID {mode}{pid}: fórmula descartada ({exc})", None
    value_range = entry.get("range") or [None, None]
    normal = entry.get("normal_range") or [None, None]
    spec = OBDexPIDSpec(
        pid_hex=mode + pid, mode=mode, pid=pid, name=_text(entry.get("name"), lang) or mode + pid,
        short_name=entry.get("short_name"), unit=entry.get("unit"), min_value=_num(value_range[0]),
        max_value=_num(value_range[1]), normal_min=_num(normal[0]), normal_max=_num(normal[1]),
        formula=formula if isinstance(formula, str) else None,
        bytes_expected=entry.get("bytes") if isinstance(entry.get("bytes"), int) else None,
        description=entry.get("description") if isinstance(entry.get("description"), str) else None)
    return spec, warning


# ---------------------------------------------------------------------------- lectura de fuentes
def _add_document(bundle: _Bundle, doc: Any, lang: str, source: str, origin: str) -> None:
    """Acepta todos los formatos de OBDex: lista de códigos, lista de PIDs, {"generic", "pids"} o la semilla."""
    if isinstance(doc, Mapping):
        if "generic" in doc:
            _add_document(bundle, doc["generic"], lang, source, origin)
        pids = doc.get("pids")
        if isinstance(pids, Mapping):
            for items in pids.values():
                _add_document(bundle, items, lang, source, origin)
        elif isinstance(pids, list):
            _add_document(bundle, pids, lang, source, origin)
        if "generic" not in doc and "pids" not in doc:
            raise OBDexImportError(f"{origin}: formato no reconocido (se esperaba 'generic' y/o 'pids')")
        return
    if not isinstance(doc, list):
        raise OBDexImportError(f"{origin}: formato no reconocido")
    for entry in doc:
        if not isinstance(entry, Mapping):
            continue
        try:
            if "code" in entry:
                info = parse_dtc(entry, lang, source)
                bundle.dtcs[info.code] = info
                for related in info.related_codes:
                    bundle.relations.setdefault((info.code, related), DTCRelation(
                        dtc_code=info.code, related_code=related, relation_type="related"))
            elif "pid" in entry and "mode" in entry:
                spec, warning = parse_pid(entry, lang)
                bundle.pids[spec.pid_hex] = spec
                if warning:
                    bundle.warnings.append(warning)
        except (KeyError, ValueError) as exc:
            bundle.warnings.append(f"{origin}: entrada {entry.get('code') or entry.get('pid')!r} omitida ({exc})")


def _split(value: str | None) -> list[str]:
    return [x.strip() for x in (value or "").split("|") if x.strip()]


def _csv_entries(path: Path) -> Iterator[dict[str, Any]]:
    with path.open(newline="", encoding="utf-8-sig") as fh:
        for row in csv.DictReader(fh):
            if not row.get("code"):
                continue
            yield {
                "code": row["code"], "title": row.get("title") or row.get("description") or row["code"],
                "description": row.get("description") or None, "severity": row.get("severity") or None,
                "common_causes": [{"id": f"csv_{i}", "likelihood": "medium", "label": c}
                                  for i, c in enumerate(_split(row.get("causes")))],
                "symptoms": _split(row.get("symptoms")),
                "related_codes": _split(row.get("related_codes")),
            }


def _load_file(bundle: _Bundle, path: Path, lang: str, source: str) -> None:
    suffix = path.suffix.lower()
    try:
        if suffix == ".json":
            doc: Any = json.loads(path.read_text(encoding="utf-8"))
        elif suffix in (".yaml", ".yml"):
            doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        elif suffix == ".csv":
            doc = list(_csv_entries(path))
            source = "csv"
        else:
            return
    except (OSError, json.JSONDecodeError, yaml.YAMLError, UnicodeDecodeError) as exc:
        raise OBDexImportError(f"No se pudo leer {path}: {exc}") from exc
    if doc is None:
        return
    _add_document(bundle, doc, lang, source, str(path))
    bundle.files.append(str(path))


def _candidate_files(root: Path) -> list[Path]:
    """En una carpeta, prefiere el bundle completo; si no está, usa todos los JSON/YAML/CSV de datos."""
    for name in ("all.min.json", "all.json"):
        bundle = next(iter(sorted(root.rglob(name))), None)
        if bundle is not None:
            return [bundle]
    skip = {"meta.json", "package.json", "package-lock.json", "sample_seed.json"}
    files = [p for p in sorted(root.rglob("*")) if p.is_file() and p.suffix.lower() in (".json", ".yaml", ".yml",
             ".csv") and p.name not in skip and ".min." not in p.name and "schema" not in p.parts
             and ".github" not in p.parts and "node_modules" not in p.parts]
    if not files:
        raise OBDexImportError(f"No hay archivos OBDex (JSON/YAML/CSV) en {root}")
    return files


# ---------------------------------------------------------------------------- API pública
def _curated_relations() -> list[DTCRelation]:
    seed = json.loads(SEED_PATH.read_text(encoding="utf-8"))
    return [DTCRelation(dtc_code=r["dtc"], related_code=r["related"], relation_type=r["type"])
            for r in seed.get("relations", []) if r.get("type") in _RELATION_TYPES]


def _store(db: Database, bundle: _Bundle, source: str, origin: str, lang: str, started: float) -> ImportResult:
    if not bundle.dtcs and not bundle.pids:
        raise OBDexImportError(f"{origin}: no se encontró ningún DTC ni PID")
    # Primero los vínculos curados (causa raíz / co-ocurrencia): al tener prioridad, OBDex no los degrada
    # a «related» cuando el mismo par aparece en su lista.
    db.obdex_store([], _curated_relations(), [], source="curated")
    if source != "seed":
        # El dataset completo sustituye a la semilla: sus vínculos genéricos ya vienen en OBDex.
        db.obdex_store([], [], [], source="seed")
    db.obdex_store(list(bundle.dtcs.values()), list(bundle.relations.values()), list(bundle.pids.values()),
                   source=source, meta={f"{source}_origin": origin, f"{source}_lang": lang,
                                        f"{source}_imported_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                                        "attribution": ATTRIBUTION})
    return ImportResult(source=origin, dtcs=len(bundle.dtcs), relations=len(bundle.relations), pids=len(bundle.pids),
                        files=bundle.files, warnings=bundle.warnings, seconds=time.monotonic() - started)


def import_seed(db: Database) -> ImportResult:
    started = time.monotonic()
    bundle = _Bundle()
    _load_file(bundle, SEED_PATH, "en", "seed")
    return _store(db, bundle, "seed", "semilla incluida", "en", started)


def ensure_seeded(db: Database) -> ImportResult | None:
    """Carga la semilla sólo si la capa OBDex está vacía (no pisa un dataset completo ya importado)."""
    stats = db.obdex_stats()
    if int(stats["dtcs"]) and int(stats["pids"]):
        return None
    return import_seed(db)


def import_path(db: Database, path: str | Path, lang: str = "en") -> ImportResult:
    started = time.monotonic()
    root = Path(path).expanduser()
    if not root.exists():
        raise OBDexImportError(f"No existe {root}")
    bundle = _Bundle()
    for file in ([root] if root.is_file() else _candidate_files(root)):
        _load_file(bundle, file, lang, "obdex")
    return _store(db, bundle, "obdex", str(root), lang, started)


def download(url: str, target_dir: Path, timeout_s: float = 120.0) -> Path:
    """Descarga el bundle OBDex por streaming (sin cargarlo entero en memoria) y devuelve la ruta local."""
    target_dir.mkdir(parents=True, exist_ok=True)
    name = url.rstrip("/").rsplit("/", 1)[-1] or "obdex.json"
    if not name.endswith((".json", ".yaml", ".yml", ".csv")):
        name += ".json"
    target = target_dir / name
    partial = target.with_suffix(target.suffix + ".part")
    try:
        with httpx.stream("GET", url, timeout=timeout_s, follow_redirects=True) as response:
            response.raise_for_status()
            with partial.open("wb") as fh:
                for chunk in response.iter_bytes(1 << 16):
                    fh.write(chunk)
    except httpx.HTTPError as exc:
        partial.unlink(missing_ok=True)
        raise OBDexImportError(f"No se pudo descargar {url}: {exc}") from exc
    partial.replace(target)
    return target


def import_url(db: Database, url: str, target_dir: Path, lang: str = "en") -> ImportResult:
    started = time.monotonic()
    local = download(url, target_dir)
    result = import_path(db, local, lang)
    result.source = f"{url} → {local}"
    result.seconds = time.monotonic() - started
    return result

