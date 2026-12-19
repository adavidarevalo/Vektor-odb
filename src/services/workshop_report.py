"""Reporte para el taller en PDF: el auto, sus códigos (motor y módulos), monitores, lecturas clave,
seguimiento, batería, consumo, mantenimiento y la conclusión de la IA.

Se arma con lo que ya está en la base de datos y, si la app está conectada, con la lectura en vivo.
El PDF lo dibuja Qt (``QTextDocument`` + ``QPdfWriter``), que ya es parte de la app: no hace falta
instalar nada más. El VIN puede ir completo o anonimizado (el comprador o el taller pueden necesitarlo).
"""

from __future__ import annotations

import html
import json
import os
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from ..analytics.derived_metrics import compute_derived_metrics
from ..analytics.fuel_economy import METHOD_LABELS, EconomyTrend, TripEconomy, trend, vehicle_trips
from ..i18n import tr
from ..models.diagnostics import DerivedMetrics
from ..models.telemetry import DTCCode, PIDReading, ReadinessStatus
from ..models.vehicle import VehicleProfile
from ..obd.brand_dtcs import lookup_brand_dtc
from ..obd.module_scan import STATE_LABELS, ModuleScanResult
from ..storage.database import Database
from .diagnostics import DiagnosticReport
from .dtc_history import HistoryAlert, history_alerts
from .maintenance import MaintenanceService, MaintenanceStatus
from .obdex_lookup import OBDexLookup

AI_TEXT_LIMIT = 3500
KEY_PIDS = ("010C", "0105", "010B", "0110", "0111", "0104", "0106", "0107", "010D", "015C", "ATRV")


@dataclass
class ModuleCodeRow:
    module: str
    address: str
    code: str
    state: str
    lamp: bool
    description: str


@dataclass
class ReportData:
    vin: str | None
    vehicle: VehicleProfile | None
    generated_at: datetime
    odometer_km: float | None = None
    readiness: ReadinessStatus | None = None
    mil_on: bool | None = None
    incomplete_monitors: list[str] = field(default_factory=list)   # si no hay readiness completo
    dtcs: list[DTCCode] = field(default_factory=list)
    dtcs_source: str = ""
    module_rows: list[ModuleCodeRow] = field(default_factory=list)
    module_unread: list[str] = field(default_factory=list)
    module_source: str = ""
    metrics: DerivedMetrics | None = None
    metrics_source: str = ""
    history: list[HistoryAlert] = field(default_factory=list)
    battery: dict[str, Any] | None = None
    trips: list[TripEconomy] = field(default_factory=list)
    economy: EconomyTrend | None = None
    maintenance: list[MaintenanceStatus] = field(default_factory=list)
    ai_text: str | None = None
    ai_source: str = ""
    notes: list[str] = field(default_factory=list)


def _describe(db: Database, make: str | None, code: str) -> str:
    brand = lookup_brand_dtc(make, code)
    if brand is not None:
        return brand.text
    info = OBDexLookup(db, seed=False).lookup_dtc(code)
    if info is not None:
        return info.title
    return "Código del fabricante: consulta el manual de servicio" if code[1] not in "02" else ""


def _brand_text(make: str | None, code: str) -> str:
    brand = lookup_brand_dtc(make, code)
    return brand.text if brand is not None else ""


def _latest_session(db: Database, vin: str | None) -> Any:
    return next((s for s in db.list_sessions(limit=200) if vin and s.vin == vin), None)


def _latest_ai(db: Database, vin: str | None) -> tuple[str | None, str]:
    for conv in db.list_conversations(limit=50):
        if vin and conv.vin != vin:
            continue
        answers = [m for m, _ in db.get_ai_messages(conv.id) if m.role == "assistant" and m.text.strip()]
        if answers:
            text = answers[-1].text.strip()
            if len(text) > AI_TEXT_LIMIT:
                text = text[:AI_TEXT_LIMIT].rsplit(" ", 1)[0] + " …"
            return text, f"{conv.title} · {conv.updated_at.astimezone():%Y-%m-%d %H:%M} · {conv.provider}"
    return None, ""


def collect(db: Database, vin: str | None, vehicle: VehicleProfile | None = None, *,
            report: DiagnosticReport | None = None, module_scan: ModuleScanResult | None = None,
            module_scan_at: datetime | None = None, odometer_km: float | None = None,
            live_samples: Sequence[PIDReading] | None = None) -> ReportData:
    vehicle = vehicle or (db.get_vehicle(vin) if vin else None)
    make = vehicle.make if vehicle else None
    data = ReportData(vin, vehicle, datetime.now().astimezone(), odometer_km)
    session = _latest_session(db, vin)

    # --- códigos del motor y readiness ---------------------------------------------------------
    engine_checks = [c for c in db.diagnostic_checks(vin) if c["source"] in ("connect", "refresh", "clear")] \
        if vin else []
    last_check = engine_checks[-1] if engine_checks else None
    if report is not None:
        data.readiness, data.dtcs, data.dtcs_source = report.readiness, report.all_dtcs, "lectura en vivo"
    elif last_check is not None and (session is None or last_check["ts"] > session.started_at):
        data.dtcs = [DTCCode(code=d["code"], kind=d["kind"]) for d in last_check["dtcs"]
                     if d.get("kind") in ("stored", "pending", "permanent")]
        data.mil_on, data.incomplete_monitors = last_check["mil_on"], list(last_check["incomplete"])
        data.dtcs_source = f"última revisión ({last_check['ts'].astimezone():%Y-%m-%d %H:%M})"
    elif session is not None:
        data.dtcs, _ = db.get_session_dtcs(session.id)
        raw = db.get_session_diagnostic_json(session.id)
        if raw:
            readiness = json.loads(raw).get("readiness")
            data.readiness = ReadinessStatus.model_validate(readiness) if readiness else None
        data.dtcs_source = f"sesión #{session.id} del {session.started_at.astimezone():%Y-%m-%d %H:%M}"
    if data.readiness is not None:
        data.mil_on = data.readiness.mil_on
    if not data.dtcs_source:
        data.notes.append("No hay lecturas de códigos del motor: conecta el auto y genera el reporte de nuevo.")

    # --- códigos de los módulos ------------------------------------------------------------------
    if module_scan is not None:
        for m, d in module_scan.dtcs:
            data.module_rows.append(ModuleCodeRow(m.name, m.tx, d.label, STATE_LABELS[d.state], d.lamp,
                                                  d.description or _describe(db, make, d.code)))
        data.module_unread = [f"{m.name} ({m.tx})" for m in module_scan.unread]
        when = f" del {module_scan_at:%Y-%m-%d %H:%M}" if module_scan_at else ""
        data.module_source = f"escaneo {'completo' if module_scan.full else 'rápido'}{when}: " \
                             f"{len(module_scan.modules)} módulos respondieron"
    elif vin:
        scans = [c for c in db.diagnostic_checks(vin) if c["source"] == "module_scan"]
        if scans:
            last = scans[-1]
            for d in last["dtcs"]:
                data.module_rows.append(ModuleCodeRow(d.get("module", ""), d.get("address", ""),
                                                      d.get("label", d["code"]), d.get("state", ""),
                                                      bool(d.get("lamp")), _describe(db, make, d["code"])))
            data.module_unread = list(last["incomplete"])   # en module_scan: módulos sin leer
            data.module_source = f"último escaneo guardado ({last['ts'].astimezone():%Y-%m-%d %H:%M})"
    if not data.module_source:
        data.notes.append("No se escanearon los demás módulos (airbag, ABS, llantas): usa «Escanear módulos».")

    # --- lecturas clave --------------------------------------------------------------------------
    if live_samples:
        data.metrics = compute_derived_metrics(live_samples, "parked")
        data.metrics_source = "últimos minutos en vivo"
    elif session is not None:
        samples = db.get_session_samples(session.id)
        if samples:
            data.metrics = compute_derived_metrics(samples, session.mode)
            data.metrics_source = f"sesión #{session.id}"

    # --- seguimiento, batería, consumo, mantenimiento, IA -----------------------------------------
    if vin:
        data.history = history_alerts(db, vin)
        tests = db.battery_tests(vin, limit=1)
        data.battery = {**tests[0]["result"], "ts": tests[0]["ts"]} if tests else None
        data.trips = vehicle_trips(db, vin, vehicle.displacement_l if vehicle else None)
        data.economy = trend(data.trips)
        data.maintenance = MaintenanceService(db).status(vin, odometer_km)
    data.ai_text, data.ai_source = _latest_ai(db, vin)
    return data


# ---------------------------------------------------------------------------- HTML
_CSS = """
body { font-family: 'DejaVu Sans', Arial, sans-serif; font-size: 9.5pt; color: #1b1f24; }
h1 { font-size: 17pt; margin: 0 0 2pt 0; color: #0b3d6e; }
h2 { font-size: 12pt; margin: 14pt 0 4pt 0; color: #0b3d6e; border-bottom: 1px solid #9bb3cc; }
.dim { color: #5b6570; }
table { border-collapse: collapse; width: 100%; margin-top: 3pt; }
th { background: #e6edf5; text-align: left; padding: 3pt; font-weight: bold; }
td { padding: 3pt; border-bottom: 1px solid #dde3ea; vertical-align: top; }
.crit { color: #b3261e; font-weight: bold; }
.warn { color: #9a6700; font-weight: bold; }
.ok { color: #1a7f37; font-weight: bold; }
.box { background: #f4f6f8; padding: 6pt; }
"""

_GRADE_CLASS = {"bien": "ok", "atención": "warn", "mal": "crit", "sin_dato": "dim"}
_DUE_CLASS = {"vencido": "crit", "pronto": "warn", "ok": "ok", "sin_datos": "dim"}
_LEVEL_CLASS = {"crit": "crit", "warn": "warn", "info": "dim"}


def _e(value: object) -> str:
    return html.escape("" if value is None else str(value))


def _table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    head = "".join(f"<th>{_e(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in rows)
    return f"<table width='100%' cellspacing='0'><tr>{head}</tr>{body}</table>"


def _vin_text(vin: str | None, anonymize: bool) -> str:
    if not vin:
        return "sin VIN"
    return vin[:11] + "******" if anonymize else vin


def render_html(data: ReportData, anonymize_vin: bool = False) -> str:
    v = data.vehicle
    name = v.display_name() if v else "Vehículo sin identificar"
    parts = [f"<html><head><meta charset='utf-8'><style>{_CSS}</style></head><body>",
             f"<h1>Reporte de diagnóstico · {_e(name)}</h1>",
             (f"<p class='dim'>Generado por Vektor OBD el {data.generated_at:%Y-%m-%d %H:%M}. "
              "Herramienta de lectura OBD-II; no sustituye la revisión de un técnico.</p>")]

    rows = [["VIN", _e(_vin_text(data.vin, anonymize_vin))]]
    if v is not None:
        engine = " · ".join(x for x in (f"{v.displacement_l:.1f} L" if v.displacement_l else None,
                                          f"{v.cylinders} cil." if v.cylinders else None, v.fuel_type) if x)
        if engine:
            rows.append(["Motor", _e(engine)])
        if v.protocol:
            rows.append(["Protocolo", _e(v.protocol)])
    rows.append(["Odómetro", _e(f"{data.odometer_km:,.0f} km".replace(",", ".")) if data.odometer_km is not None
                 else "<span class='dim'>no disponible</span>"])
    if data.mil_on is not None:
        rows.append(["Check engine (MIL)", "<span class='crit'>ENCENDIDO</span>" if data.mil_on else
                     "<span class='ok'>apagado</span>"])
    parts.append(_table(["Dato", "Valor"], rows))

    # Resumen rápido
    summary: list[str] = []
    lamps = [r for r in data.module_rows if r.lamp]
    if data.dtcs or data.module_rows:
        summary.append(f"<span class='crit'>{len(data.dtcs) + len(data.module_rows)} código(s) de falla</span>"
                       + (f", {len(lamps)} con testigo encendido" if lamps else ""))
    elif data.dtcs_source:
        summary.append("<span class='ok'>Sin códigos de falla en lo que se pudo leer</span>")
    if data.module_unread:
        summary.append(f"<span class='warn'>{len(data.module_unread)} módulo(s) que no se pudieron leer</span>")
    if data.battery:
        summary.append(f"Batería: <span class='{_GRADE_CLASS.get(data.battery['overall'], 'dim')}'>"
                       f"{_e(data.battery['summary'])}</span>")
    due = [m for m in data.maintenance if m.state in ("vencido", "pronto")]
    if due:
        summary.append(f"<span class='warn'>Mantenimiento: {len(due)} servicio(s) vencido(s) o próximo(s)</span>")
    if summary:
        parts.append("<p class='box'>" + "<br>".join(tr(item) for item in summary) + "</p>")

    # Códigos del motor
    parts.append("<h2>Códigos del motor y transmisión (OBD-II)</h2>")
    if data.dtcs_source:
        parts.append(f"<p class='dim'>Fuente: {_e(data.dtcs_source)}</p>")
    make = v.make if v else None
    if data.dtcs:
        kind = {"stored": "Guardado", "pending": "Pendiente", "permanent": "Permanente"}
        parts.append(_table(["Código", "Tipo", "Descripción"],
                            [[f"<b>{_e(d.code)}</b>", kind.get(d.kind, d.kind),
                              _e(d.description or _brand_text(make, d.code))]
                             for d in data.dtcs]))
    elif data.dtcs_source:
        parts.append("<p class='ok'>Sin códigos.</p>")

    # Módulos
    parts.append("<h2>Códigos de los demás módulos (airbag, ABS, llantas, carrocería)</h2>")
    if data.module_source:
        parts.append(f"<p class='dim'>Fuente: {_e(data.module_source)}</p>")
    if data.module_rows:
        parts.append(_table(["Módulo", "Código", "Estado", "Testigo", "Descripción"],
                            [[_e(r.module + (f" ({r.address})" if r.address else "")), f"<b>{_e(r.code)}</b>",
                              _e(r.state), "<span class='crit'>sí</span>" if r.lamp else "—", _e(r.description)]
                             for r in data.module_rows]))
    elif data.module_source:
        parts.append("<p class='ok'>Ningún módulo leído reportó códigos.</p>")
    if data.module_unread:
        names = _e(", ".join(data.module_unread))
        parts.append(f"<p class='warn'>No se pudieron leer (responden, pero usan un protocolo propio de la marca; "
                     f"requieren escáner de fabricante): {names}</p>")

    # Monitores
    if data.readiness is not None and data.readiness.monitors:
        parts.append("<h2>Monitores de emisiones (readiness)</h2>")
        label = {"Ready": "<span class='ok'>Completo</span>", "Incomplete": "<span class='warn'>Incompleto</span>",
                 "N/A": "<span class='dim'>No aplica</span>"}
        parts.append(_table(["Monitor", "Estado"], [[_e(m.name), label[m.label]] for m in data.readiness.monitors]))
    elif data.incomplete_monitors:
        parts.append("<h2>Monitores de emisiones (readiness)</h2>")
        parts.append("<p class='warn'>Incompletos: " + _e(", ".join(data.incomplete_monitors)) + "</p>")

    # Lecturas clave
    if data.metrics is not None:
        m = data.metrics
        parts.append("<h2>Lecturas clave</h2>")
        parts.append(f"<p class='dim'>Fuente: {_e(data.metrics_source)} ({m.sample_count} muestras)</p>")
        stats = [s for s in m.pid_stats if s.key in KEY_PIDS]
        if stats:
            parts.append(_table(["Lectura", "Mín", "Promedio", "Máx", "Unidad"],
                                [[_e(s.name), f"{s.min:.1f}", f"{s.avg:.1f}", f"{s.max:.1f}", _e(s.unit)]
                                 for s in stats]))
        if m.findings:
            parts.append("<ul>" + "".join(f"<li>{_e(f)}</li>" for f in m.findings) + "</ul>")

    # Seguimiento
    if data.history:
        parts.append("<h2>Seguimiento entre revisiones</h2>")
        parts.append("<ul>" + "".join(f"<li class='{_LEVEL_CLASS[a.level]}'>{_e(a.text)}</li>"
                                      for a in data.history) + "</ul>")

    # Batería
    if data.battery:
        parts.append("<h2>Prueba de batería y carga</h2>")
        parts.append(f"<p class='dim'>Realizada el {data.battery['ts'].astimezone():%Y-%m-%d %H:%M}</p>")
        parts.append(_table(["Paso", "Resultado"],
                            [[_e({"rest": "Reposo", "crank": "Arranque", "idle": "Ralentí", "rev": "2000 rpm"}
                                 [i["step"]]), f"<span class='{_GRADE_CLASS[i['grade']]}'>{_e(i['text'])}</span>"]
                             for i in data.battery["items"]]))

    # Consumo
    if data.trips:
        parts.append("<h2>Consumo de combustible por viaje</h2>")
        if data.economy is not None:
            parts.append(f"<p class='{'warn' if data.economy.alert else 'dim'}'>{_e(data.economy.text)}</p>")
        parts.append(_table(["Viaje", "Distancia", "km/L", "L/100 km", "Vel. media", "Tipo", "Método"],
                            [[_e(f"#{t.session_id}"), f"{t.distance_km:.1f} km", _e(t.km_per_l), _e(t.l_per_100km),
                              f"{t.avg_speed_kmh:.0f} km/h", _e(t.kind), _e(METHOD_LABELS[t.method])]
                             for t in data.trips[-8:]]))

    # Mantenimiento
    known = [mt for mt in data.maintenance if mt.state != "sin_datos"]
    if known:
        parts.append("<h2>Mantenimiento</h2>")
        parts.append(_table(["Servicio", "Último", "Estado"],
                            [[_e(mt.label),
                              _e(" · ".join(x for x in (f"{mt.last_km:,.0f} km".replace(",", ".") if mt.last_km
                                                        else None,
                                                        f"{mt.last_date:%Y-%m-%d}" if mt.last_date else None) if x)),
                              f"<span class='{_DUE_CLASS[mt.state]}'>{_e(mt.text)}</span>"] for mt in known]))

    # IA
    if data.ai_text:
        parts.append("<h2>Conclusión del copiloto de IA</h2>")
        parts.append(f"<p class='dim'>{_e(data.ai_source)} · generado por IA: verifícalo con un técnico.</p>")
        parts.append("<p>" + _e(data.ai_text).replace("\n", "<br>") + "</p>")

    if data.notes:
        parts.append("<h2>Notas</h2><ul>" + "".join(f"<li class='dim'>{_e(n)}</li>" for n in data.notes) + "</ul>")
    parts.append("</body></html>")
    return "".join(tr(part) for part in parts)


# ---------------------------------------------------------------------------- PDF
def write_pdf(html_text: str, path: Path) -> Path:
    """Dibuja el HTML en un PDF tamaño carta con Qt (crea una QGuiApplication sin ventana si hace falta)."""
    from PySide6.QtCore import QMarginsF, QSizeF
    from PySide6.QtGui import QGuiApplication, QPageLayout, QPageSize, QPdfWriter, QTextDocument

    if QGuiApplication.instance() is None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        _app = QGuiApplication([])
    path = path.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    writer = QPdfWriter(str(path))
    writer.setTitle("Reporte de diagnóstico Vektor OBD")
    writer.setCreator("Vektor OBD")
    writer.setPageLayout(QPageLayout(QPageSize(QPageSize.PageSizeId.Letter), QPageLayout.Orientation.Portrait,
                                     QMarginsF(15, 15, 15, 15), QPageLayout.Unit.Millimeter))
    writer.setResolution(96)
    doc = QTextDocument()
    doc.setHtml(html_text)
    rect = writer.pageLayout().paintRectPixels(writer.resolution())
    doc.setPageSize(QSizeF(rect.width(), rect.height()))
    doc.print_(writer)
    return path


def default_filename(data: ReportData) -> str:
    v = data.vehicle
    name = "-".join(str(x) for x in (v.year, v.make, v.model) if x) if v else "vehiculo"
    return f"reporte-{name.lower().replace(' ', '-')}-{data.generated_at:%Y%m%d-%H%M}.pdf"
