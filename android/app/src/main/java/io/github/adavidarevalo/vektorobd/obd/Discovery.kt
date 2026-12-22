package io.github.adavidarevalo.vektorobd.obd

/** Walks the Mode 01 bitmap chain (0100 → 0120 → … → 01C0). Port of src/obd/discovery.py. */
fun discoverPids(elm: Elm327): Set<Int> {
    val supported = mutableSetOf<Int>()
    for (base in listOf(0x00, 0x20, 0x40, 0x60, 0x80, 0xA0, 0xC0)) {
        if (base != 0x00 && base !in supported) break
        val response = try { elm.query(0x01, base) } catch (_: NoDataException) { break }
        var found = false
        for (msg in response.matching(0x01, base)) {
            if (msg.payload.size < 6) continue
            supported += decodeSupportedBitmap(base, msg.payload.copyOfRange(2, 6))
            found = true
        }
        if (!found) break
    }
    return supported - BITMAP_PIDS
}

fun readVin(elm: Elm327): String? = try {
    decodeVin(elm.query(0x09, 0x02, elm.vinTimeoutMs).primary(0x09, 0x02).payload)
} catch (_: ObdException) {
    null
} catch (_: DecodeException) {
    null
}
