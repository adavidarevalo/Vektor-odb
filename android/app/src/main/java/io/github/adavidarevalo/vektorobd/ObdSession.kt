package io.github.adavidarevalo.vektorobd

import android.os.Handler
import android.os.Looper
import io.github.adavidarevalo.vektorobd.obd.Dtc
import io.github.adavidarevalo.vektorobd.obd.Elm327
import io.github.adavidarevalo.vektorobd.obd.FuelTrimTracker
import io.github.adavidarevalo.vektorobd.obd.NoDataException
import io.github.adavidarevalo.vektorobd.obd.ObdException
import io.github.adavidarevalo.vektorobd.obd.ProtocolInfo
import io.github.adavidarevalo.vektorobd.obd.Readiness
import io.github.adavidarevalo.vektorobd.obd.Transport
import io.github.adavidarevalo.vektorobd.obd.TransportDisconnectedException
import io.github.adavidarevalo.vektorobd.obd.TransportException
import io.github.adavidarevalo.vektorobd.obd.TrimSummary
import io.github.adavidarevalo.vektorobd.obd.decodeDtcPayload
import io.github.adavidarevalo.vektorobd.obd.decodeMode01
import io.github.adavidarevalo.vektorobd.obd.decodeReadiness
import io.github.adavidarevalo.vektorobd.obd.discoverPids
import io.github.adavidarevalo.vektorobd.obd.readVin
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.asCoroutineDispatcher
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import java.util.concurrent.Executors

/**
 * The one connection to the adapter, shared by every screen and kept across screen rotations.
 * All adapter traffic runs on a single background thread; listeners are called on the main thread.
 */
object ObdSession {
    enum class Status { DISCONNECTED, CONNECTING, CONNECTED, ERROR }

    data class LivePoint(val totalB1: Double?, val totalB2: Double?)

    @Volatile var status = Status.DISCONNECTED; private set
    @Volatile var error: String? = null; private set
    @Volatile var transportName: String? = null; private set
    @Volatile var simulated = false; private set
    @Volatile var protocol: ProtocolInfo? = null; private set
    @Volatile var vin: String? = null; private set
    @Volatile var supported: Set<Int> = emptySet(); private set
    @Volatile var dtcs: List<Dtc>? = null; private set
    @Volatile var readiness: Readiness? = null; private set
    @Volatile var codesError: String? = null; private set
    @Volatile var liveRunning = false; private set
    @Volatile var lastLiveError: String? = null; private set
    val values = java.util.concurrent.ConcurrentHashMap<Int, Double>()
    val history = java.util.concurrent.ConcurrentLinkedDeque<LivePoint>()
    private val tracker = FuelTrimTracker()
    @Volatile var trims: TrimSummary? = null; private set

    const val HISTORY_POINTS = 240 // ~60 s at 4 Hz
    private val FAST = listOf(0x0C, 0x0D, 0x04, 0x06, 0x07, 0x08, 0x09, 0x10, 0x11)
    private val SLOW = listOf(0x05, 0x0F, 0x5C, 0x2F, 0x42)

    private val dispatcher = Executors.newSingleThreadExecutor { r -> Thread(r, "obd").apply { isDaemon = true } }.asCoroutineDispatcher()
    private val scope = CoroutineScope(SupervisorJob() + dispatcher)
    private val main = Handler(Looper.getMainLooper())
    private val listeners = mutableSetOf<() -> Unit>()
    private var elm: Elm327? = null
    private var liveJob: Job? = null

    fun addListener(l: () -> Unit) { listeners += l }
    fun removeListener(l: () -> Unit) { listeners -= l }
    private fun notifyChanged() = main.post { listeners.toList().forEach { it() } }

    fun connect(transport: Transport, isSimulator: Boolean) {
        if (status == Status.CONNECTING) return
        scope.launch {
            closeQuietly()
            status = Status.CONNECTING; error = null; simulated = isSimulator; transportName = transport.name
            resetData()
            notifyChanged()
            try {
                transport.open()
                val e = Elm327(transport)
                protocol = e.initialize()
                elm = e
                supported = discoverPids(e)
                vin = readVin(e)
                status = Status.CONNECTED
            } catch (ex: Exception) {
                try { transport.close() } catch (_: Exception) {}
                elm = null
                status = Status.ERROR
                error = ex.message ?: ex.javaClass.simpleName
            }
            notifyChanged()
        }
    }

    fun disconnect() {
        scope.launch {
            liveJob?.cancelAndJoin()
            closeQuietly()
            status = Status.DISCONNECTED
            notifyChanged()
        }
    }

    private fun closeQuietly() {
        liveRunning = false
        elm?.let { try { it.close() } catch (_: Exception) {} }
        elm = null
    }

    private fun resetData() {
        protocol = null; vin = null; supported = emptySet(); dtcs = null; readiness = null; codesError = null
        values.clear(); history.clear(); tracker.reset(); trims = null; lastLiveError = null
    }

    fun resetTrims() = scope.launch { tracker.reset(); trims = null; history.clear(); notifyChanged() }

    fun startLive() {
        val e = elm ?: return
        if (liveJob?.isActive == true) return
        liveRunning = true
        lastLiveError = null
        notifyChanged()
        liveJob = scope.launch {
            val fast = FAST.filter { it in supported }
            val slow = SLOW.filter { it in supported }
            var cycle = 0
            while (isActive && liveRunning) {
                val sample = HashMap<Int, Double>()
                val pids = if (cycle % 20 == 0) fast + slow else fast
                for (pid in pids) {
                    try {
                        val reading = decodeMode01(e.query(0x01, pid).primary(0x01, pid).payload)
                        sample[pid] = reading.value
                        values[pid] = reading.value
                    } catch (_: NoDataException) {
                        // the car stopped answering this PID for now
                    } catch (ex: TransportDisconnectedException) {
                        lostConnection(ex); return@launch
                    } catch (ex: TransportException) {
                        lastLiveError = ex.message
                    } catch (ex: ObdException) {
                        lastLiveError = ex.message
                    } catch (ex: Exception) {
                        lastLiveError = ex.message
                    }
                }
                if (cycle % 20 == 0) {
                    try { e.readVoltage()?.let { values[VOLTAGE] = it } } catch (_: Exception) {}
                }
                tracker.add(sample)
                trims = tracker.summary()
                fun total(s: Int, l: Int): Double? =
                    if (sample[s] == null && sample[l] == null) null else (sample[s] ?: 0.0) + (sample[l] ?: 0.0)
                history.addLast(LivePoint(total(0x06, 0x07), total(0x08, 0x09)))
                while (history.size > HISTORY_POINTS) history.pollFirst()
                cycle++
                notifyChanged()
                delay(if (simulated) 250 else 10)
            }
        }
    }

    fun stopLive() {
        liveRunning = false
        notifyChanged()
    }

    fun readCodes() {
        val e = elm ?: return
        scope.launch {
            codesError = null
            try {
                readiness = try { decodeReadiness(e.query(0x01, 0x01).primary(0x01, 0x01).payload.copyOfRange(2, 6)) } catch (_: NoDataException) { null }
                val isCan = protocol?.protocolNumber in setOf("6", "7", "8", "9", "A", "B", "C")
                val all = mutableListOf<Dtc>()
                for (mode in listOf(0x03, 0x07, 0x0A)) {
                    try {
                        for (msg in e.query(mode).matching(mode)) all += decodeDtcPayload(msg.payload, isCan)
                    } catch (_: NoDataException) {
                        // mode not supported (0A is only on 2010+ cars)
                    }
                }
                dtcs = all.distinctBy { it.code to it.kind }
            } catch (ex: TransportDisconnectedException) {
                lostConnection(ex)
            } catch (ex: Exception) {
                codesError = ex.message ?: ex.javaClass.simpleName
            }
            notifyChanged()
        }
    }

    /** Mode 04: only after the user confirmed in the dialog. */
    fun clearCodes() {
        val e = elm ?: return
        scope.launch {
            try {
                e.query(0x04).primary(0x04)
                codesError = null
            } catch (ex: TransportDisconnectedException) {
                lostConnection(ex); return@launch
            } catch (ex: Exception) {
                codesError = ex.message ?: ex.javaClass.simpleName
            }
            notifyChanged()
            readCodes()
        }
    }

    private fun lostConnection(ex: Exception) {
        closeQuietly()
        status = Status.ERROR
        error = ex.message ?: "USB"
        notifyChanged()
    }

    /** Key for the adapter's ATRV reading in [values]. */
    const val VOLTAGE = -1
}
