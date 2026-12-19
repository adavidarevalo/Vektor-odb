"""Consulta local OBDex: descripción de DTCs, vínculos entre códigos del escaneo y salud de PIDs.

Todo sale de SQLite (índices por clave primaria): sin red, sin IA, sin tokens. Una consulta típica tarda
bastante menos de 1 ms; un escaneo con varios códigos se resuelve con dos consultas `IN (…)`.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from ..models.obdex import DTCContext, EnrichedDTCReport, OBDexDTCInfo, OBDexPIDSpec, PIDHealth
from ..models.telemetry import DTCCode
from ..obd.safe_formula import FormulaError, evaluate_formula_parts
from ..storage.database import Database
from .obdex_importer import ensure_seeded, is_generic_code


@dataclass(frozen=True)
class PIDAlert:
    pid_hex: str
    name: str
    value: float
    unit: str
    health: PIDHealth
    normal_min: float | None
    normal_max: float | None

    def compact(self) -> str:
        limit = self.normal_min if self.health == "low" else self.normal_max
        sign = "<" if self.health == "low" else ">"
        return f"{self.pid_hex} {self.name}: {self.value:g} {self.unit} {sign} normal {limit:g}".replace("  ", " ")


# El vínculo más informativo gana cuando un par aparece varias veces.
_RELATION_RANK = {"root-cause": 0, "consequence": 1, "co-occurring": 2, "related": 3}
RELATION_LABELS = {"root-cause": "posible causa raíz", "consequence": "posible consecuencia",
                   "co-occurring": "suelen aparecer juntos", "related": "relacionado"}


def cluster_summaries(reports: Sequence[EnrichedDTCReport]) -> list[str]:
    """Una línea por grupo de códigos vinculados, indicando por dónde empezar si hay causa raíz."""
    clusters: dict[int, list[EnrichedDTCReport]] = {}
    for r in reports:
        if r.cluster is not None:
            clusters.setdefault(r.cluster, []).append(r)
    lines: list[str] = []
    for number, members in sorted(clusters.items()):
        roots = sorted({c for m in members for c in m.root_cause_candidates}
                       - {m.code for m in members if m.root_cause_candidates})
        line = (f"Grupo {number}: {', '.join(m.code for m in members)} están vinculados: probablemente un mismo "
                "problema.")
        if roots:
            line += f" Empieza por {', '.join(roots)} (posible causa raíz de los demás)."
        lines.append(line)
    return lines


def normalize_code(code: str) -> str:
    return code.strip().upper()


class OBDexLookup:
    def __init__(self, db: Database, seed: bool = True) -> None:
        self._db = db
        if seed:
            ensure_seeded(db)

    # ------------------------------------------------------------------ DTCs
    def lookup_dtc(self, code: str) -> OBDexDTCInfo | None:
        code = normalize_code(code)
        return self._db.obdex_dtcs([code]).get(code)

    def lookup_many_dtcs(self, codes: Iterable[str]) -> dict[str, OBDexDTCInfo]:
        return self._db.obdex_dtcs(normalize_code(c) for c in codes)

    def search(self, text: str, limit: int = 20) -> list[OBDexDTCInfo]:
        return self._db.obdex_search(text.strip(), limit)

    def find_related_clusters(self, codes: Iterable[str]) -> list[list[str]]:
        """Agrupa los códigos del escaneo que están vinculados entre sí (componentes conexos, ambos sentidos).

        Sólo devuelve grupos de 2 o más códigos: un código aislado no forma clúster.
        """
        wanted = sorted({normalize_code(c) for c in codes})
        parent = {c: c for c in wanted}

        def root(c: str) -> str:
            while parent[c] != c:
                parent[c] = parent[parent[c]]
                c = parent[c]
            return c

        for rel in self._db.obdex_relations_among(wanted):
            a, b = root(rel.dtc_code), root(rel.related_code)
            if a != b:
                parent[max(a, b)] = min(a, b)
        groups: dict[str, list[str]] = {}
        for c in wanted:
            groups.setdefault(root(c), []).append(c)
        return [g for g in groups.values() if len(g) > 1]

    def analyze_dtc_set(self, codes: Iterable[str] | Sequence[DTCCode]) -> list[EnrichedDTCReport]:
        """Ficha OBDex de cada código + qué otros códigos del mismo escaneo están vinculados a él.

        Acepta códigos sueltos o los `DTCCode` del diagnóstico (agrupa almacenado/pendiente/permanente).
        """
        kinds: dict[str, list[str]] = {}
        for item in codes:
            code = normalize_code(item.code if isinstance(item, DTCCode) else item)
            entry = kinds.setdefault(code, [])
            if isinstance(item, DTCCode) and item.kind not in entry:
                entry.append(item.kind)
        if not kinds:
            return []
        wanted = sorted(kinds)
        infos = self._db.obdex_dtcs(wanted)
        relations = self._db.obdex_relations_among(wanted)
        cluster_of = {c: i for i, group in enumerate(self.find_related_clusters(wanted), 1) for c in group}
        reports: list[EnrichedDTCReport] = []
        for code in wanted:
            report = EnrichedDTCReport(code=code, kinds=kinds[code], info=infos.get(code),
                                       manufacturer_specific=not is_generic_code(code), cluster=cluster_of.get(code))
            for rel in relations:
                # (X, Y, root-cause) = «Y puede ser la causa raíz de X»: para X, Y es causa; para Y, X es consecuencia.
                if rel.dtc_code == code:
                    other = rel.related_code
                    label: str = rel.relation_type
                    if label == "root-cause":
                        report.root_cause_candidates.append(other)
                elif rel.related_code == code:
                    other = rel.dtc_code
                    label = "consequence" if rel.relation_type == "root-cause" else rel.relation_type
                else:
                    continue
                if other not in report.related_active:
                    report.related_active.append(other)
                current = report.relation_types.get(other)
                if current is None or _RELATION_RANK[label] < _RELATION_RANK[current]:
                    report.relation_types[other] = label
            report.related_active.sort()
            report.root_cause_candidates.sort()
            reports.append(report)
        return reports

    def dtc_context(self, codes: Iterable[str] | Sequence[DTCCode], top_causes: int = 3) -> dict[str, DTCContext]:
        """Resumen compacto por código para el snapshot de IA (título, top causas, vínculos en el escaneo)."""
        context: dict[str, DTCContext] = {}
        for r in self.analyze_dtc_set(codes):
            oem = True if r.manufacturer_specific else None
            if r.info is not None:
                context[r.code] = DTCContext(title=r.info.title, causes=r.info.top_causes(top_causes),
                                             related_active=r.related_active, severity=r.info.severity, oem=oem)
            elif r.manufacturer_specific:
                # Sin ficha: se marca igual, para que la IA no le aplique un significado genérico.
                context[r.code] = DTCContext(title="Código del fabricante sin ficha genérica", oem=True)
        return context

    # ------------------------------------------------------------------ PIDs
    def get_pid_spec(self, pid_hex: str) -> OBDexPIDSpec | None:
        key = normalize_code(pid_hex).replace(" ", "")
        if len(key) == 2:
            key = "01" + key
        return self._db.obdex_pids([key]).get(key)

    def decode_pid(self, pid_hex: str, raw_bytes: Sequence[int]) -> list[tuple[str | None, float]]:
        """Aplica la fórmula OBDex (evaluador seguro) a los bytes de datos (sin el eco 41 xx)."""
        spec = self.get_pid_spec(pid_hex)
        if spec is None:
            raise FormulaError(f"PID {pid_hex} no está en la base OBDex")
        if not spec.formula:
            raise FormulaError(f"PID {spec.pid_hex} ({spec.name}) no tiene fórmula de escalado en OBDex")
        return evaluate_formula_parts(spec.formula, raw_bytes)

    def evaluate_pid_health(self, pid_hex: str, value: float, spec: OBDexPIDSpec | None = None) -> PIDHealth:
        spec = spec or self.get_pid_spec(pid_hex)
        if spec is None or (spec.normal_min is None and spec.normal_max is None):
            return "unknown"
        if spec.normal_min is not None and value < spec.normal_min:
            return "low"
        if spec.normal_max is not None and value > spec.normal_max:
            return "high"
        return "normal"

    def pid_alerts(self, values: Mapping[str, float], units: Mapping[str, str] | None = None) -> list[PIDAlert]:
        """PIDs fuera de su rango normal curado (sólo las que tienen rango: el resto es «unknown» y se omite)."""
        specs = self._db.obdex_pids(values)
        alerts: list[PIDAlert] = []
        for key in sorted(values):
            spec = specs.get(key.upper())
            if spec is None:
                continue
            health = self.evaluate_pid_health(key, values[key], spec)
            if health in ("low", "high"):
                alerts.append(PIDAlert(
                    pid_hex=spec.pid_hex, name=spec.short_name or spec.name, value=round(values[key], 2),
                    unit=(units or {}).get(key) or spec.unit or "", health=health, normal_min=spec.normal_min,
                    normal_max=spec.normal_max))
        return alerts
