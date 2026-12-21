"""Asistente por síntoma: qué lecturas, códigos y pruebas físicas importan para cada queja típica del taller.

Cada síntoma junta PIDs estándar (Mode 01), roles de DIDs (ver wheels_transmission.role_of), módulos cuyos
códigos hay que mirar y las comprobaciones físicas que confirman o descartan. No diagnostica: ordena la
información y marca de dónde sale cada dato (estándar, OBDb sin verificar, verificado en este auto).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Symptom:
    id: str
    title: str
    summary: str
    pids: tuple[str, ...]                  # claves de lecturas estándar ("010C", "0105", "ATRV"…)
    roles: tuple[str, ...]                 # roles de DIDs ("tire_pressure_fl", "atf_temp"…)
    module_words: tuple[str, ...]          # módulos cuyos códigos importan (se buscan en el nombre)
    dtc_prefixes: tuple[str, ...]          # familias de códigos relacionadas ("C07", "P07"…)
    checks: tuple[str, ...]                # pruebas físicas, en orden
    question: str                          # pregunta para el copiloto


_TIRES = tuple(f"tire_{k}_{p}" for k in ("pressure", "temp") for p in ("fl", "fr", "rl", "rr"))
_WHEELS = tuple(f"wheel_speed_{p}" for p in ("fl", "fr", "rl", "rr"))

SYMPTOMS: tuple[Symptom, ...] = (
    Symptom(
        "tpms_no_code", "Testigo de llantas (TPMS) encendido sin código",
        "El testigo de presión enciende o parpadea y el escaneo del motor no muestra nada.",
        ("010D",), _TIRES + _WHEELS, ("TPMS", "llanta", "BCM", "carrocer"), ("C07", "C15", "C16", "B1"),
        ("Mide las 4 llantas y la de refacción con manómetro, en frío, contra la etiqueta de la puerta.",
         "Si una presión sale 0 o no cambia: ese sensor no transmite (batería del sensor, ~7–10 años).",
         "Testigo que parpadea ~1 min y queda fijo = falla de sensor; fijo sin parpadeo = presión baja.",
         ("Tras cambiar o rotar llantas: reaprendizaje de los sensores con la herramienta o el procedimiento "
          "del fabricante."),
         "Busca fuga: agua jabonosa en válvula, talón y banda de rodamiento de la llanta más baja."),
        "Testigo de TPMS encendido sin código de motor. Con las presiones, temperaturas y velocidades de rueda "
        "adjuntas, ¿qué llanta o sensor es sospechoso y qué compruebo primero?"),
    Symptom(
        "cold_shift", "Tirón o cambio brusco en frío",
        "La caja golpea o tironea en los primeros minutos y mejora al calentar.",
        ("0105", "010C", "010D", "0111", "0104"), ("atf_temp", "gear", "gear_commanded", "tc_slip"),
        ("TCM", "Transmis", "ECM", "Motor"), ("P07", "P08", "P09", "U0"),
        ("Revisa nivel y estado del ATF a temperatura de operación (color, olor a quemado, limalla).",
         "Graba el mismo trayecto en frío y en caliente y compara: marcha comandada vs actual y deslizamiento.",
         "Comprueba soportes de motor y caja: un soporte roto se siente como tirón en los cambios.",
         ("Si hay códigos de solenoide o de relación de marcha en el TCM, revisa conector y resistencia del "
          "solenoide antes de cambiar piezas."),
         "Pregunta por actualizaciones o reinicio de adaptaciones del fabricante (TSB) para ese modelo."),
        "Tirón o cambio brusco en frío. Con la temperatura de ATF, marchas, deslizamiento y códigos adjuntos, "
        "¿es comportamiento normal en frío o apunta a nivel de ATF, solenoide, adaptación o soportes?"),
    Symptom(
        "abs_intermittent", "ABS / control de estabilidad intermitente",
        "Testigo de ABS o ESC que aparece y desaparece, a veces en baches o con lluvia.",
        ("010D", "ATRV", "0142"), _WHEELS, ("ABS", "ESC", "VSA", "freno", "Frenos"), ("C00", "C01", "C10", "U0"),
        (("Maneja en recta a velocidad constante y compara las 4 velocidades de rueda: la que difiere o cae a 0 "
         "es la del sensor sospechoso."),
         "Inspecciona sensor, tono/anillo magnético y rodamiento de esa rueda (suciedad, juego, óxido).",
         "Revisa el cableado del sensor en la zona de la suspensión (roces, conector con agua).",
         "Comprueba voltaje de batería y caída de tensión en la masa del módulo ABS.",
         "Una llanta de otra medida o muy baja también genera diferencia de giro."),
        "ABS/ESC intermitente. Con las velocidades de rueda, voltaje y códigos del módulo de frenos adjuntos, "
        "¿qué sensor o rueda es sospechosa y qué compruebo físicamente?"),
    Symptom(
        "atf_hot", "Transmisión se calienta (subidas, remolque, tráfico)",
        "Aviso de temperatura de caja, olor a aceite quemado o la caja entra en modo de protección.",
        ("0105", "010D", "010C", "0104"), ("atf_temp", "tc_slip", "gear", "gear_commanded"),
        ("TCM", "Transmis"), ("P07", "P0218", "P0711", "P0712", "P0713"),
        ("Verifica nivel de ATF y que no esté quemado.",
         "Revisa el enfriador de caja (radiador/intercambiador) y sus mangueras: obstrucción o fuga.",
         ("En crucero, el convertidor debería ir bloqueado (deslizamiento cercano a 0): si no, revisa el embrague "
         "del convertidor."),
         "Compara la temperatura de ATF de la app con un termómetro IR en el cárter de la caja."),
        "La transmisión se calienta. Con la temperatura de ATF, deslizamiento y marchas adjuntos, ¿es carga "
        "normal o apunta a enfriador, nivel o convertidor?"),
    Symptom(
        "rough_idle", "Ralentí inestable o falla de encendido",
        "El motor vibra en ralentí, se siente falla o hay misfires acumulados.",
        ("010C", "0105", "0106", "0107", "0108", "0109", "0110", "010B", "010E", "0104"), ("oil_temp",),
        ("ECM", "Motor"), ("P030", "P017", "P0171", "P0174", "P050", "P010"),
        (("Fíjate en el ajuste de combustible (STFT/LTFT): muy positivo en ralentí y normal en crucero apunta a "
         "fuga de vacío."),
         "Busca la fuga con humo o con limpiador de carburador alrededor de mangueras y múltiple.",
         "Intercambia bobina/bujía del cilindro sospechoso y mira si el misfire se mueve.",
         "Mide presión de combustible si el ajuste es positivo en todos los regímenes."),
        "Ralentí inestable. Con los ajustes de combustible, MAF/MAP, temperaturas y códigos adjuntos, ¿apunta a "
        "fuga de vacío, encendido o combustible y qué pruebo primero?"),
    Symptom(
        "charging", "Batería o carga (arranque débil, testigo de batería)",
        "Arranca con dificultad, la batería se descarga o enciende el testigo de carga.",
        ("ATRV", "0142", "010C"), ("battery_voltage", "battery_soc"),
        ("ECM", "Motor", "BCM", "carrocer"), ("P056", "P062", "B1", "U0"),
        ("Voltaje en reposo (motor apagado, 1 h): ~12.6 V cargada; <12.2 V descargada.",
         "Con motor en marcha y consumos encendidos: 13.5–14.7 V; menos = alternador o correa.",
         "Mide caída de tensión en positivo y masa durante el arranque (<0.5 V cada uno).",
         "Prueba de consumo parásito con el auto dormido (<50 mA típico)."),
        "Problema de batería o carga. Con el voltaje adjunto, ¿qué apunta a batería, alternador o consumo "
        "parásito y qué mido primero?"),
)

PID_LABELS: dict[str, tuple[str, str]] = {
    "010C": ("RPM", "rpm"), "010D": ("Velocidad", "km/h"), "0105": ("Refrigerante", "°C"),
    "0104": ("Carga calculada", "%"), "0111": ("Acelerador", "%"), "0106": ("STFT banco 1", "%"),
    "0107": ("LTFT banco 1", "%"), "0108": ("STFT banco 2", "%"), "0109": ("LTFT banco 2", "%"),
    "0110": ("MAF", "g/s"), "010B": ("MAP", "kPa"), "010E": ("Avance de encendido", "°"),
    "0142": ("Voltaje del módulo de control", "V"), "ATRV": ("Voltaje de batería (adaptador)", "V"),
}


def symptom(symptom_id: str) -> Symptom:
    return next(s for s in SYMPTOMS if s.id == symptom_id)
