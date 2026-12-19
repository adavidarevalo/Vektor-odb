"""Lecturas OBD que la IA puede pedir al auto, **siempre con autorización del usuario**.

La IA no tiene acceso directo al adaptador. Cuando un dato en vivo resolvería una duda, lo pide así:

- en la tarjeta de análisis, en el campo ``obd_requests``;
- en las respuestas de seguimiento, con un bloque al final::

      ```vektor-obd
      {"requests": [{"command": "0106", "reason": "STFT B1 en ralentí estable"},
                    {"command": "221101", "module": "7E1", "reason": "temperatura del ATF"}]}
      ```

La app valida cada comando contra una lista blanca de **lecturas** y le muestra al usuario qué se pide y por
qué. Sólo se ejecuta lo que el usuario marca. Los resultados vuelven a la conversación como un mensaje del
usuario, con el valor decodificado cuando se puede.

Nunca se ejecutan, aunque el usuario quiera autorizarlos: borrar DTCs (04/14), pruebas de actuadores o
control (08, 2F, 31), cambios de sesión o reset (10, 11), acceso de seguridad (27), escrituras (2E, 3B) ni
descargas de software (34–37), ni comandos AT que cambien la configuración del adaptador. Tampoco se lee el
VIN (0902): no se le envía a la IA.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from pydantic import ValidationError

from ..models.diagnostics import OBDCommandRequest

MAX_REQUESTS = 8
MAX_ROUNDS = 3                      # rondas automáticas de lectura → respuesta por cada pregunta del usuario
_BLOCK_RE = re.compile(r"```vektor-obd\s*(\{.*?\})\s*```", re.DOTALL)
_HEX = re.compile(r"^[0-9A-F]+$")
_MODULE_11 = re.compile(r"^7E[0-7]$|^7[0-9A-F]{2}$")
_MODULE_29 = re.compile(r"^18DA([0-9A-F]{2})F1$")

BLOCKED_SERVICES: dict[str, str] = {
    "04": "borra los DTCs y reinicia los monitores",
    "14": "borra los DTCs (UDS)",
    "08": "control de componentes a bordo (actuadores)",
    "2F": "control de entradas/salidas (actuadores)",
    "31": "ejecuta rutinas en el módulo",
    "10": "cambia la sesión de diagnóstico",
    "11": "reinicia el módulo",
    "27": "acceso de seguridad",
    "28": "deshabilita comunicaciones",
    "2E": "escribe datos en el módulo",
    "3B": "escribe datos en el módulo",
    "34": "descarga de software", "35": "carga de software", "36": "transferencia de software",
    "37": "fin de transferencia de software",
    "3D": "escribe memoria", "85": "control de DTCs",
}

MODE_NAMES = {
    "01": "dato en vivo", "02": "freeze frame", "03": "DTCs confirmados", "06": "prueba de monitor (Mode 06)",
    "07": "DTCs pendientes", "09": "información del vehículo", "0A": "DTCs permanentes",
    "18": "DTCs del módulo (KWP)", "19": "DTCs del módulo (UDS)", "21": "dato del módulo (KWP)", "22": "DID del módulo (UDS)",
}


@dataclass
class ValidatedRequest:
    request: OBDCommandRequest
    command: str                    # normalizado
    module: str | None = None       # header de envío normalizado
    response_header: str | None = None
    allowed: bool = True
    blocked_reason: str | None = None

    @property
    def label(self) -> str:
        """Descripción corta para el diálogo de autorización."""
        if self.command == "ATRV":
            return "Voltaje de batería en el conector"
        mode = MODE_NAMES.get(self.command[:2], "comando")
        target = f" al módulo {self.module}" if self.module else ""
        return f"{mode}{target}"


@dataclass
class CommandResult:
    command: str
    module: str | None
    ok: bool
    lines: list[str] = field(default_factory=list)      # valores decodificados o respuestas hex por ECU
    error: str | None = None


def _blocked(req: OBDCommandRequest, command: str, reason: str) -> ValidatedRequest:
    return ValidatedRequest(req, command, req.module, allowed=False, blocked_reason=reason)


def validate(req: OBDCommandRequest) -> ValidatedRequest:
    """Lista blanca de lecturas. Todo lo demás queda bloqueado con el motivo (se le informa a la IA)."""
    command = re.sub(r"\s+", "", req.command).upper()
    if command in ("ATRV", "AT RV"):
        return ValidatedRequest(req, "ATRV")
    if command.startswith("AT"):
        return _blocked(req, command, "los comandos AT cambian la configuración del adaptador; sólo se permite ATRV")
    if not command or len(command) % 2 or not _HEX.match(command):
        return _blocked(req, command, "no es un comando hexadecimal válido")
    service, rest = command[:2], command[2:]
    if service in BLOCKED_SERVICES:
        return _blocked(req, command, f"servicio 0x{service} bloqueado: {BLOCKED_SERVICES[service]}. "
                                      "Vektor sólo ejecuta lecturas, aunque se autoricen")
    module = (req.module or "").replace(" ", "").upper() or None

    if service in ("01", "06") and len(rest) == 2:
        pass
    elif service == "02" and len(rest) in (2, 4):
        command = command[:4] + "00"                        # freeze frame #0
    elif service in ("03", "07", "0A") and not rest:
        pass
    elif service == "09" and len(rest) == 2:
        if rest == "02":
            return _blocked(req, command, "el VIN no se le envía a la IA (ya tiene año, marca y modelo)")
    elif service in ("18", "19", "21", "22"):
        if service == "22" and len(rest) != 4:
            return _blocked(req, command, "pide un solo DID por comando (22 + 4 dígitos hex)")
        if service == "22" and rest == "F190":
            return _blocked(req, command, "el VIN no se le envía a la IA (ya tiene año, marca y modelo)")
        if not rest or len(rest) > 8:
            return _blocked(req, command, "longitud de petición inválida")
        if module is None:
            return _blocked(req, command, "falta `module`: el header del módulo (p. ej. 7E1 o 18DA18F1)")
        if _MODULE_11.match(module):
            rx = f"{int(module, 16) + 8:03X}"
        elif (m := _MODULE_29.match(module)) is not None:
            rx = f"18DAF1{m.group(1)}"
        else:
            return _blocked(req, command, f"header de módulo no reconocido: {module}")
        return ValidatedRequest(req, command, module, rx)
    else:
        return _blocked(req, command, f"servicio 0x{service} con esa longitud no es una lectura admitida")
    if module is not None:
        return _blocked(req, command, "los modos OBD genéricos (01–0A) van a todos los módulos: no lleves `module`")
    return ValidatedRequest(req, command)


def parse_block(text: str) -> tuple[str, list[OBDCommandRequest]]:
    """Separa el bloque ```vektor-obd``` de una respuesta en Markdown → (texto sin el bloque, pedidos)."""
    requests: list[OBDCommandRequest] = []
    for match in _BLOCK_RE.finditer(text):
        try:
            data = json.loads(match.group(1))
            items = data.get("requests", []) if isinstance(data, dict) else []
            requests += [OBDCommandRequest.model_validate(i) for i in items if isinstance(i, dict)]
        except (json.JSONDecodeError, ValidationError):
            continue
    return _BLOCK_RE.sub("", text).rstrip(), requests


def validate_all(requests: list[OBDCommandRequest]) -> list[ValidatedRequest]:
    validated = [validate(r) for r in requests]
    for extra in [v for v in validated if v.allowed][MAX_REQUESTS:]:
        extra.allowed, extra.blocked_reason = False, f"máximo {MAX_REQUESTS} comandos por solicitud"
    return validated


def results_message(results: list[CommandResult], declined: list[ValidatedRequest],
                    blocked: list[ValidatedRequest], note: str | None = None) -> str:
    """Mensaje que vuelve a la IA con lo leído. Pide interpretar y no volver a pedir lo rechazado."""
    lines = [("Resultados de las lecturas OBD que pediste (ejecutadas con autorización del usuario, ahora mismo, "
              "con el auto en el estado actual):")]
    for r in results:
        where = f" @ {r.module}" if r.module else ""
        if r.ok:
            lines.append(f"- {r.command}{where}: " + "; ".join(r.lines))
        else:
            lines.append(f"- {r.command}{where}: sin dato ({r.error})")
    if declined:
        lines.append("El usuario NO autorizó: " + ", ".join(v.command for v in declined)
                     + ". No los vuelvas a pedir; propón otra forma de obtener ese dato si es clave.")
    if blocked:
        lines.append("Bloqueados por Vektor (no se ejecutan nunca): "
                     + "; ".join(f"{v.command} — {v.blocked_reason}" for v in blocked))
    if note:
        lines.append(note)
    lines.append("Interpreta estos valores junto con el snapshot y actualiza tu diagnóstico. Pide más lecturas sólo "
                 "si siguen siendo necesarias.")
    return "\n".join(lines)
