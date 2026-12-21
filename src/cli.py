"""CLI de prueba de Vektor OBD (Fase 1).

Comandos:
    scan       Conecta, inicializa el vLinker, descubre PIDs soportados, lee VIN y guarda el perfil.
    info       Vehículo (VIN + NHTSA), protocolo, capacidades y odómetro.
    pids       Lectura única de todos los PIDs Mode 01 soportados.
    dtcs       Readiness (0101), DTCs almacenados/pendientes/permanentes y freeze frame.
    monitor    Sesión de telemetría en segundo plano (--mode parked|driving).
    odometer   Lee el odómetro (01A6 o estimado) y permite calibrar la base (--calibrate KM).
    config     Proveedor de IA y sus keys: --set-provider, --set-{claude,deepseek,kimi}-key, --status.
    ports      Lista los puertos serie detectados.
    sessions   Lista las sesiones grabadas.

Fase 4:
    profiles   Perfiles declarativos de DIDs (listar, validar, instalar, ver).
    dids       Lectura Mode 22 de DIDs de módulos (TCM, IPC…) según un perfil; consola --raw.
    can        Monitor del bus CAN con filtros (ATMA/ATCRA/ATCF/ATCM), guardar y exportar.
    notes      Notas técnicas, mediciones, archivos y recalls NHTSA por vehículo.
    compare    Comparar dos sesiones (antes/después) y exportar JSON/CSV/Markdown.
    export     Exportar una sesión a CSV/JSON/Markdown.

Fase 5:
    desktop    Instalar/quitar el lanzador de Ubuntu (vektor-obd.desktop + icono).
    analyze/chat/queue/compare/ui aceptan --provider claude|deepseek|kimi (y --mock-ai).

Todos los comandos que hablan con el carro aceptan --mock [perfil] para usar el simulador.
"""

from __future__ import annotations

import argparse
import contextlib
import functools
import getpass
import logging
import re
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from rich.console import Console, Group
from rich.live import Live
from rich.logging import RichHandler
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from . import __version__, cli_cases, cli_ownership
from .ai.base_provider import (
    AIOfflineError,
    AIRequestError,
    AIUnavailableError,
    AnalysisResult,
    BaseAIProvider,
    ChatResult,
    TextCallback,
)
from .ai.obd_requests import MAX_ROUNDS, parse_block, results_message, validate_all
from .ai.offline_queue import OfflineQueue, conversation_title
from .ai.provider_factory import ProviderFactory, create_provider
from .analytics.snapshot_builder import SnapshotError, attach_safety, snapshot_from_session, to_compact_json
from .config import (
    AI_PROVIDERS,
    PROVIDER_DEFAULTS,
    SUPPORTED_BAUDRATES,
    AIProviderName,
    AppConfig,
    load_config,
    provider_label,
    static_data_dir,
)
from .i18n import LANGUAGE_SETTING, language_from_env_or, set_language
from .models.diagnostics import (
    DerivedMetrics,
    DiagnosticCard,
    OBDCommandRequest,
    OfflinePromptJob,
    TelemetrySnapshot,
)
from .models.extended import (
    CanIdStats,
    DIDDefinition,
    ExtendedReading,
    NoteCategory,
    SessionComparison,
    VehicleNote,
    VehicleProfileSpec,
)
from .models.knowledge_context import SafetyItem, VehicleSafetyContext
from .models.monitoring import fmt
from .models.obdex import OEM_WARNING, EnrichedDTCReport, OBDexDTCInfo
from .models.telemetry import PIDReading
from .models.vehicle import ECUCapabilities, OdometerReading, ProtocolInfo, VehicleProfile
from .models.workshop_case import ChatAttachment
from .obd.bench import BenchTransport
from .obd.brand_dtcs import lookup_brand_dtc
from .obd.bus_manager import default_buses
from .obd.can_sniffer import CanFilter, CANSniffer, export_candump, export_csv
from .obd.decoders import DTC_DESCRIPTIONS, PID_TABLE, DecodeError, decode_mode01_payload, vin_check_digit_ok
from .obd.mock_transport import DEFAULT_PROFILE, PROFILES, MockTransport
from .obd.module_clear import ModuleDTCClearer, clear_warnings
from .obd.module_scan import STATE_LABELS, ModuleDTCScanner, ModuleScanResult, save_technical_detail
from .obd.protocol import ELM327, AdapterError, ISOTPError, NoDataError, OBDError, UnableToConnectError
from .obd.safe_formula import FormulaError, parse_hex_bytes
from .obd.transport import (
    AdapterNotFoundError,
    PortBusyError,
    PortPermissionError,
    SerialTransport,
    Transport,
    TransportDisconnectedError,
    TransportError,
    TransportTimeoutError,
    detect_ports,
)
from .obd.uds_client import ExtendedPoller, UDSClient
from .services.ai_obd_executor import AIOBDExecutor
from .services.case_manager import CaseError, CaseManager
from .services.diagnostics import ClearDTCError, DiagnosticReport, DiagnosticsService
from .services.dtc_history import clear_dtcs, history_alerts, record_check, report_dtcs, scan_dtcs
from .services.knowledge_base import KnowledgeBase, KnowledgeError, VehicleKey, category_label
from .services.media_service import MediaError, MediaService, media_root
from .services.monitor_tests import MonitorTestService
from .services.nhtsa_service import ALL_MAKES, NHTSAError, NHTSAService
from .services.obdex_importer import (
    ATTRIBUTION,
    DEFAULT_URL,
    OBDexImportError,
    import_path,
    import_seed,
    import_url,
    is_generic_code,
)
from .services.obdex_lookup import RELATION_LABELS, OBDexLookup, cluster_summaries
from .services.odometer import OdometerService
from .services.profile_loader import ProfileError, ProfileLibrary, ProfileMatch, load_profile_file
from .services.session_comparator import (
    ComparisonError,
    compare_sessions,
    export_comparison,
    export_session,
)
from .services.session_logger import SessionLogger
from .services.settings_service import SettingsService, key_warning
from .services.vehicle_preload import VehiclePreloader, preload_enabled
from .services.vehicle_session import ResolvedVehicle, identify_vehicle
from .services.vin_decoder import VinDecoderService
from .storage.database import Database

console = Console()
err_console = Console(stderr=True)
log = logging.getLogger("vektor_obd")


# ============================================================================ contexto
@dataclass
class ObdContext:
    transport: Transport
    elm: ELM327
    protocol: ProtocolInfo


def make_transport(args: argparse.Namespace, cfg: AppConfig) -> Transport:
    if getattr(args, "bench", None):
        return BenchTransport(Path(args.bench).expanduser())
    if args.mock:
        return MockTransport(profile=args.mock, fault=args.mock_fault, fault_after_s=args.mock_fault_after)
    return SerialTransport(args.port, cfg.serial)


@contextmanager
def obd_connection(args: argparse.Namespace, cfg: AppConfig) -> Iterator[ObdContext]:
    transport = make_transport(args, cfg)
    with console.status("Abriendo puerto e inicializando el intérprete ELM327…"):
        transport.open()
        elm = ELM327(transport, cfg.serial)
        try:
            protocol = elm.initialize()
        except BaseException:
            elm.close()
            raise
    try:
        yield ObdContext(transport, elm, protocol)
    finally:
        elm.close()


def resolve_vehicle(
    ctx: ObdContext, db: Database, cfg: AppConfig, args: argparse.Namespace, force_discovery: bool
) -> ResolvedVehicle:
    """VIN → perfil guardado (capacidades en caché) o interrogación de bitmaps; luego NHTSA/caché."""
    with console.status("Identificando vehículo…"):
        resolved = identify_vehicle(ctx.elm, ctx.protocol, db, cfg, force_discovery, allow_network=not args.offline)
    preload_vehicle_data(db, cfg, resolved.profile, offline=args.offline, simulated=bool(getattr(args, "mock", None)))
    return resolved


def preload_vehicle_data(db: Database, cfg: AppConfig, profile: VehicleProfile | None, *, offline: bool,
                         simulated: bool) -> None:
    """Auto (o marca) nuevo: deja OBDex, recalls, quejas y TSBs en la base. Sólo trabaja la primera vez."""
    if not preload_enabled(simulated):
        return
    preloader = VehiclePreloader(db, cfg, offline=offline)
    if not preloader.pending(profile):
        return
    with console.status("Auto nuevo: precargando datos de referencia…") as status:
        report = preloader.preload(profile, progress=lambda msg: status.update(msg))
    if report.steps:
        console.print(f"[dim]{report.summary()} ({report.elapsed_s:.0f} s)[/dim]")


# ============================================================================ render
def render_protocol(ctx: ObdContext) -> Panel:
    p = ctx.protocol
    grid = Table.grid(padding=(0, 2))
    grid.add_row("Transporte", ctx.transport.name)
    grid.add_row("Intérprete", f"{p.elm_version}" + (f" — {p.adapter_description}" if p.adapter_description else ""))
    grid.add_row("Protocolo", f"{p.description} (#{p.protocol_number}{', auto' if p.auto_detected else ''})")
    if p.can_id_bits:
        grid.add_row("IDs CAN", f"{p.can_id_bits} bits")
    volts = f"{p.voltage:.1f} V" if p.voltage is not None else "—"
    color = "green" if p.voltage and p.voltage >= 13.2 else "yellow" if p.voltage and p.voltage >= 12.0 else "red"
    grid.add_row("Voltaje pin 16", Text(volts, style=color))
    return Panel(grid, title="Adaptador vLinker FS", border_style="cyan")


def render_vehicle(rv: ResolvedVehicle) -> Panel:
    grid = Table.grid(padding=(0, 2))
    if rv.vin is None:
        grid.add_row("VIN", Text("No disponible (0902 sin respuesta)", style="yellow"))
    else:
        check = "✓ dígito verificador" if vin_check_digit_ok(rv.vin) else "dígito verificador no-NA"
        grid.add_row("VIN", f"[bold]{rv.vin}[/bold]  [dim]({check})[/dim]")
    if rv.profile is not None:
        p = rv.profile
        grid.add_row("Vehículo", p.display_name() if p.decoded else Text("Sin decodificar (offline)", style="yellow"))
        grid.add_row("Motor", p.engine_summary())
        source = {"nhtsa": "NHTSA vPIC (en línea)", "cache": "caché SQLite (offline)",
                  "offline": "sin datos", "database": "base de datos"}[p.source]
        grid.add_row("Fuente", source)
    caps = rv.caps
    grid.add_row("ECUs", ", ".join(caps.ecu_ids) or "—")
    grid.add_row("Medición de aire", caps.air_metering)
    yes = "[green]sí[/green]"
    no = "[dim]no[/dim]"
    grid.add_row("Banco 2", yes if caps.has_bank2 else no)
    grid.add_row("Temp. aceite (015C)", yes if caps.has_oil_temp else no)
    grid.add_row("Odómetro (01A6)", yes if caps.has_odometer else no)
    grid.add_row("PIDs Mode 01", f"{len(caps.mode01)} soportados" + (" [dim](perfil en caché)[/dim]" if rv.caps_from_cache else ""))
    grid.add_row("PIDs Mode 09", " ".join(f"{p:02X}" for p in sorted(caps.mode09)) or "—")
    return Panel(grid, title="Vehículo", border_style="green")


def render_capabilities(caps: ECUCapabilities) -> Table:
    table = Table(title="PIDs Mode 01 soportados por esta ECU", show_lines=False)
    table.add_column("PID", style="bold cyan")
    table.add_column("Descripción")
    table.add_column("Unidad")
    table.add_column("Frecuencia")
    for pid in sorted(caps.mode01):
        d = PID_TABLE.get(pid)
        if pid == 0x01:
            table.add_row("0101", "Estado MIL y monitores de emisiones (ver `dtcs`)", "", "")
        elif d is None:
            table.add_row(f"01{pid:02X}", "[dim]sin decodificador en Fase 1[/dim]", "", "")
        else:
            table.add_row(f"01{pid:02X}", d.name, d.unit, "alta" if d.rate == "fast" else "baja")
    return table


def render_odometer(reading: OdometerReading) -> Panel:
    if reading.value_km is not None:
        miles = reading.value_miles or 0.0
        value = f"[bold]{reading.value_km:,.1f} km[/bold]  ({miles:,.0f} mi)"
    else:
        value = "[yellow]—[/yellow]"
    grid = Table.grid(padding=(0, 2))
    grid.add_row("Odómetro", value)
    grid.add_row("Fuente", {"ecu": "ECU (PID 01A6)", "estimated": "estimado (0131 + base)",
                            "unavailable": "no disponible"}[reading.source])
    if reading.distance_since_clear_km is not None:
        grid.add_row("Desde borrado (0131)", f"{reading.distance_since_clear_km:,.0f} km")
    if reading.base_km is not None:
        grid.add_row("Base calibrada", f"{reading.base_km:,.1f} km")
    if reading.note:
        grid.add_row("Nota", Text(reading.note, style="dim"))
    return Panel(grid, title="Odómetro", border_style="magenta")


def render_report(report: DiagnosticReport) -> Group:
    parts: list[Panel | Table] = []
    if report.readiness is not None:
        r = report.readiness
        mil = "[bold red]ENCENDIDA[/bold red]" if r.mil_on else "[green]apagada[/green]"
        table = Table(title=f"Monitores ({'encendido por chispa' if r.ignition == 'spark' else 'diésel'}) — "
                            f"MIL {mil}, {r.dtc_count} DTC(s)")
        table.add_column("Monitor")
        table.add_column("Estado")
        for m in r.monitors:
            style = "dim" if not m.available else "green" if m.complete else "yellow"
            table.add_row(m.name, Text(m.label, style=style))
        parts.append(table)

    dtc_table = Table(title="Códigos de falla (DTC)")
    dtc_table.add_column("Código", style="bold")
    dtc_table.add_column("Tipo")
    dtc_table.add_column("Sistema")
    dtc_table.add_column("ECU")
    dtc_table.add_column("Descripción")
    kinds = {"stored": "[red]almacenado (03)[/red]", "pending": "[yellow]pendiente (07)[/yellow]",
             "permanent": "[magenta]permanente (0A)[/magenta]"}
    for d in report.all_dtcs:
        dtc_table.add_row(d.code, kinds[d.kind], d.system, d.ecu or "—", d.description or "[dim]—[/dim]")
    if not report.all_dtcs:
        dtc_table.add_row("[green]Sin códigos[/green]", "", "", "", "")
    parts.append(dtc_table)

    if report.freeze_frame is not None:
        ff = report.freeze_frame
        table = Table(title=f"Freeze frame #{ff.frame} — disparado por {ff.trigger_dtc}")
        table.add_column("PID")
        table.add_column("Parámetro")
        table.add_column("Valor", justify="right")
        for r_ in ff.readings:
            table.add_row(r_.key, r_.name, f"{r_.value:g} {r_.unit}")
        parts.append(table)
    for e in report.errors:
        parts.append(Panel(e, border_style="yellow", title="Aviso"))
    return Group(*parts)


def _fmt(reading: PIDReading) -> str:
    v = reading.value
    if abs(v) >= 100:
        return f"{v:,.0f}"
    if abs(v) >= 10:
        return f"{v:.1f}"
    return f"{v:.2f}"


# ============================================================================ comandos
def cmd_scan(args: argparse.Namespace, cfg: AppConfig, db: Database) -> int:
    with obd_connection(args, cfg) as ctx:
        console.print(render_protocol(ctx))
        rv = resolve_vehicle(ctx, db, cfg, args, force_discovery=True)
        console.print(render_vehicle(rv))
        console.print(render_capabilities(rv.caps))
        if rv.vin:
            console.print(f"[green]✓ Perfil de PIDs guardado para {rv.vin} en {cfg.db_path}[/green]")
        else:
            console.print("[yellow]Sin VIN: el perfil no se guardó (se re-interrogará la ECU en cada sesión).[/yellow]")
    return 0


def cmd_info(args: argparse.Namespace, cfg: AppConfig, db: Database) -> int:
    with obd_connection(args, cfg) as ctx:
        console.print(render_protocol(ctx))
        rv = resolve_vehicle(ctx, db, cfg, args, force_discovery=args.rediscover)
        console.print(render_vehicle(rv))
        console.print(render_odometer(OdometerService(ctx.elm, db).read(rv.vin, rv.caps)))
    return 0


def cmd_pids(args: argparse.Namespace, cfg: AppConfig, db: Database) -> int:
    with obd_connection(args, cfg) as ctx:
        rv = resolve_vehicle(ctx, db, cfg, args, force_discovery=args.rediscover)
        table = Table(title=f"Lectura Mode 01 — {rv.profile.display_name() if rv.profile else 'vehículo sin VIN'}")
        table.add_column("PID", style="cyan")
        table.add_column("Parámetro")
        table.add_column("Valor", justify="right", style="bold")
        table.add_column("Unidad")
        table.add_column("Raw", style="dim")
        table.add_column("ECU", style="dim")
        skipped: list[str] = []
        with console.status("Leyendo PIDs soportados…"):
            for pid in sorted(rv.caps.mode01):
                if pid == 0x01:
                    continue
                if pid not in PID_TABLE:
                    skipped.append(f"01{pid:02X}")
                    continue
                try:
                    msg = ctx.elm.query(0x01, pid).primary(0x01, pid)
                    r = decode_mode01_payload(msg.payload, msg.ecu)
                    table.add_row(r.key, r.name, _fmt(r), r.unit, r.raw, r.ecu or "")
                except (NoDataError, DecodeError, AdapterError) as exc:
                    table.add_row(f"01{pid:02X}", PID_TABLE[pid].name, "[yellow]NO DATA[/yellow]", "", str(exc)[:30], "")
            voltage = ctx.elm.read_voltage()
        if voltage is not None:
            table.add_row("ATRV", "Voltaje batería (pin 16)", f"{voltage:.1f}", "V", "", "")
        console.print(table)
        if skipped:
            console.print(f"[dim]Soportados sin decodificador en Fase 1: {', '.join(skipped)}[/dim]")
    return 0


def _confirm_clear(report: DiagnosticReport) -> bool:
    codes = ", ".join(d.code for d in report.stored + report.pending) or "ninguno (no hay almacenados ni pendientes)"
    console.print(Panel(
        f"Se borrarán: [bold]{codes}[/bold]\n\n"
        "También se apaga la MIL, se borra el freeze frame y los monitores de emisiones quedan «Incomplete» "
        "(no pasará una verificación hasta completar ciclos de manejo). Los códigos permanentes no se borran.\n"
        "Si la falla sigue presente, el código volverá. Hazlo con el motor APAGADO y el contacto en ON.\n"
        "[bold]No se puede deshacer.[/bold]",
        title="Borrar códigos de falla (Mode 04)", border_style="yellow"))
    if not sys.stdin.isatty():
        err_console.print("[red]Sin terminal interactiva: usa --yes para confirmar el borrado.[/red]")
        return False
    return input("Escribe BORRAR para confirmar: ").strip().upper() == "BORRAR"


def cmd_dtcs(args: argparse.Namespace, cfg: AppConfig, db: Database) -> int:
    with obd_connection(args, cfg) as ctx:
        rv = resolve_vehicle(ctx, db, cfg, args, force_discovery=False)
        if args.clear:
            service = DiagnosticsService(ctx.elm)
            with console.status("Leyendo códigos actuales…"):
                current = service.full_report(rv.caps, include_freeze_frame=False)
            console.print(render_report(current))
            if current.all_dtcs:
                console.print(render_obdex_scan(OBDexLookup(db).analyze_dtc_set(current.all_dtcs)))
            if not args.yes and not _confirm_clear(current):
                console.print("[dim]Borrado cancelado. No se envió nada a la ECU.[/dim]")
                return 1
            with console.status("Borrando (Mode 04) y releyendo…"):
                result = service.clear_dtcs(rv.caps)
            console.print(render_report(result.after))
            console.print(Panel(result.summary(), title="Resultado del borrado",
                                border_style="yellow" if result.remaining else "green"))
            record_check(db, rv.vin, "clear", [], result.after, cli_ownership.last_known_km(rv.profile))
            if rv.vin:
                key = VehicleKey.from_vehicle(rv.profile) if rv.profile else VehicleKey(rv.vin, None, None, None)
                title = "Códigos borrados (Mode 04)" + (f": {', '.join(result.cleared)}" if result.cleared else "")
                KnowledgeBase(db, cfg.nhtsa_recalls_url, cfg.http_timeout_s).add(
                    key, title[:200], result.summary(), category="note", tags=["borrado-dtc", *result.cleared])
                console.print("[dim]Registrado como nota del vehículo (vektor notes --list).[/dim]")
            return 0
        with console.status("Leyendo diagnóstico…"):
            report = DiagnosticsService(ctx.elm).full_report(rv.caps, include_freeze_frame=not args.no_freeze_frame)
        console.print(render_report(report))
        if report.all_dtcs:
            console.print(render_obdex_scan(OBDexLookup(db).analyze_dtc_set(report.all_dtcs)))
        mil = report.readiness.mil_on if report.readiness else None
        record_check(db, rv.vin, "connect", report_dtcs(report), report, cli_ownership.last_known_km(rv.profile))
        for alert in history_alerts(db, rv.vin):
            console.print(f"[{cli_ownership.LEVEL_STYLE[alert.level]}]• {alert.text}[/]")
        saved = db.insert_dtc_events(rv.vin, None, report.all_dtcs, mil)
        if saved:
            console.print(f"[dim]{saved} evento(s) DTC registrados en dtc_events.[/dim]")
        if args.modules or args.full or args.ms_can or args.clear_module:
            make = rv.profile.make if rv.profile else None
            scan = _print_module_scan(ctx.elm, db, make, full=args.full, vin=rv.vin, ms_can=args.ms_can or None)
            if args.clear_module:
                return _clear_module(ctx.elm, db, cfg, rv, scan, args.clear_module, args.yes)
        else:
            console.print("[dim]Sólo motor/emisiones. Airbag, ABS, presión de llantas…: "
                          "vektor dtcs --modules[/dim]")
    return 0


def _module_describer(db: Database, make: str | None) -> Callable[[str], str | None]:
    lookup = OBDexLookup(db, seed=False)

    def describe(code: str) -> str | None:
        brand = lookup_brand_dtc(make, code)
        if brand is not None:
            return brand.text
        info = lookup.lookup_dtc(code)
        return info.title if info else (None if code[1] in "02" else "Código del fabricante: consulta el manual")

    return describe


def _print_module_scan(elm: ELM327, db: Database, make: str | None, full: bool, vin: str | None = None,
                       ms_can: bool | None = None) -> ModuleScanResult:
    describe = _module_describer(db, make)
    with console.status("Preguntando a los módulos…") as status:
        result = ModuleDTCScanner(elm, describe).scan(
            full=full, make=make, buses=default_buses(make, ms_can),
            progress=lambda i, n, tx: status.update(f"Módulo {tx} · {i + 1}/{n}") if tx else None)
    try:
        saved = None if str(db.path) == ":memory:" else save_technical_detail(result, db.path.parent / "module-scans")
    except OSError:
        saved = None
    table = Table(title=f"Códigos de todos los módulos ({'completo' if full else 'rápido'}: {result.probed} "
                        f"direcciones, {len(result.modules)} respondieron, {result.seconds:.0f} s)")
    for col in ("Módulo", "Dir.", "Código", "Estado", "Testigo", "Descripción"):
        table.add_column(col, overflow="fold")
    for m in result.modules:
        address = m.tx if m.bus == "HS-CAN" else f"{m.tx} {m.bus}"
        if not m.dtcs:
            table.add_row(m.label, address, "—", "—", "—", f"[dim]{m.note or 'sin códigos'}[/dim]")
        for d in m.dtcs:
            style = "red" if d.state == "active" or d.lamp else "yellow" if d.state != "history" else "dim"
            table.add_row(m.label, address, f"[{style}]{d.label}[/{style}]", STATE_LABELS[d.state],
                          "[red]sí[/red]" if d.lamp else "—", d.description or f"Sistema: {d.system}")
    console.print(table)
    if not result.modules:
        console.print("[yellow]Ningún módulo respondió. Contacto en ON y prueba --full.[/yellow]")
    for note in result.notes:
        console.print(f"[yellow]{note}[/yellow]")
    if saved is not None:
        console.print(f"[dim]Detalle técnico guardado en {saved}[/dim]")
    record_check(db, vin, "module_scan", scan_dtcs(result), unread_modules=[f"{m.name} ({m.tx})" for m in result.unread])
    for alert in history_alerts(db, vin):
        if alert.kind == "returned":
            console.print(f"[{cli_ownership.LEVEL_STYLE[alert.level]}]• {alert.text}[/]")
    return result


def _clear_module(elm: ELM327, db: Database, cfg: AppConfig, rv: ResolvedVehicle, scan: ModuleScanResult, address: str,
                  yes: bool) -> int:
    """Borra los códigos de UN módulo del escaneo (0x14), con confirmación, y los vuelve a leer."""
    wanted = address.upper().replace(" ", "")
    matches = [m for m in scan.modules if m.tx == wanted or f"{m.tx}@{m.bus}" == wanted]
    if len(matches) != 1:
        found = ", ".join(f"{m.tx}@{m.bus}" if m.bus != "HS-CAN" else m.tx for m in scan.modules) or "ninguno"
        console.print(f"[yellow]{'Hay más de un módulo' if matches else 'No hay un módulo'} con la dirección {address} "
                      f"en este escaneo (contestaron: {found}). Usa DIRECCIÓN@BUS, p. ej. 740@MS-CAN.[/yellow]")
        return 2
    entry = matches[0]
    if not entry.read_ok:
        console.print(f"[yellow]{entry.name}: sus códigos no se pudieron leer, así que no se borra a ciegas.[/yellow]")
        return 1
    codes = ", ".join(d.label for d in entry.dtcs) or "ninguno"
    console.print(Panel("\n".join(f"• {w}" for w in clear_warnings(entry)),
                        title=f"Borrar los códigos de {entry.name} ({entry.bus} {entry.tx}) · códigos: {codes}",
                        border_style="yellow"))
    if not yes and input("Escribe BORRAR para confirmar: ").strip().upper() != "BORRAR":
        console.print("[dim]Borrado cancelado. No se envió nada al módulo.[/dim]")
        return 1
    make = rv.profile.make if rv.profile else None
    with console.status(f"Borrando los códigos de {entry.name} y releyendo…"):
        result = ModuleDTCClearer(elm, _module_describer(db, make)).clear(entry, make)
    console.print(Panel(result.message + "\n\n[dim]" + "\n".join(result.trace) + "[/dim]",
                        title="Resultado del borrado",
                        border_style="green" if result.accepted and not result.returned else "yellow"))
    if result.accepted:
        record_check(db, rv.vin, "module_clear", clear_dtcs(entry.name, entry.tx, [d.label for d in result.before]))
        if rv.vin:
            key = VehicleKey.from_vehicle(rv.profile) if rv.profile else VehicleKey(rv.vin, None, None, None)
            labels = [d.label for d in result.before]
            title = f"Códigos borrados en {entry.name} ({entry.tx})" + (f": {', '.join(labels)}" if labels else "")
            KnowledgeBase(db, cfg.nhtsa_recalls_url, cfg.http_timeout_s).add(
                key, title[:200], result.message + "\n\n" + "\n".join(result.trace), category="note",
                tags=["borrado-dtc", "modulo", *labels])
    return 0 if result.accepted else 1


_OBDEX_SEVERITY = {"high": ("alta", "bold red"), "medium": ("media", "yellow"), "low": ("baja", "green")}
_DIFFICULTY = {"easy": "fácil", "medium": "media", "hard": "difícil", "shop_only": "sólo en taller"}
_LIKELIHOOD = {"high": "[red]alta[/red]", "medium": "[yellow]media[/yellow]", "low": "[dim]baja[/dim]"}


def _severity(info: OBDexDTCInfo) -> Text:
    label, style = _OBDEX_SEVERITY[info.severity]
    return Text(label, style=style)


def render_obdex_scan(reports: list[EnrichedDTCReport]) -> Group:
    """DTCs del escaneo con su ficha OBDex local y los grupos de códigos vinculados (sin IA)."""
    table = Table(title="Contexto OBDex (base local, sin IA)", expand=True)
    table.add_column("Código", style="bold", no_wrap=True)
    table.add_column("Descripción (OBDex)")
    table.add_column("Sev.", no_wrap=True)
    table.add_column("Causas más probables")
    table.add_column("Vinculado en este escaneo")
    for r in reports:
        code = f"{r.code} [yellow]⚠ OEM[/yellow]" if r.manufacturer_specific else r.code
        if r.info is None:
            why = ("código del fabricante sin ficha: OBDex sólo cubre códigos genéricos" if r.manufacturer_specific
                   else "no está en la base local (vektor obdex import)")
            table.add_row(code, f"[dim]{why}[/dim]", "—", "—", "—")
            continue
        causes = "\n".join(f"• {c}" for c in r.info.top_causes(3)) or "—"
        links = "\n".join(f"{code} ({RELATION_LABELS.get(r.relation_types.get(code, 'related'), 'relacionado')})"
                          for code in r.related_active) or "[dim]—[/dim]"
        table.add_row(code, r.info.title, _severity(r.info), causes, links)
    parts: list[Table | Text] = [table]
    if any(r.manufacturer_specific for r in reports):
        parts.append(Text(f"⚠ OEM: {OEM_WARNING}", style="yellow"))
    parts += [Text(line, style="cyan") for line in cluster_summaries(reports)]
    parts.append(Text(ATTRIBUTION, style="dim"))
    return Group(*parts)


def render_obdex_card(info: OBDexDTCInfo) -> Panel:
    body = Table.grid(padding=(0, 1))
    body.add_column(style="bold cyan", no_wrap=True)
    body.add_column()
    local = DTC_DESCRIPTIONS.get(info.code)
    if local:
        body.add_row("En español", local)
    body.add_row("Sistema", f"{info.category} · {'genérico SAE J2012' if info.is_generic else 'específico del fabricante'}")
    if info.manufacturer_specific:
        body.add_row("[yellow]⚠ Fabricante[/yellow]", Text(OEM_WARNING, style="yellow"))
    severity = _severity(info)
    flags = [label for flag, label in ((info.mil, "enciende MIL"), (info.emissions_relevant, "emisiones"),
                                       (info.limp_mode_possible, "posible modo de emergencia")) if flag]
    if flags:
        severity.append(f"  ({', '.join(flags)})", style="dim")
    body.add_row("Severidad", severity)
    if info.description:
        body.add_row("Descripción", info.description)
    if info.symptoms:
        body.add_row("Síntomas", "\n".join(f"• {s}" for s in info.symptoms))
    if info.causes:
        body.add_row("Causas", "\n".join(f"• {c.label}  {_LIKELIHOOD[c.likelihood]}" for c in info.causes))
    if info.repair_difficulty:
        body.add_row("Reparación", _DIFFICULTY.get(info.repair_difficulty, info.repair_difficulty))
    if info.related_codes:
        body.add_row("Relacionados", ", ".join(info.related_codes))
    origin = {"seed": "semilla incluida", "obdex": "dataset OBDex", "csv": "CSV importado"}[info.source]
    return Panel(body, title=f"[bold]{info.code}[/bold] — {info.title}", subtitle=f"{origin} · OBDex CC0",
                 border_style="cyan")


def cmd_obdex(args: argparse.Namespace, cfg: AppConfig, db: Database) -> int:
    """Base local OBDex: importar, consultar DTCs/PIDs y buscar. Todo offline una vez importado."""
    action = args.obdex_action
    if action == "import":
        if args.seed_minimal:
            with console.status("Cargando la semilla incluida…"):
                result = import_seed(db)
        elif args.path:
            with console.status(f"Importando OBDex desde {args.path}…"):
                result = import_path(db, args.path, args.lang)
        else:
            local = static_data_dir() / "obdex" / "all.min.json"
            if local.is_file() and not args.url and not args.download:
                with console.status(f"Importando OBDex desde {local}…"):
                    result = import_path(db, local, args.lang)
            else:
                url = args.url or DEFAULT_URL
                with console.status(f"Descargando {url} a {local.parent}…"):
                    result = import_url(db, url, local.parent, args.lang)
        console.print(Panel(f"{result.summary()}\nOrigen: {result.source}", title="OBDex importado",
                            border_style="green"))
        for warning in result.warnings[:10]:
            console.print(f"[yellow]Aviso:[/yellow] {warning}")
        if len(result.warnings) > 10:
            console.print(f"[dim]… y {len(result.warnings) - 10} aviso(s) más.[/dim]")
        console.print(f"[dim]{ATTRIBUTION}[/dim]")
        return 0

    lookup = OBDexLookup(db)
    if action == "stats":
        stats = db.obdex_stats()
        table = Table(title="Base local OBDex", show_header=False)
        for key, value in stats.items():
            table.add_row(key, value)
        console.print(table)
        return 0
    if action == "search":
        found = lookup.search(" ".join(args.text), args.limit)
        table = Table(title=f"Búsqueda OBDex: {' '.join(args.text)!r} ({len(found)})")
        table.add_column("Código", style="bold")
        table.add_column("Título")
        table.add_column("Sev.")
        for info in found:
            table.add_row(info.code, info.title, _severity(info))
        console.print(table)
        return 0 if found else 1
    if action == "dtc":
        started = time.perf_counter()
        infos = lookup.lookup_many_dtcs(args.codes)
        elapsed_ms = (time.perf_counter() - started) * 1000
        missing = [c.upper() for c in args.codes if c.upper() not in infos]
        for code in dict.fromkeys(c.upper() for c in args.codes):
            if code in infos:
                console.print(render_obdex_card(infos[code]))
        if len(args.codes) > 1:
            console.print(render_obdex_scan(lookup.analyze_dtc_set(args.codes)))
        full = db.obdex_stats().get("obdex_origin") is not None
        for code in missing:
            if not is_generic_code(code):
                hint = (f"código del fabricante sin ficha local (OBDex sólo cubre códigos genéricos SAE). "
                        f"{OEM_WARNING}")
            elif full:
                hint = "no figura en el dataset OBDex importado"
            else:
                hint = ("no está en la semilla (~60 códigos frecuentes); importa el dataset completo con "
                        "[bold]vektor obdex import[/bold]")
            console.print(f"[yellow]{code}[/yellow]: {hint}.")
        console.print(f"[dim]Consulta local en {elapsed_ms:.2f} ms · {ATTRIBUTION}[/dim]")
        return 0 if not missing else 1
    # pid
    spec = lookup.get_pid_spec(args.pid)
    if spec is None:
        console.print(f"[yellow]PID {args.pid}[/yellow] no está en la base local.")
        return 1
    body = Table.grid(padding=(0, 1))
    body.add_column(style="bold cyan", no_wrap=True)
    body.add_column()
    if spec.short_name or spec.description:
        body.add_row("Nombre", " · ".join(x for x in (spec.short_name, spec.description) if x))
    body.add_row("Unidad", spec.unit or "—")
    body.add_row("Bytes", str(spec.bytes_expected or "—"))
    body.add_row("Fórmula", spec.formula or "[dim]sin fórmula (bitmap/codificado)[/dim]")
    if spec.min_value is not None or spec.max_value is not None:
        body.add_row("Rango", f"{fmt(spec.min_value or 0)} … {fmt(spec.max_value or 0)}")
    if spec.normal_min is not None or spec.normal_max is not None:
        low = "—" if spec.normal_min is None else fmt(spec.normal_min)
        high = "—" if spec.normal_max is None else fmt(spec.normal_max)
        body.add_row("Normal", f"{low} … {high} (referencia de Vektor OBD, motor caliente)")
    if args.raw:
        try:
            values = lookup.decode_pid(spec.pid_hex, parse_hex_bytes(args.raw))
        except FormulaError as exc:
            body.add_row("Valor", f"[red]{exc}[/red]")
        else:
            units = [u.strip() for u in (spec.unit or "").split(";")]
            health_label = {"normal": "normal", "low": "bajo lo normal", "high": "sobre lo normal",
                            "unknown": "sin rango normal de referencia"}
            for i, (label, number) in enumerate(values):
                unit = units[i] if len(units) == len(values) else spec.unit or ""
                health = lookup.evaluate_pid_health(spec.pid_hex, number, spec) if len(values) == 1 else "unknown"
                style = {"normal": "green", "low": "yellow", "high": "yellow"}.get(health, "white")
                body.add_row(f"Valor{f' ({label})' if label else ''}",
                             f"[{style}]{fmt(number)} {unit}[/{style}]  [dim]{health_label[health]}[/dim]")
    console.print(Panel(body, title=f"[bold]{spec.pid_hex}[/bold] — {spec.name}", border_style="cyan"))
    return 0


def _safety_table(title: str, items: list[SafetyItem]) -> Table | Group:
    if console.width < 110:
        # Terminal angosta: una tabla de 5 columnas deja una palabra por renglón; mejor una lista.
        lines: list[Text] = [Text(title, style="bold italic")]
        for item in items:
            head = Text("• ")
            head.append(item.ref, style="bold")
            head.append(f" · {item.date or '—'}" + (f" · {item.component}" if item.component else ""), style="dim")
            if item.why:
                head.append(f" — {item.why}", style="cyan")
            lines.append(head)
            lines.append(Text(f"  {item.summary}"))
        if not items:
            lines.append(Text("  —", style="dim"))
        lines.append(Text(""))
        return Group(*lines)
    table = Table(title=title, expand=True, title_justify="left")
    table.add_column("Referencia", style="bold", no_wrap=True)
    table.add_column("Fecha", no_wrap=True)
    table.add_column("Componente")
    table.add_column("Resumen")
    table.add_column("Por qué", style="cyan")
    for item in items:
        table.add_row(item.ref, item.date or "—", item.component or "—", item.summary, item.why or "—")
    return table


def render_safety(ctx: VehicleSafetyContext) -> Group:
    parts: list[Table | Text | Panel | Group] = [Panel(ctx.note, title=f"NHTSA — {ctx.vehicle}", border_style="yellow")]
    parts.append(_safety_table(f"Recalls ({len(ctx.recalls)} de {ctx.recalls_total})", ctx.recalls))
    top = ", ".join(f"{c.component} ({c.count})" for c in ctx.complaints_top_components) or "—"
    parts.append(_safety_table(f"Quejas relevantes ({len(ctx.complaints_relevant)} de {ctx.complaints_total}) · "
                               f"componentes más citados: {top}", ctx.complaints_relevant))
    parts.append(_safety_table(f"Comunicaciones del fabricante / TSBs ({len(ctx.tsbs_relevant)} de "
                               f"{ctx.tsbs_total})", ctx.tsbs_relevant))
    if ctx.data_age:
        parts.append(Text("Caché: " + " · ".join(f"{k} {v}" for k, v in ctx.data_age.items()), style="dim"))
    for missing in ctx.unavailable:
        parts.append(Text(f"Sin datos — {missing}", style="yellow"))
    return Group(*parts)


def cmd_nhtsa(args: argparse.Namespace, cfg: AppConfig, db: Database) -> int:
    """Recalls, quejas y TSBs públicos de NHTSA, cacheados en SQLite y resumidos como pistas."""
    service = NHTSAService(db, recalls_url=cfg.nhtsa_recalls_url, timeout_s=cfg.http_timeout_s, offline=args.offline)
    if args.nhtsa_action == "stats":
        stats = db.nhtsa_stats()
        console.print(f"TSBs importados: [bold]{stats['tsb_rows']:,}[/bold] filas (boletín × vehículo)")
        for f in stats["tsb_files"]:
            console.print(f"  • {f['name']}: {f['rows']:,} filas, marcas {f['makes']}, {f['imported_at'][:19]}")
        table = Table(title="Caché de consultas")
        for column in ("Tipo", "Vehículo", "Ítems", "Consultado"):
            table.add_column(column)
        for c in stats["cache"]:
            table.add_row(c["kind"], f"{c['year']} {c['make']} {c['model']}", str(c["item_count"]), c["fetched_at"][:19])
        console.print(table)
        return 0
    if args.nhtsa_action == "import-tsbs":
        if not args.make and not args.all_makes:
            console.print("[yellow]Indica --make (p. ej. --make HYUNDAI) o --all-makes: el archivo completo tiene "
                          "millones de filas.[/yellow]")
            return 2
        tsb_dir = static_data_dir() / "nhtsa"
        if args.path:
            files = [Path(args.path).expanduser()]
        else:
            # Por defecto, los archivos ya descargados en data/nhtsa; sólo se descarga lo que falta.
            periods = args.period or (NHTSAService.periods_for(args.year) if args.year
                                      else NHTSAService.all_periods() if args.all_makes else [])
            if not periods:
                files = sorted(tsb_dir.glob("TSBS_RECEIVED_*.zip"))
                if not files:
                    console.print("[yellow]No hay archivos en data/nhtsa: indica --path, --period 2015-2019 o "
                                  "--year del vehículo para descargarlos.[/yellow]")
                    return 2
            else:
                files = []
                for period in periods:
                    local = tsb_dir / f"TSBS_RECEIVED_{period}.zip"
                    if local.is_file() and not args.download:
                        files.append(local)
                        continue
                    with console.status(f"Descargando TSBs {period} de NHTSA a {tsb_dir}…"):
                        try:
                            files.append(service.download_tsbs(period, tsb_dir))
                        except NHTSAError as exc:
                            console.print(f"[dim]{exc}[/dim]")
        total = 0
        for file in files:
            with console.status(f"Importando {file.name}…") as status:
                rows = service.import_tsbs(file, makes=None if args.all_makes else args.make, models=args.model,
                                           progress=lambda n, name=file.name: status.update(f"Importando {name}… {n:,} líneas"))
            console.print(f"{file.name}: [bold]{rows:,}[/bold] boletines × vehículo guardados")
            total += rows
        if args.make and not args.model and not args.all_makes and not args.path and not args.period \
                and not args.year:
            for make in args.make:       # todos los archivos locales de la marca: la precarga ya no la repite
                db.nhtsa_tsb_make_done(make.strip().upper(), total, ", ".join(f.name for f in files))
        elif args.all_makes and not args.model and not args.path and not args.period and not args.year and total:
            db.nhtsa_tsb_make_done(ALL_MAKES, total, ", ".join(f.name for f in files))
        return 0 if total else 1
    # lookup
    year, make, model = args.year, args.make_name, args.model_name
    if args.vin:
        profile = db.get_vehicle(args.vin.upper())
        if profile is None or not profile.make:
            profile = VinDecoderService(db, cfg.nhtsa_url, cfg.http_timeout_s).decode(args.vin.upper(),
                                                                                       allow_network=not args.offline)
        year, make, model = year or profile.year, make or profile.make, model or profile.model
    if not (year and make and model):
        console.print("[yellow]Hace falta --year, --make y --model (o un --vin decodificable).[/yellow]")
        return 2
    if args.refresh and not args.offline:
        for kind in ("recalls", "complaints"):
            service.fetch(kind, make, model, year, force=True)
    titles = {code: info.title for code, info in OBDexLookup(db).lookup_many_dtcs(args.dtc or []).items()}
    with console.status("Consultando NHTSA (o la caché)…"):
        context = service.summarize(make, model, year, [c.upper() for c in args.dtc or []], titles, limit=args.limit)
    console.print(render_safety(context))
    return 0


_MONITOR_STYLE = {"fail": ("✗ Falla", "bold red"), "near": ("▲ Cerca", "yellow"), "pass": ("✓ Pasa", "green"),
                  "incomplete": ("… Sin completar", "dim")}


def cmd_monitors(args: argparse.Namespace, cfg: AppConfig, db: Database) -> int:
    """Mode 06: pruebas de automonitoreo con margen al límite y comparación con la lectura anterior."""
    with obd_connection(args, cfg) as ctx:
        rv = resolve_vehicle(ctx, db, cfg, args, force_discovery=False)
        with console.status("Leyendo pruebas de automonitoreo (Mode 06)…"):
            report = MonitorTestService(ctx.elm, db).read(rv.vin, rv.caps, save=not args.no_save)
    if report.unsupported_reason:
        console.print(Panel(report.unsupported_reason, title="Mode 06 no disponible", border_style="yellow"))
        return 1
    tests = report.alerts if args.alerts else report.tests
    table = Table(title=f"Automonitoreo (Mode 06) — {rv.profile.display_name() if rv.profile else rv.vin or 'vehículo'}",
                  expand=True)
    for column, justify in (("Estado", "left"), ("Monitor", "left"), ("Prueba", "left"), ("Valor", "right"),
                            ("Límites", "right"), ("Unidad", "left"), ("Margen", "right"), ("Anterior", "right")):
        table.add_column(column, justify=justify)  # type: ignore[arg-type]
    for t in tests:
        text, style = _MONITOR_STYLE[t.status]
        previous = "—" if t.previous_value is None else fmt(t.previous_value)
        table.add_row(Text(text, style=style), t.mid_name, t.tid_name, Text(fmt(t.value), style=style),
                      f"{fmt(t.min_limit)} … {fmt(t.max_limit)}", t.unit,
                      "—" if t.margin_pct is None else f"{t.margin_pct:.1f} %", previous)
    console.print(table)
    console.print(f"[bold red]{report.count('fail')} falla(s)[/bold red] · [yellow]{report.count('near')} cerca del "
                  f"límite[/yellow] · [green]{report.count('pass')} pasan[/green] · [dim]{report.count('incomplete')} "
                  f"sin completar[/dim] · {len(report.supported_mids)} monitores")
    for error in report.errors:
        console.print(f"[dim]Aviso: {error}[/dim]")
    if not args.no_save and rv.vin:
        console.print("[dim]Lectura guardada: la próxima vez verás la columna «Anterior».[/dim]")
    return 0


def cmd_monitor(args: argparse.Namespace, cfg: AppConfig, db: Database) -> int:
    with obd_connection(args, cfg) as ctx:
        rv = resolve_vehicle(ctx, db, cfg, args, force_discovery=False)
        with console.status("Leyendo DTCs iniciales…"):
            report = DiagnosticsService(ctx.elm).full_report(rv.caps, include_freeze_frame=True)
        mil = report.readiness.mil_on if report.readiness else None

        poller = make_poller(args, cfg, ctx, rv) if args.profile else None
        logger = SessionLogger(ctx.elm, db, rv.caps, rv.vin, args.mode, cfg.logger, extended=poller)
        session_id = logger.start(report.all_dtcs, mil, report.to_json())
        started = time.monotonic()
        title = rv.profile.display_name() if rv.profile else "vehículo sin VIN"

        def render() -> Panel:
            snap = logger.snapshot()
            table = Table(expand=True)
            table.add_column("Clave", style="cyan", width=6)
            table.add_column("Parámetro")
            table.add_column("Valor", justify="right", style="bold")
            table.add_column("Unidad", width=6)
            table.add_column("Frec.", width=5, style="dim")
            for key in sorted(snap):
                r = snap[key]
                rate = ("DID" if key.startswith("X:") else
                        "alta" if r.pid is not None and r.pid in logger.fast_pids else "baja")
                table.add_row(key, r.name, _fmt(r), r.unit, rate)
            elapsed = time.monotonic() - started
            footer = (f"Sesión #{session_id} · modo [bold]{args.mode}[/bold] · {elapsed:,.0f}s · "
                      f"ciclos {logger.cycles} · muestras guardadas {logger.samples_written} · "
                      f"alta cada {logger.fast_interval}s / baja cada {logger.slow_interval}s")
            if poller is not None:
                unavailable = [r.key for r in poller.last.values() if r.status != "ok"]
                footer += f" · perfil {poller.profile.name}"
                if unavailable:
                    footer += f" · [yellow]DIDs sin respuesta: {', '.join(unavailable)}[/yellow]"
            if logger.disabled_pids:
                footer += f" · excluidos: {', '.join(f'01{p:02X}' for p in sorted(logger.disabled_pids))}"
            if report.all_dtcs:
                footer += f" · [red]DTCs: {', '.join(sorted({d.code for d in report.all_dtcs}))}[/red]"
            return Panel(Group(table, Text.from_markup(footer)), title=f"Vektor OBD — {title}  (Ctrl+C para detener)",
                         border_style="blue")

        try:
            with Live(render(), console=console, refresh_per_second=4) as live:
                while logger.running:
                    if args.duration and time.monotonic() - started >= args.duration:
                        logger.stop("duration")
                        break
                    live.update(render())
                    logger.wait(0.25)
                live.update(render())
        except KeyboardInterrupt:
            logger.stop("user")
        record = logger.stop("user")
        console.print()

        if record is not None:
            reason = {"user": "detenida por el usuario", "duration": "duración alcanzada",
                      "engine_off": "motor apagado / ECU sin respuesta (NO DATA)",
                      "ecu_unreachable": "ECU inalcanzable (UNABLE TO CONNECT)",
                      "usb_disconnected": "adaptador USB desconectado"}.get(record.end_reason or "", record.end_reason)
            style = "green" if record.end_reason in {"user", "duration"} else "yellow"
            console.print(Panel(f"Sesión #{record.id} cerrada limpiamente: {reason}\n"
                                f"Muestras guardadas: {record.sample_count}", border_style=style))
            stats = db.session_stats(record.id)
            if stats:
                t = Table(title="Resumen de la sesión")
                for col in ("Clave", "Parámetro", "n", "mín", "prom", "máx", "Unidad"):
                    t.add_column(col, justify="right" if col in {"n", "mín", "prom", "máx"} else "left")
                for s in stats:
                    t.add_row(s["key"], s["name"], str(s["n"]), f"{s['vmin']:.2f}", f"{s['vavg']:.2f}",
                              f"{s['vmax']:.2f}", s["unit"])
                console.print(t)
    return 0


def cmd_odometer(args: argparse.Namespace, cfg: AppConfig, db: Database) -> int:
    with obd_connection(args, cfg) as ctx:
        rv = resolve_vehicle(ctx, db, cfg, args, force_discovery=False)
        service = OdometerService(ctx.elm, db)
        if args.calibrate is not None:
            if rv.vin is None:
                err_console.print("[red]No se puede calibrar sin VIN (la base se guarda por vehículo).[/red]")
                return 2
            reading = service.calibrate(rv.vin, args.calibrate, rv.caps)
        else:
            reading = service.read(rv.vin, rv.caps)
        console.print(render_odometer(reading))
    return 0


def _key_args(args: argparse.Namespace) -> tuple[str, AIProviderName, str | None] | None:
    """('set'|'clear', proveedor, valor) a partir de --set-<p>-key / --clear-<p>-key."""
    for name in AI_PROVIDERS:
        value = getattr(args, f"set_{name}_key", None)
        if value is not None:
            return "set", name, value
        if getattr(args, f"clear_{name}_key", False):
            return "clear", name, None
    return None


def cmd_config(args: argparse.Namespace, cfg: AppConfig, db: Database) -> int:
    settings = SettingsService(db, cfg.keyring_service)
    if args.set_provider:
        name = settings.set_provider(args.set_provider)
        status = settings.ai_status(name)
        if status.enabled:
            console.print(f"[green]✓ Proveedor activo: {status.label} ({status.model}). Copiloto habilitado.[/green]")
        else:
            console.print(f"[yellow]Proveedor activo: {status.label}. El copiloto queda DESACTIVADO hasta "
                          f"configurar su key:[/yellow]  vektor config --set-{name}-key")
        return 0

    key_action = _key_args(args)
    if key_action is not None:
        action, name, value = key_action
        label = provider_label(name)
        if action == "clear":
            removed = settings.clear_api_key(name)
            if removed:
                was_active = settings.get_provider() == name
                console.print(f"[green]✓ API key de {label} eliminada de: {', '.join(removed)}.[/green]"
                              + (" [yellow]Es el proveedor activo: el copiloto queda desactivado.[/yellow]"
                                 if was_active else ""))
            else:
                console.print(f"[dim]No había API key de {label} configurada.[/dim]")
            return 0
        key = value or ""
        if not key:
            key = getpass.getpass(f"API key de {label} (no se mostrará): ")
        else:
            err_console.print(f"[yellow]Aviso: pasar la key como argumento la deja en el historial del shell; "
                              f"prefiere `config --set-{name}-key` sin valor.[/yellow]")
        warning = key_warning(name, key)
        if warning:
            err_console.print(f"[yellow]Aviso: {warning}[/yellow]")
        try:
            backend = settings.set_api_key(name, key)
        except ValueError as exc:
            err_console.print(f"[red]{exc}[/red]")
            return 2
        where = "keyring del sistema" if backend == "keyring" else f"SQLite ({cfg.db_path}, permisos 0600)"
        current = settings.get_provider()
        tail = ("Copiloto habilitado." if current == name else
                f"El proveedor activo es {provider_label(current)}; usa `vektor config --set-provider {name}` "
                f"o `--provider {name}` para usar {label}.")
        console.print(f"[green]✓ API key de {label} guardada en {where}.[/green] {tail}")
        return 0

    if args.set_model is not None or args.set_base_url is not None or args.reset_endpoint:
        name = settings.resolve_provider(args.provider)
        try:
            if args.reset_endpoint:
                settings.set_model(name, None)
                settings.set_base_url(name, None)
            if args.set_model is not None:
                settings.set_model(name, args.set_model)
            if args.set_base_url is not None:
                settings.set_base_url(name, args.set_base_url)
        except ValueError as exc:
            err_console.print(f"[red]{exc}[/red]")
            return 2
        console.print(f"[green]✓ {provider_label(name)}: modelo {settings.get_model(name)} · "
                      f"{settings.get_base_url(name)}[/green]")
        return 0

    table = Table(title="Proveedores del copiloto IA", expand=True)
    for col in ("", "Proveedor", "Estado", "API key", "Guardada en", "Modelo", "Endpoint"):
        table.add_column(col)
    for st in settings.all_statuses():
        state = "[green]habilitado[/green]" if st.enabled else "[yellow]sin key[/yellow]"
        table.add_row("[bold cyan]●[/bold cyan]" if st.active else "", f"[bold]{st.label}[/bold]" if st.active else st.label,
                      state, st.masked_key or "—", st.backend or "—", st.model, st.base_url)
    console.print(table)
    active_status = settings.ai_status()
    if not active_status.enabled:
        console.print(Panel(active_status.reason, title=f"Copiloto desactivado ({active_status.label} sin key)",
                            border_style="yellow"))
    grid = Table.grid(padding=(0, 2))
    grid.add_row("Proveedor activo",
                 f"{active_status.label}  (cambiar: vektor config --set-provider claude|deepseek|kimi)")
    grid.add_row("Backend keyring", active_status.keyring_backend
                 + ("" if active_status.keyring_usable else " [yellow](no usable → fallback SQLite)[/yellow]"))
    grid.add_row("Base de datos", str(cfg.db_path))
    grid.add_row("Baudrate", str(cfg.serial.baudrate))
    grid.add_row("Tablas", ", ".join(db.table_names()))
    console.print(Panel(grid, title=f"Vektor OBD {__version__} — configuración", border_style="cyan"))
    return 0


def cmd_ports(args: argparse.Namespace, cfg: AppConfig, db: Database) -> int:
    ports = detect_ports()
    if not ports:
        console.print("[yellow]No se detectaron puertos serie.[/yellow]")
        return 1
    table = Table(title="Puertos detectados (el primero se usa por defecto)")
    table.add_column("Puerto", style="bold")
    table.add_column("Descripción")
    table.add_column("Prioridad", justify="right")
    for p in ports:
        table.add_row(p.device, p.description, str(p.score))
    console.print(table)
    return 0


def cmd_sessions(args: argparse.Namespace, cfg: AppConfig, db: Database) -> int:
    if args.delete:
        return _delete_sessions(args, db)
    table = Table(title="Sesiones grabadas")
    for col in ("#", "VIN", "Modo", "Inicio (UTC)", "Duración", "Fin", "Muestras"):
        table.add_column(col)
    for s in db.list_sessions(args.limit):
        duration = f"{(s.ended_at - s.started_at).total_seconds():,.0f}s" if s.ended_at else "abierta"
        table.add_row(str(s.id), s.vin or "—", s.mode, s.started_at.strftime("%Y-%m-%d %H:%M:%S"),
                      duration, s.end_reason or "—", str(s.sample_count))
    console.print(table)
    return 0


def _delete_sessions(args: argparse.Namespace, db: Database) -> int:
    ids: set[int] = set()
    for part in args.delete:
        for chunk in part.split(","):
            chunk = chunk.strip()
            lo, _, hi = chunk.partition("-")
            if not lo.isdigit() or (hi and not hi.isdigit()):
                console.print(f"[red]«{chunk}» no es un número de sesión ni un rango (p.ej. 3, 3,5 o 3-7)[/red]")
                return 2
            ids.update(range(int(lo), int(hi or lo) + 1))
    found = [s for s in (db.get_session(i) for i in sorted(ids)) if s is not None]
    missing = sorted(ids - {s.id for s in found})
    if missing:
        console.print(f"[yellow]No existen: {', '.join(f'#{i}' for i in missing)}[/yellow]")
    if not found:
        return 1
    for s in found:
        console.print(f"  #{s.id} · {s.mode} · {s.started_at.astimezone():%Y-%m-%d %H:%M} · {s.sample_count:,} muestras")
    if not args.yes and console.input(
            f"¿Borrar {len(found)} sesión(es) con sus muestras y marcadores? No se puede deshacer [s/N] ") \
            .strip().lower() not in {"s", "si", "sí", "y", "yes"}:
        console.print("No se borró nada.")
        return 1
    try:
        deleted = db.delete_sessions([s.id for s in found])
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        return 1
    console.print(f"[green]Borradas {deleted} sesión(es).[/green]")
    return 0


# ============================================================================ Fase 2: métricas, snapshot e IA
def _session_arg(value: str) -> str:
    if value != "last" and not value.isdigit():
        raise argparse.ArgumentTypeError("usa un número de sesión o 'last'")
    return value


def _resolve_session_id(db: Database, value: str) -> int:
    if value == "last":
        latest = db.latest_session_id()
        if latest is None:
            raise SnapshotError("No hay sesiones grabadas. Graba una con `vektor monitor`.")
        return latest
    return int(value)


def capture_live_session(args: argparse.Namespace, cfg: AppConfig, db: Database, seconds: float) -> int:
    """Graba una ventana en vivo de `seconds` (queda como sesión normal) y devuelve su id."""
    with obd_connection(args, cfg) as ctx:
        rv = resolve_vehicle(ctx, db, cfg, args, force_discovery=False)
        with console.status("Leyendo diagnóstico inicial…"):
            report = DiagnosticsService(ctx.elm).full_report(rv.caps, include_freeze_frame=True)
        mil = report.readiness.mil_on if report.readiness else None
        logger = SessionLogger(ctx.elm, db, rv.caps, rv.vin, args.mode, cfg.logger)
        session_id = logger.start(report.all_dtcs, mil, report.to_json())
        started = time.monotonic()
        try:
            with console.status("") as status:
                while logger.running and time.monotonic() - started < seconds:
                    status.update(f"Capturando ventana en vivo ({args.mode}): {time.monotonic() - started:,.0f}/"
                                  f"{seconds:,.0f}s · {logger.samples_written} muestras")
                    logger.wait(0.5)
        except KeyboardInterrupt:
            logger.stop("user")
        record = logger.stop("duration")
        if record is not None and record.end_reason not in {"duration", "user"}:
            console.print(f"[yellow]La captura terminó antes de tiempo: {record.end_reason}[/yellow]")
    return session_id


def obtain_snapshot(args: argparse.Namespace, cfg: AppConfig, db: Database) -> TelemetrySnapshot:
    anonymize = cfg.ai.anonymize_vin and not args.no_anonymize
    specs = did_specs(profile_library(cfg))
    if args.live:
        session_id = capture_live_session(args, cfg, db, args.live)
        snapshot = snapshot_from_session(db, session_id, args.window or args.live, anonymize, source="live",
                                         did_specs=specs)
    elif not args.session:
        raise SnapshotError("Indica --session <id|last> o --live <segundos>")
    else:
        snapshot = snapshot_from_session(db, _resolve_session_id(db, args.session), args.window, anonymize,
                                         did_specs=specs)
    return enrich_snapshot(snapshot, args, cfg, db)


def enrich_snapshot(snapshot: TelemetrySnapshot, args: argparse.Namespace, cfg: AppConfig,
                    db: Database) -> TelemetrySnapshot:
    """Fase 4: adjunta notas del vehículo (--notes) y la comparación con un baseline (--baseline)."""
    session = db.get_session(snapshot.capture.session_id) if snapshot.capture.session_id else None
    notes_arg = getattr(args, "notes", "auto")
    if session is not None and session.vin and notes_arg != "none":
        vehicle = db.get_vehicle(session.vin)
        key = VehicleKey.from_vehicle(vehicle) if vehicle else VehicleKey(session.vin, None, None, None)
        selected = [int(x) for x in notes_arg.split(",") if x.strip().isdigit()] if notes_arg != "auto" else []
        kb = KnowledgeBase(db, cfg.nhtsa_recalls_url, cfg.http_timeout_s)
        snapshot.knowledge = kb.relevant_context(
            key, dtcs=sorted({d.code for d in snapshot.diagnostics.dtcs}), fuel_pattern=snapshot.metrics.fuel.pattern,
            selected_ids=selected, mask_vin=snapshot.vehicle.vin if snapshot.vehicle.vin_anonymized else None)
    baseline = getattr(args, "baseline", None)
    if baseline is not None and session is not None:
        try:
            snapshot.comparison = compare_sessions(db, baseline, session.id)
        except ComparisonError as exc:
            raise SnapshotError(f"No se pudo comparar con la sesión #{baseline}: {exc}") from exc
    if session is not None and session.vin and not getattr(args, "no_nhtsa", False):
        nhtsa = NHTSAService(db, recalls_url=cfg.nhtsa_recalls_url, timeout_s=cfg.http_timeout_s,
                             offline=getattr(args, "offline", False))
        attach_safety(snapshot, nhtsa, db.get_vehicle(session.vin))
    return snapshot


def _pct(value: float | None) -> str:
    return "—" if value is None else f"{value:+.1f} %"


def _val(value: float | str | None, unit: str = "") -> str:
    return "—" if value is None else f"{value}{unit}"


def render_metrics(m: DerivedMetrics) -> Group:
    parts: list[Panel | Table | Text] = []
    if m.fuel.banks:
        t = Table(title=f"Combustible — patrón: [bold]{m.fuel.pattern}[/bold]")
        for col in ("Banco", "STFT", "LTFT", "Total", "Ralentí", "Carga", "n ralentí/carga"):
            t.add_column(col, justify="right" if col != "Banco" else "left")
        for b in m.fuel.banks:
            t.add_row(f"B{b.bank}", _pct(b.stft_avg), _pct(b.ltft_avg), _pct(b.total_avg), _pct(b.total_idle),
                      _pct(b.total_load), f"{b.idle_samples}/{b.load_samples}")
        if m.fuel.bank_delta is not None:
            t.caption = f"|Total B1 − Total B2| = {m.fuel.bank_delta:.1f} %"
        parts.append(t)
    grid = Table.grid(padding=(0, 2))
    e, th, lp = m.electrical, m.thermal, m.fuel_loop
    grid.add_row("[bold]Eléctrico[/bold]", f"reposo {_val(e.rest_voltage, ' V')} · en marcha {_val(e.running_voltage, ' V')} · "
                 f"mín {_val(e.min_voltage, ' V')} · carga: {e.charging_status}" + (" · [red]caída al arranque[/red]"
                                                                                  if e.cranking_dip_detected else ""))
    grid.add_row("[bold]Térmico[/bold]", f"ECT inicio {_val(th.ect_start, ' °C')} · máx {_val(th.ect_max, ' °C')} · sostenida "
                 f"{_val(th.ect_sustained, ' °C')} · a temperatura en {_val(th.time_to_operating_s, ' s')}"
                 + (f" · aceite máx {th.oil_temp_max} °C" if th.oil_temp_max is not None else ""))
    grid.add_row("[bold]Lazo comb.[/bold]", f"{lp.source}: cerrado {_val(lp.closed_loop_pct, ' %')} · abierto "
                 f"{_val(lp.open_loop_pct, ' %')} · a lazo cerrado en {_val(lp.time_to_closed_loop_s, ' s')}")
    parts.append(Panel(grid, title=f"Métricas derivadas — ventana {m.window_s:,.0f}s, {m.sample_count} muestras, "
                                   f"modo {m.mode}", border_style="cyan"))
    if m.findings:
        parts.append(Panel("\n".join(f"• {f}" for f in m.findings), title="Hallazgos", border_style="yellow"))
    stats = Table(title="Estadísticas por PID")
    for col in ("Clave", "Parámetro", "n", "mín", "prom", "p95", "máx", "Unidad"):
        stats.add_column(col, justify="right" if col in {"n", "mín", "prom", "p95", "máx"} else "left")
    for s in m.pid_stats:
        stats.add_row(s.key, s.name, str(s.n), f"{s.min:g}", f"{s.avg:.2f}", f"{s.p95:g}", f"{s.max:g}", s.unit)
    parts.append(stats)
    return Group(*parts)


_SEVERITY_STYLE = {"low": "green", "medium": "yellow", "high": "red", "critical": "bold red"}
_SAFE_TEXT = {"yes": "[green]sí[/green]", "with_caution": "[yellow]con precaución[/yellow]", "no": "[red]no[/red]"}


def render_card(card: DiagnosticCard, conversation_id: int | None, model: str) -> Group:
    style = _SEVERITY_STYLE[card.severity]
    head = Panel(f"{card.summary}\n\nSeveridad: [{style}]{card.severity}[/{style}] · ¿Se puede conducir? "
                 f"{_SAFE_TEXT[card.safe_to_drive]}",
                 title=f"Diagnóstico Vektor OBD — {model}" + (f" · conversación #{conversation_id}" if conversation_id else ""),
                 border_style=style)
    causes = Table(title="Causas probables", show_lines=True, expand=True)
    causes.add_column("%", justify="right", width=10)
    causes.add_column("Causa", ratio=2)
    causes.add_column("Justificación técnica", ratio=3)
    for c in card.probable_causes:
        bar = "█" * max(1, round(c.probability_pct / 10))
        causes.add_row(f"[bold]{c.probability_pct}[/bold]\n[cyan]{bar}[/cyan]", f"[bold]{c.title}[/bold]",
                       c.technical_justification + ("\n[dim]" + "; ".join(c.supporting_evidence) + "[/dim]"
                                                    if c.supporting_evidence else ""))
    evidence = Table(title="Evidencia medida", expand=True)
    evidence.add_column("PID/Métrica", style="cyan")
    evidence.add_column("Observación")
    evidence.add_column("Interpretación")
    for ev in card.measured_evidence:
        evidence.add_row(ev.pid, ev.observation, ev.interpretation)
    missing = Table(title="Datos faltantes (no disponibles en este auto/captura)", expand=True)
    missing.add_column("Sensor", style="magenta")
    missing.add_column("Por qué importa")
    missing.add_column("Cómo obtenerlo")
    for md in card.missing_data:
        missing.add_row(md.sensor, md.why_it_matters, md.how_to_obtain)
    tests = Table(title="Pruebas físicas recomendadas", show_lines=True, expand=True)
    tests.add_column("Prueba", style="bold")
    tests.add_column("Procedimiento")
    tests.add_column("Resultado esperado")
    tests.add_column("Herramientas", style="dim")
    for pt in card.physical_tests:
        tests.add_row(pt.name, pt.procedure, pt.expected_result, ", ".join(pt.tools))
    parts: list[Panel | Table] = [head, causes, evidence]
    if card.missing_data:
        parts.append(missing)
    parts.append(tests)
    return Group(*parts)


_SUMMARY_RE = re.compile(r'"summary"\s*:\s*"((?:[^"\\]|\\.)*)')


def _model_label(copilot: BaseAIProvider, model: str) -> str:
    return f"{copilot.info.label} · {model}" + (" (simulado)" if copilot.simulated else "")


def _stream_card(copilot: BaseAIProvider, run: Callable[[TextCallback], AnalysisResult]) -> AnalysisResult:
    """Ejecuta un análisis mostrando el progreso del JSON estructurado en vivo."""
    buffer: list[str] = []

    def render() -> Panel:
        text = "".join(buffer)
        match = _SUMMARY_RE.search(text)
        summary = match.group(1).replace('\\"', '"') if match else ""
        causes = len(re.findall(r'"probability_pct"', text))
        body = Text.from_markup(f"[dim]Recibiendo tarjeta estructurada… {len(text):,} caracteres · "
                                f"{causes} causa(s)[/dim]\n\n") + Text(summary)
        return Panel(body, title=f"{copilot.info.display} analizando (streaming)", border_style="blue")

    with Live(render(), console=console, refresh_per_second=8, transient=True) as live:
        def on_text(chunk: str) -> None:
            buffer.append(chunk)
            live.update(render())

        return run(on_text)


def _stream_markdown(copilot: BaseAIProvider, run: Callable[[TextCallback], ChatResult]) -> ChatResult:
    buffer: list[str] = []
    with Live(Markdown(""), console=console, refresh_per_second=10) as live:
        def on_text(chunk: str) -> None:
            buffer.append(chunk)
            live.update(Panel(Markdown("".join(buffer)), title=copilot.info.display, border_style="blue"))

        return run(on_text)


def _ai_unavailable(exc: AIUnavailableError) -> int:
    console.print(Panel(str(exc), title="Copiloto IA desactivado", border_style="yellow"))
    return 0


def _make_copilot(args: argparse.Namespace, cfg: AppConfig, db: Database) -> BaseAIProvider:
    """Proveedor de --provider (o el guardado). Lanza AIUnavailableError si falta su key (salvo --mock-ai)."""
    settings = SettingsService(db, cfg.keyring_service)
    copilot = create_provider(settings, db, cfg.ai, args.provider, mock=args.mock_ai,
                              force_offline=args.simulate_offline)
    if copilot.simulated and not settings.is_ai_enabled(copilot.provider):
        console.print(f"[dim]--mock-ai: respuestas simuladas de {copilot.info.label}. Sin --mock-ai el copiloto "
                      f"estaría desactivado: falta la key de {copilot.info.label} "
                      f"(vektor config --set-{copilot.provider}-key).[/dim]")
    return copilot


def _queued_panel(job_id: int, reason: str) -> None:
    console.print(Panel(f"{reason}\n\nLa consulta quedó guardada en la cola offline como trabajo #{job_id} "
                        "(estado: pending).\nCuando vuelva la conexión ejecuta:  [bold]vektor queue --flush[/bold]",
                        title="Sin conexión — consulta en cola", border_style="yellow"))


def cmd_snapshot(args: argparse.Namespace, cfg: AppConfig, db: Database) -> int:
    snapshot = obtain_snapshot(args, cfg, db)
    payload = snapshot.model_dump_json(indent=2, exclude_none=True) if args.pretty else to_compact_json(snapshot)
    if args.output:
        Path(args.output).write_text(payload + "\n", encoding="utf-8")
        console.print(f"[green]✓ Snapshot escrito en {args.output}[/green] ({len(payload):,} caracteres, "
                      f"≈{len(payload) // 4:,} tokens)")
    else:
        sys.stdout.write(payload + "\n")
    return 0


def cmd_metrics(args: argparse.Namespace, cfg: AppConfig, db: Database) -> int:
    snapshot = obtain_snapshot(args, cfg, db)
    console.print(render_metrics(snapshot.metrics))
    return 0


def cmd_analyze(args: argparse.Namespace, cfg: AppConfig, db: Database) -> int:
    # La regla de activación se evalúa antes de tocar el carro o la red.
    try:
        copilot = _make_copilot(args, cfg, db)
    except AIUnavailableError as exc:
        if args.session:
            console.print(render_metrics(obtain_snapshot(args, cfg, db).metrics))
        return _ai_unavailable(exc)

    snapshot = obtain_snapshot(args, cfg, db)
    snapshot_json = to_compact_json(snapshot)
    console.print(render_metrics(snapshot.metrics))
    described = sum(1 for d in snapshot.diagnostics.dtcs if d.obdex is not None)
    if described or snapshot.diagnostics.pid_alerts:
        console.print(f"[dim]Contexto OBDex local adjunto: {described} DTC(s) descritos, "
                      f"{len(snapshot.diagnostics.pid_alerts)} PID(s) fuera de rango normal (sin costo de IA).[/dim]")
    if args.show_snapshot:
        console.print(Panel(snapshot_json, title=f"Snapshot enviado (≈{len(snapshot_json) // 4:,} tokens)",
                            border_style="dim"))
    session_id = snapshot.capture.session_id
    session = db.get_session(session_id) if session_id else None
    title = conversation_title(snapshot.vehicle.model_dump(), session_id)
    try:
        result = _stream_card(copilot, lambda on_text: copilot.analyze(
            snapshot_json, session_id=session_id, vin=session.vin if session else None, title=title,
            question=args.question, on_text=on_text))
    except AIOfflineError as exc:
        job_id = OfflineQueue(db).enqueue_analysis(snapshot_json, session_id, args.question, str(exc),
                                                   copilot.provider)
        _queued_panel(job_id, str(exc))
        return 0
    except AIRequestError as exc:
        _error("Error del copiloto IA", str(exc))
        return 1
    console.print(render_card(result.card, result.conversation_id, _model_label(copilot, result.completion.model)))
    usage = result.completion
    console.print(f"[dim]Tokens: entrada {usage.input_tokens} · salida {usage.output_tokens}. Continúa con: "
                  f"vektor chat --conversation {result.conversation_id}[/dim]")
    return 0


def cmd_chat(args: argparse.Namespace, cfg: AppConfig, db: Database) -> int:
    if args.list:
        table = Table(title="Conversaciones con el copiloto")
        for col in ("#", "Sesión", "Proveedor", "Modelo", "Título", "Actualizada (UTC)"):
            table.add_column(col)
        for c in db.list_conversations():
            table.add_row(str(c.id), str(c.session_id or "—"), provider_label(c.provider), c.model, c.title,
                          c.updated_at.strftime("%Y-%m-%d %H:%M"))
        console.print(table)
        return 0
    cases = CaseManager(db)
    media = MediaService(db, media_root(cfg.data_dir))
    args.question = args.question or args.text
    try:
        copilot = _make_copilot(args, cfg, db)
    except AIUnavailableError as exc:
        # Sin IA las fotos igual quedan guardadas en el caso, para enviarlas cuando haya key.
        if args.images:
            try:
                case = cases.ensure_active()
                for path in args.images:
                    media.store_file(case.id, path)
                console.print(f"[dim]{len(args.images)} foto(s) guardada(s) en el caso #{case.id}.[/dim]")
            except (MediaError, CaseError) as photo_exc:
                _error("Foto no guardada", str(photo_exc))
        return _ai_unavailable(exc)
    queue = OfflineQueue(db)
    copilot.media = media

    conversation_id: int | None = args.conversation
    session_id: int | None = None
    fresh_card: DiagnosticCard | None = None
    if conversation_id is None and not args.session:
        # Sin --session ni --conversation: seguir el chat del caso activo.
        active = cases.active_case()
        if active is not None:
            state = cases.restore_case_state(active.id)
            if state.active_conversation is not None:
                conversation_id = state.active_conversation.conversation.id
                console.print(f"[dim]Caso #{active.id} ({active.label}): conversación #{conversation_id}.[/dim]")
    # Fotos: las de --image más las pendientes del caso; viajan con la primera consulta.
    vin_hint: str | None = None
    if args.session:
        hinted = db.get_session(_resolve_session_id(db, args.session))
        vin_hint = hinted.vin if hinted else None
    elif conversation_id is not None:
        hinted_conv = db.get_conversation(conversation_id)
        vin_hint = hinted_conv.vin if hinted_conv else None
    photo_case: int | None = cases.active_case_id
    photos: list[ChatAttachment] = []
    if args.images or photo_case is not None:
        gathered = _chat_photos(args, cases, media, vin_hint)
        if gathered is None:
            return 2
        photo_case, photos = gathered
    copilot.case_id = photo_case

    def take_photos() -> list[ChatAttachment]:
        nonlocal photos
        taken, photos = photos, []
        return taken

    if conversation_id is not None:
        record = db.get_conversation(conversation_id)
        if record is None:
            _error("Conversación inexistente", f"No existe la conversación #{conversation_id}")
            return 2
        session_id = record.session_id
    else:
        if not args.session:
            _error("Falta el contexto", "Usa --session <id|last> o --conversation <id> (o abre un caso con chat: "
                                        "vektor case switch N)")
            return 2
        session_id = _resolve_session_id(db, args.session)
        existing = db.latest_conversation_for_session(session_id)
        if existing is not None:
            conversation_id = existing.id
            console.print(f"[dim]Retomando conversación #{conversation_id} de la sesión #{session_id}.[/dim]")
        else:
            snapshot = snapshot_from_session(db, session_id, None, cfg.ai.anonymize_vin and not args.no_anonymize)
            snapshot_json = to_compact_json(snapshot)
            session = db.get_session(session_id)
            first_photos = [] if args.question else take_photos()   # con pregunta, las fotos van con ella
            try:
                result = _stream_card(copilot, lambda on_text: copilot.analyze(
                    snapshot_json, session_id=session_id, vin=session.vin if session else None,
                    title=conversation_title(snapshot.vehicle.model_dump(), session_id), on_text=on_text,
                    attachments=first_photos, case_id=photo_case))
            except AIOfflineError as exc:
                job_id = queue.enqueue_analysis(snapshot_json, session_id, args.question, str(exc), copilot.provider,
                                                photo_case, first_photos)
                _queued_panel(job_id, str(exc))
                return 0
            except AIRequestError as exc:
                _error("Error del copiloto IA", str(exc))
                return 1
            conversation_id = result.conversation_id
            fresh_card = result.card
            console.print(render_card(result.card, conversation_id, _model_label(copilot, result.completion.model)))
            cli_cases.print_notices(result.completion.notices)
            if photo_case is not None:
                cases.link_conversation(conversation_id, photo_case)

    adapter = contextlib.ExitStack()
    executor: AIOBDExecutor | None = None

    def run_reads(requests: list[OBDCommandRequest]) -> str | None:
        """Lecturas pedidas por la IA: el usuario autoriza una por una; devuelve el mensaje de resultados."""
        nonlocal executor
        if not requests:
            return None
        validated = validate_all(requests)
        table = Table(title="La IA pide leer el auto", title_justify="left")
        for column in ("Comando", "Qué es", "Motivo", "Estado"):
            table.add_column(column)
        for v in validated:
            table.add_row(v.command + (f" @ {v.module}" if v.module else ""), v.label, v.request.reason,
                          "[green]lectura[/green]" if v.allowed else f"[red]bloqueado:[/red] {v.blocked_reason}")
        console.print(table)
        allowed = [v for v in validated if v.allowed]
        if not allowed:
            return None
        if not args.obd:
            console.print("[dim]Para ejecutarlas, repite con --obd (y --port o --mock): se pide autorización "
                          "por cada lectura.[/dim]")
            return None
        authorized = [v for v in allowed if console.input(
            f"¿Autorizas leer [bold]{v.command}[/bold]{' @ ' + v.module if v.module else ''}? [s/N] "
        ).strip().lower() in {"s", "si", "sí", "y", "yes"}]
        if not authorized:
            console.print("[yellow]No autorizaste ninguna lectura: no se ejecutó ni se envió nada.[/yellow]")
            return None
        if executor is None:
            ctx = adapter.enter_context(obd_connection(args, cfg))
            executor = AIOBDExecutor(ctx.elm, OBDexLookup(db))
        with console.status("Leyendo el auto…"):
            results = executor.run(authorized)
        for r in results:
            console.print(f"  [bold]{r.command}[/bold]{' @ ' + r.module if r.module else ''}: "
                          + ("; ".join(r.lines) if r.ok else f"[yellow]sin dato ({r.error})[/yellow]"))
        declined = [v for v in allowed if v not in authorized]
        return results_message(results, declined, [v for v in validated if not v.allowed])

    card_json = db.get_conversation_card_json(conversation_id)
    # Análisis recién hecho: si la IA pidió lecturas, se resuelven (con autorización) antes de seguir.
    initial_reads = run_reads(fresh_card.obd_requests) if fresh_card is not None else None
    if args.conversation is not None and card_json and not args.question:
        record = db.get_conversation(conversation_id)
        origin = f"{provider_label(record.provider)} · {record.model}" if record else copilot.info.display
        console.print(render_card(DiagnosticCard.model_validate_json(card_json), conversation_id, origin))
        if record is not None and record.provider != copilot.provider:
            console.print(f"[dim]La conversación se creó con {provider_label(record.provider)}; las respuestas "
                          f"nuevas las dará {copilot.info.label}.[/dim]")

    def ask(question: str) -> bool:
        assert conversation_id is not None
        for _round in range(MAX_ROUNDS + 1):
            sent = take_photos()
            try:
                result = _stream_markdown(copilot, functools.partial(copilot.ask, conversation_id, question,
                                                                     attachments=sent))
            except AIOfflineError as exc:
                _queued_panel(queue.enqueue_question(conversation_id, session_id, question, str(exc),
                                                     copilot.provider, photo_case, sent), str(exc))
                return False
            except AIRequestError as exc:
                _error("Error del copiloto IA", str(exc))
                return True
            cli_cases.print_notices(result.completion.notices)
            if photo_case is not None:
                cases.link_conversation(conversation_id, photo_case)
            _text, requests = parse_block(result.text)
            if _round == MAX_ROUNDS and requests:
                console.print(f"[dim]Máximo de {MAX_ROUNDS} rondas de lecturas por pregunta.[/dim]")
                return True
            follow = run_reads(requests)
            if follow is None:
                return True
            question = follow
        return True

    with adapter:
        if initial_reads is not None:
            ask(initial_reads)
        if args.question:
            ask(args.question)
            return 0
        return _chat_loop(ask)


def _chat_photos(args: argparse.Namespace, cases: CaseManager, media: MediaService,
                 vin: str | None) -> tuple[int, list[ChatAttachment]] | None:
    """Fotos de --image (guardadas en el caso activo) más las que el caso tenía pendientes de enviar."""
    try:
        case = cases.ensure_active(vin)
        stored = [media.store_file(case.id, path) for path in args.images]
    except (MediaError, CaseError) as exc:
        _error("Foto no adjuntada", str(exc))
        return None
    pending = [a for a in cases.restore_case_state(case.id).pending_attachments if a not in stored]
    photos = pending + stored
    if photos:
        console.print(f"[dim]📎 {len(photos)} foto(s) del caso #{case.id} acompañan la pregunta.[/dim]")
    return case.id, photos


def _chat_loop(ask: Callable[[str], bool]) -> int:
    console.print("[dim]Escribe tu pregunta (Enter vacío o 'salir' para terminar).[/dim]")
    while True:
        try:
            question = console.input("[bold cyan]tú ›[/bold cyan] ").strip()
        except EOFError:
            break
        if not question or question.lower() in {"salir", "exit", "quit"}:
            break
        if not ask(question):
            break
    return 0


def cmd_queue(args: argparse.Namespace, cfg: AppConfig, db: Database) -> int:
    queue = OfflineQueue(db)
    if args.flush:
        pending = queue.pending()
        if not pending:
            console.print("[green]La cola offline está vacía.[/green]")
            return 0
        settings = SettingsService(db, cfg.keyring_service)
        if args.provider:
            # Reasignar los pendientes a otro proveedor (p.ej. el original se quedó sin saldo).
            target = settings.resolve_provider(args.provider)
            moved = db.reassign_ai_jobs(target)
            if moved:
                console.print(f"[dim]{moved} trabajo(s) pendiente(s) reasignado(s) a {provider_label(target)}.[/dim]")
        factory = ProviderFactory(settings, db, cfg.ai, mock=args.mock_ai, force_offline=args.simulate_offline)

        def on_start(job: OfflinePromptJob) -> None:
            label = "análisis" if job.kind == "analyze" else f"pregunta en conversación #{job.conversation_id}"
            console.print(f"[cyan]▶ Trabajo #{job.id}[/cyan] ({label} con {provider_label(job.provider)}, "
                          f"creado {job.created_at:%Y-%m-%d %H:%M} UTC)")

        report = queue.flush(factory, on_start)
        for provider, message in report.unavailable.items():
            console.print(Panel(message, title=f"Trabajos de {provider_label(provider)} en espera (sin key)",
                                border_style="yellow"))
        for job, result in report.done:
            if isinstance(result, AnalysisResult):
                console.print(render_card(result.card, result.conversation_id,
                                          f"{provider_label(job.provider)} · {result.completion.model}"))
            else:
                console.print(Panel(Markdown(result.text), title=f"Respuesta a: {job.question}", border_style="blue"))
        for job, error in report.failed:
            console.print(f"[red]✗ Trabajo #{job.id} falló definitivamente: {error}[/red]")
        if report.stopped_offline:
            console.print(f"[yellow]Sigue sin conexión: {report.still_pending} trabajo(s) continúan pendientes.[/yellow]")
        else:
            console.print(f"[green]✓ {len(report.done)} procesado(s)[/green], {len(report.failed)} fallido(s), "
                          f"{report.still_pending} pendiente(s) para reintento.")
        return 0

    table = Table(title="Cola offline del copiloto")
    for col in ("#", "Tipo", "Proveedor", "Estado", "Sesión", "Conv.", "Pregunta", "Intentos", "Creado (UTC)",
                "Último error"):
        table.add_column(col)
    styles = {"pending": "yellow", "processing": "cyan", "done": "green", "failed": "red"}
    for job in queue.list():
        table.add_row(str(job.id), job.kind, provider_label(job.provider),
                      f"[{styles[job.status]}]{job.status}[/{styles[job.status]}]",
                      str(job.session_id or "—"), str(job.result_conversation_id or job.conversation_id or "—"),
                      (job.question or "—")[:40], str(job.attempts), f"{job.created_at:%Y-%m-%d %H:%M}",
                      (job.last_error or "")[:50])
    console.print(table)
    return 0


# ============================================================================ Fase 3: app de escritorio
def cmd_ui(args: argparse.Namespace, cfg: AppConfig, db: Database) -> int:
    try:
        from .ui.app import run_app
    except ImportError as exc:
        _error("Faltan dependencias de la interfaz",
               f"{exc}\nInstálalas con:  pip install -e .   (PySide6 y pyqtgraph)")
        return 1
    return run_app(args, cfg, db)


def cmd_desktop(args: argparse.Namespace, cfg: AppConfig, db: Database) -> int:
    from .desktop_entry import desktop_entry_text, install_desktop_entry, launcher_command, uninstall_desktop_entry

    if not sys.platform.startswith("linux"):
        _error("Sólo en Linux", "En Windows y macOS el instalador ya crea el acceso directo de Vektor OBD.")
        return 2
    extra = args.launch_args.split() if args.launch_args else []
    if args.print:
        console.print(desktop_entry_text(launcher_command(extra), "vektor-obd"), markup=False, highlight=False)
        return 0
    if args.uninstall:
        removed = uninstall_desktop_entry()
        console.print(f"[green]✓ {len(removed)} archivo(s) eliminados.[/green]" if removed
                      else "[dim]No había lanzador instalado.[/dim]")
        return 0
    result = install_desktop_entry(extra, png=not args.no_png)
    console.print(f"[green]✓ Lanzador:[/green] {result.desktop_file}")
    console.print(f"[green]✓ Icono SVG:[/green] {result.svg_icon}")
    if result.png_icons:
        console.print(f"[green]✓ {len(result.png_icons)} PNG[/green] ({', '.join(p.parent.parent.name for p in result.png_icons)})")
    if result.refreshed:
        console.print(f"[dim]Cachés actualizadas: {', '.join(result.refreshed)}[/dim]")
    console.print("Busca «Vektor OBD» en Actividades. Para fijarlo al dock: clic derecho → Añadir a favoritos.")
    return 0


# ============================================================================ parser
# ============================================================================ Fase 4
def profile_library(cfg: AppConfig) -> ProfileLibrary:
    library = ProfileLibrary(cfg.profiles_dir, cfg.bundled_profiles_dir, obdb_dir=cfg.obdb_profiles_dir)
    library.reload()
    return library


def did_specs(library: ProfileLibrary) -> dict[str, DIDDefinition]:
    """Definiciones por key (para rangos esperados en snapshots). El primer perfil que la define gana."""
    specs: dict[str, DIDDefinition] = {}
    for loaded in library.loaded:
        for did in loaded.spec.dids if loaded.spec else []:
            specs.setdefault(did.key, did)
    return specs


def choose_profile(args: argparse.Namespace, cfg: AppConfig, ctx: ObdContext,
                   rv: ResolvedVehicle) -> ProfileMatch | None:
    library = profile_library(cfg)
    for broken in library.errors:
        console.print(f"[yellow]Perfil ignorado:[/yellow] {broken.error}")
    matches = library.best_for(rv.profile, rv.caps, ctx.protocol.protocol_number)
    wanted = (args.profile or "auto").strip()
    if wanted == "none":
        return None
    if wanted == "auto":
        if not matches:
            console.print("[yellow]Ningún perfil de DIDs aplica a este vehículo.[/yellow] "
                          "Crea uno a partir de profiles/templates/plantilla-uds.yaml")
            return None
        return matches[0]
    loaded = library.by_name(wanted)
    if loaded is None or loaded.spec is None:
        raise ProfileError(f"No existe el perfil {wanted!r}. Ver: vektor profiles --list")
    match = next((m for m in matches if m.spec.name == loaded.spec.name), None)
    if match is None:
        raise ProfileError(f"El perfil {wanted!r} no es compatible con este vehículo/bus "
                           f"({ctx.protocol.description}). Ver: vektor profiles --match")
    return match


def make_poller(args: argparse.Namespace, cfg: AppConfig, ctx: ObdContext, rv: ResolvedVehicle) -> ExtendedPoller | None:
    match = choose_profile(args, cfg, ctx, rv)
    if match is None:
        return None
    client = UDSClient(ctx.elm, match.spec.name)
    fast = cfg.logger.driving_fast_interval_s if args.mode == "driving" else cfg.logger.parked_fast_interval_s
    console.print(f"[cyan]Perfil de DIDs:[/cyan] {match.spec.name} ({len(match.usable_dids)} DIDs; "
                  f"{', '.join(match.reasons)})")
    return ExtendedPoller(client, match.spec, match.usable_dids, fast_interval_s=max(1.0, fast))


def render_profile(spec: VehicleProfileSpec, path: Path | None = None) -> Group:
    head = Table.grid(padding=(0, 2))
    head.add_row("Nombre", f"[bold]{spec.name}[/bold]")
    if spec.description:
        head.add_row("Descripción", spec.description)
    if spec.source:
        head.add_row("Fuente", spec.source)
    if path:
        head.add_row("Archivo", str(path))
    crit = spec.vehicle_match
    criteria = [f"VIN {','.join(crit.vin_prefixes)}" if crit.vin_prefixes else "",
                f"marca {','.join(crit.makes)}" if crit.makes else "", f"modelo {','.join(crit.models)}" if crit.models else "",
                f"años {crit.year_min or '…'}–{crit.year_max or '…'}" if crit.year_min or crit.year_max else "",
                f"bus {crit.can_bits} bits" if crit.can_bits else ""]
    head.add_row("Aplica a", ", ".join(c for c in criteria if c) or "cualquier vehículo")
    modules = Table(title="Módulos")
    for col in ("ID", "Nombre", "TX (ATSH)", "RX (ATCRA)"):
        modules.add_column(col)
    for m in spec.modules:
        modules.add_row(m.id, m.name, m.tx_header, m.rx_header)
    dids = Table(title="DIDs")
    for col in ("Key", "Nombre", "Módulo", "Petición", "Bytes", "Fórmula", "Unidad", "Rango", "Frec."):
        dids.add_column(col)
    for d in spec.dids:
        rng = f"{'' if d.expected_min is None else d.expected_min}…{'' if d.expected_max is None else d.expected_max}"
        dids.add_row(d.key, d.name, d.target_module, d.request_hex, f"{d.start_byte}+{d.length}", d.formula, d.unit,
                     rng if rng != "…" else "", d.rate)
    return Group(Panel(head, title="Perfil de DIDs", border_style="cyan"), modules, dids)


def cmd_profiles(args: argparse.Namespace, cfg: AppConfig, db: Database) -> int:
    library = ProfileLibrary(cfg.profiles_dir, cfg.bundled_profiles_dir, obdb_dir=cfg.obdb_profiles_dir)
    if args.validate:
        spec = load_profile_file(Path(args.validate))
        console.print(render_profile(spec, Path(args.validate)))
        console.print(f"[green]✓ Perfil válido:[/green] {len(spec.modules)} módulos, {len(spec.dids)} DIDs")
        return 0
    if args.install:
        target = library.install(Path(args.install))
        console.print(f"[green]✓ Instalado en {target}[/green]")
        return 0
    library.reload()
    if args.show:
        loaded = library.by_name(args.show)
        if loaded is None or loaded.spec is None:
            raise ProfileError(f"No existe el perfil {args.show!r}")
        console.print(render_profile(loaded.spec, loaded.path))
        return 0
    if args.match:
        with obd_connection(args, cfg) as ctx:
            rv = resolve_vehicle(ctx, db, cfg, args, force_discovery=False)
            matches = library.best_for(rv.profile, rv.caps, ctx.protocol.protocol_number)
        table = Table(title=f"Perfiles para {rv.profile.display_name() if rv.profile else rv.vin or 'el vehículo'}")
        for col in ("Perfil", "Puntaje", "Por qué", "DIDs usables", "Redundantes con Mode 01"):
            table.add_column(col)
        for m in matches:
            table.add_row(m.spec.name, str(m.score), "; ".join(m.reasons), str(len(m.usable_dids)),
                          ", ".join(d.key for d, _ in m.redundant_dids) or "—")
        console.print(table if matches else "[yellow]Ningún perfil aplica a este vehículo.[/yellow]")
        return 0
    table = Table(title="Perfiles de DIDs")
    for col in ("Nombre", "Origen", "Módulos", "DIDs", "Aplica a", "Archivo"):
        table.add_column(col)
    for loaded in library.loaded:
        if loaded.spec is None:
            table.add_row("[red]inválido[/red]", loaded.origin, "", "", (loaded.error or "")[:80], loaded.path.name)
            continue
        crit = loaded.spec.vehicle_match
        applies = ", ".join(crit.vin_prefixes or crit.makes or crit.models) or "genérico"
        table.add_row(loaded.spec.name, loaded.origin, str(len(loaded.spec.modules)), str(len(loaded.spec.dids)),
                      applies, loaded.path.name)
    console.print(table)
    console.print(f"[dim]Perfiles del usuario: {cfg.profiles_dir}  ·  incluidos: {cfg.bundled_profiles_dir}[/dim]")
    return 0


_STATUS_STYLE = {"ok": "green", "nrc": "yellow", "no_data": "yellow", "error": "red", "disabled": "dim"}


def render_dids(readings: list[ExtendedReading], specs: dict[str, DIDDefinition], title: str) -> Table:
    table = Table(title=title, expand=True)
    for col in ("Módulo", "DID", "Parámetro", "Valor", "Unidad", "Estado", "Raw / detalle"):
        table.add_column(col, justify="right" if col == "Valor" else "left")
    for r in readings:
        spec = specs.get(r.key)
        value = "—" if r.value is None else f"{r.value:g}"
        if r.value is not None and spec is not None and (
                (spec.expected_min is not None and r.value < spec.expected_min)
                or (spec.expected_max is not None and r.value > spec.expected_max)):
            value = f"[bold red]{value}[/bold red]"
        style = _STATUS_STYLE.get(r.status, "")
        table.add_row(r.module, f"{r.mode}{r.did}", r.name, value, r.unit, f"[{style}]{r.status}[/{style}]",
                      r.detail or r.raw_hex[:40])
    return table


def cmd_dids(args: argparse.Namespace, cfg: AppConfig, db: Database) -> int:
    with obd_connection(args, cfg) as ctx:
        rv = resolve_vehicle(ctx, db, cfg, args, force_discovery=False)
        if args.raw:
            tx, rx, request = args.raw
            client = UDSClient(ctx.elm, "manual")
            replies = client.read_raw(tx, rx, request)
            if not replies:
                console.print("[yellow]NO DATA: el módulo no respondió[/yellow]")
            for ecu, payload in replies:
                negative = payload.startswith("7F")
                console.print(f"[cyan]{ecu}[/cyan]  {'[yellow]' if negative else ''}{payload}"
                              f"{'[/yellow]' if negative else ''}")
            return 0
        match = choose_profile(args, cfg, ctx, rv)
        if match is None:
            return 1
        dids = match.usable_dids
        if args.only:
            wanted = {k.strip() for k in args.only.split(",")}
            dids = [d for d in dids if d.key in wanted]
            if not dids:
                raise ProfileError(f"Ninguna key de --only existe en {match.spec.name}")
        for did, reason in match.redundant_dids:
            console.print(f"[dim]{did.key}: {reason}[/dim]")
        specs = {d.key: d for d in match.spec.dids}
        client = UDSClient(ctx.elm, match.spec.name)
        title = f"DIDs · {match.spec.name} · {rv.profile.display_name() if rv.profile else rv.vin or ''}"
        if not args.watch:
            readings = client.read_dids(match.spec, dids)
            console.print(render_dids(readings, specs, title))
            if not args.no_save:
                db.insert_extended_readings(None, rv.vin, readings)
            return 0
        try:
            with Live(console=console, refresh_per_second=4) as live:
                while True:
                    started = time.monotonic()
                    readings = client.read_dids(match.spec, dids)
                    if not args.no_save:
                        db.insert_extended_readings(None, rv.vin, readings)
                    live.update(render_dids(readings, specs, title + "  (Ctrl+C para salir)"))
                    time.sleep(max(0.0, args.watch - (time.monotonic() - started)))
        except KeyboardInterrupt:
            pass
    return 0


def render_can(view_ids: list[CanIdStats], total: int, fps: float, filt: str, elapsed: float, extra: str = "") -> Panel:
    table = Table(expand=True)
    for col in ("ID", "Tramas", "Periodo ms", "Jitter ms", "Hueco máx ms", "Bytes que cambian", "Último payload"):
        table.add_column(col, justify="right" if col in ("Tramas", "Periodo ms", "Jitter ms", "Hueco máx ms") else "left")
    for st in view_ids[:30]:
        table.add_row(st.can_id, str(st.count), _val(st.period_ms), _val(st.jitter_ms), _val(st.max_gap_ms),
                      " ".join(str(i) for i in st.changing_bytes) or "—", st.last_data)
    footer = f"{total:,} tramas · {fps:,.0f} fps · {len(view_ids)} IDs · filtro: {filt} · {elapsed:,.1f} s {extra}"
    return Panel(Group(table, Text(footer, style="dim")), title="Monitor CAN (Ctrl+C para detener)",
                 border_style="magenta")


def cmd_can(args: argparse.Namespace, cfg: AppConfig, db: Database) -> int:
    if args.list:
        table = Table(title="Capturas CAN guardadas")
        for col in ("ID", "Inicio (UTC)", "VIN", "Protocolo", "Filtro", "Tramas", "Perdidas", "BUFFER FULL", "Nota"):
            table.add_column(col)
        for row in db.list_can_captures():
            table.add_row(str(row["id"]), str(row["started_at"])[:19], row["vin"] or "—", row["protocol"] or "—",
                          row["filter_desc"], str(row["frame_count"]), str(row["dropped_count"]),
                          str(row["buffer_full_events"]), row["note"] or "")
        console.print(table)
        return 0
    if args.export is not None:
        stored = db.get_can_capture(args.export)
        if stored is None:
            raise ValueError(f"No existe la captura #{args.export}")
        _, frames = stored
        if not (args.csv or args.candump):
            raise ValueError("Indica --csv ARCHIVO y/o --candump ARCHIVO")
        if args.csv:
            console.print(f"[green]✓ {len(frames)} tramas → {export_csv(frames, Path(args.csv))}[/green]")
        if args.candump:
            console.print(f"[green]✓ {len(frames)} tramas → {export_candump(frames, Path(args.candump))}[/green]")
        return 0
    with obd_connection(args, cfg) as ctx:
        rv = resolve_vehicle(ctx, db, cfg, args, force_discovery=False)
        sniffer = CANSniffer(ctx.elm, max_frames=max(100, args.max_frames), max_duration_s=120.0)
        can_filter = CanFilter.parse(args.filter, sniffer.extended)
        console.print(f"[cyan]Monitor CAN[/cyan] · {ctx.protocol.description} · {can_filter.describe()} · "
                      f"comandos de filtro: {' '.join(can_filter.hardware_commands()) or 'ninguno'}")
        if can_filter.is_empty:
            console.print("[yellow]Sin filtro: en un bus activo el vLinker puede saturarse (BUFFER FULL); "
                          "la captura se reanuda sola, pero conviene filtrar por ID o rango.[/yellow]")
        failures: list[Exception] = []

        def worker() -> None:
            try:
                sniffer.run(can_filter, args.duration)
            except Exception as exc:  # noqa: BLE001 - se re-lanza en el hilo principal
                failures.append(exc)

        thread = threading.Thread(target=worker, name="vektor-can", daemon=True)
        thread.start()
        try:
            with Live(console=console, refresh_per_second=4) as live:
                while thread.is_alive():
                    v = sniffer.view(0)
                    live.update(render_can(v.ids, v.total, v.fps, v.filter, v.elapsed_s,
                                           f"· BUFFER FULL {v.buffer_full_events}" if v.buffer_full_events else ""))
                    thread.join(0.25)
                v = sniffer.view(0)
                live.update(render_can(v.ids, v.total, v.fps, v.filter, v.elapsed_s))
        except KeyboardInterrupt:
            sniffer.stop()
            thread.join(5.0)
        if failures:
            raise failures[0]
        summary = sniffer.summary()
        frames = sniffer.frames()
        lines = [(f"{summary.frames:,} tramas en {summary.duration_s:.1f} s ({summary.fps:.0f} fps), "
                  f"{summary.unique_ids} IDs. En memoria: {len(frames):,} (descartadas por el ring buffer: "
                  f"{summary.dropped:,}).")]
        if sniffer.message:
            lines.append(sniffer.message)
        lines += [f"• {a}" for a in summary.anomalies]
        console.print(Panel("\n".join(lines), title="Resumen de la captura", border_style="magenta"))
        if args.save:
            capture_id = db.save_can_capture(rv.vin, None, sniffer.started_at, sniffer.ended_at or sniffer.started_at,
                                             ctx.protocol.description, summary, frames, args.note)
            console.print(f"[green]✓ Captura #{capture_id} guardada en SQLite[/green]")
        if args.csv:
            console.print(f"[green]✓ CSV: {export_csv(frames, Path(args.csv))}[/green]")
        if args.candump:
            console.print(f"[green]✓ candump: {export_candump(frames, Path(args.candump), sniffer.started_at.timestamp())}[/green]")
    return 0


def _vehicle_key(args: argparse.Namespace, db: Database, cfg: AppConfig) -> VehicleKey:
    """--make/--model explícitos > --vin > vehículo del simulador (--mock) > última sesión > único vehículo."""
    if args.make and args.model:
        return VehicleKey(args.vin, args.year, args.make.upper(), args.model.upper())
    vin = args.vin
    if vin is None and args.mock:
        with obd_connection(args, cfg) as ctx:
            vin = resolve_vehicle(ctx, db, cfg, args, force_discovery=False).vin
    if vin is None:
        latest = db.latest_session_id()
        session = db.get_session(latest) if latest else None
        vin = session.vin if session else None
        if vin is None:
            vehicles = db.list_vehicles()
            if len(vehicles) == 1:
                vin = vehicles[0].vin
    if vin is None:
        raise KnowledgeError("No sé a qué vehículo asociar la nota: usa --vin o --make/--model/--year")
    vehicle = db.get_vehicle(vin)
    return VehicleKey.from_vehicle(vehicle) if vehicle else VehicleKey(vin, args.year, None, None)


def render_notes(notes: list[VehicleNote], title: str) -> Table:
    table = Table(title=title, expand=True, show_lines=True)
    for col in ("ID", "Tipo", "Título", "Valor", "Alcance", "Fecha", "Detalle"):
        table.add_column(col)
    for n in notes:
        value = "" if n.value is None else f"{n.value:g} {n.unit or ''}".strip()
        scope = "este VIN" if n.vin else f"{n.year or ''} {n.make or ''} {n.model or ''}".strip()
        detail = (n.file_path + "\n" if n.file_path else "") + (n.body[:160] + ("…" if len(n.body) > 160 else ""))
        pin = "📌 " if n.pinned else ""
        table.add_row(str(n.id), category_label(n.category), pin + n.title, value, scope,
                      n.created_at.date().isoformat(), detail)
    return table


def cmd_notes(args: argparse.Namespace, cfg: AppConfig, db: Database) -> int:
    kb = KnowledgeBase(db, cfg.nhtsa_recalls_url, cfg.http_timeout_s)
    if args.delete is not None:
        console.print("[green]✓ Nota eliminada[/green]" if kb.delete(args.delete) else "[yellow]No existe[/yellow]")
        return 0
    if args.pin is not None or args.unpin is not None:
        kb.pin(args.pin if args.pin is not None else args.unpin, args.pin is not None)
        console.print("[green]✓ Actualizada[/green]")
        return 0
    key = _vehicle_key(args, db, cfg)
    if args.add:
        category: NoteCategory = args.category
        note = kb.add(key, args.add, args.body, category, args.value, args.unit, args.tag, pinned=args.pinned,
                      scope=args.scope)
        console.print(f"[green]✓ Nota #{note.id} guardada para {key.describe() if args.scope == 'vin' else 'la familia'}"
                      f"[/green]")
        return 0
    if args.file:
        note = kb.add_file(key, Path(args.file), body=args.body, scope=args.scope)
        console.print(f"[green]✓ Archivo registrado como nota #{note.id}[/green] ({note.file_path})")
        return 0
    if args.recalls:
        with console.status("Consultando recalls públicos de NHTSA…"):
            found, new = kb.fetch_recalls(key)
        console.print(f"[green]✓ {found} recalls encontrados, {new} nuevos guardados como boletines[/green]")
        return 0
    if args.search:
        console.print(render_notes(kb.search(key, args.search), f"Resultados para «{args.search}» · {key.describe()}"))
        return 0
    if args.context:
        latest = db.latest_session_id()
        dtcs = sorted({d.code for d in db.get_session_dtcs(latest)[0]}) if latest else []
        ctx = kb.relevant_context(key, dtcs=dtcs)
        table = Table(title=f"Notas que se adjuntarían al snapshot (DTCs: {', '.join(dtcs) or 'ninguno'})")
        for col in ("ID", "Tipo", "Título", "Motivo", "Caracteres"):
            table.add_column(col)
        for c in ctx:
            table.add_row(str(c.id), category_label(c.category), c.title, c.reason, str(len(c.body)))
        console.print(table)
        return 0
    console.print(render_notes(kb.list_notes(key), f"Notas · {key.describe()}"))
    return 0


def render_comparison(c: SessionComparison) -> Group:
    marks = {"better": "[green]mejora[/green]", "worse": "[red]empeora[/red]", "same": "[dim]igual[/dim]", "n/a": "—"}
    table = Table(title=f"Sesión #{c.baseline.session_id} (baseline) vs. #{c.test.session_id} (prueba)", expand=True)
    for col in ("Métrica", "Baseline", "Prueba", "Δ", "Evaluación"):
        table.add_column(col, justify="right" if col in ("Baseline", "Prueba", "Δ") else "left")
    for d in c.deltas:
        if d.a is None and d.b is None:
            continue
        unit = f" {d.unit}" if d.unit else ""
        table.add_row(d.label, "—" if d.a is None else f"{d.a:g}{unit}", "—" if d.b is None else f"{d.b:g}{unit}",
                      "—" if d.delta is None else f"{d.delta:+g}", marks[d.assessment])
    color = {"improved": "green", "worse": "red", "mixed": "yellow", "unchanged": "blue", "inconclusive": "yellow"}
    body = [c.summary]
    if c.warnings:
        body += [""] + [f"⚠ {w}" for w in c.warnings]
    return Group(table, Panel("\n".join(body), title=f"Veredicto: {c.verdict}", border_style=color[c.verdict]))


def cmd_compare(args: argparse.Namespace, cfg: AppConfig, db: Database) -> int:
    a, b = _resolve_session_id(db, args.baseline), _resolve_session_id(db, args.test)
    comparison = compare_sessions(db, a, b)
    console.print(render_comparison(comparison))
    if args.export:
        path = export_comparison(comparison, Path(args.export))
        console.print(f"[green]✓ Exportado a {path}[/green]")
    if not args.analyze:
        return 0
    try:
        copilot = _make_copilot(args, cfg, db)
    except AIUnavailableError as exc:
        return _ai_unavailable(exc)
    anonymize = cfg.ai.anonymize_vin and not args.no_anonymize
    snapshot = snapshot_from_session(db, b, None, anonymize, did_specs=did_specs(profile_library(cfg)))
    snapshot = enrich_snapshot(snapshot, argparse.Namespace(notes="auto", baseline=a), cfg, db)
    snapshot_json = to_compact_json(snapshot)
    question = ("Valida si la reparación entre la sesión baseline y la de prueba corrigió el síntoma. "
                + (args.question or ""))
    session = db.get_session(b)
    title = f"Comparación #{a}→#{b}"
    try:
        result = _stream_card(copilot, lambda on_text: copilot.analyze(
            snapshot_json, session_id=b, vin=session.vin if session else None, title=title, question=question,
            on_text=on_text))
    except AIOfflineError as exc:
        job_id = OfflineQueue(db).enqueue_analysis(snapshot_json, b, question, str(exc), copilot.provider)
        _queued_panel(job_id, str(exc))
        return 0
    except AIRequestError as exc:
        _error("Error del copiloto IA", str(exc))
        return 1
    console.print(render_card(result.card, result.conversation_id, _model_label(copilot, result.completion.model)))
    return 0


def cmd_export(args: argparse.Namespace, cfg: AppConfig, db: Database) -> int:
    session_id = _resolve_session_id(db, args.session)
    path = export_session(db, session_id, Path(args.output))
    console.print(f"[green]✓ Sesión #{session_id} exportada a {path}[/green]")
    return 0


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    g = common.add_argument_group("conexión")
    g.add_argument("--port", help="Puerto serie (default: autodetección; p. ej. /dev/ttyUSB0, COM3 o /dev/cu.usbserial-XXXX)")
    g.add_argument("--baud", type=int, choices=SUPPORTED_BAUDRATES, help="Baudrate (default 115200)")
    g.add_argument("--db", help="Ruta del archivo SQLite")
    g.add_argument("--mock", nargs="?", const=DEFAULT_PROFILE, choices=sorted(PROFILES), metavar="PERFIL",
                   help=f"Usar el simulador. Perfiles: {', '.join(sorted(PROFILES))} (default {DEFAULT_PROFILE})")
    g.add_argument("--mock-fault", choices=("none", "usb", "engine-off"), default="none",
                   help="Falla simulada para probar el cierre de sesión")
    g.add_argument("--mock-fault-after", type=float, default=20.0, metavar="S", help="Segundos hasta la falla simulada")
    g.add_argument("--bench", metavar="ARCHIVO",
                   help="Modo banco: reproducir una grabación de respuestas reales (se graba desde la app, "
                        "Configuración › Conexión) en vez de hablar con un adaptador")
    g.add_argument("--offline", action="store_true", help="No consultar NHTSA (sólo caché)")
    g.add_argument("--no-internet", action="store_true",
                   help="Interfaz como si no hubiera internet (prueba el bloqueo de funciones en línea)")
    g.add_argument("-v", "--verbose", action="store_true", help="Log detallado (incluye tráfico serie TX/RX)")

    parser = argparse.ArgumentParser(prog="vektor-obd", description="Vektor OBD — núcleo OBD-II para vLinker FS")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMANDO")

    sub.add_parser("scan", parents=[common], help="Inicializa, descubre PIDs, lee VIN y guarda el perfil")
    p = sub.add_parser("info", parents=[common], help="Vehículo, protocolo y odómetro")
    p.add_argument("--rediscover", action="store_true", help="Ignorar perfil de PIDs en caché")
    p = sub.add_parser("pids", parents=[common], help="Lectura única de PIDs soportados")
    p.add_argument("--rediscover", action="store_true", help="Ignorar perfil de PIDs en caché")
    p = sub.add_parser("dtcs", parents=[common], help="Readiness, DTCs y freeze frame")
    p.add_argument("--no-freeze-frame", action="store_true")
    p.add_argument("--clear", action="store_true",
                   help="Borrar códigos (Mode 04): apaga la MIL y reinicia monitores. Pide confirmación")
    p.add_argument("--yes", action="store_true", help="Con --clear: no pedir confirmación (scripts)")
    p.add_argument("--modules", "--modulos", action="store_true",
                   help="Leer también airbag, ABS, presión de llantas y demás módulos (sólo lectura)")
    p.add_argument("--full", action="store_true", help="Con --modules: probar todas las direcciones (1–2 min)")
    p.add_argument("--ms-can", action="store_true",
                   help="Con --modules: escanear también el MS-CAN (pines 3 y 11; Ford, Lincoln, Mazda)")
    p.add_argument("--clear-module", metavar="DIRECCIÓN",
                   help="Borrar los códigos de UN módulo (p. ej. 7D2, o 740@MS-CAN) tras escanear; pide confirmación "
                        "(--yes para no pedirla) y los vuelve a leer")
    p = sub.add_parser("obdex", parents=[common], help="Base local OBDex (DTCs/PIDs, CC0): importar y consultar sin IA")
    ox = p.add_subparsers(dest="obdex_action", required=True, metavar="ACCIÓN")
    q = ox.add_parser("import", parents=[common], help="Importar el dataset OBDex completo o la semilla incluida")
    src = q.add_mutually_exclusive_group()
    src.add_argument("--path", metavar="RUTA", help="Carpeta o archivo local (all.json, clon del repo con YAML, CSV)")
    src.add_argument("--url", metavar="URL", help=f"Descargar e importar (default: {DEFAULT_URL})")
    src.add_argument("--seed-minimal", action="store_true", help="Sólo la semilla incluida (~60 DTCs, sin red)")
    q.add_argument("--download", action="store_true",
                   help="Volver a descargar all.min.json a data/obdex aunque ya exista")
    q.add_argument("--lang", choices=("en", "de"), default="en", help="Idioma de los textos de OBDex (default en)")
    q = ox.add_parser("dtc", parents=[common], help="Ficha de uno o más DTCs (con varios: detecta vínculos)")
    q.add_argument("codes", nargs="+", metavar="CÓDIGO")
    q = ox.add_parser("pid", parents=[common], help="Metadatos de una PID; con --raw evalúa su fórmula")
    q.add_argument("pid", metavar="HEX", help="'010C' (o '0C' = Mode 01)")
    q.add_argument("--raw", metavar="BYTES", help="Bytes de datos sin el eco 41 xx, p. ej. '1A F8'")
    q = ox.add_parser("search", parents=[common], help="Buscar DTCs por texto del título")
    q.add_argument("text", nargs="+", metavar="TEXTO")
    q.add_argument("--limit", type=int, default=20)
    ox.add_parser("stats", parents=[common], help="Contenido de la base local OBDex")
    p = sub.add_parser("nhtsa", parents=[common], help="Recalls, quejas y TSBs públicos de NHTSA (pistas, con caché)")
    nh = p.add_subparsers(dest="nhtsa_action", required=True, metavar="ACCIÓN")
    q = nh.add_parser("lookup", parents=[common], help="Resumen acotado por año/marca/modelo (o VIN)")
    q.add_argument("--year", type=int)
    q.add_argument("--make", dest="make_name")
    q.add_argument("--model", dest="model_name")
    q.add_argument("--vin", help="Usa año/marca/modelo del VIN (perfil guardado o vPIC)")
    q.add_argument("--dtc", nargs="*", metavar="CÓDIGO", help="Prioriza lo relacionado con estos DTCs")
    q.add_argument("--limit", type=int, default=5, help="Máximo de ítems por categoría (default 5)")
    q.add_argument("--refresh", action="store_true", help="Ignorar la caché y volver a consultar")
    q = nh.add_parser("import-tsbs", parents=[common],
                      help="Importar comunicaciones del fabricante (TSBs) desde los archivos masivos de NHTSA")
    q.add_argument("--path", help="TSBS_RECEIVED_*.zip o .txt ya descargado")
    q.add_argument("--period", action="append", metavar="AAAA-AAAA", help="Quinquenio a descargar (repetible)")
    q.add_argument("--year", type=int, help="Año modelo: descarga los quinquenios que lo cubren")
    q.add_argument("--make", action="append", help="Marca a conservar (repetible), p. ej. HYUNDAI")
    q.add_argument("--model", action="append", help="Modelo a conservar (repetible)")
    q.add_argument("--all-makes", action="store_true", help="Importar todas las marcas de todos los quinquenios publicados (1995 en adelante; base mucho más grande)")
    q.add_argument("--download", action="store_true", help="Volver a descargar los archivos aunque estén en data/nhtsa")
    nh.add_parser("stats", parents=[common], help="TSBs importados y consultas en caché")
    p = sub.add_parser("monitors", parents=[common],
                       help="Pruebas de automonitoreo (Mode 06): fallos incipientes antes de que se encienda la MIL")
    p.add_argument("--alerts", action="store_true", help="Mostrar sólo fallas y pruebas cerca del límite")
    p.add_argument("--no-save", action="store_true", help="No guardar la lectura en el historial")
    p = sub.add_parser("monitor", parents=[common], help="Grabación de sesión de telemetría")
    p.add_argument("--mode", choices=("parked", "driving"), default="parked")
    p.add_argument("--duration", type=float, default=0.0, metavar="S", help="Detener tras S segundos (0 = manual)")
    p.add_argument("--profile", metavar="NOMBRE|auto", help="Muestrear también los DIDs Mode 22 de un perfil")
    p = sub.add_parser("odometer", parents=[common], help="Odómetro (01A6 o estimado)")
    p.add_argument("--calibrate", type=float, metavar="KM", help="Km que marca el tablero ahora (calibra la base)")
    p = sub.add_parser("config", parents=[common], help="Proveedor de IA, API keys y estado")
    mx = p.add_mutually_exclusive_group()
    mx.add_argument("--set-provider", metavar="claude|deepseek|kimi", help="Elegir el proveedor del copiloto")
    for name in AI_PROVIDERS:
        label = PROVIDER_DEFAULTS[name].label
        mx.add_argument(f"--set-{name}-key", nargs="?", const="", metavar="KEY",
                        help=f"Guardar la API key de {label} (sin valor: se pide de forma oculta)")
        mx.add_argument(f"--clear-{name}-key", action="store_true", help=f"Eliminar la API key de {label}")
    mx.add_argument("--status", action="store_true", help="Mostrar estado de los tres proveedores (default)")
    ep = p.add_argument_group("endpoint por proveedor (default: el activo, o --provider)")
    ep.add_argument("--provider", choices=AI_PROVIDERS, help="Proveedor al que aplican --set-model/--set-base-url")
    ep.add_argument("--set-model", metavar="MODELO", help="Modelo a usar (vacío = default de config.py)")
    ep.add_argument("--set-base-url", metavar="URL", help="Endpoint base de la API (https://…)")
    ep.add_argument("--reset-endpoint", action="store_true", help="Volver al modelo y endpoint por defecto")
    sub.add_parser("ports", parents=[common], help="Listar puertos serie detectados")
    p = sub.add_parser("sessions", parents=[common], help="Listar sesiones grabadas")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--delete", "--borrar", nargs="+", metavar="ID",
                   help="Borrar sesiones: 3 · 3 5 8 · 3,5 · 3-7 (pide confirmación)")
    p.add_argument("--yes", "-y", action="store_true", help="No pedir confirmación al borrar")

    # --- Fase 2 -------------------------------------------------------------------------
    source = argparse.ArgumentParser(add_help=False)
    sg = source.add_argument_group("origen de la telemetría")
    sx = sg.add_mutually_exclusive_group()
    sx.add_argument("--session", type=_session_arg, metavar="ID|last", help="Sesión grabada en SQLite")
    sx.add_argument("--live", type=float, metavar="S", help="Capturar ahora una ventana en vivo de S segundos")
    sg.add_argument("--mode", choices=("parked", "driving"), default="driving", help="Modo para --live")
    sg.add_argument("--window", type=float, metavar="S", help="Analizar sólo los últimos S segundos")
    sg.add_argument("--no-anonymize", action="store_true", help="Enviar el VIN completo (por defecto se enmascara)")
    sg.add_argument("--notes", default="auto", metavar="auto|none|ID,ID",
                    help="Notas del vehículo a adjuntar (default auto: fijadas + relevantes a DTCs/patrón)")
    sg.add_argument("--baseline", type=int, metavar="ID", help="Adjuntar la comparación con esta sesión baseline")
    sg.add_argument("--no-nhtsa", action="store_true",
                    help="No adjuntar antecedentes NHTSA (recalls, quejas, TSBs) al snapshot")
    ai = argparse.ArgumentParser(add_help=False)
    ag = ai.add_argument_group("copiloto IA")
    ag.add_argument("--provider", choices=AI_PROVIDERS,
                    help="Proveedor para esta ejecución (default: el guardado con config --set-provider)")
    ag.add_argument("--mock-ai", action="store_true",
                    help="Respuestas simuladas del proveedor elegido (sin API key, red ni tokens)")
    ag.add_argument("--simulate-offline", action="store_true", help="Simular falta de internet (prueba la cola)")

    p = sub.add_parser("snapshot", parents=[common, source], help="Generar el TelemetrySnapshot JSON")
    p.add_argument("--pretty", action="store_true", help="JSON indentado (por defecto compacto)")
    p.add_argument("--output", "-o", metavar="ARCHIVO", help="Escribir a un archivo en vez de stdout")
    sub.add_parser("metrics", parents=[common, source], help="Mostrar métricas derivadas de una sesión")
    p = sub.add_parser("analyze", parents=[common, source, ai], help="Diagnóstico con IA (tarjeta estructurada)")
    p.add_argument("--question", "-q", help="Síntoma o pregunta concreta para el análisis")
    p.add_argument("--show-snapshot", action="store_true", help="Mostrar el JSON enviado")
    p = sub.add_parser("chat", parents=[common, ai], help="Conversación de diagnóstico con seguimiento")
    p.add_argument("--session", type=_session_arg, metavar="ID|last", help="Sesión a analizar/retomar")
    p.add_argument("--conversation", type=int, metavar="ID", help="Retomar una conversación existente")
    p.add_argument("--question", "-q", help="Hacer una sola pregunta y salir")
    p.add_argument("--no-anonymize", action="store_true")
    p.add_argument("--list", action="store_true", help="Listar conversaciones")
    p.add_argument("--obd", action="store_true",
                   help="Permitir que la IA pida lecturas al auto (con --port o --mock); cada una pide tu autorización")
    p.add_argument("--image", "--foto", dest="images", action="append", default=[], metavar="FOTO",
                   help="Adjuntar una foto (JPEG/PNG/WebP) a la pregunta; se guarda en el caso activo. Repetible")
    p.add_argument("text", nargs="?", metavar="PREGUNTA", help="Pregunta (igual que --question)")
    p = sub.add_parser("queue", parents=[common, ai], help="Cola offline de consultas al copiloto")
    qx = p.add_mutually_exclusive_group()
    qx.add_argument("--list", action="store_true", help="Listar trabajos (default)")
    qx.add_argument("--flush", action="store_true", help="Procesar los trabajos pendientes")

    # --- Fase 3 -------------------------------------------------------------------------
    p = sub.add_parser("ui", parents=[common, ai], help="Abrir la aplicación de escritorio (PySide6)")
    p.add_argument("--mode", choices=("parked", "driving"), default="parked", help="Vista/modo inicial")
    p.add_argument("--profile", metavar="NOMBRE|auto", default="auto",
                   help="Perfil de DIDs a muestrear al conectar (default auto; 'none' para desactivar)")

    p = sub.add_parser("desktop", parents=[common], help="Lanzador de Ubuntu (.desktop + icono)")
    dx = p.add_mutually_exclusive_group()
    dx.add_argument("--install", action="store_true", help="Instalar en ~/.local/share (default)")
    dx.add_argument("--uninstall", action="store_true", help="Quitar el lanzador y los iconos")
    dx.add_argument("--print", action="store_true", help="Sólo mostrar el .desktop que se instalaría")
    p.add_argument("--no-png", action="store_true", help="Instalar sólo el icono SVG (sin PNG 48…512)")
    p.add_argument("--launch-args", default="", metavar="'ARGS'",
                   help="Argumentos extra de `vektor ui` en el lanzador, p.ej. '--provider deepseek'")

    # --- Fase 4 -------------------------------------------------------------------------
    p = sub.add_parser("profiles", parents=[common], help="Perfiles declarativos de DIDs / módulos")
    px = p.add_mutually_exclusive_group()
    px.add_argument("--list", action="store_true", help="Listar perfiles cargados (default)")
    px.add_argument("--validate", metavar="ARCHIVO", help="Validar un perfil YAML/JSON sin instalarlo")
    px.add_argument("--install", metavar="ARCHIVO", help="Validar y copiar a ~/.config/vektor-obd/profiles")
    px.add_argument("--show", metavar="NOMBRE", help="Ver módulos y DIDs de un perfil")
    px.add_argument("--match", action="store_true", help="Conectar y ver qué perfiles aplican al vehículo")

    p = sub.add_parser("dids", parents=[common], help="Leer DIDs Mode 22 de módulos según un perfil")
    p.add_argument("--profile", default="auto", metavar="NOMBRE|auto")
    p.add_argument("--only", metavar="KEY,KEY", help="Sólo estos DIDs (keys del perfil)")
    p.add_argument("--watch", type=float, metavar="S", help="Repetir cada S segundos hasta Ctrl+C")
    p.add_argument("--no-save", action="store_true", help="No guardar en extended_readings")
    p.add_argument("--raw", nargs=3, metavar=("TX", "RX", "HEX"),
                   help="Petición manual de sólo lectura, p.ej. --raw 7E1 7E9 221101")

    p = sub.add_parser("can", parents=[common], help="Monitor del bus CAN (ATMA) con filtros")
    p.add_argument("--filter", default="", metavar="IDS|RANGO",
                   help="'7E8', '0C9,1A0', '700-7FF' o comodín '7EX' (default: todo el bus)")
    p.add_argument("--duration", type=float, default=10.0, metavar="S", help="Duración máxima (default 10, tope 120)")
    p.add_argument("--max-frames", type=int, default=20_000, help="Tamaño del ring buffer (default 20000)")
    p.add_argument("--save", action="store_true", help="Guardar la captura en SQLite (can_captures)")
    p.add_argument("--note", help="Nota para la captura guardada")
    p.add_argument("--csv", metavar="ARCHIVO", help="Exportar tramas a CSV")
    p.add_argument("--candump", metavar="ARCHIVO", help="Exportar en formato candump -l (can-utils/SavvyCAN)")
    p.add_argument("--list", action="store_true", help="Listar capturas guardadas")
    p.add_argument("--export", type=int, metavar="ID", help="Exportar una captura guardada (con --csv/--candump)")

    p = sub.add_parser("notes", parents=[common], help="Notas técnicas, mediciones y recalls por vehículo")
    vg = p.add_argument_group("vehículo (default: el de la última sesión)")
    vg.add_argument("--vin")
    vg.add_argument("--make")
    vg.add_argument("--model")
    vg.add_argument("--year", type=int)
    nx = p.add_mutually_exclusive_group()
    nx.add_argument("--list", action="store_true", help="Listar notas del vehículo (default)")
    nx.add_argument("--add", metavar="TÍTULO", help="Nueva nota")
    nx.add_argument("--file", metavar="RUTA", help="Registrar un manual/procedimiento local")
    nx.add_argument("--search", metavar="TEXTO", help="Búsqueda de texto completo (FTS5)")
    nx.add_argument("--delete", type=int, metavar="ID")
    nx.add_argument("--pin", type=int, metavar="ID", help="Fijar: siempre se adjunta al análisis")
    nx.add_argument("--unpin", type=int, metavar="ID")
    nx.add_argument("--recalls", action="store_true", help="Descargar recalls públicos de NHTSA")
    nx.add_argument("--context", action="store_true", help="Ver qué notas se adjuntarían al snapshot")
    p.add_argument("--body", default="", help="Texto de la nota")
    p.add_argument("--category", default="note",
                   choices=("note", "measurement", "procedure", "repair", "pinout", "file", "bulletin"))
    p.add_argument("--value", type=float, help="Valor medido (con --category measurement)")
    p.add_argument("--unit")
    p.add_argument("--tag", action="append", default=[], help="Etiqueta (repetible)")
    p.add_argument("--pinned", action="store_true", help="Con --add: fijar la nota (siempre se adjunta)")
    p.add_argument("--scope", choices=("vin", "model"), default="vin",
                   help="vin = sólo este auto; model = toda la familia año/marca/modelo")

    p = sub.add_parser("compare", parents=[common, ai], help="Comparar dos sesiones (baseline vs. prueba)")
    p.add_argument("baseline", type=_session_arg, help="Sesión baseline (antes)")
    p.add_argument("test", type=_session_arg, help="Sesión de prueba (después)")
    p.add_argument("--export", "-o", metavar="ARCHIVO", help="Exportar a .json, .csv o .md")
    p.add_argument("--analyze", action="store_true", help="Pedir a Claude que valide si la reparación funcionó")
    p.add_argument("--question", "-q", help="Contexto de la reparación para Claude")
    p.add_argument("--no-anonymize", action="store_true")

    p = sub.add_parser("export", parents=[common], help="Exportar una sesión a CSV/JSON/Markdown")
    p.add_argument("session", type=_session_arg)
    p.add_argument("--output", "-o", required=True, metavar="ARCHIVO", help="Destino .csv, .json o .md")
    cli_ownership.add_parsers(sub, common)
    cli_cases.add_parsers(sub, common)
    return parser


COMMANDS = {
    "scan": cmd_scan, "info": cmd_info, "pids": cmd_pids, "dtcs": cmd_dtcs, "monitor": cmd_monitor,
    "monitors": cmd_monitors, "nhtsa": cmd_nhtsa, "obdex": cmd_obdex, "odometer": cmd_odometer, "config": cmd_config, "ports": cmd_ports, "sessions": cmd_sessions,
    "ui": cmd_ui, "snapshot": cmd_snapshot, "metrics": cmd_metrics, "analyze": cmd_analyze, "chat": cmd_chat,
    "queue": cmd_queue, "desktop": cmd_desktop, "profiles": cmd_profiles, "dids": cmd_dids, "can": cmd_can, "notes": cmd_notes,
    "compare": cmd_compare, "export": cmd_export, **cli_ownership.COMMANDS, **cli_cases.COMMANDS,
}


def _error(title: str, message: str) -> None:
    err_console.print(Panel(message, title=title, border_style="red"))


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(message)s",
        handlers=[RichHandler(console=err_console, show_path=False, rich_tracebacks=True)],
    )
    try:
        cfg = load_config(args.db, args.baud)
    except ValueError as exc:
        _error("Configuración inválida", str(exc))
        return 2
    db = Database(cfg.db_path)
    # La CLI sigue en español; el idioma elegido aplica a las respuestas de la IA y al reporte PDF.
    set_language(language_from_env_or(SettingsService(db, cfg.keyring_service).get(LANGUAGE_SETTING)))
    try:
        orphans = db.close_orphan_sessions()
        if orphans:
            log.warning("%d sesión(es) abiertas de una ejecución anterior se marcaron como 'interrupted'", orphans)
        return COMMANDS[args.command](args, cfg, db)
    except PortPermissionError as exc:
        _error("Permiso denegado en el puerto serie", str(exc))
    except PortBusyError as exc:
        _error("Puerto ocupado", str(exc))
    except AdapterNotFoundError as exc:
        _error("Adaptador no encontrado", str(exc))
    except UnableToConnectError as exc:
        _error("La ECU no responde", f"{exc}\n• Gira la llave a ON (o enciende el motor).\n"
               "• Verifica que el vLinker esté bien insertado en el conector OBD-II.")
    except TransportDisconnectedError as exc:
        _error("Adaptador desconectado", str(exc))
    except TransportTimeoutError as exc:
        _error("Sin respuesta del adaptador", f"{exc}\nRespuesta parcial: {exc.partial!r}\n"
               "• ¿Baudrate correcto? El vLinker FS USB usa 115200 por defecto.")
    except NHTSAError as exc:
        _error("NHTSA", str(exc))
    except OBDexImportError as exc:
        _error("No se pudo importar OBDex", str(exc))
    except ClearDTCError as exc:
        _error("La ECU no borró los códigos", str(exc))
    except (NoDataError, ISOTPError, AdapterError, OBDError) as exc:
        _error("Error OBD", str(exc))
    except TransportError as exc:
        _error("Error de transporte", str(exc))
    except SnapshotError as exc:
        _error("No se pudo construir el snapshot", str(exc))
    except ProfileError as exc:
        _error("Perfil de DIDs inválido", str(exc))
    except KnowledgeError as exc:
        _error("Base de conocimiento", str(exc))
    except ComparisonError as exc:
        _error("Comparación de sesiones", str(exc))
    except ValueError as exc:
        _error("Parámetro inválido", str(exc))
    except KeyboardInterrupt:
        err_console.print("[dim]Interrumpido.[/dim]")
        return 130
    finally:
        db.close()
    return 1


if __name__ == "__main__":
    sys.exit(main())
