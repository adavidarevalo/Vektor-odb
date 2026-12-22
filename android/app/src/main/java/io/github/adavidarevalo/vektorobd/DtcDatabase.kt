package io.github.adavidarevalo.vektorobd

import android.content.Context

/**
 * Code descriptions without internet: OBDex titles (CC0, English) from assets/dtc_titles.tsv, plus the
 * desktop app's short Spanish table for the most common codes.
 */
class DtcDatabase(context: Context) {
    private val english: Map<String, String> = try {
        context.assets.open("dtc_titles.tsv").bufferedReader().useLines { lines ->
            lines.mapNotNull { line -> line.split('\t', limit = 2).takeIf { it.size == 2 }?.let { it[0] to it[1] } }.toMap()
        }
    } catch (_: java.io.IOException) {
        emptyMap() // asset not generated (see android/tools/make_dtc_asset.py)
    }

    fun describe(code: String, lang: String): String? = if (lang == "es") SPANISH[code] ?: english[code] else english[code]

    /** P1xxx, B1xxx, C1xxx, U1xxx (and P3xxx, U3xxx): their meaning depends on the manufacturer. */
    fun isManufacturerSpecific(code: String): Boolean = code.length == 5 && (code[1] == '1' || code[1] == '3')

    companion object {
        /** Same texts as DTC_DESCRIPTIONS in src/obd/decoders.py. */
        private val SPANISH = mapOf(
            "P0010" to "Actuador posición árbol de levas 'A' - circuito (Banco 1)",
            "P0011" to "Árbol de levas 'A' - avance excesivo (Banco 1)",
            "P0101" to "Sensor MAF - rango/rendimiento",
            "P0102" to "Sensor MAF - entrada baja",
            "P0106" to "Sensor MAP - rango/rendimiento",
            "P0113" to "Sensor IAT - entrada alta",
            "P0117" to "Sensor ECT - entrada baja",
            "P0128" to "Termostato - temperatura de refrigerante bajo lo regulado",
            "P0131" to "Sensor O2 B1S1 - voltaje bajo",
            "P0133" to "Sensor O2 B1S1 - respuesta lenta",
            "P0171" to "Sistema demasiado pobre (Banco 1)",
            "P0172" to "Sistema demasiado rico (Banco 1)",
            "P0174" to "Sistema demasiado pobre (Banco 2)",
            "P0175" to "Sistema demasiado rico (Banco 2)",
            "P0300" to "Falla de encendido aleatoria/múltiple",
            "P0301" to "Falla de encendido cilindro 1",
            "P0302" to "Falla de encendido cilindro 2",
            "P0303" to "Falla de encendido cilindro 3",
            "P0304" to "Falla de encendido cilindro 4",
            "P0305" to "Falla de encendido cilindro 5",
            "P0306" to "Falla de encendido cilindro 6",
            "P0335" to "Sensor posición cigüeñal 'A' - circuito",
            "P0340" to "Sensor posición árbol de levas 'A' - circuito",
            "P0401" to "Flujo EGR insuficiente",
            "P0420" to "Eficiencia del catalizador bajo el umbral (Banco 1)",
            "P0430" to "Eficiencia del catalizador bajo el umbral (Banco 2)",
            "P0440" to "Sistema EVAP - mal funcionamiento",
            "P0442" to "Sistema EVAP - fuga pequeña detectada",
            "P0455" to "Sistema EVAP - fuga grande detectada",
            "P0456" to "Sistema EVAP - fuga muy pequeña detectada",
            "P0500" to "Sensor de velocidad del vehículo 'A'",
            "P0505" to "Sistema de control de ralentí",
            "P0562" to "Voltaje del sistema bajo",
            "P0700" to "Sistema de control de transmisión (solicitud MIL)",
        )
    }
}
