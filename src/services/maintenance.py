"""Mantenimiento por kilometraje y tiempo: «te toca el cambio de aceite en 500 km».

Los intervalos por defecto son GENÉRICOS para un auto de gasolina en uso normal; cada quien los ajusta
a su manual del propietario (uso severo: tráfico pesado, polvo, viajes cortos ⇒ intervalos más cortos).
El kilometraje actual sale del odómetro que lee la app (01A6 o la estimación calibrada) o se escribe a
mano al registrar un servicio.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from ..storage.database import Database

DueState = Literal["vencido", "pronto", "ok", "sin_datos"]

# (tipo, nombre, cada km, cada meses)
DEFAULT_PLAN: tuple[tuple[str, str, float | None, int | None], ...] = (
    ("aceite", "Cambio de aceite y filtro", 8000, 6),
    ("filtro_aire", "Filtro de aire del motor", 24000, 24),
    ("filtro_cabina", "Filtro de aire de cabina (A/C)", 15000, 12),
    ("rotacion_llantas", "Rotación y presión de llantas", 10000, 12),
    ("frenos", "Revisión de frenos (balatas y discos)", 20000, 12),
    ("liquido_frenos", "Cambio de líquido de frenos", None, 24),
    ("bujias", "Bujías", 100000, None),
    ("bateria", "Prueba de batería y bornes", None, 12),
)
SOON_KM = 1000.0
SOON_DAYS = 30


@dataclass(frozen=True)
class MaintenanceStatus:
    item_id: int
    kind: str
    label: str
    interval_km: float | None
    interval_months: int | None
    last_km: float | None
    last_date: datetime | None
    km_left: float | None
    days_left: int | None
    state: DueState

    @property
    def text(self) -> str:
        if self.state == "sin_datos":
            return "Registra cuándo se hizo la última vez"
        parts = []
        if self.km_left is not None:
            parts.append(f"vencido hace {-self.km_left:,.0f} km" if self.km_left < 0
                         else f"te toca en {self.km_left:,.0f} km")
        if self.days_left is not None:
            parts.append(f"venció hace {-self.days_left} días" if self.days_left < 0
                         else f"en {self.days_left} días")
        return " · ".join(parts).replace(",", ".")


def _months_between(start: datetime, months: int) -> datetime:
    month = start.month - 1 + months
    year = start.year + month // 12
    month = month % 12 + 1
    day = min(start.day, calendar.monthrange(year, month)[1])
    return start.replace(year=year, month=month, day=day)


def evaluate(item: dict[str, Any], current_km: float | None, now: datetime | None = None) -> MaintenanceStatus:
    now = now or datetime.now(UTC)
    interval_km = item.get("interval_km")
    interval_months = item.get("interval_months")
    last_km = item.get("last_km")
    raw_date = item.get("last_date")
    last_date = datetime.fromisoformat(str(raw_date)) if raw_date else None
    if last_date is not None and last_date.tzinfo is None:
        last_date = last_date.replace(tzinfo=UTC)

    km_left: float | None = None
    if isinstance(interval_km, (int, float)) and isinstance(last_km, (int, float)) and current_km is not None:
        km_left = round(float(last_km) + float(interval_km) - current_km, 0)
    days_left: int | None = None
    if isinstance(interval_months, int) and last_date is not None:
        days_left = (_months_between(last_date, interval_months) - now).days

    state: DueState
    if km_left is None and days_left is None:
        state = "sin_datos"
    elif (km_left is not None and km_left < 0) or (days_left is not None and days_left < 0):
        state = "vencido"
    elif (km_left is not None and km_left <= SOON_KM) or (days_left is not None and days_left <= SOON_DAYS):
        state = "pronto"
    else:
        state = "ok"
    return MaintenanceStatus(int(item["id"]), str(item["kind"]), str(item["label"]),
                             float(interval_km) if isinstance(interval_km, (int, float)) else None,
                             interval_months if isinstance(interval_months, int) else None,
                             float(last_km) if isinstance(last_km, (int, float)) else None, last_date,
                             km_left, days_left, state)


_ORDER = {"vencido": 0, "pronto": 1, "sin_datos": 2, "ok": 3}


class MaintenanceService:
    def __init__(self, db: Database) -> None:
        self.db = db

    def ensure_plan(self, vin: str) -> None:
        """Crea el plan genérico la primera vez (no toca lo que el usuario ya ajustó)."""
        if self.db.maintenance_items(vin):
            return
        for kind, label, km, months in DEFAULT_PLAN:
            self.db.upsert_maintenance_item(vin, kind, label, km, months)

    def status(self, vin: str, current_km: float | None, now: datetime | None = None) -> list[MaintenanceStatus]:
        self.ensure_plan(vin)
        out = [evaluate(item, current_km, now) for item in self.db.maintenance_items(vin)]
        return sorted(out, key=lambda s: (_ORDER[s.state], s.km_left if s.km_left is not None else 1e12))

    def mark_done(self, item_id: int, km: float | None, when: datetime | None = None, notes: str | None = None) -> None:
        self.db.record_maintenance(item_id, km, when or datetime.now(UTC), notes)

    def set_interval(self, vin: str, kind: str, label: str, interval_km: float | None,
                     interval_months: int | None) -> int:
        return self.db.upsert_maintenance_item(vin, kind, label, interval_km, interval_months)

    def reminders(self, vin: str, current_km: float | None) -> list[MaintenanceStatus]:
        """Sólo lo vencido o próximo: para avisos al conectar."""
        return [s for s in self.status(vin, current_km) if s.state in ("vencido", "pronto")]
