"""NHTSA: recalls, quejas de usuarios y comunicaciones del fabricante (TSBs) como **pistas** acotadas.

Fuentes (todas públicas):

- Recalls: ``api.nhtsa.gov/recalls/recallsByVehicle`` (año + marca + modelo).
- Quejas: ``api.nhtsa.gov/complaints/complaintsByVehicle`` (año + marca + modelo; un modelo popular tiene
  cientos o miles).
- TSBs / Manufacturer Communications: NHTSA **no** publica una API por vehículo; sólo archivos masivos por
  quinquenio (``static.nhtsa.gov/odi/ffdd/tsbs/TSBS_RECEIVED_2015-2019.zip``, ~33 MB comprimido, ~880 MB TSV).
  `import_tsbs` los lee por streaming, filtra por marca y guarda una fila por boletín y vehículo.

Las consultas de recalls y quejas se cachean en SQLite (``nhtsa_cache``, vigencia de 7 días). Sin red se usa
la caché aunque esté vencida y el resumen lo indica.

El resumen (`summarize`) es deliberadamente pequeño. Incluye como máximo `limit` ítems por categoría, con
textos recortados y priorizados por relación con los DTC activos: primero los que mencionan el código
literalmente, después los que coinciden en sistema o síntomas, y por último el componente. Las quejas
públicas son ruidosas (mal descritas, mezclan motorizaciones), así que se descartan las muy cortas y las
repetidas, y nada se presenta como causa.
"""

from __future__ import annotations

import csv
import logging
import re
import zipfile
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from ..config import NHTSA_RECALLS_URL
from ..integrations.nhtsa_client import NHTSAClient, NHTSAClientError
from ..models.knowledge_context import (
    NHTSATSB,
    ComponentCount,
    NHTSAComplaint,
    NHTSAFetchResult,
    NHTSAKind,
    NHTSARecall,
    SafetyItem,
    VehicleSafetyContext,
)
from ..models.vehicle import utcnow
from ..storage.database import Database

log = logging.getLogger(__name__)

NHTSA_COMPLAINTS_URL = "https://api.nhtsa.gov/complaints/complaintsByVehicle"
NHTSA_TSB_URL = "https://static.nhtsa.gov/odi/ffdd/tsbs/TSBS_RECEIVED_{period}.zip"
TSB_FIRST_YEAR = 1995          # primer quinquenio que publica NHTSA (1995-1999)
ALL_MAKES = "*"                # en nhtsa_tsb_makes: se importaron todas las marcas
CACHE_TTL = timedelta(days=7)
DEFAULT_LIMIT = 5
SNIPPET_CHARS = 160
MIN_COMPLAINT_CHARS = 40
TSB_BATCH = 5000
_DTC_IN_TEXT = re.compile(r"\b([PCBU][0-3][0-9A-F]{3})\b")


class NHTSAError(RuntimeError):
    pass


# ---------------------------------------------------------------------------- relevancia DTC → texto
@dataclass(frozen=True)
class _Topic:
    pattern: re.Pattern[str]            # se busca en «código + título OBDex»
    keywords: tuple[str, ...]           # se buscan en el texto de quejas/TSBs (minúsculas)
    components: tuple[str, ...]         # fragmentos de componentes NHTSA


_TOPICS: tuple[_Topic, ...] = (
    _Topic(re.compile(r"lean|rich|fuel trim|P017[0-5]", re.IGNORECASE),
           ("lean", "rich", "fuel trim", "vacuum leak", "rough idle", "hesitat", "stall"), ("FUEL", "ENGINE")),
    _Topic(re.compile(r"misfire|P03[0-9]{2}", re.IGNORECASE),
           ("misfire", "rough idle", "shak", "stumbl", "spark plug", "ignition coil", "flashing"), ("ENGINE",)),
    _Topic(re.compile(r"catalyst|P04[23]", re.IGNORECASE),
           ("catalytic", "catalyst", "converter", "rotten egg", "sulfur"), ("ENGINE", "EXHAUST")),
    _Topic(re.compile(r"EVAP|evaporative|purge|vent|P04[4-5]|P1456", re.IGNORECASE),
           ("evap", "purge", "canister", "gas cap", "fuel cap", "fuel odor", "smell of gas", "gas smell"),
           ("FUEL",)),
    _Topic(re.compile(r"oxygen|O2 sensor|air.fuel ratio|P01[3-6]|P2[12]", re.IGNORECASE),
           ("oxygen sensor", "o2 sensor", "air fuel", "a/f sensor"), ("ENGINE", "ELECTRICAL")),
    _Topic(re.compile(r"mass air|MAF|manifold absolute|MAP|air flow|P010", re.IGNORECASE),
           ("mass air", "maf", "air flow", "map sensor"), ("ENGINE",)),
    _Topic(re.compile(r"throttle|pedal|P012|P022|P210|P2135", re.IGNORECASE),
           ("throttle", "reduced power", "limp", "accelerat", "loss of power"), ("ENGINE", "SPEED CONTROL")),
    _Topic(re.compile(r"transmission|gear|shift|torque converter|P07|P08|P09", re.IGNORECASE),
           ("transmission", "shift", "slipping", "jerk", "torque converter", "gear"), ("POWER TRAIN",)),
    _Topic(re.compile(r"coolant|thermostat|P012[5-8]|P011[5-9]", re.IGNORECASE),
           ("coolant", "overheat", "thermostat", "temperature gauge"), ("COOLING",)),
    _Topic(re.compile(r"camshaft|crankshaft|timing|P001|P002|P033|P034|P036", re.IGNORECASE),
           ("timing chain", "camshaft", "crankshaft", "engine knock", "no start", "stall"), ("ENGINE",)),
    _Topic(re.compile(r"fuel pressure|fuel pump|P008|P019|P023", re.IGNORECASE),
           ("fuel pump", "fuel pressure", "stall", "no start"), ("FUEL",)),
    _Topic(re.compile(r"voltage|battery|charging|generator|P056|P062", re.IGNORECASE),
           ("battery", "alternator", "voltage", "charging", "dead"), ("ELECTRICAL",)),
    _Topic(re.compile(r"communication|U0|U1|U2|U3", re.IGNORECASE),
           ("communication", "warning lights", "dashboard", "module", "no start"), ("ELECTRICAL",)),
)
_CHECK_ENGINE = ("check engine", "engine light", "malfunction indicator", "mil ")


@dataclass
class _Relevance:
    codes: set[str]
    keywords: set[str]
    components: set[str]

    @classmethod
    def from_dtcs(cls, dtcs: Sequence[str], titles: dict[str, str] | None = None) -> _Relevance:
        keywords: set[str] = set()
        components: set[str] = set()
        for code in dtcs:
            text = f"{code} {(titles or {}).get(code, '')}"
            for topic in _TOPICS:
                if topic.pattern.search(text):
                    keywords.update(topic.keywords)
                    components.update(topic.components)
        return cls({c.upper() for c in dtcs}, keywords, components)

    def score(self, text: str, components: str) -> tuple[int, str | None]:
        lowered = text.lower()
        mentioned = sorted(self.codes & set(_DTC_IN_TEXT.findall(text.upper())))
        if mentioned:
            return 10 + len(mentioned), f"menciona {', '.join(mentioned)}"
        score, why = 0, None
        hits = sorted(k for k in self.keywords if k in lowered)
        if hits:
            score += 3 * min(len(hits), 3)
            why = f"coincide: {', '.join(hits[:3])}"
        comp_upper = components.upper()
        if any(c in comp_upper for c in self.components):
            score += 2
            why = why or "mismo sistema"
        if self.codes and any(k in lowered for k in _CHECK_ENGINE):
            score += 1
            why = why or "testigo de motor encendido"
        return score, why


def _snippet(text: str, keywords: Iterable[str], limit: int = SNIPPET_CHARS) -> str:
    """Recorta alrededor de la primera coincidencia (o el inicio) sin cortar palabras a la mitad."""
    clean = re.sub(r"\s+", " ", text).strip()
    if len(clean) <= limit:
        return clean
    lowered = clean.lower()
    positions = [p for p in (lowered.find(k.lower()) for k in keywords) if p >= 0]
    start = max(0, min(positions) - limit // 3) if positions else 0
    piece = clean[start:start + limit]
    if start:
        piece = "…" + piece.split(" ", 1)[-1]
    return piece.rsplit(" ", 1)[0] + "…"


def _iso_date(value: Any, day_first: bool) -> str | None:
    """NHTSA usa dd/mm/aaaa en recalls y mm/dd/aaaa en quejas → 'aaaa-mm-dd'."""
    match = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", str(value or "").strip())
    if not match:
        return str(value) if value else None
    a, b, year = match.groups()
    day, month = (a, b) if day_first else (b, a)
    return f"{year}-{int(month):02d}-{int(day):02d}"


# «Honda (American Honda Motor Co.) is recalling certain 2019 … vehicles.»: lista de modelos, no aporta.
_RECALL_BOILERPLATE = re.compile(r"^.{0,80}?\bis recalling\b.*?\bvehicles?\b[^.]*\.\s*", re.IGNORECASE | re.DOTALL)
RELEVANT_SCORE = 5      # con DTCs: 2+ coincidencias de síntoma, o síntoma + mismo sistema, o el código literal


def _norm(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip().upper()


# ---------------------------------------------------------------------------- servicio
class NHTSAService:
    def __init__(self, db: Database, *, recalls_url: str = NHTSA_RECALLS_URL,
                 complaints_url: str = NHTSA_COMPLAINTS_URL, timeout_s: float = 10.0, offline: bool = False,
                 client: httpx.Client | None = None, max_retries: int = 3) -> None:
        self._db = db
        self._urls: dict[NHTSAKind, str] = {"recalls": recalls_url, "complaints": complaints_url}
        self._timeout = timeout_s
        self.offline = offline
        self._client = client
        # Recalls: misma caché y reintentos que «Mi auto» (integrations.nhtsa_client).
        self.api = NHTSAClient(db, timeout_s=timeout_s, max_retries=max_retries, offline=offline, client=client,
                               recalls_url=recalls_url)

    # ------------------------------------------------------------------ recalls y quejas (API + caché)
    def _get(self, url: str, params: dict[str, str]) -> Any:
        self.api.offline = self.offline
        return self.api.get_json(url, params, "quejas")

    @staticmethod
    def _slim(kind: NHTSAKind, raw: dict[str, Any]) -> dict[str, Any] | None:
        if kind == "recalls":
            campaign = raw.get("NHTSACampaignNumber")
            if not campaign:
                return None
            return NHTSARecall(
                campaign=str(campaign), component=str(raw.get("Component") or "").strip(),
                summary=str(raw.get("Summary") or "").strip(), remedy=(raw.get("Remedy") or None),
                report_date=_iso_date(raw.get("ReportReceivedDate"), day_first=True),
                park_it=bool(raw.get("parkIt"))).model_dump()
        odi = raw.get("odiNumber")
        if odi is None:
            return None
        return NHTSAComplaint(
            odi_number=int(odi),
            date=_iso_date(raw.get("dateComplaintFiled") or raw.get("dateOfIncident"), day_first=False),
            components=[c.strip() for c in str(raw.get("components") or "").split(",") if c.strip()],
            summary=str(raw.get("summary") or "").strip(), crash=bool(raw.get("crash")), fire=bool(raw.get("fire")),
            injuries=int(raw.get("numberOfInjuries") or 0), deaths=int(raw.get("numberOfDeaths") or 0)).model_dump()

    def fetch(self, kind: NHTSAKind, make: str, model: str, year: int,
              force: bool = False) -> tuple[list[dict[str, Any]], NHTSAFetchResult]:
        """Caché vigente → API → caché vencida. Nunca lanza por falta de red: lo informa en el resultado."""
        if kind == "recalls":
            return self._fetch_recalls(make, model, year, force)
        make, model = _norm(make), _norm(model)
        cached = self._db.nhtsa_cache_get(kind, make, model, year)
        fresh = cached is not None and utcnow() - cached[0] < CACHE_TTL
        if cached is not None and (fresh or self.offline) and not force:
            return cached[1], NHTSAFetchResult(kind=kind, items=len(cached[1]), from_cache=True, stale=not fresh,
                                               fetched_at=cached[0])
        if self.offline:
            return [], NHTSAFetchResult(kind=kind, items=0, from_cache=False, error="modo sin conexión y sin caché")
        params = {"make": make, "model": model, "modelYear": str(year)}
        try:
            data = self._get(self._urls[kind], params)
        except (httpx.HTTPError, ValueError, NHTSAClientError) as exc:
            log.info("NHTSA %s no disponible: %s", kind, exc)
            if cached is not None:
                return cached[1], NHTSAFetchResult(kind=kind, items=len(cached[1]), from_cache=True, stale=True,
                                                   fetched_at=cached[0], error=str(exc) or type(exc).__name__)
            return [], NHTSAFetchResult(kind=kind, items=0, from_cache=False, error=str(exc) or type(exc).__name__)
        raw_items = (data.get("results") or data.get("Results") or []) if isinstance(data, dict) else []
        items = [s for s in (self._slim(kind, r) for r in raw_items if isinstance(r, dict)) if s is not None]
        self._db.nhtsa_cache_put(kind, make, model, year, items)
        return items, NHTSAFetchResult(kind=kind, items=len(items), from_cache=False, fetched_at=utcnow())

    def vin_spec(self, vin: str | None) -> dict[str, Any] | None:
        """Ficha vPIC guardada para ese VIN (sólo caché, sin red): la usa el snapshot del copiloto."""
        if not vin:
            return None
        cached = self._db.nhtsa_vin_cache_get(vin.strip().upper())
        decoded = cached[0].get("decoded") if cached is not None and isinstance(cached[0], dict) else None
        return dict(decoded) if isinstance(decoded, dict) else None

    def _fetch_recalls(self, make: str, model: str, year: int,
                       force: bool) -> tuple[list[dict[str, Any]], NHTSAFetchResult]:
        self.api.offline = self.offline
        try:
            result = self.api.recalls(make, model, year, force=force)
        except NHTSAClientError as exc:
            return [], NHTSAFetchResult(kind="recalls", items=0, from_cache=False, error=str(exc))
        items = [NHTSARecall.model_validate(r).model_dump() for r in result.items]
        return items, NHTSAFetchResult(kind="recalls", items=len(items), from_cache=result.from_cache,
                                       stale=result.stale, fetched_at=result.fetched_at, error=result.error)

    # ------------------------------------------------------------------ TSBs (archivos masivos)
    @staticmethod
    def tsb_url(period: str) -> str:
        return NHTSA_TSB_URL.format(period=period)

    @staticmethod
    def periods_for(year: int, now: int | None = None) -> list[str]:
        """Quinquenios en los que se pudieron publicar TSBs de un año modelo (desde el año anterior)."""
        last = now or datetime.now().year
        first = max(TSB_FIRST_YEAR, year - 1)
        starts = sorted({s - (s % 5) for s in range(first, last + 1)})
        return [f"{s}-{s + 4}" for s in starts]

    @classmethod
    def all_periods(cls, now: int | None = None) -> list[str]:
        """Todos los quinquenios que NHTSA pudo publicar, de 1995-1999 al actual."""
        return cls.periods_for(TSB_FIRST_YEAR + 1, now)

    def download_tsbs(self, period: str, target_dir: Path) -> Path:
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / f"TSBS_RECEIVED_{period}.zip"
        partial = target.with_suffix(".zip.part")
        try:
            with httpx.stream("GET", self.tsb_url(period), timeout=max(self._timeout, 120.0),
                              follow_redirects=True) as response:
                response.raise_for_status()
                with partial.open("wb") as fh:
                    for chunk in response.iter_bytes(1 << 16):
                        fh.write(chunk)
        except httpx.HTTPStatusError as exc:
            partial.unlink(missing_ok=True)
            code = exc.response.status_code
            reason = "NHTSA todavía no publica ese quinquenio" if code == 404 else f"HTTP {code}"
            raise NHTSAError(f"TSBs {period}: {reason}") from exc
        except httpx.HTTPError as exc:
            partial.unlink(missing_ok=True)
            raise NHTSAError(f"No se pudo descargar los TSBs {period} de NHTSA: {exc}") from exc
        partial.replace(target)
        return target

    @staticmethod
    def _decode(line: bytes) -> str:
        """Los archivos son UTF-8 (comillas tipográficas, guiones largos); por si alguna fila no lo es, latin-1."""
        try:
            return line.decode("utf-8")
        except UnicodeDecodeError:
            return line.decode("latin-1")

    @classmethod
    def _tsb_lines(cls, path: Path) -> Iterator[str]:
        if path.suffix.lower() == ".zip":
            with zipfile.ZipFile(path) as archive:
                for info in archive.infolist():
                    if info.filename.lower().endswith((".txt", ".tsv")):
                        with archive.open(info) as raw:
                            yield from (cls._decode(line) for line in raw)
        else:
            with path.open("rb") as fh:
                yield from (cls._decode(line) for line in fh)

    def import_tsbs(self, path: Path, makes: Iterable[str] | None = None, models: Iterable[str] | None = None,
                    progress: Any = None) -> int:
        """Importa un archivo TSBS_RECEIVED_*.zip/.txt (14 columnas, TSV) filtrando por marca/modelo.

        Una comunicación con varios componentes viene repetida; se guarda una fila por boletín y vehículo con
        los componentes unidos. Devuelve cuántas filas (boletín × vehículo) quedaron en la base.
        """
        make_set = {_norm(m) for m in makes or []}
        model_set = {_norm(m) for m in models or []}
        merged: dict[tuple[int, str, str, int], list[Any]] = {}
        stored = 0

        def flush() -> None:
            nonlocal stored
            if merged:
                self._db.nhtsa_tsbs_insert([tuple(v) for v in merged.values()])
                stored += len(merged)
                merged.clear()

        for line_no, fields in enumerate(csv.reader(self._tsb_lines(path), delimiter="\t", quoting=csv.QUOTE_NONE)):
            if progress is not None and line_no % 200_000 == 0:
                progress(line_no)
            if len(fields) < 14 or not fields[0].strip().isdigit():
                continue
            make, model, year_txt = _norm(fields[7]), _norm(fields[8]), fields[9].strip()
            if (make_set and make not in make_set) or (model_set and model not in model_set):
                continue
            if not year_txt.isdigit() or year_txt == "9999":
                continue
            key = (int(fields[0]), make, model, int(year_txt))
            component = fields[10].strip()
            row = merged.get(key)
            if row is None:
                summary = re.sub(r"\s+", " ", fields[13]).strip()[:1500]
                comm_date = fields[4].strip()
                merged[key] = [key[0], make, model, key[3], fields[3].strip() or fields[1].strip() or str(key[0]),
                               f"{comm_date[:4]}-{comm_date[4:6]}-{comm_date[6:8]}" if len(comm_date) == 8 else None,
                               fields[6].strip() or None, component, summary]
            elif component and component not in (row[7] or "").split(" | "):
                row[7] = f"{row[7]} | {component}" if row[7] else component
            if len(merged) >= TSB_BATCH:
                flush()
        flush()
        scope = ",".join(sorted(make_set)) or "*"
        if model_set:
            scope += " / " + ",".join(sorted(model_set))
        self._db.nhtsa_tsb_file_done(path.name, stored, scope)
        return stored

    def tsbs(self, make: str, model: str, year: int) -> list[NHTSATSB]:
        return [NHTSATSB(nhtsa_id=r["nhtsa_id"], document_id=r["document_id"], date=r["comm_date"],
                         comm_type=r["comm_type"], components=r["components"], summary=r["summary"])
                for r in self._db.nhtsa_tsbs_for(_norm(make), _norm(model), year)]

    # ------------------------------------------------------------------ resumen acotado
    def summarize(self, make: str, model: str, year: int, dtcs: Sequence[str] = (),
                  dtc_titles: dict[str, str] | None = None, limit: int = DEFAULT_LIMIT,
                  fetch: bool = True) -> VehicleSafetyContext:
        """Bloque compacto para la IA y la CLI: máximo `limit` ítems por categoría, priorizados por los DTC."""
        relevance = _Relevance.from_dtcs(dtcs, dtc_titles)
        context = VehicleSafetyContext(vehicle=f"{year} {_norm(make)} {_norm(model)}")
        data: dict[NHTSAKind, list[dict[str, Any]]] = {}
        for kind in ("recalls", "complaints"):
            if fetch:
                items, result = self.fetch(kind, make, model, year)
            else:
                cached = self._db.nhtsa_cache_get(kind, _norm(make), _norm(model), year)
                items = cached[1] if cached else []
                result = NHTSAFetchResult(kind=kind, items=len(items), from_cache=cached is not None,
                                          fetched_at=cached[0] if cached else None,
                                          error=None if cached else "sin caché")
            data[kind] = items
            if result.fetched_at is not None:
                age = result.fetched_at.astimezone().strftime("%Y-%m-%d")
                context.data_age[kind] = age + (" (caché vencida)" if result.stale else "")
            if result.error and not items:
                context.unavailable.append(f"{kind}: {result.error}")

        recalls = [NHTSARecall.model_validate(r) for r in data["recalls"]]
        context.recalls_total = len(recalls)
        # Con DTCs: sólo los recalls relacionados (o «no conducir»); sin DTCs: los más recientes. El resto se cuenta.
        scored_recalls = sorted(((relevance.score(r.summary, r.component), r) for r in recalls),
                                key=lambda x: (x[1].park_it, x[0][0], x[1].report_date or ""), reverse=True)
        for (score, why), r in scored_recalls:
            if len(context.recalls) >= (limit if relevance.codes else 3):
                break
            if relevance.codes and score < 2 and not r.park_it:
                continue
            text = _RECALL_BOILERPLATE.sub("", r.summary) or r.summary
            context.recalls.append(SafetyItem(
                ref=f"Recall {r.campaign}", component=r.component.split(":")[0].title() or None, date=r.report_date,
                summary=_snippet(text, relevance.keywords), why="¡no conducir (park it)!" if r.park_it else why))

        complaints = [NHTSAComplaint.model_validate(c) for c in data["complaints"]]
        context.complaints_total = len(complaints)
        counter = Counter(comp for c in complaints for comp in c.components)
        context.complaints_top_components = [ComponentCount(component=k.title(), count=v)
                                             for k, v in counter.most_common(3)]
        seen: set[str] = set()
        ranked: list[tuple[int, NHTSAComplaint, str | None]] = []
        for c in complaints:
            if len(c.summary) < MIN_COMPLAINT_CHARS:
                continue            # quejas vacías o de una línea: ruido
            fingerprint = re.sub(r"\W+", "", c.summary.lower())[:80]
            if fingerprint in seen:
                continue            # duplicadas (mismo texto enviado varias veces)
            seen.add(fingerprint)
            score, why = relevance.score(c.summary, ",".join(c.components))
            if c.crash or c.fire or c.injuries or c.deaths:
                score += 1
                why = why or "con choque/incendio/lesiones"
            if score >= (RELEVANT_SCORE if relevance.codes else 1):
                ranked.append((score, c, why))
        ranked.sort(key=lambda t: (t[0], t[1].date or "", t[1].odi_number), reverse=True)
        for _, c, why in ranked[:limit if relevance.codes else 3]:
            context.complaints_relevant.append(SafetyItem(
                ref=f"ODI {c.odi_number}", component=", ".join(x.title() for x in c.components[:2]) or None,
                date=c.date, summary=_snippet(c.summary, relevance.keywords | relevance.codes), why=why))

        tsbs = self.tsbs(make, model, year)
        context.tsbs_total = len(tsbs)
        if not tsbs and not self._db.nhtsa_stats()["tsb_rows"]:
            context.unavailable.append("tsbs: no importados (vektor nhtsa import-tsbs)")
        ranked_tsbs = sorted(((relevance.score(t.summary, t.components or ""), t) for t in tsbs),
                             key=lambda x: (x[0][0], x[1].date or ""), reverse=True)
        documents: set[str] = set()
        for (score, why), t in ranked_tsbs:
            # Con DTCs: sólo lo relacionado. Sin DTCs: los 3 más recientes, como referencia general.
            if len(context.tsbs_relevant) >= (limit if relevance.codes else 3) or (
                    relevance.codes and score < RELEVANT_SCORE):
                break
            base_id = re.sub(r"[^A-Z0-9]", "", t.document_id.upper())
            if base_id in documents:
                continue        # revisiones del mismo boletín: basta la más reciente
            documents.add(base_id)
            context.tsbs_relevant.append(SafetyItem(
                ref=f"TSB {t.document_id}", component=(t.components or "").split(" | ")[0].title() or None,
                date=t.date, summary=_snippet(t.summary, relevance.keywords | relevance.codes),
                why=why if relevance.codes else "más reciente"))
        return context
