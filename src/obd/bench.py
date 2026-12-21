"""Modo banco: grabar las respuestas reales del auto y reproducirlas después sin el auto.

`BenchRecorder` se engancha a `Transport.exchange()` y guarda, por cada comando y estado del adaptador
(header ATSH, filtro ATCRA, protocolo, formato), las respuestas en bruto tal como llegaron. `BenchTransport`
las devuelve en el mismo orden y en bucle, así la app entera (telemetría, DIDs, escaneo de módulos,
copiloto) funciona en la mesa con datos de ESE auto: útil para probar un perfil, preparar un reporte o
reproducir un problema sin volver al estacionamiento.

Las grabaciones contienen el VIN y los códigos del auto: se guardan sólo en la carpeta de datos del usuario y
nunca se envían a ningún lado.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .transport import PROMPT, MonitorEnd, Transport, TransportDisconnectedError, TransportError

FORMAT = "vektor-bench"
VERSION = 1
MAX_PER_KEY = 120            # respuestas distintas guardadas por comando (las lecturas cambian con el tiempo)
MAX_KEYS = 6000
_RESETS = {"ATZ", "ATD", "ATWS"}
_FLAGS = {"ATE": "e", "ATH": "h", "ATS": "s", "ATL": "l"}
_DEFAULTS = {"e": "1", "h": "0", "s": "1", "l": "0", "sh": "", "cra": "", "sp": "", "cp": "", "stp": ""}


def _normalize(command: str) -> str:
    return command.strip().upper().replace(" ", "")


class AdapterState:
    """Lo que hace que la misma petición tenga otra respuesta: a quién se pregunta y con qué formato."""

    def __init__(self) -> None:
        self.values = dict(_DEFAULTS)

    def apply(self, cmd: str) -> None:
        if cmd in _RESETS:
            self.values = dict(_DEFAULTS)
        elif cmd[:3] in _FLAGS and cmd[3:] in {"0", "1"}:
            self.values[_FLAGS[cmd[:3]]] = cmd[3:]
        elif cmd.startswith("ATSH"):
            self.values["sh"] = cmd[4:]
        elif cmd.startswith("ATCRA"):
            self.values["cra"] = cmd[5:]
        elif cmd == "ATAR":
            self.values["cra"] = ""
        elif cmd.startswith(("ATSP", "ATTP")):
            self.values["sp"] = cmd[4:].lstrip("A")
            self.values["stp"] = ""
        elif cmd.startswith("ATCP"):
            self.values["cp"] = cmd[4:]
        elif cmd.startswith("STP") and cmd[3:].isdigit():
            self.values["stp"] = cmd[3:]

    def key(self, cmd: str) -> str:
        v = self.values
        return f"{v['sp']}/{v['stp']}|{v['cp']}{v['sh']}>{v['cra']}|{v['e']}{v['h']}{v['s']}{v['l']}|{cmd}"


@dataclass
class BenchRecording:
    responses: dict[str, list[str]] = field(default_factory=dict)
    meta: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return {"format": FORMAT, "version": VERSION, "meta": self.meta, "responses": self.responses}

    @classmethod
    def load(cls, path: Path) -> BenchRecording:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise TransportError(f"No se pudo leer la grabación de banco {path.name}: {exc}") from exc
        if not isinstance(data, dict) or data.get("format") != FORMAT or not isinstance(data.get("responses"), dict):
            raise TransportError(f"{path.name} no es una grabación de banco de Vektor.")
        responses = {str(k): [str(x) for x in v] for k, v in data["responses"].items()
                     if isinstance(v, list) and v}
        meta = data.get("meta")
        return cls(responses, dict(meta) if isinstance(meta, dict) else {})


class BenchRecorder:
    """Se asigna a `transport.recorder`; cada `exchange()` le pasa el comando y la respuesta en bruto."""

    def __init__(self) -> None:
        self._state = AdapterState()
        self._lock = threading.Lock()
        self.recording = BenchRecording(meta={"created": datetime.now().isoformat(timespec="seconds")})
        self.exchanges = 0

    def record(self, command: str, response: str) -> None:
        cmd = _normalize(command)
        if not cmd:
            return
        with self._lock:
            key = self._state.key(cmd)
            values = self.recording.responses.get(key)
            if values is None:
                if len(self.recording.responses) < MAX_KEYS:
                    self.recording.responses[key] = [response]
            elif len(values) < MAX_PER_KEY and not (cmd.startswith("AT") and response in values):
                values.append(response)
            self._state.apply(cmd)
            self.exchanges += 1

    def save(self, folder: Path, **meta: Any) -> Path | None:
        """Escribe la grabación en `folder`; None si no hubo nada que guardar."""
        with self._lock:
            if not self.recording.responses:
                return None
            self.recording.meta.update({k: v for k, v in meta.items() if v is not None})
            self.recording.meta["exchanges"] = self.exchanges
            data = self.recording.to_json()
        folder.mkdir(parents=True, exist_ok=True)
        vin = str(meta.get("vin") or "sin-vin")
        path = folder / f"banco-{datetime.now():%Y%m%d-%H%M%S}-{re.sub(r'[^A-Za-z0-9]', '', vin)[-8:]}.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=0), encoding="utf-8")
        tmp.replace(path)
        return path


def list_recordings(folder: Path) -> list[tuple[Path, dict[str, Any]]]:
    """Grabaciones disponibles, más recientes primero, con su metadata (sin cargar las respuestas)."""
    out: list[tuple[Path, dict[str, Any]]] = []
    if not folder.is_dir():
        return out
    for path in sorted(folder.glob("banco-*.json"), reverse=True):
        try:
            out.append((path, BenchRecording.load(path).meta))
        except TransportError:
            continue
    return out


class BenchTransport(Transport):
    """Adaptador falso que responde con una grabación de banco.

    Respuestas grabadas: en orden y en bucle por comando. Comandos AT no grabados: «OK». Peticiones al auto no
    grabadas: «NO DATA» (lo mismo que un módulo que no contesta)."""

    def __init__(self, path: Path, latency_s: float = 0.004) -> None:
        super().__init__()
        self.path = path
        self.recording = BenchRecording.load(path)
        self.latency_s = latency_s
        self._state = AdapterState()
        self._cursor: dict[str, int] = {}
        self._pending = b""
        self._open = False
        self.misses: set[str] = set()

    @property
    def name(self) -> str:
        return f"banco [{self.path.stem}]"

    @property
    def is_open(self) -> bool:
        return self._open

    def open(self) -> None:
        self._open = True

    def close(self) -> None:
        self._open = False

    def _discard_input(self) -> None:
        self._pending = b""

    def respond(self, command: str) -> str:
        cmd = _normalize(command)
        key = self._state.key(cmd)
        values = self.recording.responses.get(key)
        if values:
            index = self._cursor.get(key, 0)
            self._cursor[key] = index + 1
            text = values[index % len(values)]
        else:
            self.misses.add(key)
            echo = f"{cmd}\r" if self._state.values["e"] == "1" else ""
            text = echo + ("OK\r\r" if cmd.startswith(("AT", "ST")) else "NO DATA\r\r")
        self._state.apply(cmd)
        return text

    def _write(self, data: bytes) -> None:
        if not self._open:
            raise TransportDisconnectedError("El transporte de banco está cerrado")
        self._pending = self.respond(data.decode("ascii", errors="replace")).encode("ascii", errors="replace") + PROMPT

    def _read_until_prompt(self, timeout: float) -> bytes:
        time.sleep(self.latency_s)
        out, self._pending = self._pending, b""
        return out[: out.rindex(PROMPT)] if PROMPT in out else out

    def _read_line(self, timeout: float) -> bytes | None:
        if self._pending:
            self._pending = b""
            return PROMPT
        time.sleep(min(timeout, 0.05))
        return None

    def monitor(self, command: str, on_line: Callable[[str], None], stop: threading.Event,
                max_duration_s: float, poll_s: float = 0.1) -> MonitorEnd:
        raise TransportError("El modo banco no reproduce el monitor del bus CAN (ATMA): sólo las respuestas a "
                             "peticiones. Usa una captura CAN guardada.")
