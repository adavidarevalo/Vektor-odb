package io.github.adavidarevalo.vektorobd.obd

/**
 * ELM327 / vLinker FS text protocol: response parsing, ISO-TP assembly and the interpreter session.
 * Port of src/obd/protocol.py from the desktop app; keep both in step.
 */

open class ObdException(message: String) : Exception(message)
class NoDataException(message: String = "NO DATA") : ObdException(message)
class UnableToConnectException(message: String) : ObdException(message)
class AdapterException(message: String) : ObdException(message)
class IsoTpException(message: String) : ObdException(message)

private val NO_DATA = setOf("NO DATA")
private val UNABLE = listOf("UNABLE TO CONNECT", "BUS INIT: ...ERROR", "BUS INIT:...ERROR", "BUS ERROR")
private val ADAPTER_ERRORS = listOf(
    "CAN ERROR", "BUFFER FULL", "STOPPED", "FB ERROR", "DATA ERROR", "<DATA ERROR",
    "RX ERROR", "<RX ERROR", "LV RESET", "ACT ALERT", "ERR",
)
private val HEX = Regex("^[0-9A-F]+$")
private val FRAME_INDEX = Regex("^([0-9A-F]):(.*)$")

/** Priority for choosing the "main response": the engine ECU. */
private val PREFERRED_ECUS = listOf("7E8", "18DAF110", "10")

val PROTOCOL_NAMES = mapOf(
    "1" to "SAE J1850 PWM (41.6 kbaud)",
    "2" to "SAE J1850 VPW (10.4 kbaud)",
    "3" to "ISO 9141-2 (5 baud init)",
    "4" to "ISO 14230-4 KWP (5 baud init)",
    "5" to "ISO 14230-4 KWP (fast init)",
    "6" to "ISO 15765-4 (CAN 11/500)",
    "7" to "ISO 15765-4 (CAN 29/500)",
    "8" to "ISO 15765-4 (CAN 11/250)",
    "9" to "ISO 15765-4 (CAN 29/250)",
    "A" to "SAE J1939 (CAN 29/250)",
)

class EcuMessage(val ecu: String, val payload: ByteArray) {
    val hex: String get() = payload.toHex(" ")
}

class ObdResponse(val command: String, val raw: String, val messages: MutableList<EcuMessage> = mutableListOf()) {
    /** Positive messages (mode + 0x40) for the given PID, discarding 7F negative responses. */
    fun matching(mode: Int, pid: Int? = null): List<EcuMessage> = messages.filter { m ->
        val p = m.payload
        p.isNotEmpty() && p.u(0) == mode + 0x40 && (pid == null || (p.size >= 2 && p.u(1) == pid))
    }

    fun primary(mode: Int, pid: Int? = null): EcuMessage {
        val candidates = matching(mode, pid)
        if (candidates.isEmpty()) throw NoDataException("No positive response to $command (raw=${raw.trim()})")
        for (preferred in PREFERRED_ECUS) candidates.firstOrNull { it.ecu == preferred }?.let { return it }
        return candidates.minBy { it.ecu }
    }
}

data class ProtocolInfo(
    val elmVersion: String,
    val adapterDescription: String?,
    val protocolNumber: String,
    val description: String,
    val autoDetected: Boolean,
    val voltage: Double?,
)

fun ByteArray.u(i: Int): Int = this[i].toInt() and 0xFF
fun ByteArray.toHex(sep: String = ""): String = joinToString(sep) { "%02X".format(it.toInt() and 0xFF) }
fun hexToBytes(hex: String): ByteArray = ByteArray(hex.length / 2) { hex.substring(it * 2, it * 2 + 2).toInt(16).toByte() }

internal fun cleanLines(raw: String): List<String> {
    val lines = mutableListOf<String>()
    for (part in raw.split(Regex("[\r\n]+"))) {
        var line = part.trim()
        if (line.isEmpty()) continue
        if (line.startsWith("SEARCHING")) line = if ("..." in line) line.substringAfter("...").trim() else ""
        if (line.startsWith("BUS INIT:") && line.endsWith("OK")) continue
        if (line.isNotEmpty()) lines.add(line)
    }
    return lines
}

fun checkErrors(raw: String) {
    for (line in cleanLines(raw.uppercase())) {
        if (line in NO_DATA) throw NoDataException()
        if (UNABLE.any { line.startsWith(it) }) throw UnableToConnectException(line)
        if (line == "?") throw AdapterException("Command not recognized by the interpreter (?)")
        if (ADAPTER_ERRORS.any { line.startsWith(it) || line.endsWith(it) }) throw AdapterException(line)
    }
}

/** Assemble ISO 15765-2 CAN frames (with PCI) from ONE ECU into one or more complete messages. */
fun isoTpAssemble(frames: List<ByteArray>): List<ByteArray> {
    val messages = mutableListOf<ByteArray>()
    var i = 0
    while (i < frames.size) {
        val frame = frames[i]
        if (frame.isEmpty()) { i++; continue }
        when (frame.u(0) shr 4) {
            0x0 -> {
                val length = frame.u(0) and 0x0F
                if (length == 0 || length > frame.size - 1) throw IsoTpException("Single Frame with invalid length: ${frame.toHex(" ")}")
                messages.add(frame.copyOfRange(1, 1 + length))
                i++
            }
            0x1 -> {
                if (frame.size < 2) throw IsoTpException("Truncated First Frame")
                val total = ((frame.u(0) and 0x0F) shl 8) or frame.u(1)
                val data = ArrayList<Byte>()
                frame.copyOfRange(2, frame.size).forEach { data.add(it) }
                var expected = 1
                i++
                while (data.size < total) {
                    if (i >= frames.size) throw IsoTpException("Incomplete multiframe message: ${data.size}/$total bytes")
                    val cf = frames[i]
                    if (cf.isEmpty() || cf.u(0) shr 4 != 0x2) throw IsoTpException("Consecutive Frame expected, got ${cf.toHex(" ")}")
                    val seq = cf.u(0) and 0x0F
                    if (seq != expected) throw IsoTpException("Invalid ISO-TP sequence: expected $expected, got $seq")
                    cf.copyOfRange(1, cf.size).forEach { data.add(it) }
                    expected = (expected + 1) and 0x0F
                    i++
                }
                messages.add(data.subList(0, total).toByteArray())
            }
            0x3 -> i++ // Flow Control (should not be seen as a response): ignore
            else -> throw IsoTpException("Unknown PCI or orphan Consecutive Frame: ${frame.toHex(" ")}")
        }
    }
    return messages
}

/** Join multi-line J1850/ISO9141/KWP responses (without ISO-TP). */
internal fun assembleLegacy(frames: List<ByteArray>): ByteArray {
    if (frames.size == 1) return frames[0]
    val first = frames[0]
    if (first.isNotEmpty() && first.u(0) == 0x49 && frames.all { it.size >= 3 }) {
        // Mode 09: [49, PID, message number, 4 data bytes]; sort by message number.
        val ordered = frames.sortedBy { it.u(2) }
        return byteArrayOf(0x49, first[1]) + ordered.fold(ByteArray(0)) { acc, f -> acc + f.copyOfRange(3, f.size) }
    }
    return frames.drop(1).fold(first) { acc, f -> acc + f.copyOfRange(1, f.size) }
}

/** Turn the ELM327 text into already assembled messages per ECU. */
fun parseResponse(command: String, raw: String, protocolNumber: String, headersOn: Boolean): ObdResponse {
    checkErrors(raw)
    val lines = cleanLines(raw.uppercase())
    val number = protocolNumber.uppercase()
    val isCan = number in setOf("6", "7", "8", "9", "A", "B", "C")
    val headerLen = if (number in setOf("7", "9", "A")) 8 else 3
    val response = ObdResponse(command, raw)

    if (headersOn) {
        val perEcu = LinkedHashMap<String, MutableList<ByteArray>>()
        for (line in lines) {
            val compact = line.replace(" ", "")
            if (!HEX.matches(compact)) continue
            val ecu: String
            val data: String
            if (isCan) {
                if (compact.length <= headerLen) continue
                ecu = compact.substring(0, headerLen)
                data = compact.substring(headerLen)
            } else {
                if (compact.length < 8) continue // at least 3 header bytes + 1 checksum byte
                ecu = compact.substring(4, 6)     // header byte 3 = source address (10 = engine)
                data = compact.substring(6, compact.length - 2)
            }
            if (data.length % 2 != 0) continue
            perEcu.getOrPut(ecu) { mutableListOf() }.add(hexToBytes(data))
        }
        for ((ecu, frames) in perEcu) {
            if (isCan) isoTpAssemble(frames).forEach { response.messages.add(EcuMessage(ecu, it)) }
            else response.messages.add(EcuMessage(ecu, assembleLegacy(frames)))
        }
        return response
    }

    // Headers off: "41 0C 1A F8" or "014 / 0: ... / 1: ...".
    var expectedLen: Int? = null
    val indexed = mutableListOf<ByteArray>()
    for (line in lines) {
        val compact = line.replace(" ", "")
        val m = FRAME_INDEX.matchEntire(compact)
        if (m != null && HEX.matches(m.groupValues[2].ifEmpty { "0" })) {
            indexed.add(hexToBytes(m.groupValues[2]))
        } else if (compact.length == 3 && HEX.matches(compact)) {
            expectedLen = compact.toInt(16)
        } else if (HEX.matches(compact) && compact.length % 2 == 0) {
            response.messages.add(EcuMessage("UNK", hexToBytes(compact)))
        }
    }
    if (indexed.isNotEmpty()) {
        val payload = indexed.fold(ByteArray(0)) { acc, b -> acc + b }
        response.messages.add(EcuMessage("UNK", expectedLen?.let { payload.copyOfRange(0, minOf(it, payload.size)) } ?: payload))
    }
    return response
}

data class SerialTimings(
    val commandTimeoutMs: Long = 5_000,
    val resetTimeoutMs: Long = 4_000,
    val protocolSearchTimeoutMs: Long = 20_000,
    val vinTimeoutMs: Long = 8_000,
)

/** High-level session with an ELM327 interpreter (vLinker FS). Not thread-safe: use it from one coroutine. */
class Elm327(private val transport: Transport, private val timings: SerialTimings = SerialTimings()) {
    var protocol: ProtocolInfo? = null
        private set
    private var headersOn = true

    fun sendAt(command: String, timeoutMs: Long? = null, expectOk: Boolean = false): String {
        val raw = transport.exchange(command, timeoutMs ?: timings.commandTimeoutMs)
        val norm = command.uppercase().replace(" ", "")
        val text = cleanLines(raw).filter { it.uppercase().replace(" ", "") != norm }.joinToString("\n").trim()
        if (text == "?") throw AdapterException("$command: not supported by the adapter")
        if (expectOk && "OK" !in text.uppercase()) throw AdapterException("$command: unexpected response '$text'")
        return text
    }

    fun readVoltage(): Double? =
        Regex("(\\d+(?:\\.\\d+)?)\\s*V?").find(sendAt("ATRV"))?.groupValues?.get(1)?.toDoubleOrNull()

    /** ATZ, ATE0, ATL0, ATS1, ATH1, ATAT1, ATSP0, AT RV, protocol search and AT DP/DPN. */
    fun initialize(): ProtocolInfo {
        val banner = try {
            sendAt("ATZ", timings.resetTimeoutMs)
        } catch (e: TransportTimeoutException) {
            // Some firmwares do not resend the prompt after ATZ if there was garbage in the buffer.
            sendAt("ATZ", timings.resetTimeoutMs)
        }
        sendAt("ATE0", expectOk = true)
        sendAt("ATL0", expectOk = true)
        sendAt("ATS1", expectOk = true)
        sendAt("ATH1", expectOk = true)
        headersOn = true
        try { sendAt("ATAT1", expectOk = true) } catch (_: AdapterException) { /* fixed timing */ }
        sendAt("ATSP0", expectOk = true)

        val version = sendAt("ATI").ifEmpty { banner.lines().lastOrNull().orEmpty() }
        val description = try { sendAt("AT@1") } catch (_: AdapterException) { null }
        val voltage = readVoltage()

        // Force the automatic protocol search with the first real request.
        val raw = transport.exchange("0100", timings.protocolSearchTimeoutMs)
        checkErrors(raw)

        val dp = sendAt("ATDP")
        val dpn = sendAt("ATDPN").uppercase().trim()
        val auto = dpn.startsWith("A")
        val number = (if (auto) dpn.drop(1) else dpn).take(1).ifEmpty { "0" }
        val desc = dp.replace("AUTO,", "").trim().ifEmpty { PROTOCOL_NAMES[number] ?: "Protocol $number" }
        val info = ProtocolInfo(version.trim(), description, number, desc, auto, voltage)
        protocol = info
        parseResponse("0100", raw, number, headersOn) // check that the parser understands this protocol
        return info
    }

    fun request(command: String, timeoutMs: Long? = null): ObdResponse {
        val p = protocol ?: throw ObdException("ELM327 not initialized")
        val raw = transport.exchange(command, timeoutMs ?: timings.commandTimeoutMs)
        return parseResponse(command, raw, p.protocolNumber, headersOn)
    }

    fun query(mode: Int, pid: Int? = null, timeoutMs: Long? = null): ObdResponse =
        request("%02X".format(mode) + (pid?.let { "%02X".format(it) } ?: ""), timeoutMs)

    val vinTimeoutMs: Long get() = timings.vinTimeoutMs

    fun close() {
        try {
            if (transport.isOpen) transport.exchange("ATPC", 1_000) // close the protocol to release the bus
        } catch (_: Exception) {
            // best-effort: the port may no longer exist
        }
        transport.close()
    }
}
