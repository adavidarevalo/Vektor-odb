"""On-demand download of OBDb signalsets and their conversion to Vektor DID profiles.

Nothing from OBDb ships inside the repository or the installer: the user downloads it from the app for
THEIR model, and the converted profile is stored in `<user data>/obdb/`. Each profile carries the
CC BY-SA 4.0 attribution and OBDb's notice about commercial products.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from .obdb_converter import OBDB_CONTACT, OBDB_LICENSE, OBDB_ORG_URL, ConversionResult, OBDbError, convert_signalset

log = logging.getLogger(__name__)

SIGNALSET_PATH = "signalsets/v3/default.json"
RAW_URL = "https://raw.githubusercontent.com/OBDb/{repo}/{ref}/" + SIGNALSET_PATH
COMMITS_URL = "https://api.github.com/repos/OBDb/{repo}/commits?path=" + SIGNALSET_PATH + "&per_page=1"
CONTENTS_URL = "https://api.github.com/repos/OBDb/{repo}/contents/" + SIGNALSET_PATH + "?ref={ref}"
_SHA = re.compile(r"^[0-9a-f]{40}$")
REPO_URL = "https://github.com/OBDb/{repo}"
MAX_BYTES = 8 * 1024 * 1024
_ACRONYM_MAKES = {"BMW", "GMC", "MG", "BYD"}
_REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
ATTRIBUTION = (f"Datos de OBDb ({OBDB_ORG_URL}), licencia {OBDB_LICENSE}. Definiciones comunitarias, sin verificar "
               f"en tu auto. Si vas a distribuir o vender un producto con estos datos, escribe antes a {OBDB_CONTACT}.")


def suggest_repo(make: str | None, model: str | None) -> str:
    """"HYUNDAI" + "Elantra" → "Hyundai-Elantra" (OBDb naming convention). Empty if something is missing."""
    def part(text: str | None) -> str:
        plain = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
        words = re.split(r"[\s_/-]+", plain.strip())
        return "-".join(w if any(c.isupper() for c in w[1:]) or w.isdigit() else w.capitalize()
                        for w in words if w)
    make_part, model_part = part(make), part(model)
    if not make_part or not model_part:
        return ""
    if make_part.upper() not in _ACRONYM_MAKES:
        make_part = "-".join(w.capitalize() for w in make_part.split("-"))   # "HYUNDAI" → "Hyundai"
    else:
        make_part = make_part.upper()
    return f"{make_part}-{model_part}"


def validate_repo(repo: str) -> str:
    repo = repo.strip()
    if not _REPO.match(repo) or ".." in repo:
        raise OBDbError(f"Nombre de repositorio inválido: {repo!r}. Usa el formato Marca-Modelo, p.ej. Hyundai-Elantra.")
    return repo


def git_blob_sha(data: bytes) -> str:
    """SHA-1 git gives a file: what the GitHub API returns as the content's "sha"."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


@dataclass
class Fetched:
    document: dict[str, Any]
    commit: str | None          # exact OBDb commit (None if the GitHub API did not answer)
    commit_date: str | None
    sha256: str
    verified: bool              # the file's git SHA-1 matches the one GitHub publishes for that commit
    warning: str | None = None


@dataclass
class DownloadResult:
    conversion: ConversionResult
    path: Path
    repo: str
    url: str
    commit: str | None = None
    commit_date: str | None = None
    sha256: str = ""
    verified: bool = False
    previous_commit: str | None = None
    previous_sha256: str | None = None
    warning: str | None = None

    @property
    def unchanged(self) -> bool:
        return self.previous_sha256 is not None and self.previous_sha256 == self.sha256

    def revision_text(self) -> str:
        if self.commit is None:
            return f"OBDb main (sin commit fijo) · sha256 {self.sha256[:12]}"
        date = f" · {self.commit_date[:10]}" if self.commit_date else ""
        check = "checksum verificado" if self.verified else "checksum sin verificar"
        return f"OBDb commit {self.commit[:7]}{date} · {check}"


def read_revision(path: Path) -> tuple[str | None, str | None]:
    """(commit, sha256) stored in an already downloaded OBDb profile; (None, None) if missing or unreadable."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, None
    if not isinstance(data, dict):
        return None, None
    commit, digest = data.get("_obdb_commit"), data.get("_obdb_sha256")
    return (commit if isinstance(commit, str) else None), (digest if isinstance(digest, str) else None)


class OBDbService:
    def __init__(self, target_dir: Path, timeout_s: float = 15.0, offline: bool = False,
                 client: httpx.Client | None = None) -> None:
        self.target_dir = target_dir
        self.timeout_s = timeout_s
        self.offline = offline
        self._client = client

    def _get(self, client: httpx.Client, url: str) -> httpx.Response:
        try:
            return client.get(url)
        except httpx.HTTPError as exc:
            raise OBDbError(f"No se pudo descargar {url}: {exc}") from exc

    def _resolve_commit(self, client: httpx.Client, repo: str) -> tuple[str, str | None] | None:
        """Last commit that touched the signalset (sha, ISO date); None if the API does not answer (e.g. rate limit)."""
        try:
            response = client.get(COMMITS_URL.format(repo=repo), headers={"Accept": "application/vnd.github+json"})
            data = response.json() if response.status_code == 200 else None
        except (httpx.HTTPError, ValueError) as exc:
            log.info("No answer from the GitHub API for %s: %s", repo, exc)
            return None
        if not isinstance(data, list) or not data or not isinstance(data[0], dict):
            return None
        sha = data[0].get("sha")
        if not isinstance(sha, str) or not _SHA.match(sha):
            return None
        commit = data[0].get("commit")
        date = None
        if isinstance(commit, dict) and isinstance(commit.get("committer"), dict):
            raw = commit["committer"].get("date")
            date = raw if isinstance(raw, str) else None
        return sha, date

    def _expected_blob(self, client: httpx.Client, repo: str, ref: str) -> str | None:
        try:
            response = client.get(CONTENTS_URL.format(repo=repo, ref=ref),
                                  headers={"Accept": "application/vnd.github.object+json"})
            data = response.json() if response.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            return None
        sha = data.get("sha") if isinstance(data, dict) else None
        return sha if isinstance(sha, str) and _SHA.match(sha) else None

    def fetch_pinned(self, repo: str) -> Fetched:
        """Download the signalset pinned to an exact commit and verify its checksum against GitHub.

        If the GitHub API does not answer (limit of 60 queries/h without an account, filtered network), download the
        `main` version without a pinned commit and say so: the file's sha256 is stored anyway."""
        repo = validate_repo(repo)
        if self.offline:
            raise OBDbError("Modo sin red activo: la descarga de OBDb necesita internet.")
        if self._client is not None:
            return self._fetch_with(self._client, repo)
        with httpx.Client(timeout=self.timeout_s, follow_redirects=True,
                          headers={"User-Agent": "vektor-obd"}) as client:
            return self._fetch_with(client, repo)

    def _fetch_with(self, client: httpx.Client, repo: str) -> Fetched:
        pinned = self._resolve_commit(client, repo)
        commit, date = pinned if pinned else (None, None)
        url = RAW_URL.format(repo=repo, ref=commit or "main")
        response = self._get(client, url)
        if response.status_code == 404:
            raise OBDbError(f"OBDb no tiene el repositorio «{repo}» (o no tiene signalsets/v3/default.json). "
                            f"Revisa el nombre en {OBDB_ORG_URL}.")
        if response.status_code != 200:
            raise OBDbError(f"OBDb respondió HTTP {response.status_code} para {url}.")
        if len(response.content) > MAX_BYTES:
            raise OBDbError(f"El archivo de {repo} pesa más de {MAX_BYTES // 1024 // 1024} MB: no se importa.")
        try:
            document = json.loads(response.content)
        except ValueError as exc:
            raise OBDbError(f"El archivo de {repo} no es JSON válido: {exc}") from exc
        if not isinstance(document, dict):
            raise OBDbError(f"El archivo de {repo} no es un signalset de OBDb.")
        data = response.content
        digest = hashlib.sha256(data).hexdigest()
        if commit is None:
            return Fetched(document, None, None, digest, False,
                           "La API de GitHub no contestó (¿límite de consultas?): se bajó la versión actual de main "
                           "sin fijar el commit. Vuelve a descargar más tarde para fijarlo.")
        expected = self._expected_blob(client, repo, commit)
        if expected is not None and expected != git_blob_sha(data):
            raise OBDbError(f"El archivo de {repo} descargado no coincide con el checksum que GitHub publica para el "
                            f"commit {commit[:7]}: se descartó. Vuelve a intentarlo (¿proxy o red que lo modifica?).")
        warning = None if expected else "No se pudo leer el checksum de GitHub: el archivo quedó fijado al commit pero sin verificar."
        return Fetched(document, commit, date, digest, expected is not None, warning)

    def fetch(self, repo: str) -> dict[str, Any]:
        return self.fetch_pinned(repo).document

    def path_for(self, repo: str, year: int) -> Path:
        return self.target_dir / f"obdb-{validate_repo(repo).lower()}-{year}.json"

    def save(self, conversion: ConversionResult, repo: str, fetched: Fetched | None = None) -> Path:
        self.target_dir.mkdir(parents=True, exist_ok=True)
        path = self.path_for(repo, conversion.year)
        data = conversion.profile.model_dump(mode="json", exclude_none=True)
        meta: dict[str, Any] = {"_attribution": ATTRIBUTION, "_obdb_repo": REPO_URL.format(repo=repo)}
        if fetched is not None:
            meta.update({"_obdb_commit": fetched.commit, "_obdb_commit_date": fetched.commit_date,
                         "_obdb_sha256": fetched.sha256, "_obdb_checksum_verified": fetched.verified})
        data = {**meta, **data}
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(path)
        log.info("OBDb profile %s saved in %s (%d DIDs)", conversion.profile.name, path, conversion.signal_count)
        return path

    def download(self, repo: str, year: int, make: str | None = None, model: str | None = None) -> DownloadResult:
        """Download, convert for `year` and save. OBDbError with a message for the user if something fails."""
        repo = validate_repo(repo)
        if not make or not model:
            # No car connected: "Hyundai-Elantra" → HYUNDAI / ELANTRA, so the profile only applies to that model.
            head, _, tail = repo.partition("-")
            make, model = make or head.upper(), model or tail.replace("-", " ").upper() or None
        fetched = self.fetch_pinned(repo)
        url = REPO_URL.format(repo=repo) + (f"/blob/{fetched.commit}/{SIGNALSET_PATH}" if fetched.commit else "")
        conversion = convert_signalset(fetched.document, repo=repo, year=year, make=make, model=model, source_url=url)
        previous_commit, previous_sha = read_revision(self.path_for(repo, year))
        result = DownloadResult(conversion, self.path_for(repo, year), repo, url, fetched.commit, fetched.commit_date,
                                fetched.sha256, fetched.verified, previous_commit, previous_sha, fetched.warning)
        conversion.profile.revision = result.revision_text()
        result.path = self.save(conversion, repo, fetched)
        return result

    def ensure(self, make: str | None, model: str | None, year: int | None) -> DownloadResult | None:
        """Automatic download: that car's profile if it is not stored yet. None if it already was or if make, model
        or year is missing. OBDbError if OBDb does not have the model or there is no network (the caller decides
        whether to tell the user)."""
        repo = suggest_repo(make, model)
        if not repo or year is None:
            return None
        if self.path_for(repo, year).exists():
            return None
        return self.download(repo, year, make, model)

    def installed(self) -> list[Path]:
        return sorted(self.target_dir.glob("obdb-*.json")) if self.target_dir.is_dir() else []
