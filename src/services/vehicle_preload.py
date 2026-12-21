"""Preloads reference data when a vehicle is detected: everything that is later queried without a network.

When a car is identified (VIN decoded to year/make/model) the following is left ready in SQLite:

1. **Full OBDex**: if the database only has the seed, ``data/obdex/all.min.json`` is imported (local, ~2 s).
2. **NHTSA recalls and complaints** for that year/make/model (two API queries, into the cache).
3. **TSBs of the make**: the ``data/nhtsa/TSBS_RECEIVED_*.zip`` files are imported filtering by make (~10 s per
   file). With a network, missing five-year files covering the model year are downloaded first.

Each step is idempotent: skipped if already done (full OBDex, that vehicle's cache, make imported).
So it can be called on every connection; it only works the first time a car (or a make) appears. With
``offline`` the network is not used: OBDex and local TSBs are imported anyway and NHTSA queries are skipped.
Only year, make and model are sent to NHTSA (never the VIN).
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from ..config import AppConfig, static_data_dir
from ..models.vehicle import VehicleProfile
from ..storage.database import Database
from .nhtsa_service import ALL_MAKES, NHTSAError, NHTSAService, _norm
from .obdex_importer import OBDexImportError, import_path

log = logging.getLogger(__name__)

FULL_OBDEX_MIN_DTCS = 1000          # the seed has ~60: fewer than this = the full dataset is missing
StepName = Literal["obdex", "recalls", "complaints", "tsbs"]
StepStatus = Literal["ok", "skipped", "unavailable", "error"]
Progress = Callable[[str], None]


@dataclass
class PreloadStep:
    name: StepName
    status: StepStatus
    detail: str = ""


@dataclass
class PreloadReport:
    vehicle: str
    steps: list[PreloadStep] = field(default_factory=list)
    elapsed_s: float = 0.0

    @property
    def did_work(self) -> bool:
        return any(s.status == "ok" for s in self.steps)

    @property
    def obdex_loaded(self) -> bool:
        return any(s.name == "obdex" and s.status == "ok" for s in self.steps)

    def summary(self) -> str:
        labels = {"obdex": "OBDex", "recalls": "recalls", "complaints": "quejas", "tsbs": "TSBs"}
        done = [f"{labels[s.name]} ({s.detail})" if s.detail else labels[s.name]
                for s in self.steps if s.status == "ok"]
        missing = [f"{labels[s.name]}: {s.detail}" for s in self.steps if s.status in ("unavailable", "error")]
        text = f"Datos precargados para {self.vehicle}: " + (", ".join(done) if done else "ya estaban al día")
        if missing:
            text += " · sin datos de " + "; ".join(missing)
        return text


def preload_enabled(simulated: bool) -> bool:
    """A simulated car is not a new car: no preload, except with VEKTOR_PRELOAD_MOCK=1 (tests)."""
    if os.environ.get("VEKTOR_NO_PRELOAD") == "1":
        return False
    return not simulated or os.environ.get("VEKTOR_PRELOAD_MOCK") == "1"


class VehiclePreloader:
    def __init__(self, db: Database, cfg: AppConfig, offline: bool = False, data_dir: Path | None = None,
                 nhtsa: NHTSAService | None = None) -> None:
        self._db = db
        self._offline = offline
        self._data = data_dir or static_data_dir()
        self._nhtsa = nhtsa or NHTSAService(db, recalls_url=cfg.nhtsa_recalls_url, timeout_s=cfg.http_timeout_s,
                                            offline=offline)

    # ------------------------------------------------------------------ what is missing
    def _obdex_needed(self) -> bool:
        return int(self._db.obdex_stats().get("dtcs", "0")) < FULL_OBDEX_MIN_DTCS and \
            (self._data / "obdex" / "all.min.json").is_file()

    @staticmethod
    def _identity(profile: VehicleProfile | None) -> tuple[str, str, int] | None:
        if profile is None or not (profile.year and profile.make and profile.model):
            return None
        return _norm(profile.make), _norm(profile.model), int(profile.year)

    def pending(self, profile: VehicleProfile | None) -> list[StepName]:
        """Steps that would do something (cheap: only SQLite and disk lookups)."""
        steps: list[StepName] = ["obdex"] if self._obdex_needed() else []
        ident = self._identity(profile)
        if ident is None:
            return steps
        make, model, year = ident
        if not self._offline:
            steps += [k for k in ("recalls", "complaints") if not self._db.nhtsa_cache_has(k, make, model, year)]
        imported = self._db.nhtsa_tsb_makes()
        if make not in imported and ALL_MAKES not in imported and (self._tsb_files() or not self._offline):
            steps.append("tsbs")
        return steps

    def _tsb_files(self) -> list[Path]:
        return sorted((self._data / "nhtsa").glob("TSBS_RECEIVED_*.zip"))

    # ------------------------------------------------------------------ preload
    def preload(self, profile: VehicleProfile | None, progress: Progress | None = None) -> PreloadReport:
        started = time.monotonic()
        say = progress or (lambda _msg: None)
        ident = self._identity(profile)
        report = PreloadReport(vehicle=f"{ident[2]} {ident[0]} {ident[1]}" if ident else "vehículo sin identificar")
        todo = self.pending(profile)

        if "obdex" in todo:
            say("Importando la base OBDex completa (data/obdex)…")
            try:
                result = import_path(self._db, self._data / "obdex" / "all.min.json")
                report.steps.append(PreloadStep("obdex", "ok", f"{result.dtcs:,} DTCs"))
            except OBDexImportError as exc:
                report.steps.append(PreloadStep("obdex", "error", str(exc)))

        if ident is None:
            report.elapsed_s = time.monotonic() - started
            return report
        make, model, year = ident

        for kind in ("recalls", "complaints"):
            if kind not in todo:
                continue
            say(f"Consultando {'recalls' if kind == 'recalls' else 'quejas'} de NHTSA para {report.vehicle}…")
            items, fetched = self._nhtsa.fetch(kind, make, model, year)
            if fetched.error and not items:
                report.steps.append(PreloadStep(kind, "unavailable", fetched.error))
            else:
                report.steps.append(PreloadStep(kind, "ok", str(len(items))))

        if "tsbs" in todo:
            report.steps.append(self._import_make_tsbs(make, year, say))

        report.elapsed_s = time.monotonic() - started
        log.info("%s (%.1f s)", report.summary(), report.elapsed_s)
        return report

    def _import_make_tsbs(self, make: str, year: int, say: Progress) -> PreloadStep:
        tsb_dir = self._data / "nhtsa"
        if not self._offline:
            for period in NHTSAService.periods_for(year):
                if (tsb_dir / f"TSBS_RECEIVED_{period}.zip").is_file():
                    continue
                say(f"Buscando TSBs {period} en NHTSA…")
                try:
                    self._nhtsa.download_tsbs(period, tsb_dir)
                except NHTSAError as exc:
                    log.info("%s", exc)          # e.g. five-year file not published yet: not an error
        files = self._tsb_files()
        if not files:
            return PreloadStep("tsbs", "unavailable", "no hay archivos en data/nhtsa")
        total = 0
        for file in files:
            say(f"Importando TSBs de {make} desde {file.name}…")
            total += self._nhtsa.import_tsbs(file, makes=[make])
        self._db.nhtsa_tsb_make_done(make, total, ", ".join(f.name for f in files))
        return PreloadStep("tsbs", "ok", f"{total:,} de {make}")
