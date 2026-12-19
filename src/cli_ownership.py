"""Comandos de dueño de auto: reporte PDF, mantenimiento, batería, consumo y seguimiento de códigos.

    vektor report [-o reporte.pdf] [--vin VIN] [--anonymize]   PDF para el taller (con lo guardado)
    vektor maintenance [--done aceite --km 85200] [--set aceite --every-km 10000 --every-months 12]
    vektor battery                                            prueba guiada (necesita el adaptador)
    vektor fuel                                               km/L por viaje grabado y tendencia
    vektor history                                            códigos nuevos, que volvieron y monitores
"""

from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from .analytics.fuel_economy import METHOD_LABELS, trend, vehicle_trips
from .config import AppConfig
from .models.vehicle import VehicleProfile
from .services.battery_test import STEP_HELP, STEP_LABELS, BatteryTester, Step, StepResult, evaluate
from .services.dtc_history import history_alerts, timeline
from .services.maintenance import DEFAULT_PLAN, MaintenanceService
from .services.workshop_report import collect, default_filename, render_html, write_pdf
from .storage.database import Database

console = Console()
STATE_STYLE = {"vencido": "bold red", "pronto": "yellow", "ok": "green", "sin_datos": "dim"}
GRADE_STYLE = {"bien": "green", "atención": "yellow", "mal": "bold red", "sin_dato": "dim"}
LEVEL_STYLE = {"crit": "bold red", "warn": "yellow", "info": "dim"}


def pick_vehicle(db: Database, vin: str | None) -> VehicleProfile | None:
    """El auto pedido, o el de la sesión más reciente, o el único guardado."""
    if vin:
        return db.get_vehicle(vin.upper())
    latest = next((s.vin for s in db.list_sessions(limit=50) if s.vin), None)
    if latest is not None:
        return db.get_vehicle(latest)
    vehicles = db.list_vehicles()
    return vehicles[0] if len(vehicles) == 1 else None


def last_known_km(profile: VehicleProfile | None) -> float | None:
    if profile is None or profile.odometer_base_km is None or profile.last_distance_since_clear_km is None:
        return None
    return round(profile.odometer_base_km + profile.last_distance_since_clear_km, 0)


def _need_vehicle(db: Database, args: argparse.Namespace) -> VehicleProfile | None:
    profile = pick_vehicle(db, getattr(args, "vin", None))
    if profile is None:
        console.print("[red]No sé de qué auto: conecta el auto una vez o usa --vin.[/red]")
    return profile


# ---------------------------------------------------------------------------- report
def cmd_report(args: argparse.Namespace, cfg: AppConfig, db: Database) -> int:
    profile = _need_vehicle(db, args)
    if profile is None:
        return 2
    km = args.km if args.km is not None else last_known_km(profile)
    data = collect(db, profile.vin, profile, odometer_km=km)
    output = Path(args.output) if args.output else Path.cwd() / default_filename(data)
    path = write_pdf(render_html(data, anonymize_vin=args.anonymize), output)
    console.print(f"[green]Reporte guardado en[/green] {path}")
    for note in data.notes:
        console.print(f"[dim]• {note}[/dim]")
    return 0


# ---------------------------------------------------------------------------- maintenance
def cmd_maintenance(args: argparse.Namespace, cfg: AppConfig, db: Database) -> int:
    profile = _need_vehicle(db, args)
    if profile is None:
        return 2
    service = MaintenanceService(db)
    km = args.km if args.km is not None else last_known_km(profile)
    kinds = {k for k, *_ in DEFAULT_PLAN} | {i["kind"] for i in db.maintenance_items(profile.vin)}
    if args.set:
        label = next((i["label"] for i in db.maintenance_items(profile.vin) if i["kind"] == args.set),
                     args.label or args.set.replace("_", " ").capitalize())
        service.set_interval(profile.vin, args.set, args.label or label, args.every_km, args.every_months)
        console.print(f"[green]Intervalo de «{args.set}» actualizado.[/green]")
    if args.done:
        service.ensure_plan(profile.vin)
        item = next((i for i in db.maintenance_items(profile.vin) if i["kind"] == args.done), None)
        if item is None:
            console.print(f"[red]No existe «{args.done}». Opciones: {', '.join(sorted(kinds))}[/red]")
            return 2
        when = datetime.fromisoformat(args.date).astimezone() if args.date else datetime.now().astimezone()
        service.mark_done(item["id"], km, when, args.notes)
        console.print(f"[green]Registrado: {item['label']}[/green]" + (f" a los {km:,.0f} km" if km else ""))
    table = Table(title=f"Mantenimiento · {profile.display_name()}" + (f" · {km:,.0f} km" if km else ""))
    for col in ("Tipo", "Servicio", "Cada", "Último", "Estado"):
        table.add_column(col)
    for s in service.status(profile.vin, km):
        every = " / ".join(x for x in (f"{s.interval_km:,.0f} km" if s.interval_km else None,
                                         f"{s.interval_months} meses" if s.interval_months else None) if x)
        last = " · ".join(x for x in (f"{s.last_km:,.0f} km" if s.last_km else None,
                                        f"{s.last_date:%Y-%m-%d}" if s.last_date else None) if x) or "—"
        table.add_row(s.kind, s.label, every, last, f"[{STATE_STYLE[s.state]}]{s.text}[/]")
    console.print(table)
    if km is None:
        console.print("[dim]Sin odómetro conocido: usa --km con lo que marca el tablero.[/dim]")
    return 0


# ---------------------------------------------------------------------------- battery
def cmd_battery(args: argparse.Namespace, cfg: AppConfig, db: Database) -> int:
    from .cli import obd_connection, resolve_vehicle  # import tardío: cli importa este módulo

    with obd_connection(args, cfg) as ctx:
        rv = resolve_vehicle(ctx, db, cfg, args, force_discovery=False)
        make = rv.profile.make if rv.profile else None
        tester = BatteryTester(ctx.elm)
        results: dict[Step, StepResult] = {}
        steps: tuple[Step, ...] = ("rest", "crank", "idle", "rev")
        for step in steps:
            console.print(Panel(STEP_HELP[step], title=f"{STEP_LABELS[step]}"))
            answer = console.input("[bold]Enter[/bold] para medir · [bold]s[/bold] para saltar: ").strip().lower()
            if answer == "s":
                continue
            with console.status(f"Midiendo {STEP_LABELS[step].lower()}…"):
                results[step] = tester.measure(step)
            r = results[step]
            console.print(f"  {len(r.voltages)} lecturas · valor: {r.value} V" +
                          (f" · {r.avg_rpm} rpm" if r.avg_rpm else ""))
        verdict = evaluate(results, make)
    _print_verdict(verdict.overall, verdict.summary, [(i.step, i.grade, i.text) for i in verdict.items])
    if results:
        db.save_battery_test(rv.vin, verdict.overall, verdict.to_dict())
        console.print("[dim]Guardada en el historial del auto (aparece en el reporte PDF).[/dim]")
    return 0


def _print_verdict(overall: str, summary: str, items: list[tuple[Any, str, str]]) -> None:
    table = Table(title="Prueba de batería y carga")
    table.add_column("Paso")
    table.add_column("Resultado")
    for step, grade, text in items:
        table.add_row(STEP_LABELS[step], f"[{GRADE_STYLE[grade]}]{text}[/]")
    console.print(table)
    console.print(Panel(summary, border_style=GRADE_STYLE[overall].split()[-1]))


# ---------------------------------------------------------------------------- fuel
def cmd_fuel(args: argparse.Namespace, cfg: AppConfig, db: Database) -> int:
    profile = _need_vehicle(db, args)
    if profile is None:
        return 2
    trips = vehicle_trips(db, profile.vin, profile.displacement_l)
    if not trips and not profile.displacement_l:
        console.print("[yellow]No se puede calcular: el auto no reporta consumo ni flujo de aire (MAF) y no se "
                      "conoce su cilindrada para estimarlo con la presión MAP.[/yellow]")
        return 0
    if not trips:
        console.print("[yellow]No hay viajes grabados con velocidad y datos de combustible (mínimo 1 km).[/yellow] "
                      "Graba una sesión manejando (● Grabar en Driving).")
        return 0
    table = Table(title=f"Consumo por viaje · {profile.display_name()}")
    for col in ("Sesión", "Fecha", "Distancia", "km/L", "L/100 km", "Vel. media", "Tipo", "Método"):
        table.add_column(col)
    for t in trips[-args.limit:]:
        date = datetime.fromisoformat(t.started_at).astimezone().strftime("%Y-%m-%d %H:%M") if t.started_at else ""
        table.add_row(f"#{t.session_id}", date, f"{t.distance_km:.1f} km", f"{t.km_per_l}", f"{t.l_per_100km}",
                      f"{t.avg_speed_kmh:.0f} km/h", t.kind, METHOD_LABELS[t.method])
    console.print(table)
    result = trend(trips)
    if result is not None:
        console.print(Panel(result.text, border_style="yellow" if result.alert else "green"))
    if any(t.method == "map_estimate" for t in trips):
        console.print("[dim]«Estimado por presión MAP»: el auto no reporta consumo ni MAF; sirve para comparar "
                      "viajes, no como cifra exacta (±15 %).[/dim]")
    return 0


# ---------------------------------------------------------------------------- history
def cmd_history(args: argparse.Namespace, cfg: AppConfig, db: Database) -> int:
    profile = _need_vehicle(db, args)
    if profile is None:
        return 2
    alerts = history_alerts(db, profile.vin)
    for a in alerts:
        console.print(f"[{LEVEL_STYLE[a.level]}]• {a.text}[/]")
    if not alerts:
        console.print("[green]Sin novedades entre las últimas revisiones.[/green]")
    table = Table(title="Revisiones recientes")
    for col in ("Fecha", "Origen", "km", "MIL", "Códigos", "Monitores incompletos / módulos sin leer"):
        table.add_column(col, overflow="fold")
    names = {"connect": "conexión", "refresh": "releer", "clear": "borrado", "module_scan": "módulos",
                "module_clear": "borrado en módulo"}
    for c in timeline(db, profile.vin, args.limit):
        table.add_row(f"{c['ts'].astimezone():%Y-%m-%d %H:%M}", names[c["source"]],
                      f"{c['odometer_km']:,.0f}" if c["odometer_km"] else "—",
                      {True: "[red]sí[/red]", False: "no", None: "—"}[c["mil_on"]],
                      ", ".join(d.get("label", d["code"]) for d in c["dtcs"]) or "—", ", ".join(c["incomplete"]) or "—")
    console.print(table)
    return 0


def add_parsers(sub: Any, common: argparse.ArgumentParser) -> None:
    vin = argparse.ArgumentParser(add_help=False)
    vin.add_argument("--vin", help="VIN del auto (default: el de la sesión más reciente)")
    p = sub.add_parser("report", parents=[common, vin], help="Reporte PDF para el taller (con lo guardado)")
    p.add_argument("--output", "-o", metavar="ARCHIVO.pdf")
    p.add_argument("--km", type=float, help="Odómetro actual (si la app no lo conoce)")
    p.add_argument("--anonymize", action="store_true", help="Ocultar los últimos 6 caracteres del VIN")
    p = sub.add_parser("maintenance", parents=[common, vin], help="Mantenimiento: qué toca y cuándo")
    p.add_argument("--km", type=float, help="Odómetro actual del tablero")
    p.add_argument("--done", metavar="TIPO", help="Registrar un servicio hecho (aceite, filtro_aire, frenos…)")
    p.add_argument("--date", help="Con --done: fecha AAAA-MM-DD (default hoy)")
    p.add_argument("--notes", help="Con --done: nota (marca de aceite, taller…)")
    p.add_argument("--set", metavar="TIPO", help="Cambiar o crear un intervalo")
    p.add_argument("--label", help="Con --set: nombre del servicio")
    p.add_argument("--every-km", type=float, help="Con --set: cada cuántos km")
    p.add_argument("--every-months", type=int, help="Con --set: cada cuántos meses")
    sub.add_parser("battery", parents=[common], help="Prueba guiada de batería y alternador (con el adaptador)")
    p = sub.add_parser("fuel", parents=[common, vin], help="Consumo (km/L) por viaje grabado y tendencia")
    p.add_argument("--limit", type=int, default=20)
    p = sub.add_parser("history", parents=[common, vin], help="Seguimiento de códigos y monitores entre revisiones")
    p.add_argument("--limit", type=int, default=20)


COMMANDS = {"report": cmd_report, "maintenance": cmd_maintenance, "battery": cmd_battery, "fuel": cmd_fuel,
            "history": cmd_history}
