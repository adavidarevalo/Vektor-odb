package io.github.adavidarevalo.vektorobd.obd

import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.max
import kotlin.math.min
import kotlin.math.pow
import kotlin.math.roundToInt
import kotlin.math.sin
import kotlin.random.Random

/**
 * vLinker FS + ECU simulator for trying the app without a car. It answers at ELM327 text level
 * (echo, headers, spaces, SEARCHING..., NO DATA) and frames the ECU replies as ISO-TP, so the real
 * parser and decoders run exactly as with a car. Port of the "sedan-i4-map" and "suv-v6-maf" profiles of
 * src/obd/mock_transport.py (without Mode 06, freeze frame or the other modules).
 */
class MockTransport(val profile: MockProfile = MockProfile.SUV_V6_MAF, private val latencyMs: Long = 8) : Transport {
    private val rng = Random(1979)
    private var t0 = System.currentTimeMillis()
    private var open = false
    private var echo = true
    private var spaces = true
    private var headers = false
    private var connected = false
    private val stored = profile.stored.toMutableList()
    private val pending = profile.pending.toMutableList()

    override val name: String get() = "Simulator · ${profile.label}"
    override val isOpen: Boolean get() = open

    override fun open() { open = true; t0 = System.currentTimeMillis() }
    override fun close() { open = false }

    override fun exchange(command: String, timeoutMs: Long): String {
        if (!open) throw TransportDisconnectedException("Transport is closed")
        Thread.sleep(latencyMs)
        val cmd = command.trim().uppercase().replace(" ", "")
        val body = handle(cmd)
        val prefix = if (echo) command.trim() + "\r" else ""
        return prefix + body.joinToString("\r") + "\r\r"
    }

    private fun handle(cmd: String): List<String> {
        if (cmd.startsWith("AT")) return handleAt(cmd.substring(2))
        if (cmd.startsWith("ST")) return listOf("OK")
        if (cmd.isEmpty() || cmd.any { it !in "0123456789ABCDEF" } || cmd.length % 2 != 0) return listOf("?")
        val lines = mutableListOf<String>()
        if (!connected) { lines += "SEARCHING..."; connected = true }
        lines += handleObd(hexToBytes(cmd))
        return lines
    }

    private fun handleAt(at: String): List<String> {
        when (at) {
            "Z" -> { echo = true; spaces = true; headers = false; connected = false; return listOf("", "ELM327 v2.3") }
            "I" -> return listOf("ELM327 v2.3")
            "@1" -> return listOf("vLinker FS USB (Vektor simulator)")
            "RV" -> return listOf("%.1fV".format(java.util.Locale.US, state().voltage))
            "DP" -> return listOf(if (connected) "AUTO, ${profile.protocolDescription}" else "AUTO")
            "DPN" -> return listOf(if (connected) "A${profile.protocolNumber}" else "A0")
            "E0" -> echo = false
            "E1" -> echo = true
            "S0" -> spaces = false
            "S1" -> spaces = true
            "H0" -> headers = false
            "H1" -> headers = true
            "L0", "L1", "D", "PC", "AT0", "AT1", "AT2" -> {}
            else -> if (at.startsWith("SP") || at.startsWith("TP")) connected = false else return listOf("?")
        }
        return listOf("OK")
    }

    private fun handleObd(request: ByteArray): List<String> {
        val mode = request.u(0)
        val pid = if (request.size > 1) request.u(1) else null
        val s = state()
        val replies = mutableListOf<Pair<String, ByteArray>>()
        when {
            mode == 0x01 && pid != null -> {
                mode01(profile.pids, pid, s, readiness = true)?.let { replies += profile.ecmHeader to it }
                if (profile.tcmHeader != null) mode01(profile.tcmPids, pid, s, readiness = false)?.let { replies += profile.tcmHeader to it }
            }
            mode == 0x03 || mode == 0x07 || mode == 0x0A -> {
                val codes = when (mode) { 0x03 -> stored; 0x07 -> pending; else -> profile.permanent }
                replies += profile.ecmHeader to (byteArrayOf((mode + 0x40).toByte(), codes.size.toByte()) +
                    codes.fold(ByteArray(0)) { acc, c -> acc + dtcToBytes(c) })
            }
            mode == 0x04 -> { stored.clear(); pending.clear(); replies += profile.ecmHeader to byteArrayOf(0x44) }
            mode == 0x09 && pid == 0x00 -> replies += profile.ecmHeader to (byteArrayOf(0x49, 0x00) + bitmap(setOf(0x02), 0x00))
            mode == 0x09 && pid == 0x02 -> replies += profile.ecmHeader to (byteArrayOf(0x49, 0x02, 0x01) + profile.vin.toByteArray())
        }
        if (replies.isEmpty()) return listOf("NO DATA")
        Thread.sleep(latencyMs * replies.size)
        return replies.flatMap { (header, payload) -> format(header, payload) }
    }

    private fun mode01(table: Map<Int, (SimState) -> Double>, pid: Int, s: SimState, readiness: Boolean): ByteArray? {
        val supported = table.keys + (if (readiness) setOf(0x01) else emptySet())
        if (pid % 0x20 == 0) {
            if (pid != 0 && supported.none { it > pid }) return null
            return byteArrayOf(0x41, pid.toByte()) + bitmap(supported, pid)
        }
        if (pid == 0x01 && readiness) {
            val a = (if (stored.isNotEmpty()) 0x80 else 0) or stored.size
            val (b, c, d) = profile.readiness
            return byteArrayOf(0x41, 0x01, a.toByte(), b.toByte(), c.toByte(), d.toByte())
        }
        val fn = table[pid] ?: return null
        return byteArrayOf(0x41, pid.toByte()) + encodePid(pid, fn(s))
    }

    private fun format(header: String, payload: ByteArray): List<String> {
        val sep = if (spaces) " " else ""
        fun hex(b: ByteArray) = b.toHex(sep)
        val frames = mutableListOf<ByteArray>()
        if (payload.size <= 7) {
            frames += byteArrayOf(payload.size.toByte()) + payload
        } else {
            val total = payload.size
            frames += byteArrayOf((0x10 or ((total shr 8) and 0x0F)).toByte(), (total and 0xFF).toByte()) + payload.copyOfRange(0, 6)
            var rest = payload.copyOfRange(6, payload.size)
            var seq = 1
            while (rest.isNotEmpty()) {
                frames += byteArrayOf((0x20 or (seq and 0x0F)).toByte()) + rest.copyOfRange(0, min(7, rest.size))
                rest = rest.copyOfRange(min(7, rest.size), rest.size)
                seq++
            }
        }
        if (!headers) {
            if (frames.size == 1) return listOf(hex(payload))
            val lines = mutableListOf("%03X".format(payload.size))
            frames.forEachIndexed { i, f -> lines += "%X:".format(i % 16) + sep + hex(if (i == 0) f.copyOfRange(2, f.size) else f.copyOfRange(1, f.size)) }
            return lines
        }
        val padded = profile.padByte?.let { pad -> frames.map { f -> f + ByteArray(8 - f.size) { pad.toByte() } } } ?: frames
        val hdr = if (header.length == 8) header.chunked(2).joinToString(sep) else header
        return padded.map { "$hdr$sep${hex(it)}" }
    }

    private fun state(): SimState = simulate((System.currentTimeMillis() - t0) / 1000.0, profile.displacementL, rng)
}

class SimState(
    val t: Double, val speed: Double, val rpm: Double, val tps: Double, val load: Double, val mapKpa: Double,
    val maf: Double, val ect: Double, val iat: Double, val oil: Double, val fuelLevel: Double, val voltage: Double,
    val stftB1: Double, val stftB2: Double, val o2Phase: Double, val distanceKm: Double,
)

private fun Random.uniform(a: Double, b: Double) = a + nextDouble() * (b - a)

/** 90 s driving cycle: traffic light stops, acceleration and cruise. */
internal fun simulate(t: Double, displacementL: Double, rng: Random): SimState {
    val rawSpeed = 55.0 + 55.0 * sin(2 * PI * t / 90.0)
    val speed = if (rawSpeed < 6) 0.0 else rawSpeed + rng.uniform(-0.8, 0.8)
    val accel = 55.0 * (2 * PI / 90.0) * cos(2 * PI * t / 90.0)
    val rpm = if (speed == 0.0) 720.0 + rng.uniform(-25.0, 25.0) else {
        val gear = min(6, 1 + (speed / 24).toInt())
        1100.0 + (speed - (gear - 1) * 24) * 75.0 / gear.toDouble().pow(0.3) + rng.uniform(-30.0, 30.0)
    }
    val tps = max(0.0, min(100.0, 11.0 + max(0.0, accel) * 9.0 + speed * 0.12 + rng.uniform(-0.5, 0.5)))
    val load = max(15.0, min(100.0, 18.0 + tps * 0.75))
    val map = max(25.0, min(101.0, 28.0 + load * 0.7))
    val maf = rpm * displacementL * 0.85 * (map / 101.3) * 1.184 / 120.0
    val ect = min(90.0, 38.0 + t * 0.9) + rng.uniform(-0.3, 0.3)
    return SimState(
        t, speed, rpm, tps, load, map, maf, ect, 29.0 + rng.uniform(-0.5, 0.5), max(30.0, ect - 6.0),
        max(5.0, 63.0 - t * 0.003), 14.15 + rng.uniform(-0.08, 0.08), rng.uniform(-3.5, 3.5), rng.uniform(-3.5, 3.5),
        sin(t * 7.0), t * 0.012,
    )
}

private fun u8(v: Double) = byteArrayOf(max(0, min(255, v.roundToInt())).toByte())
private fun u16(v: Double): ByteArray { val x = max(0, min(0xFFFF, v.roundToInt())); return byteArrayOf((x shr 8).toByte(), x.toByte()) }

internal fun encodePid(pid: Int, value: Double): ByteArray = when (pid) {
    0x03 -> byteArrayOf(max(0, min(255, value.toInt())).toByte(), 0)
    0x04, 0x11, 0x2F, 0x45, 0x49, 0x4C -> u8(value * 255.0 / 100.0)
    0x05, 0x0F, 0x46, 0x5C -> u8(value + 40)
    0x06, 0x07, 0x08, 0x09 -> u8(value * 128.0 / 100.0 + 128)
    0x0B, 0x0D, 0x33 -> u8(value)
    0x1F, 0x21, 0x31 -> u16(value)
    in 0x14..0x1B -> u8(value * 200.0) + byteArrayOf(0x80.toByte())
    0x0C -> u16(value * 4)
    0x0E -> u8((value + 64.0) * 2)
    0x10 -> u16(value * 100)
    0x42 -> u16(value * 1000)
    0x43 -> u16(value * 255.0 / 100.0)
    0x44 -> u16(value * 32768.0)
    0x5E -> u16(value * 20)
    0xA6 -> { val x = (value * 10).roundToInt(); byteArrayOf((x shr 24).toByte(), (x shr 16).toByte(), (x shr 8).toByte(), x.toByte()) }
    else -> throw IllegalArgumentException("The simulator cannot encode PID %02X".format(pid))
}

internal fun bitmap(supported: Set<Int>, base: Int): ByteArray {
    var value = 0L
    for (i in 0 until 32) {
        val pid = base + i + 1
        if (pid == base + 0x20) { if (supported.any { it > base + 0x20 }) value = value or 1L }
        else if (pid in supported) value = value or (1L shl (31 - i))
    }
    return byteArrayOf((value shr 24).toByte(), (value shr 16).toByte(), (value shr 8).toByte(), value.toByte())
}

private fun makeVin(template: String): String {
    val zeroed = template.substring(0, 8) + "0" + template.substring(9)
    return template.substring(0, 8) + vinCheckDigit(zeroed) + template.substring(9)
}

private fun loopStatus(s: SimState): Double = if (s.ect < 70.0) 1.0 else if (s.tps > 70.0) 4.0 else 2.0

private val COMMON: Map<Int, (SimState) -> Double> = mapOf(
    0x03 to ::loopStatus, 0x04 to { s -> s.load }, 0x05 to { s -> s.ect }, 0x06 to { s -> s.stftB1 },
    0x0C to { s -> s.rpm }, 0x0D to { s -> s.speed }, 0x0E to { s -> 8.0 + s.rpm / 320.0 }, 0x0F to { s -> s.iat },
    0x11 to { s -> s.tps }, 0x14 to { s -> 0.45 + 0.4 * s.o2Phase }, 0x15 to { _ -> 0.68 }, 0x1F to { s -> s.t },
    0x21 to { _ -> 0.0 }, 0x2F to { s -> s.fuelLevel }, 0x33 to { _ -> 101.0 }, 0x42 to { s -> s.voltage },
    0x43 to { s -> s.load * 0.9 }, 0x44 to { _ -> 1.0 }, 0x45 to { s -> max(0.0, s.tps - 8.0) }, 0x46 to { _ -> 24.0 },
    0x49 to { s -> s.tps * 0.9 }, 0x4C to { s -> s.tps },
)

class MockProfile(
    val key: String,
    val label: String,
    val vin: String,
    val protocolNumber: String,
    val protocolDescription: String,
    val ecmHeader: String,
    val tcmHeader: String?,
    val padByte: Int?,
    val displacementL: Double,
    val pids: Map<Int, (SimState) -> Double>,
    val readiness: Triple<Int, Int, Int>,
    val tcmPids: Map<Int, (SimState) -> Double> = emptyMap(),
    val stored: List<String> = emptyList(),
    val pending: List<String> = emptyList(),
    val permanent: List<String> = emptyList(),
) {
    companion object {
        val SEDAN_I4_MAP = MockProfile(
            "sedan-i4-map", "Sedan 2.0 L I4 (MAP)", makeVin("1HGCV2F30LA012345"), "6", "ISO 15765-4 (CAN 11/500)",
            "7E8", null, null, 2.0,
            COMMON + mapOf(0x07 to { _ -> 2.3 }, 0x0B to { s -> s.mapKpa }, 0x31 to { s -> 4821.0 + s.distanceKm }),
            Triple(0x07, 0xE5, 0x04),
        )

        /** Post-MAF vacuum leak: very lean at idle (unmetered air weighs more at low flow), better under load. */
        val SUV_V6_MAF = MockProfile(
            "suv-v6-maf", "SUV 3.5 L V6 (MAF, P0171/P0174)", makeVin("5FNYF6H50KB054321"), "7", "ISO 15765-4 (CAN 29/500)",
            "18DAF110", "18DAF118", 0x55, 3.5,
            COMMON + mapOf(
                0x06 to { s -> s.stftB1 + if (s.speed == 0.0) 7.5 else 0.5 },
                0x07 to { _ -> 10.9 },
                0x08 to { s -> s.stftB2 + if (s.speed == 0.0) 6.5 else 0.0 },
                0x09 to { _ -> 9.8 },
                0x10 to { s -> s.maf },
                0x18 to { s -> 0.45 - 0.38 * s.o2Phase },
                0x19 to { _ -> 0.71 },
                0x31 to { s -> 312.0 + s.distanceKm },
                0x5C to { s -> s.oil },
                0x5E to { s -> s.maf / 14.7 / 745.0 * 3600.0 },
                0xA6 to { s -> 84213.4 + s.distanceKm },
            ),
            Triple(0x07, 0xE5, 0x05),
            tcmPids = mapOf(0x05 to { s -> s.ect - 12.0 }, 0x0D to { s -> s.speed }),
            stored = listOf("P0171", "P0174"), pending = listOf("P0442"), permanent = listOf("P0171"),
        )

        val ALL = listOf(SUV_V6_MAF, SEDAN_I4_MAP)
    }
}
