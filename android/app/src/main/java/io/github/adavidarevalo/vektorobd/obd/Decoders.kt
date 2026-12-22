package io.github.adavidarevalo.vektorobd.obd

/**
 * Pure decoders (no I/O) for SAE J1979: supported-PID bitmaps, Mode 01, readiness (0101),
 * DTCs (Mode 03/07/0A) and VIN (0902). Port of src/obd/decoders.py.
 */

class DecodeException(message: String) : Exception(message)

/** Names in Spanish, English and Portuguese (the app's three languages). */
data class Names(val es: String, val en: String, val pt: String) {
    fun get(lang: String): String = when (lang) { "es" -> es; "pt" -> pt; else -> en }
}

class PidDef(val pid: Int, val names: Names, val unit: String, val length: Int, val decode: (ByteArray) -> Double)

private fun u16(d: ByteArray) = (d.u(0) shl 8) or d.u(1)
private fun pct(d: ByteArray) = d.u(0) * 100.0 / 255.0
private fun temp(d: ByteArray) = (d.u(0) - 40).toDouble()
private fun trim(d: ByteArray) = (d.u(0) - 128) * 100.0 / 128.0
private fun o2(d: ByteArray) = d.u(0) / 200.0

private fun def(pid: Int, es: String, en: String, pt: String, unit: String, len: Int, f: (ByteArray) -> Double) =
    PidDef(pid, Names(es, en, pt), unit, len, f)

val PID_TABLE: Map<Int, PidDef> = listOf(
    def(0x04, "Carga calculada del motor", "Calculated engine load", "Carga calculada do motor", "%", 1, ::pct),
    def(0x05, "Temperatura refrigerante", "Coolant temperature", "Temperatura do arrefecimento", "°C", 1, ::temp),
    def(0x06, "STFT banco 1", "STFT bank 1", "STFT banco 1", "%", 1, ::trim),
    def(0x07, "LTFT banco 1", "LTFT bank 1", "LTFT banco 1", "%", 1, ::trim),
    def(0x08, "STFT banco 2", "STFT bank 2", "STFT banco 2", "%", 1, ::trim),
    def(0x09, "LTFT banco 2", "LTFT bank 2", "LTFT banco 2", "%", 1, ::trim),
    def(0x0A, "Presión de combustible", "Fuel pressure", "Pressão de combustível", "kPa", 1) { it.u(0) * 3.0 },
    def(0x0B, "Presión del colector (MAP)", "Intake manifold pressure (MAP)", "Pressão do coletor (MAP)", "kPa", 1) { it.u(0).toDouble() },
    def(0x0C, "RPM del motor", "Engine RPM", "RPM do motor", "rpm", 2) { u16(it) / 4.0 },
    def(0x0D, "Velocidad", "Vehicle speed", "Velocidade", "km/h", 1) { it.u(0).toDouble() },
    def(0x0E, "Avance de encendido", "Timing advance", "Avanço de ignição", "°", 1) { it.u(0) / 2.0 - 64.0 },
    def(0x0F, "Temperatura aire admisión", "Intake air temperature", "Temperatura do ar de admissão", "°C", 1, ::temp),
    def(0x10, "Flujo de aire (MAF)", "Mass air flow (MAF)", "Fluxo de ar (MAF)", "g/s", 2) { u16(it) / 100.0 },
    def(0x11, "Posición del acelerador", "Throttle position", "Posição do acelerador", "%", 1, ::pct),
    def(0x14, "Sensor O2 B1S1", "O2 sensor B1S1", "Sensor O2 B1S1", "V", 2, ::o2),
    def(0x15, "Sensor O2 B1S2", "O2 sensor B1S2", "Sensor O2 B1S2", "V", 2, ::o2),
    def(0x18, "Sensor O2 B2S1", "O2 sensor B2S1", "Sensor O2 B2S1", "V", 2, ::o2),
    def(0x19, "Sensor O2 B2S2", "O2 sensor B2S2", "Sensor O2 B2S2", "V", 2, ::o2),
    def(0x1F, "Tiempo desde arranque", "Run time since start", "Tempo desde a partida", "s", 2) { u16(it).toDouble() },
    def(0x21, "Distancia con MIL encendida", "Distance with MIL on", "Distância com MIL acesa", "km", 2) { u16(it).toDouble() },
    def(0x2F, "Nivel de combustible", "Fuel level", "Nível de combustível", "%", 1, ::pct),
    def(0x31, "Distancia desde borrado", "Distance since codes cleared", "Distância desde a limpeza", "km", 2) { u16(it).toDouble() },
    def(0x33, "Presión barométrica", "Barometric pressure", "Pressão barométrica", "kPa", 1) { it.u(0).toDouble() },
    def(0x42, "Voltaje del módulo", "Control module voltage", "Tensão do módulo", "V", 2) { u16(it) / 1000.0 },
    def(0x43, "Carga absoluta", "Absolute load", "Carga absoluta", "%", 2) { u16(it) * 100.0 / 255.0 },
    def(0x44, "Lambda comandada", "Commanded lambda", "Lambda comandada", "λ", 2) { u16(it) * 2.0 / 65536.0 },
    def(0x45, "Acelerador relativo", "Relative throttle", "Acelerador relativo", "%", 1, ::pct),
    def(0x46, "Temperatura ambiente", "Ambient temperature", "Temperatura ambiente", "°C", 1, ::temp),
    def(0x49, "Pedal del acelerador D", "Accelerator pedal D", "Pedal do acelerador D", "%", 1, ::pct),
    def(0x4C, "Acelerador comandado", "Commanded throttle", "Acelerador comandado", "%", 1, ::pct),
    def(0x5C, "Temperatura de aceite", "Engine oil temperature", "Temperatura do óleo", "°C", 1, ::temp),
    def(0x5E, "Consumo de combustible", "Fuel rate", "Consumo de combustível", "L/h", 2) { u16(it) / 20.0 },
    def(0xA6, "Odómetro", "Odometer", "Hodômetro", "km", 4) {
        ((it.u(0).toLong() shl 24) or (it.u(1).toLong() shl 16) or (it.u(2).toLong() shl 8) or it.u(3).toLong()) / 10.0
    },
).associateBy { it.pid }

/** PIDs that are only bitmaps of other PIDs (0100, 0120…). */
val BITMAP_PIDS = setOf(0x00, 0x20, 0x40, 0x60, 0x80, 0xA0, 0xC0, 0xE0)

data class PidReading(val pid: Int, val value: Double)

/** 4 bytes A..D: bit 7 of A is base+1 and bit 0 of D is base+32. */
fun decodeSupportedBitmap(base: Int, data: ByteArray): Set<Int> {
    if (data.size < 4) throw DecodeException("Truncated PID bitmap (${data.size} bytes)")
    val value = (data.u(0).toLong() shl 24) or (data.u(1).toLong() shl 16) or (data.u(2).toLong() shl 8) or data.u(3).toLong()
    return (0 until 32).filter { value and (1L shl (31 - it)) != 0L }.map { base + it + 1 }.toSet()
}

/** payload = [0x41, PID, data...] */
fun decodeMode01(payload: ByteArray): PidReading {
    if (payload.size < 3 || payload.u(0) != 0x41) throw DecodeException("Invalid Mode 01 response: ${payload.toHex(" ")}")
    val def = PID_TABLE[payload.u(1)] ?: throw DecodeException("PID %02X has no decoder".format(payload.u(1)))
    if (payload.size - 2 < def.length) throw DecodeException("PID %02X: expected ${def.length} bytes".format(def.pid))
    return PidReading(def.pid, def.decode(payload.copyOfRange(2, 2 + def.length)))
}

enum class DtcKind { STORED, PENDING, PERMANENT }

data class Dtc(val code: String, val kind: DtcKind)

private const val DTC_LETTERS = "PCBU"

fun dtcFromBytes(a: Int, b: Int): String =
    "${DTC_LETTERS[(a shr 6) and 3]}${(a shr 4) and 3}%X%X%X".format(a and 0x0F, b shr 4, b and 0x0F)

fun dtcToBytes(code: String): ByteArray {
    if (!Regex("[PCBU][0-3][0-9A-F]{3}").matches(code)) throw DecodeException("Invalid DTC: $code")
    val a = (DTC_LETTERS.indexOf(code[0]) shl 6) or (code[1].digitToInt() shl 4) or code[2].digitToInt(16)
    return byteArrayOf(a.toByte(), code.substring(3, 5).toInt(16).toByte())
}

private val DTC_MODE_RESPONSE = mapOf(0x43 to DtcKind.STORED, 0x47 to DtcKind.PENDING, 0x4A to DtcKind.PERMANENT)

/** payload = [0x43|0x47|0x4A, (number of DTCs on CAN), A1, B1, A2, B2, ...] */
fun decodeDtcPayload(payload: ByteArray, hasCountByte: Boolean): List<Dtc> {
    if (payload.isEmpty() || payload.u(0) !in DTC_MODE_RESPONSE) throw DecodeException("Invalid DTC response: ${payload.toHex(" ")}")
    val kind = DTC_MODE_RESPONSE.getValue(payload.u(0))
    var body = if (hasCountByte && payload.size >= 2) payload.copyOfRange(2, payload.size) else payload.copyOfRange(1, payload.size)
    if (hasCountByte && payload.size >= 2) body = body.copyOfRange(0, minOf(body.size, payload.u(1) * 2))
    val out = LinkedHashMap<String, Dtc>()
    var i = 0
    while (i + 1 < body.size) {
        val a = body.u(i)
        val b = body.u(i + 1)
        if (a != 0 || b != 0) dtcFromBytes(a, b).let { out.putIfAbsent(it, Dtc(it, kind)) }
        i += 2
    }
    return out.values.toList()
}

data class Readiness(val milOn: Boolean, val dtcCount: Int, val total: Int, val incomplete: Int)

/** Mode 01 PID 01: A=MIL+count, B=continuous monitors, C=available, D=incomplete (spark ignition counts). */
fun decodeReadiness(data: ByteArray): Readiness {
    if (data.size < 4) throw DecodeException("Truncated 0101 response")
    val a = data.u(0); val b = data.u(1); val c = data.u(2); val d = data.u(3)
    var total = 0
    var incomplete = 0
    for (bit in 0..2) if (b and (1 shl bit) != 0) { total++; if (b and (1 shl (bit + 4)) != 0) incomplete++ }
    for (bit in 0..7) if (c and (1 shl bit) != 0) { total++; if (d and (1 shl bit) != 0) incomplete++ }
    return Readiness(a and 0x80 != 0, a and 0x7F, total, incomplete)
}

private val VIN_RE = Regex("^[A-HJ-NPR-Z0-9]{17}$")
private val VIN_WEIGHTS = intArrayOf(8, 7, 6, 5, 4, 3, 2, 10, 0, 9, 8, 7, 6, 5, 4, 3, 2)
private fun vinValue(c: Char): Int = when (c) {
    in '0'..'9' -> c - '0'
    in "AJ" -> 1; in "BKS" -> 2; in "CLT" -> 3; in "DMU" -> 4; in "ENV" -> 5; in "FW" -> 6
    in "GPX" -> 7; in "HY" -> 8; in "RZ" -> 9
    else -> 0
}

/** Check digit (position 9) per 49 CFR 565, mandatory only in North America. */
fun vinCheckDigit(vin: String): Char {
    val r = vin.uppercase().withIndex().sumOf { (i, c) -> vinValue(c) * VIN_WEIGHTS[i] } % 11
    return if (r == 10) 'X' else ('0' + r)
}

/** payload = [0x49, 0x02, (items on CAN), 17 ASCII bytes...] possibly padded with 0x00. */
fun decodeVin(payload: ByteArray): String {
    if (payload.size < 2 || payload.u(0) != 0x49 || payload.u(1) != 0x02) throw DecodeException("Invalid 0902 response")
    val text = payload.drop(2).map { it.toInt() and 0xFF }.filter { it in 0x30..0x39 || it in 0x41..0x5A }
        .joinToString("") { it.toChar().toString() }
    if (text.length < 17) throw DecodeException("Incomplete VIN (${text.length} characters)")
    val vin = text.takeLast(17)
    if (!VIN_RE.matches(vin)) throw DecodeException("VIN with invalid characters")
    return vin
}
