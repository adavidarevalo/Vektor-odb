"""Tracking of codes and monitors between one check and the next.

Each time the app reads the codes (on connect, on "Releer", on clearing or on scanning modules)
it stores a "check" in ``diagnostic_checks``. By comparing them it warns about:

* a NEW code compared with the previous check of the same type;
* a code that CAME BACK after being cleared (the fault was not solved);
* codes that no longer appear (solved or cleared);
* emission monitors that do not finish after several checks (it will not pass inspection);
* the check engine light having come on.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from ..obd.module_scan import STATE_LABELS, ModuleScanResult
from ..storage.database import Database
from .diagnostics import DiagnosticReport

AlertLevel = Literal["crit", "warn", "info"]
Source = Literal["connect", "refresh", "clear", "module_scan", "module_clear"]

MONITOR_STUCK_CHECKS = 3          # consecutive checks with the monitor incomplete
MONITOR_STUCK_KM = 150.0          # …or this distance since the clear without completing


@dataclass(frozen=True)
class HistoryAlert:
    level: AlertLevel
    kind: Literal["new", "returned", "resolved", "monitor", "mil"]
    text: str
    codes: tuple[str, ...] = ()


def report_dtcs(report: DiagnosticReport) -> list[dict[str, Any]]:
    return [{"code": d.code, "kind": d.kind, "module": "motor"} for d in report.all_dtcs]


def scan_dtcs(result: ModuleScanResult) -> list[dict[str, Any]]:
    """Codes from a module scan (and, as a separate entry, the modules that could not be read)."""
    return [{"code": d.code, "label": d.label, "kind": "module", "module": m.name, "address": m.tx,
             "state": STATE_LABELS[d.state], "lamp": d.lamp} for m, d in result.dtcs]


def record_check(db: Database, vin: str | None, source: Source, dtcs: Sequence[dict[str, Any]],
                 report: DiagnosticReport | None = None, odometer_km: float | None = None,
                 ts: datetime | None = None, unread_modules: Sequence[str] = ()) -> int | None:
    """Store a check. ``incomplete`` holds the monitors not completed or, for a module scan,
    the modules that could not be read."""
    if not vin:
        return None
    readiness = report.readiness if report is not None else None
    incomplete = [m.name for m in readiness.incomplete] if readiness is not None else list(unread_modules)
    mil = readiness.mil_on if readiness is not None else None
    return db.add_diagnostic_check(vin, source, dtcs, incomplete, mil, odometer_km, ts)


def _codes(check: dict[str, Any]) -> set[str]:
    return {d["code"] for d in check["dtcs"]}


def _scope(check: dict[str, Any]) -> str:
    return "modules" if check["source"] in ("module_scan", "module_clear") else "engine"


def clear_dtcs(module: str, address: str, codes: Sequence[str]) -> list[dict[str, Any]]:
    """Codes cleared from ONE module, for the "module_clear" check."""
    return [{"code": code.split("-")[0], "label": code, "kind": "module", "module": module, "address": address}
            for code in codes]


_CLEARS = ("clear", "module_clear")


def analyze(checks: Sequence[dict[str, Any]]) -> list[HistoryAlert]:
    """Alerts for the most recent check of each type (engine and modules), most to least serious."""
    alerts: list[HistoryAlert] = []
    for scope in ("engine", "modules"):
        own = [c for c in checks if c["source"] not in _CLEARS and _scope(c) == scope]
        if not own:
            continue
        latest = own[-1]
        current = _codes(latest)
        previous = own[-2] if len(own) >= 2 else None
        # Clearing (Mode 04) only affects the engine/transmission; a module clear (14), only that module.
        kind = "clear" if scope == "engine" else "module_clear"
        clears = [c for c in checks if c["source"] == kind and c["ts"] <= latest["ts"]]
        last_clear = clears[-1] if clears else None
        where = "en los módulos" if scope == "modules" else ""

        returned: set[str] = set()
        if scope == "engine" and last_clear is not None:
            before = set().union(*(_codes(c) for c in own if c["ts"] < last_clear["ts"])) if own else set()
            returned = current & before
        elif scope == "modules" and clears:
            # What the last clear of each module erased and the most recent scan shows again.
            last_by_address: dict[Any, set[str]] = {}
            for c in clears:
                for address in {d.get("address") for d in c["dtcs"]}:
                    last_by_address[address] = {d["code"] for d in c["dtcs"] if d.get("address") == address}
            returned = {d["code"] for d in latest["dtcs"] if d["code"] in last_by_address.get(d.get("address"), set())}
        if returned:
            alerts.append(HistoryAlert(
                "crit", "returned",
                f"Volvió después de borrarlo {where}: {', '.join(sorted(returned))}. La falla no está "
                "resuelta: borrar el código sólo apagó el aviso.".replace(" :", ":"), tuple(sorted(returned))))
        if previous is not None:
            new = current - _codes(previous) - returned
            if new:
                alerts.append(HistoryAlert("crit", "new", f"Código nuevo desde la revisión anterior {where}: "
                                           f"{', '.join(sorted(new))}".replace("  ", " "), tuple(sorted(new))))
            gone = _codes(previous) - current
            if scope == "modules":
                gone -= {d["code"] for c in clears if c["ts"] > previous["ts"] for d in c["dtcs"]}
            if gone and not (scope == "engine" and last_clear is not None and previous["ts"] < last_clear["ts"]):
                alerts.append(HistoryAlert("info", "resolved", f"Ya no aparece {where}: {', '.join(sorted(gone))}"
                                           .replace("  ", " "), tuple(sorted(gone))))
            if scope == "engine" and latest["mil_on"] and previous["mil_on"] is False:
                alerts.append(HistoryAlert("crit", "mil", "Se encendió el testigo check engine desde la revisión "
                                                          "anterior"))

        if scope == "engine" and latest["incomplete"]:
            since = [c for c in own if last_clear is None or c["ts"] > last_clear["ts"]]
            stuck: list[str] = []
            for name in latest["incomplete"]:
                streak = 0
                for check in reversed(since):
                    if name not in check["incomplete"]:
                        break
                    streak += 1
                km = None
                first = since[-streak] if streak else None
                if first is not None and first["odometer_km"] is not None and latest["odometer_km"] is not None:
                    km = latest["odometer_km"] - first["odometer_km"]
                if streak >= MONITOR_STUCK_CHECKS or (km is not None and km >= MONITOR_STUCK_KM):
                    stuck.append(name + (f" ({km:.0f} km)" if km else f" ({streak} revisiones)"))
            if stuck:
                alerts.append(HistoryAlert(
                    "warn", "monitor", "Monitores que no terminan: " + ", ".join(stuck) + ". Haz un ciclo de "
                    "manejo completo (ciudad + carretera); si siguen igual, algo impide la prueba y no pasaría "
                    "la verificación."))
    order = {"crit": 0, "warn": 1, "info": 2}
    return sorted(alerts, key=lambda a: order[a.level])


def history_alerts(db: Database, vin: str | None) -> list[HistoryAlert]:
    return analyze(db.diagnostic_checks(vin)) if vin else []


def timeline(db: Database, vin: str, limit: int = 30) -> list[dict[str, Any]]:
    """Recent checks, newest first (for tables and the PDF)."""
    return list(reversed(db.diagnostic_checks(vin, limit)))
