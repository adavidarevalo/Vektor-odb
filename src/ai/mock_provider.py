"""Proveedor simulado (`--mock-ai`): prueba análisis, chat y cola offline sin red ni tokens.

Las respuestas salen del propio snapshot (patrón de trims, DTCs, voltajes, DIDs, notas y
comparación) y se emiten en trozos para ejercitar el streaming de la UI y el CLI.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

from ..config import PROVIDER_DEFAULTS, AIConfig, AIProviderName, model_supports_vision
from ..storage.database import Database
from .base_provider import BaseAIProvider, CompletionResult, Message, TextCallback, text_of

MOCK_MODEL = "mock-claude"


def mock_model(provider: AIProviderName) -> str:
    return f"mock-{provider}"


_SNAPSHOT_RE = re.compile(r"<snapshot>\s*(\{.*\})\s*</snapshot>", re.DOTALL)

_MISSING_HOWTO: dict[str, tuple[str, str]] = {
    "010A": ("Separa bomba/regulador de una fuga de vacío", "Manómetro en la válvula Schrader del riel"),
    "0122": ("Confirma presión de riel bajo carga", "Manómetro de combustible en el riel"),
    "0123": ("Confirma presión de riel bajo carga", "Manómetro de alta presión / datos del fabricante"),
    "015C": ("Diferencia sobrecalentamiento real de lectura errónea", "Termómetro infrarrojo en el cárter"),
    "0110": ("Medir caudal de aire real", "Calcular carga con MAP + RPM (speed-density)"),
    "010B": ("Vacío del múltiple en ralentí", "Vacuómetro en una toma del múltiple (esperado 50-70 kPa de vacío)"),
}


class MockAIProvider(BaseAIProvider):
    """Respuestas deterministas derivadas del snapshot: prueba el pipeline sin gastar tokens.
    Se hace pasar por el proveedor elegido (`mock-claude`, `mock-deepseek`, `mock-kimi`)."""

    simulated = True

    def __init__(self, db: Database, config: AIConfig, force_offline: bool = False, chunk_delay_s: float = 0.01,
                 provider: AIProviderName = "claude") -> None:
        super().__init__(db, config, force_offline)
        self._delay = chunk_delay_s
        self.provider = provider
        self.model_name = mock_model(provider)
        self.base_url = "mock://" + provider

    @property
    def supports_vision(self) -> bool:
        """Igual que el modelo real por defecto de ese proveedor (Claude y Kimi K3 sí; DeepSeek Pro no)."""
        return model_supports_vision(self.provider, PROVIDER_DEFAULTS[self.provider].model)

    def _stream(self, messages: list[Message], structured: bool, on_text: TextCallback) -> CompletionResult:
        first = text_of(messages[0]["content"])
        match = _SNAPSHOT_RE.search(first)
        snapshot: dict[str, Any] = json.loads(match.group(1)) if match else {}
        if structured:
            text = json.dumps(self._card(snapshot), ensure_ascii=False)
        else:
            question = text_of(messages[-1]["content"]).split("\n\n(Pregunta de seguimiento")[0]
            text = self._answer(snapshot, question)
            images = [b for b in messages[-1]["content"] if isinstance(b, dict) and b.get("type") == "image"] \
                if isinstance(messages[-1]["content"], list) else []
            if images:
                kinds = ", ".join(sorted({str(b.get("media_type")) for b in images}))
                text = (f"**Fotos recibidas ({len(images)}, {kinds}).** En una respuesta real compararía lo que se ve "
                        "con los datos OBD-II; si la foto está borrosa pediría otra toma.\n\n" + text)
        for i in range(0, len(text), 40):
            on_text(text[i : i + 40])
            time.sleep(self._delay)
        return CompletionResult(text=text, content=[{"type": "text", "text": text}], model=self.model_name,
                                input_tokens=len(json.dumps(messages)) // 4, output_tokens=len(text) // 4)

    @staticmethod
    def _bank_line(snapshot: dict[str, Any]) -> list[dict[str, str]]:
        evidence: list[dict[str, str]] = []
        for b in snapshot.get("metrics", {}).get("fuel", {}).get("banks", []):
            idle, load = b.get("total_idle"), b.get("total_load")
            if idle is not None and load is not None:
                evidence.append({
                    "pid": f"fuel.bank{b['bank']}",
                    "observation": f"Total trim B{b['bank']}: {idle:+.1f} % ralentí / {load:+.1f} % carga "
                                   f"(LTFT {b.get('ltft_avg', 0):+.1f} %)",
                    "interpretation": "La ECU agrega combustible; el exceso de aire pesa más con poco flujo"
                    if idle > load else "La corrección crece con la demanda de combustible",
                })
        return evidence

    def _card(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        metrics = snapshot.get("metrics", {})
        pattern = metrics.get("fuel", {}).get("pattern", "insufficient_data")
        electrical = metrics.get("electrical", {})
        dtcs = [d["code"] for d in snapshot.get("diagnostics", {}).get("dtcs", [])]
        caps = snapshot.get("capabilities", {})
        evidence = self._bank_line(snapshot)
        if electrical.get("running_voltage") is not None:
            evidence.append({"pid": "ATRV/0142", "observation": f"{electrical['running_voltage']} V con motor encendido",
                             "interpretation": f"Sistema de carga: {electrical.get('charging_status')}"})
        tests: list[dict[str, Any]] = []
        causes: list[dict[str, Any]]
        if pattern in ("vacuum_leak_suspected", "lean_overall"):
            causes = [
                {"title": "Fuga de vacío post-MAF (manguera PCV, junta del múltiple o booster de freno)",
                 "probability_pct": 60 if pattern == "vacuum_leak_suspected" else 30,
                 "technical_justification": "Trim positivo en ambos bancos, mayor en ralentí que bajo carga: "
                                            "el aire no medido es proporcionalmente mayor con poco caudal.",
                 "supporting_evidence": [e["observation"] for e in evidence[:2]] + dtcs[:2]},
                {"title": "Sensor MAF contaminado (sub-reporta caudal)",
                 "probability_pct": 25 if pattern == "vacuum_leak_suspected" else 45,
                 "technical_justification": "Un MAF sucio produce mezcla pobre en ambos bancos; suele afectar "
                                            "también a alto caudal.",
                 "supporting_evidence": ["P0171 y P0174 simultáneos" if {"P0171", "P0174"} <= set(dtcs) else
                                         "Trim positivo sostenido"]},
                {"title": "Presión de combustible baja (bomba o regulador)",
                 "probability_pct": 15 if pattern == "vacuum_leak_suspected" else 25,
                 "technical_justification": "Se descarta parcialmente porque el trim no empeora bajo carga.",
                 "supporting_evidence": ["0110/0104 sin anomalías de carga"]},
            ]
            tests = [
                {"name": "Prueba de humo en admisión", "procedure": "Motor apagado, inyectar humo por la toma "
                 "post-MAF a 1-2 psi; revisar PCV, juntas del múltiple, mangueras de vacío y booster.",
                 "expected_result": "Sin fugas visibles; cualquier salida de humo es la fuga.",
                 "tools": ["Máquina de humo"]},
                {"name": "MAF en ralentí caliente", "procedure": "ECT > 85 °C, accesorios apagados: leer 0110.",
                 "expected_result": "≈ 1 g/s por litro de cilindrada (3.5 L ≈ 3-4 g/s). Menor → MAF sucio.",
                 "tools": ["Escáner Vektor OBD"]},
                {"name": "Presión de combustible", "procedure": "Manómetro en el riel; ralentí y a 2500 rpm; "
                 "luego prueba de caída con motor apagado 10 min.",
                 "expected_result": "Dentro de especificación del fabricante y caída < 10 % en 10 min.",
                 "tools": ["Manómetro de combustible"]},
            ]
            severity, safe = "medium", "with_caution"
            summary = ("Mezcla pobre en ambos bancos con patrón de fuga de vacío" if pattern ==
                       "vacuum_leak_suspected" else "Mezcla pobre sostenida en todo el rango") + \
                      (f" (DTCs {', '.join(sorted(set(dtcs)))})." if dtcs else ".")
        elif pattern == "fuel_delivery_suspected":
            causes = [
                {"title": "Bomba de combustible débil o filtro obstruido", "probability_pct": 55,
                 "technical_justification": "El trim empeora al aumentar la demanda de combustible.",
                 "supporting_evidence": [e["observation"] for e in evidence[:2]]},
                {"title": "Inyectores parcialmente obstruidos", "probability_pct": 30,
                 "technical_justification": "Caudal insuficiente a alta demanda.", "supporting_evidence": []},
                {"title": "Regulador de presión defectuoso", "probability_pct": 15,
                 "technical_justification": "Presión cae bajo carga.", "supporting_evidence": []},
            ]
            tests = [{"name": "Presión y caudal de combustible", "procedure": "Manómetro en el riel a 2500 rpm y "
                      "prueba de caudal en 15 s.", "expected_result": "Presión estable bajo carga.",
                      "tools": ["Manómetro", "Probeta"]}]
            severity, safe, summary = "medium", "with_caution", "Mezcla pobre que empeora bajo carga."
        else:
            causes = [{"title": "Sin anomalías en la telemetría medida", "probability_pct": 80,
                       "technical_justification": "Trims dentro de ±10 %, carga y temperaturas normales.",
                       "supporting_evidence": [e["observation"] for e in evidence[:2]]},
                      {"title": "Falla intermitente no capturada en esta ventana", "probability_pct": 20,
                       "technical_justification": "Una sesión corta puede no cubrir la condición de falla.",
                       "supporting_evidence": dtcs[:3]}]
            tests = [{"name": "Grabar sesión 'driving' más larga", "procedure": "15-20 min con ralentí, ciudad y "
                      "carretera.", "expected_result": "Ventana suficiente para comparar condiciones.",
                      "tools": ["Vektor OBD"]}]
            severity, safe, summary = ("low" if not dtcs else "medium"), "yes", \
                "Parámetros medidos dentro de rango" + (f"; revisar {', '.join(dtcs)}." if dtcs else ".")
        if electrical.get("charging_status") == "undercharging":
            causes[-1]["probability_pct"] = max(5, causes[-1]["probability_pct"] - 10)
            causes.append({"title": "Alternador/regulador con subcarga", "probability_pct": 10,
                           "technical_justification": f"{electrical.get('running_voltage')} V en marcha < 13.2 V.",
                           "supporting_evidence": ["ATRV"]})
            tests.append({"name": "Caída de tensión en circuito de carga", "procedure": "Multímetro B+ alternador a "
                          "B+ batería a 2000 rpm con carga eléctrica.", "expected_result": "< 0.3 V",
                          "tools": ["Multímetro"]})
        # --- Fase 4: DIDs, notas del técnico y comparación -----------------------------------
        for ext in snapshot.get("extended", []):
            if ext.get("key", "").startswith("misfire") and ext.get("max", 0) > ext.get("min", 0):
                evidence.append({"pid": f"{ext.get('module')} 22{ext.get('did')}",
                                 "observation": f"{ext.get('name')}: {ext.get('min'):g} → {ext.get('max'):g} "
                                                f"{ext.get('unit', '')}".strip(),
                                 "interpretation": "Misfires acumulándose en un solo cilindro: con mezcla pobre "
                                                   "la combustión se vuelve inestable en ralentí"})
            elif ext.get("out_of_range"):
                evidence.append({"pid": f"{ext.get('module')} 22{ext.get('did')}",
                                 "observation": f"{ext.get('name')} máx. {ext.get('max'):g} {ext.get('unit', '')}",
                                 "interpretation": "Fuera del rango esperado declarado en el perfil"})
        for note in snapshot.get("knowledge", [])[:3]:
            if note.get("category") in ("measurement", "repair"):
                value = f" = {note['value']:g} {note.get('unit') or ''}".rstrip() if note.get("value") is not None else ""
                evidence.append({"pid": f"nota {note.get('date')}",
                                 "observation": f"{note.get('title')}{value}",
                                 "interpretation": f"Dato del técnico ({note.get('reason')})"})
        comparison = snapshot.get("comparison")
        if comparison:
            verdict = comparison.get("verdict")
            summary = f"[Comparación #{comparison['baseline']['session_id']}→#{comparison['test']['session_id']}: " \
                      f"{verdict}] " + summary
            if comparison.get("dtcs_resolved"):
                evidence.append({"pid": "DTC", "observation": "Ya no aparecen: " + ", ".join(comparison["dtcs_resolved"]),
                                 "interpretation": "Confirmar con un ciclo de manejo y monitores completos"})
        missing = []
        for label in caps.get("missing_key_sensors", [])[:4]:
            code = label.split(" ")[0]
            why, how = _MISSING_HOWTO.get(code, ("Ampliaría la evidencia disponible", "Instrumento externo"))
            missing.append({"sensor": label, "why_it_matters": why, "how_to_obtain": how})
        return {"summary": summary, "severity": severity, "safe_to_drive": safe, "probable_causes": causes,
                "measured_evidence": evidence or [{"pid": "—", "observation": "Sin trims registrados",
                                                   "interpretation": "Grabar más telemetría"}],
                "missing_data": missing, "physical_tests": tests,
                "obd_requests": self._requests(snapshot)}

    @staticmethod
    def _requests(snapshot: dict[str, Any]) -> list[dict[str, str]]:
        """Simula que la IA quiere confirmar los trims y el voltaje en este momento (con autorización)."""
        supported = set(snapshot.get("capabilities", {}).get("supported_pids", []))
        wanted = [("0106", "STFT banco 1 ahora: si sigue > +10 % en ralentí caliente, apoya fuga de vacío"),
                  ("0107", "LTFT banco 1 ahora, para ver si la corrección ya se aprendió"),
                  ("0105", "Temperatura del refrigerante: los trims sólo valen con el motor caliente (> 80 °C)")]
        out = [{"command": c, "module": "", "reason": r} for c, r in wanted if not supported or c in supported]
        return out + [{"command": "ATRV", "module": "", "reason": "Voltaje en el conector: 13.5–14.8 V con motor en marcha"}]

    def _answer(self, snapshot: dict[str, Any], question: str) -> str:
        if question.startswith("Resultados de las lecturas OBD"):
            read = [line for line in question.splitlines() if line.startswith("- ")]
            return "\n".join([f"**Lecturas recibidas ({self.info.label}, simulado)**", "",
                               *read, "", ("Con estos valores el diagnóstico de la tarjeta se mantiene: confirma con "
                                           "la prueba física de mayor probabilidad antes de cambiar piezas.")])
        if any(word in question.lower() for word in ("lee", "mide", "revisa", "verifica", "comprueba")):
            return (f"**Respuesta simulada ({self.info.label})**: para responder necesito leer el auto ahora.\n\n"
                    "```vektor-obd\n"
                    '{"requests": [{"command": "010C", "reason": "RPM actuales para saber si está en ralentí"}, '
                    '{"command": "0106", "reason": "STFT B1 en este momento"}, '
                    '{"command": "04", "reason": "(prueba: debe quedar bloqueado)"}]}\n```')
        findings = snapshot.get("metrics", {}).get("findings", [])
        missing = snapshot.get("capabilities", {}).get("missing_key_sensors", [])
        lines = [f"**Respuesta simulada ({self.info.label})** a: _{question.strip()}_", "",
                 "Datos medidos relevantes:"]
        lines += [f"- {f}" for f in findings[:4]] or ["- Sin hallazgos fuera de rango en la ventana analizada."]
        notes = snapshot.get("knowledge", [])
        if notes:
            lines += ["", "Notas del técnico consideradas:"]
            lines += [f"- {n.get('title')} ({n.get('date')}, {n.get('reason')})" for n in notes[:3]]
        comparison = snapshot.get("comparison")
        if comparison:
            lines += ["", f"Comparación de sesiones: **{comparison.get('verdict')}** — {comparison.get('summary')}"]
        if missing:
            lines += ["", f"No disponible en este auto: {', '.join(missing[:3])}."]
        lines += ["", ("Siguiente paso: ejecuta la prueba física de mayor probabilidad de la tarjeta y repite la "
                       "captura en `driving` para confirmar.")]
        return "\n".join(lines)
