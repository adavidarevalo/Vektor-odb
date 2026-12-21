"""Comandos de casos de taller: `vektor case list | show | new | save | switch | photo`.

Comparten el caso ACTIVO con la app de escritorio (tabla settings). `case save` y `case switch` no
necesitan el adaptador: el punto de control usa la última revisión de códigos y la última sesión
grabada del VIN. Las fotos se adjuntan al chat con `vektor chat --image FOTO "pregunta"`.
"""

from __future__ import annotations

import argparse
from typing import Any

from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table

from .config import AppConfig
from .models.workshop_case import CASE_STATUS_LABELS, CaseCheckpoint, CaseState, DiagnosticCase
from .services.case_manager import CaseError, CaseManager, checkpoint_from
from .services.media_service import MediaError, MediaService, media_root
from .storage.database import Database

console = Console()


def _case_row(case: DiagnosticCase, active_id: int | None) -> list[str]:
    mark = "▶ " if case.id == active_id else ""
    dtcs = str(case.checkpoint.dtc_count) if case.checkpoint is not None else "—"
    return [f"{mark}#{case.id}", case.vehicle_name or case.title or "—", case.vin or "—", case.plate or "",
            case.customer or "", CASE_STATUS_LABELS[case.status], dtcs,
            case.updated_at.astimezone().strftime("%Y-%m-%d %H:%M")]


def _cases_table(cases: list[DiagnosticCase], active_id: int | None, title: str) -> Table:
    table = Table(title=title)
    for column in ("Caso", "Vehículo", "VIN", "Placa", "Cliente", "Estado", "Códigos", "Actualizado"):
        table.add_column(column)
    for case in cases:
        table.add_row(*_case_row(case, active_id))
    return table


def _stored_checkpoint(db: Database, case: DiagnosticCase) -> CaseCheckpoint:
    """Punto de control sin adaptador: última revisión de códigos del VIN y última sesión del caso."""
    sessions = db.case_session_ids(case.id)
    dtcs: list[str] = []
    mil: bool | None = None
    odometer: float | None = None
    if case.vin:
        checks = db.diagnostic_checks(case.vin, limit=1)
        if checks:
            dtcs = [str(d.get("code")) for d in checks[-1]["dtcs"] if d.get("code")]
            mil, odometer = checks[-1]["mil_on"], checks[-1]["odometer_km"]
    return checkpoint_from(dtcs=dtcs, mil_on=mil, odometer_km=odometer,
                           session_id=sessions[-1] if sessions else None)


def print_state(state: CaseState, media: MediaService) -> None:
    case = state.case
    lines = [f"[bold]{case.label}[/bold]", f"Estado: {CASE_STATUS_LABELS[case.status]}"]
    if case.vin:
        lines.append(f"VIN: {case.vin}")
    if case.checkpoint is not None:
        cp = case.checkpoint
        lines.append(f"Punto de control: {cp.saved_at.astimezone():%Y-%m-%d %H:%M} · "
                     f"códigos: {', '.join(cp.dtcs) or 'ninguno'}"
                     + (f" · sesión #{cp.session_id}" if cp.session_id else ""))
    lines.append(f"Sesiones grabadas: {', '.join(f'#{s}' for s in state.session_ids) or 'ninguna'}")
    console.print(Panel("\n".join(lines), title=f"Caso #{case.id}", border_style="cyan"))
    if case.notes.strip():
        console.print(Panel(case.notes.strip(), title="Notas del taller", border_style="dim"))
    for conversation in state.conversations:
        record = conversation.conversation
        console.print(f"[bold]Conversación #{record.id}[/bold] · {record.title} · {record.model}")
        for message in conversation.messages:
            who = "Tú" if message.role == "user" else "IA"
            text = message.text if message.kind != "analysis" else "(tarjeta de diagnóstico)"
            photos = conversation.attachments.get(message.id or -1, [])
            suffix = f"  [dim]📎 {len(photos)} foto(s)[/dim]" if photos else ""
            console.print(f"  [cyan]{who}:[/cyan] {text[:300]}{'…' if len(text) > 300 else ''}{suffix}")
    if state.pending_attachments:
        console.print(f"[yellow]{len(state.pending_attachments)} foto(s) guardada(s) sin enviar a la IA:[/yellow]")
        for attachment in state.pending_attachments:
            console.print(f"  #{attachment.id} {media.resolve(attachment.file_path)}")


def cmd_case(args: argparse.Namespace, cfg: AppConfig, db: Database) -> int:
    cases = CaseManager(db)
    media = MediaService(db, media_root(cfg.data_dir))
    action = args.case_action or "list"
    try:
        if action == "list":
            query, limit = getattr(args, "query", None), getattr(args, "limit", 30)
            found = cases.find(query) if query else cases.list_recent_cases(limit, getattr(args, "all", False))
            console.print(_cases_table(found, cases.active_case_id, "Casos de taller"))
            if not found:
                console.print("[dim]Sin casos. Se crean solos al conectar un auto, o con «vektor case new».[/dim]")
            return 0
        if action == "show":
            case_id = args.id or cases.active_case_id
            if case_id is None:
                console.print("[yellow]No hay caso activo. Usa «vektor case list» y «vektor case switch N».[/yellow]")
                return 1
            print_state(cases.restore_case_state(case_id), media)
            return 0
        if action == "new":
            current = cases.active_case()
            if current is not None:
                cases.save_and_close_current(_stored_checkpoint(db, current))
            case, created = cases.open_or_create(vin=args.vin, plate=args.plate, customer=args.customer,
                                                 title=args.title or "")
            console.print(f"[green]Caso #{case.id} {'abierto' if created else 'retomado (ya existía para ese auto)'}"
                          f"[/green] ({case.label})."
                          + (f" El caso #{current.id} quedó en pausa." if current is not None else ""))
            return 0
        if action == "save":
            current = cases.active_case()
            if current is None:
                console.print("[yellow]No hay caso activo que guardar.[/yellow]")
                return 1
            if args.notes is not None:
                cases.update_notes(current.id, args.notes)
            saved = cases.save_and_close_current(_stored_checkpoint(db, current),
                                                 "resolved" if args.resolved else "paused")
            assert saved is not None
            console.print(f"[green]Caso #{saved.id} guardado[/green] ({CASE_STATUS_LABELS[saved.status]}). "
                          "Ya puedes desconectar el vLinker e ir al otro auto.")
            return 0
        if action == "switch":
            current = cases.active_case()
            checkpoint = _stored_checkpoint(db, current) if current is not None else None
            state = cases.switch_to_vehicle(args.target, checkpoint)
            if current is not None and current.id != state.case.id:
                console.print(f"[dim]Caso #{current.id} guardado en pausa.[/dim]")
            console.print(f"[green]Caso #{state.case.id} activo.[/green]")
            print_state(state, media)
            return 0
        if action == "merge":
            merged = cases.merge_into(args.source, args.target)
            console.print(f"[green]Caso #{args.source} unido al #{merged.id}[/green] ({merged.label}): sesiones, "
                          "chat, fotos y notas quedaron en un solo caso.")
            return 0
        if action == "photo":
            case = cases.ensure_active()
            for path in args.paths:
                attachment = media.store_file(case.id, path, args.caption or "")
                console.print(f"[green]Foto #{attachment.id} guardada en el caso #{case.id}[/green] "
                              f"({attachment.width}×{attachment.height}, {attachment.size_bytes / 1024:,.0f} KB). "
                              "Se enviará con la próxima pregunta del chat.")
            return 0
    except (CaseError, MediaError) as exc:
        console.print(Panel(str(exc), title="Caso de taller", border_style="red"))
        return 2
    raise ValueError(action)


def print_notices(notices: list[str]) -> None:
    for notice in notices:
        console.print(Panel(Markdown(notice), title="Aviso", border_style="yellow"))


def add_parsers(sub: Any, common: argparse.ArgumentParser) -> None:
    p = sub.add_parser("case", parents=[common], help="Casos de taller: guardar y cambiar de carro")
    cs = p.add_subparsers(dest="case_action", metavar="ACCIÓN")
    lp = cs.add_parser("list", parents=[common], help="Casos recientes (o buscar por VIN, placa o cliente)")
    lp.add_argument("query", nargs="?", help="Texto a buscar")
    lp.add_argument("--all", action="store_true", help="Incluir los resueltos")
    lp.add_argument("--limit", type=int, default=30)
    sp = cs.add_parser("show", parents=[common], help="Ver el caso activo (o otro) con su chat y fotos")
    sp.add_argument("id", nargs="?", type=int)
    np_ = cs.add_parser("new", parents=[common], help="Pausar el caso activo y abrir uno nuevo")
    np_.add_argument("--vin")
    np_.add_argument("--plate", "--placa", dest="plate")
    np_.add_argument("--customer", "--cliente", dest="customer")
    np_.add_argument("--title", "--motivo", dest="title")
    vp = cs.add_parser("save", parents=[common], help="Guardar el caso activo (punto de control) para ir a otro auto")
    vp.add_argument("--resolved", "--resuelto", dest="resolved", action="store_true", help="Marcarlo resuelto")
    vp.add_argument("--notes", "--notas", dest="notes", help="Reemplazar las notas del taller")
    wp = cs.add_parser("switch", parents=[common], help="Guardar el activo y abrir otro: número de caso, VIN, placa o cliente")
    wp.add_argument("target", metavar="ID|VIN|PLACA|CLIENTE")
    mp = cs.add_parser("merge", parents=[common], help="Unir dos casos del mismo auto (el primero se borra)")
    mp.add_argument("source", type=int, metavar="DE", help="Caso que se une y desaparece")
    mp.add_argument("target", type=int, metavar="EN", help="Caso que se conserva")
    fp = cs.add_parser("photo", parents=[common], help="Guardar fotos en el caso activo (se envían con la próxima pregunta)")
    fp.add_argument("paths", nargs="+", metavar="FOTO")
    fp.add_argument("--caption", "--nota", dest="caption")


COMMANDS = {"case": cmd_case}
