package io.github.adavidarevalo.vektorobd.obd

open class TransportException(message: String) : Exception(message)
class TransportDisconnectedException(message: String) : TransportException(message)
class TransportTimeoutException(message: String, val partial: String = "") : TransportException(message)

/** A link to an ELM327 interpreter: USB serial, or the simulator. */
interface Transport {
    val name: String
    val isOpen: Boolean
    fun open()
    fun close()

    /** Send [command] + CR and return the text received up to the '>' prompt (not included). */
    fun exchange(command: String, timeoutMs: Long): String
}

/** Shared prompt handling for byte-stream transports. */
abstract class StreamTransport : Transport {
    private val rx = StringBuilder()
    private var desynced = false

    protected abstract fun write(data: ByteArray)

    /** Read whatever arrives within [timeoutMs]; empty if nothing. */
    protected abstract fun read(timeoutMs: Int): ByteArray

    @Synchronized
    override fun exchange(command: String, timeoutMs: Long): String {
        if (!isOpen) throw TransportDisconnectedException("Transport is closed")
        if (desynced) resync()
        rx.setLength(0)
        write((command + "\r").toByteArray(Charsets.US_ASCII))
        val deadline = System.currentTimeMillis() + timeoutMs
        while (true) {
            val chunk = read(50)
            if (chunk.isNotEmpty()) rx.append(String(chunk, Charsets.US_ASCII).replace("\u0000", ""))
            val prompt = rx.indexOf(">")
            if (prompt >= 0) return rx.substring(0, prompt)
            if (System.currentTimeMillis() > deadline) {
                desynced = true
                throw TransportTimeoutException("No '>' prompt after $command", rx.toString())
            }
        }
    }

    /** After a timeout the adapter may still be answering: wait for its prompt and drop it. */
    private fun resync() {
        write("\r".toByteArray())
        val deadline = System.currentTimeMillis() + 1_500
        val sb = StringBuilder()
        while (System.currentTimeMillis() < deadline) {
            sb.append(String(read(50), Charsets.US_ASCII))
            if (">" in sb) break
        }
        while (read(20).isNotEmpty()) { /* drain */ }
        desynced = false
    }
}
