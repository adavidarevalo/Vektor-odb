"""Comparación de dos sesiones (baseline vs. prueba posterior) y exportación de reportes.

Ejemplo de uso: sesión #12 antes de limpiar el MAF, sesión #15 después. El comparador calcula
deltas de Total Fuel Trim (STFT+LTFT) por banco, LTFT en ralentí vs. carga, ECT máxima, voltaje
mínimo/promedio, DIDs extendidos comunes (ATF, misfires por cilindro) y DTCs resueltos/nuevos, y
emite un veredicto prudente: "inconclusive" si las condiciones de ambas sesiones no son comparables.
"""

from __future__ import annotations

import csv
import io
import json
import statistics
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

from ..analytics.derived_metrics import _is_idle, _is_loaded, build_series, compute_derived_metrics
from ..models.diagnostics import DerivedMetrics
from ..models.extended import Assessment, MetricDelta, SessionComparison, SessionSide
from ..models.telemetry import DTCCode, PIDReading, SessionRecord
from ..storage.database import Database

ExportFormat = Literal["json", "csv", "md"]
LTFT_KEYS = {1: "0107", 2: "0109"}
MIN_COMPARABLE_S = 60.0
MIN_CONDITION_SAMPLES = 5


class ComparisonError(ValueError):
    pass


@dataclass
class SessionData:
    record: SessionRecord
    samples: list[PIDReading]
    extended: list[PIDReading]
    metrics: DerivedMetrics
    dtcs: list[DTCCode]
    ltft_idle: dict[int, float | None]
    ltft_load: dict[int, float | None]

    @property
    def duration_s(self) -> float:
        if not self.samples:
            return 0.0
        end = self.record.ended_at or self.samples[-1].timestamp
        return max(0.0, (end - self.record.started_at).total_seconds())


def _ltft_by_condition(samples: Sequence[PIDReading]) -> tuple[dict[int, float | None], dict[int, float | None]]:
    series, _ = build_series(samples)
    idle: dict[int, float | None] = {}
    load: dict[int, float | None] = {}
    for bank, key in LTFT_KEYS.items():
        if key not in series:
            continue
        s = series[key]
        idle_v = [v for t, v in zip(s.t, s.v, strict=True) if _is_idle(series, t)]
        load_v = [v for t, v in zip(s.t, s.v, strict=True) if _is_loaded(series, t)]
        idle[bank] = round(statistics.fmean(idle_v), 2) if len(idle_v) >= MIN_CONDITION_SAMPLES else None
        load[bank] = round(statistics.fmean(load_v), 2) if len(load_v) >= MIN_CONDITION_SAMPLES else None
    return idle, load


def load_session_data(db: Database, session_id: int) -> SessionData:
    record = db.get_session(session_id)
    if record is None:
        raise ComparisonError(f"La sesión #{session_id} no existe")
    all_samples = db.get_session_samples(session_id)
    if not all_samples:
        raise ComparisonError(f"La sesión #{session_id} no tiene muestras")
    samples = [s for s in all_samples if not s.key.startswith("X:")]
    extended = [s for s in all_samples if s.key.startswith("X:")]
    dtcs, _ = db.get_session_dtcs(session_id)
    idle, load = _ltft_by_condition(samples)
    return SessionData(record, samples, extended, compute_derived_metrics(samples, record.mode), dtcs, idle, load)


# ---------------------------------------------------------------------------- reglas de evaluación
Rule = Callable[[float, float], Assessment]


def _closer_to_zero(tol: float) -> Rule:
    def rule(a: float, b: float) -> Assessment:
        if abs(abs(b) - abs(a)) < tol:
            return "same"
        return "better" if abs(b) < abs(a) else "worse"
    return rule


def _lower(tol: float) -> Rule:
    def rule(a: float, b: float) -> Assessment:
        if abs(b - a) < tol:
            return "same"
        return "better" if b < a else "worse"
    return rule


def _higher(tol: float) -> Rule:
    def rule(a: float, b: float) -> Assessment:
        if abs(b - a) < tol:
            return "same"
        return "better" if b > a else "worse"
    return rule


def _within(low: float, high: float, tol: float) -> Rule:
    def distance(x: float) -> float:
        return max(0.0, low - x, x - high)

    def rule(a: float, b: float) -> Assessment:
        da, db_ = distance(a), distance(b)
        if abs(da - db_) < tol:
            return "same"
        return "better" if db_ < da else "worse"
    return rule


def _neutral(tol: float) -> Rule:
    def rule(a: float, b: float) -> Assessment:
        return "same" if abs(b - a) < tol else "n/a"
    return rule


def _delta(metric: str, label: str, unit: str, a: float | None, b: float | None, rule: Rule,
           note: str | None = None) -> MetricDelta:
    if a is None or b is None:
        return MetricDelta(metric=metric, label=label, unit=unit, a=a, b=b, delta=None, assessment="n/a", note=note)
    return MetricDelta(metric=metric, label=label, unit=unit, a=round(a, 2), b=round(b, 2), delta=round(b - a, 2),
                       assessment=rule(a, b), note=note)


def _side(data: SessionData) -> SessionSide:
    banks = data.metrics.fuel.banks
    return SessionSide(
        session_id=data.record.id, vin=data.record.vin, mode=data.record.mode, started_at=data.record.started_at,
        duration_s=round(data.duration_s, 1), samples=len(data.samples), fuel_pattern=data.metrics.fuel.pattern,
        idle_samples=sum(b.idle_samples for b in banks), load_samples=sum(b.load_samples for b in banks),
    )


def _extended_stats(samples: list[PIDReading]) -> dict[str, tuple[str, str, list[float], list[datetime]]]:
    out: dict[str, tuple[str, str, list[float], list[datetime]]] = {}
    for s in sorted(samples, key=lambda r: r.timestamp):
        entry = out.setdefault(s.key, (s.name, s.unit, [], []))
        entry[2].append(s.value)
        entry[3].append(s.timestamp)
    return out


def compare_sessions(db: Database, session_a: int, session_b: int) -> SessionComparison:
    if session_a == session_b:
        raise ComparisonError("Elige dos sesiones distintas")
    a, b = load_session_data(db, session_a), load_session_data(db, session_b)
    deltas: list[MetricDelta] = []
    warnings: list[str] = []

    # --- combustible ---------------------------------------------------------------------
    banks_a = {bk.bank: bk for bk in a.metrics.fuel.banks}
    banks_b = {bk.bank: bk for bk in b.metrics.fuel.banks}
    for bank in sorted(set(banks_a) | set(banks_b)):
        ba, bb = banks_a.get(bank), banks_b.get(bank)
        tag = f"B{bank}"
        deltas.append(_delta(f"total_trim_b{bank}", f"Total fuel trim {tag} (prom.)", "%",
                             ba.total_avg if ba else None, bb.total_avg if bb else None, _closer_to_zero(1.5)))
        deltas.append(_delta(f"total_trim_idle_b{bank}", f"Total fuel trim {tag} en ralentí", "%",
                             ba.total_idle if ba else None, bb.total_idle if bb else None, _closer_to_zero(1.5)))
        deltas.append(_delta(f"total_trim_load_b{bank}", f"Total fuel trim {tag} con carga", "%",
                             ba.total_load if ba else None, bb.total_load if bb else None, _closer_to_zero(1.5)))
        deltas.append(_delta(f"ltft_idle_b{bank}", f"LTFT {tag} en ralentí", "%",
                             a.ltft_idle.get(bank), b.ltft_idle.get(bank), _closer_to_zero(1.0)))
        deltas.append(_delta(f"ltft_load_b{bank}", f"LTFT {tag} con carga", "%",
                             a.ltft_load.get(bank), b.ltft_load.get(bank), _closer_to_zero(1.0)))
        if ba and bb and ba.total_idle is not None and ba.total_load is not None \
                and bb.total_idle is not None and bb.total_load is not None:
            gap_a, gap_b = ba.total_idle - ba.total_load, bb.total_idle - bb.total_load
            deltas.append(_delta(f"idle_load_gap_b{bank}", f"Diferencia ralentí − carga {tag}", "%", gap_a, gap_b,
                                 _closer_to_zero(1.5),
                                 note="Una fuga de vacío produce pobreza en ralentí que se corrige con carga"))

    # --- térmico y eléctrico -------------------------------------------------------------
    deltas.append(_delta("ect_max", "Temperatura máx. refrigerante", "°C", a.metrics.thermal.ect_max,
                         b.metrics.thermal.ect_max, _within(80, 104, 2.0)))
    deltas.append(_delta("oil_temp_max", "Temperatura máx. aceite", "°C", a.metrics.thermal.oil_temp_max,
                         b.metrics.thermal.oil_temp_max, _within(80, 120, 3.0)))
    deltas.append(_delta("volt_min", "Voltaje mínimo", "V", a.metrics.electrical.min_voltage,
                         b.metrics.electrical.min_voltage, _higher(0.1)))
    deltas.append(_delta("volt_running", "Voltaje promedio en marcha", "V", a.metrics.electrical.running_voltage,
                         b.metrics.electrical.running_voltage, _within(13.5, 14.8, 0.1)))
    deltas.append(_delta("volt_rest", "Voltaje en reposo", "V", a.metrics.electrical.rest_voltage,
                         b.metrics.electrical.rest_voltage, _within(12.4, 12.9, 0.1)))
    deltas.append(_delta("closed_loop_pct", "Tiempo en lazo cerrado", "%", a.metrics.fuel_loop.closed_loop_pct,
                         b.metrics.fuel_loop.closed_loop_pct, _neutral(5.0),
                         note="Depende de la temperatura de arranque y del manejo"))

    # --- DIDs extendidos comunes ---------------------------------------------------------
    ext_a, ext_b = _extended_stats(a.extended), _extended_stats(b.extended)
    for key in sorted(set(ext_a) & set(ext_b)):
        name, unit, va, ta = ext_a[key]
        _, _, vb, tb = ext_b[key]
        short = key[2:]
        if short.startswith("misfire"):
            minutes_a = max((ta[-1] - ta[0]).total_seconds() / 60.0, 1 / 60)
            minutes_b = max((tb[-1] - tb[0]).total_seconds() / 60.0, 1 / 60)
            rate_a = max(0.0, va[-1] - va[0]) / minutes_a
            rate_b = max(0.0, vb[-1] - vb[0]) / minutes_b
            deltas.append(_delta(key, f"{name} (por minuto)", "/min", rate_a, rate_b, _lower(0.2),
                                 note="Incremento del contador durante la sesión"))
        elif "temp" in short or unit in ("°C", "C"):
            deltas.append(_delta(key, f"{name} (máx.)", unit, max(va), max(vb), _neutral(2.0)))
        else:
            deltas.append(_delta(key, f"{name} (prom.)", unit, statistics.fmean(va), statistics.fmean(vb),
                                 _neutral(abs(statistics.fmean(va)) * 0.03 + 0.01)))

    # --- DTCs ----------------------------------------------------------------------------
    codes_a = {d.code for d in a.dtcs}
    codes_b = {d.code for d in b.dtcs}
    resolved = sorted(codes_a - codes_b)
    new = sorted(codes_b - codes_a)
    persisting = sorted(codes_a & codes_b)
    only_permanent = [c for c in persisting if {d.kind for d in b.dtcs if d.code == c} == {"permanent"}]

    # --- advertencias de comparabilidad --------------------------------------------------
    if a.record.vin and b.record.vin and a.record.vin != b.record.vin:
        warnings.append("Las sesiones son de vehículos distintos (VIN diferente)")
    if a.record.mode != b.record.mode:
        warnings.append(f"Modos distintos ({a.record.mode} vs. {b.record.mode}): las condiciones de carga difieren")
    for label, data in (("baseline", a), ("prueba", b)):
        if data.duration_s < MIN_COMPARABLE_S:
            warnings.append(f"La sesión {label} #{data.record.id} dura sólo {data.duration_s:.0f} s")
        if not data.metrics.thermal.operating_temp_reached and data.metrics.thermal.ect_max is not None:
            warnings.append(f"La sesión {label} #{data.record.id} no llegó a temperatura de operación: "
                            "los trims pueden no ser representativos")
        if data.metrics.fuel.pattern == "insufficient_data":
            warnings.append(f"La sesión {label} #{data.record.id} no tiene datos de trims suficientes")
    if only_permanent:
        warnings.append(f"{', '.join(only_permanent)} sigue sólo como código permanente: se borra solo cuando el "
                        "monitor correspondiente corra y pase (ciclo de manejo); no indica que la falla siga activa")
    if (a.dtcs or b.dtcs) and not (a.dtcs and b.dtcs):
        warnings.append("Sólo una sesión tiene lectura de DTCs: los códigos 'resueltos/nuevos' son orientativos")

    key_metrics = [d for d in deltas if d.metric.startswith(("total_trim", "ltft", "idle_load_gap", "ect_max",
                                                              "volt_", "X:misfire"))]
    better = sum(1 for d in key_metrics if d.assessment == "better")
    worse = sum(1 for d in key_metrics if d.assessment == "worse")
    comparable = [d for d in key_metrics if d.assessment != "n/a"]
    verdict: Literal["improved", "worse", "mixed", "unchanged", "inconclusive"]
    if not comparable and not (resolved or new):
        verdict = "inconclusive"
    elif (worse or new) and not (better or resolved):
        verdict = "worse"
    elif (better or resolved) and not (worse or new):
        verdict = "improved"
    elif better or worse or resolved or new:
        verdict = "mixed"
    else:
        verdict = "unchanged"
    if verdict in ("improved", "worse", "mixed") and any("no llegó a temperatura" in w or "no tiene datos" in w
                                                          for w in warnings):
        verdict = "inconclusive" if not (resolved or new) else verdict

    comparison = SessionComparison(
        baseline=_side(a), test=_side(b), deltas=deltas, dtcs_resolved=resolved, dtcs_new=new,
        dtcs_persisting=persisting, verdict=verdict, summary="", warnings=warnings,
    )
    comparison.summary = summarize(comparison)
    return comparison


_VERDICT_TEXT = {
    "improved": "La prueba mejora respecto al baseline",
    "worse": "La prueba empeora respecto al baseline",
    "mixed": "Resultado mixto: algunas métricas mejoran y otras empeoran",
    "unchanged": "Sin cambios relevantes entre las sesiones",
    "inconclusive": "No concluyente: faltan datos comparables",
}


def summarize(c: SessionComparison) -> str:
    parts = [f"{_VERDICT_TEXT[c.verdict]} (#{c.baseline.session_id} → #{c.test.session_id})."]
    notable = sorted((d for d in c.deltas if d.assessment in ("better", "worse") and d.delta is not None),
                     key=lambda d: -abs(d.delta or 0.0))[:4]
    for d in notable:
        verb = "mejora" if d.assessment == "better" else "empeora"
        parts.append(f"{d.label}: {d.a:+g} → {d.b:+g} {d.unit} ({verb}).")
    if c.dtcs_resolved:
        parts.append("DTCs que ya no aparecen: " + ", ".join(c.dtcs_resolved) + ".")
    if c.dtcs_new:
        parts.append("DTCs nuevos: " + ", ".join(c.dtcs_new) + ".")
    if c.dtcs_persisting:
        parts.append("Persisten: " + ", ".join(c.dtcs_persisting) + ".")
    return " ".join(parts)


# ---------------------------------------------------------------------------- exportación
def comparison_to_csv(c: SessionComparison) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["metric", "label", "unit", f"baseline_{c.baseline.session_id}", f"test_{c.test.session_id}",
                     "delta", "assessment", "note"])
    for d in c.deltas:
        writer.writerow([d.metric, d.label, d.unit, "" if d.a is None else d.a, "" if d.b is None else d.b,
                         "" if d.delta is None else d.delta, d.assessment, d.note or ""])
    for code in c.dtcs_resolved:
        writer.writerow(["dtc", code, "", "presente", "ausente", "", "better", "resuelto"])
    for code in c.dtcs_new:
        writer.writerow(["dtc", code, "", "ausente", "presente", "", "worse", "nuevo"])
    for code in c.dtcs_persisting:
        writer.writerow(["dtc", code, "", "presente", "presente", "", "same", "persiste"])
    return buffer.getvalue()


_MARK = {"better": "✅ mejora", "worse": "❌ empeora", "same": "＝ igual", "n/a": "—"}


def _fmt(value: float | None) -> str:
    return "—" if value is None else f"{value:g}"


def comparison_to_markdown(c: SessionComparison, title: str | None = None) -> str:
    a, b = c.baseline, c.test
    lines = [
        f"# {title or 'Comparación de sesiones'}",
        "",
        f"**Veredicto:** {_VERDICT_TEXT[c.verdict]}",
        "",
        c.summary,
        "",
        "| | Baseline | Prueba |",
        "|---|---|---|",
        f"| Sesión | #{a.session_id} | #{b.session_id} |",
        f"| Fecha (UTC) | {a.started_at:%Y-%m-%d %H:%M} | {b.started_at:%Y-%m-%d %H:%M} |",
        f"| Modo | {a.mode} | {b.mode} |",
        f"| Duración | {a.duration_s:.0f} s | {b.duration_s:.0f} s |",
        f"| Muestras | {a.samples} | {b.samples} |",
        f"| Patrón de trims | {a.fuel_pattern} | {b.fuel_pattern} |",
        "",
        "## Métricas",
        "",
        "| Métrica | Baseline | Prueba | Δ | Evaluación |",
        "|---|---:|---:|---:|---|",
    ]
    for d in c.deltas:
        if d.a is None and d.b is None:
            continue
        unit = f" {d.unit}" if d.unit else ""
        delta = "—" if d.delta is None else f"{d.delta:+g}"
        lines.append(f"| {d.label} | {_fmt(d.a)}{unit} | {_fmt(d.b)}{unit} | {delta} | {_MARK[d.assessment]} |")
    lines += ["", "## Códigos de falla", ""]
    lines.append(f"- Resueltos: {', '.join(c.dtcs_resolved) or 'ninguno'}")
    lines.append(f"- Nuevos: {', '.join(c.dtcs_new) or 'ninguno'}")
    lines.append(f"- Persisten: {', '.join(c.dtcs_persisting) or 'ninguno'}")
    if c.warnings:
        lines += ["", "## Advertencias", ""] + [f"- {w}" for w in c.warnings]
    lines += ["", "_Generado por Vektor OBD. Los deltas usan sólo datos medidos en ambas sesiones._", ""]
    return "\n".join(lines)


def export_comparison(c: SessionComparison, path: Path, fmt: ExportFormat | None = None) -> Path:
    fmt = fmt or _format_from_suffix(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if fmt == "json":
        path.write_text(c.model_dump_json(indent=2), encoding="utf-8")
    elif fmt == "csv":
        path.write_text(comparison_to_csv(c), encoding="utf-8", newline="")
    else:
        path.write_text(comparison_to_markdown(c), encoding="utf-8")
    return path


def _format_from_suffix(path: Path) -> ExportFormat:
    suffix = path.suffix.lower().lstrip(".")
    if suffix in ("json", "csv"):
        return suffix  # type: ignore[return-value]
    if suffix in ("md", "markdown"):
        return "md"
    raise ComparisonError(f"Formato no soportado por extensión {path.suffix!r}: usa .json, .csv o .md")


# ---------------------------------------------------------------------------- exportar una sesión
def export_session(db: Database, session_id: int, path: Path, fmt: ExportFormat | None = None) -> Path:
    """Log de una sesión: CSV largo (ts,key,name,value,unit), JSON completo o resumen Markdown."""
    data = load_session_data(db, session_id)
    fmt = fmt or _format_from_suffix(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    markers = db.get_markers(session_id)
    if fmt == "csv":
        with path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(["ts_utc", "t_s", "key", "name", "value", "unit"])
            start = data.record.started_at
            for s in sorted(data.samples + data.extended, key=lambda r: r.timestamp):
                writer.writerow([s.timestamp.isoformat(), f"{(s.timestamp - start).total_seconds():.3f}", s.key,
                                 s.name, s.value, s.unit])
            for ts, label in markers:
                writer.writerow([ts.isoformat(), f"{(ts - start).total_seconds():.3f}", "MARKER", label, "", ""])
        return path
    if fmt == "json":
        payload = {
            "session": data.record.model_dump(mode="json"),
            "metrics": data.metrics.model_dump(mode="json", exclude_none=True),
            "dtcs": [d.model_dump(mode="json") for d in data.dtcs],
            "markers": [{"ts": ts.isoformat(), "label": label} for ts, label in markers],
            "extended": [r.model_dump(mode="json") for r in db.get_extended_readings(session_id)],
            "samples": [{"ts": s.timestamp.isoformat(), "key": s.key, "value": s.value, "unit": s.unit}
                        for s in data.samples + data.extended],
        }
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        return path
    m = data.metrics
    lines = [f"# Sesión #{session_id}", "",
             f"- Vehículo: {data.record.vin or '—'}", f"- Modo: {data.record.mode}",
             f"- Inicio (UTC): {data.record.started_at:%Y-%m-%d %H:%M:%S}", f"- Duración: {data.duration_s:.0f} s",
             f"- Muestras: {len(data.samples)} (+{len(data.extended)} DIDs extendidos)",
             f"- Patrón de trims: {m.fuel.pattern}", "", "## Hallazgos", ""]
    lines += [f"- {f}" for f in m.findings] or ["- Sin hallazgos automáticos"]
    lines += ["", "## Estadísticas", "", "| Clave | Nombre | Min | Prom | Max | Unidad |", "|---|---|---:|---:|---:|---|"]
    lines += [f"| {p.key} | {p.name} | {p.min:g} | {p.avg:g} | {p.max:g} | {p.unit} |" for p in m.pid_stats]
    if data.dtcs:
        lines += ["", "## DTCs", ""] + [f"- {d.code} ({d.kind}) {d.description or ''}".rstrip() for d in data.dtcs]
    if markers:
        lines += ["", "## Marcadores", ""] + [f"- {ts:%H:%M:%S} {label}" for ts, label in markers]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path
