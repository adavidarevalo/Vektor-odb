package io.github.adavidarevalo.vektorobd

import android.app.Activity
import android.app.AlertDialog
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.hardware.usb.UsbDevice
import android.hardware.usb.UsbManager
import android.os.Build
import android.os.Bundle
import android.view.Gravity
import android.view.View
import android.view.WindowManager
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import io.github.adavidarevalo.vektorobd.obd.DtcKind
import io.github.adavidarevalo.vektorobd.obd.MockProfile
import io.github.adavidarevalo.vektorobd.obd.MockTransport
import io.github.adavidarevalo.vektorobd.obd.PID_TABLE
import io.github.adavidarevalo.vektorobd.obd.TrimPattern
import io.github.adavidarevalo.vektorobd.ui.C
import io.github.adavidarevalo.vektorobd.ui.Tile
import io.github.adavidarevalo.vektorobd.ui.TrimChart
import io.github.adavidarevalo.vektorobd.ui.button
import io.github.adavidarevalo.vektorobd.ui.card
import io.github.adavidarevalo.vektorobd.ui.dp
import io.github.adavidarevalo.vektorobd.ui.text
import io.github.adavidarevalo.vektorobd.usb.UsbSerialTransport

class MainActivity : Activity() {
    private enum class Tab { CONNECTION, LIVE, CODES }

    private lateinit var usb: UsbManager
    private lateinit var dtcDb: DtcDatabase
    private lateinit var content: ScrollView
    private lateinit var statusView: TextView
    private val tabButtons = mutableMapOf<Tab, TextView>()
    private var tab = Tab.CONNECTION
    private var refresh: () -> Unit = {}
    private val lang: String by lazy {
        val l = resources.configuration.locales[0].language
        if (l == "es" || l == "pt") l else "en"
    }
    private val listener: () -> Unit = { updateHeader(); refresh() }

    private val usbReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            if (intent.action != ACTION_USB_PERMISSION) return
            val device = intent.usbDevice() ?: return
            if (intent.getBooleanExtra(UsbManager.EXTRA_PERMISSION_GRANTED, false)) connectUsb(device)
            else toast(getString(R.string.usb_permission_denied))
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        usb = getSystemService(Context.USB_SERVICE) as UsbManager
        dtcDb = DtcDatabase(applicationContext)
        tab = savedInstanceState?.getString("tab")?.let { Tab.valueOf(it) } ?: Tab.CONNECTION
        window.statusBarColor = C.BG
        window.navigationBarColor = C.BG
        buildShell()
        val filter = IntentFilter(ACTION_USB_PERMISSION)
        if (Build.VERSION.SDK_INT >= 33) registerReceiver(usbReceiver, filter, Context.RECEIVER_NOT_EXPORTED)
        else @Suppress("UnspecifiedRegisterReceiverFlag") registerReceiver(usbReceiver, filter)
        handleAttach(intent)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handleAttach(intent)
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        outState.putString("tab", tab.name)
    }

    override fun onStart() { super.onStart(); ObdSession.addListener(listener); listener() }
    override fun onStop() { ObdSession.removeListener(listener); super.onStop() }
    override fun onDestroy() { unregisterReceiver(usbReceiver); super.onDestroy() }

    // ------------------------------------------------------------------ shell
    private fun buildShell() {
        val root = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setBackgroundColor(C.BG) }
        val header = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(16), dp(14), dp(16), dp(6))
        }
        header.addView(text(getString(R.string.app_name), 20f, C.TEXT, bold = true))
        statusView = text(size = 13f, color = C.MUTED)
        header.addView(statusView)
        root.addView(header)

        val tabs = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL; setPadding(dp(8), 0, dp(8), dp(4)) }
        for ((t, label) in listOf(Tab.CONNECTION to R.string.tab_connection, Tab.LIVE to R.string.tab_live, Tab.CODES to R.string.tab_codes)) {
            val b = text(getString(label), 15f, C.MUTED, bold = true).apply {
                gravity = Gravity.CENTER
                setPadding(0, dp(12), 0, dp(12))
                setOnClickListener { show(t) }
                layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
            }
            tabButtons[t] = b
            tabs.addView(b)
        }
        root.addView(tabs)
        content = ScrollView(this).apply { layoutParams = LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f) }
        root.addView(content)
        setContentView(root)
        show(tab)
    }

    private fun show(t: Tab) {
        tab = t
        tabButtons.forEach { (k, v) -> v.setTextColor(if (k == t) C.SKY else C.MUTED) }
        val page = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(dp(16), dp(8), dp(16), dp(24)) }
        refresh = when (t) {
            Tab.CONNECTION -> connectionPage(page)
            Tab.LIVE -> livePage(page)
            Tab.CODES -> codesPage(page)
        }
        content.removeAllViews()
        content.addView(page)
        refresh()
    }

    private fun updateHeader() {
        val s = ObdSession
        statusView.text = when (s.status) {
            ObdSession.Status.DISCONNECTED -> getString(R.string.status_disconnected)
            ObdSession.Status.CONNECTING -> getString(R.string.status_connecting)
            ObdSession.Status.CONNECTED -> "● " + getString(R.string.status_connected) + " · " + (s.protocol?.description ?: "") +
                if (s.simulated) " · " + getString(R.string.simulated) else ""
            ObdSession.Status.ERROR -> getString(R.string.status_error, s.error ?: "")
        }
        statusView.setTextColor(when (s.status) {
            ObdSession.Status.CONNECTED -> C.GREEN
            ObdSession.Status.ERROR -> C.RED
            else -> C.MUTED
        })
        if (s.liveRunning) window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        else window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
    }

    // ------------------------------------------------------------------ connection
    private fun connectionPage(page: LinearLayout): () -> Unit {
        val connectUsbButton = button(getString(R.string.connect_usb), primary = true) { requestUsb() }
        val simButton = button(getString(R.string.connect_sim)) { chooseSimulator() }
        val disconnectButton = button(getString(R.string.disconnect)) { ObdSession.disconnect() }
        page.addView(connectUsbButton)
        page.addView(simButton)
        page.addView(disconnectButton)
        val info = card()
        val infoText = text(size = 14f)
        info.addView(infoText)
        page.addView(info)
        val help = card().apply { addView(text(getString(R.string.help_connection), 14f, C.MUTED)) }
        page.addView(help)
        return {
            val s = ObdSession
            val busy = s.status == ObdSession.Status.CONNECTING
            connectUsbButton.isEnabled = !busy
            simButton.isEnabled = !busy
            disconnectButton.visibility = if (s.status == ObdSession.Status.CONNECTED) View.VISIBLE else View.GONE
            info.visibility = if (s.status == ObdSession.Status.CONNECTED) View.VISIBLE else View.GONE
            val p = s.protocol
            infoText.text = listOfNotNull(
                getString(R.string.info_adapter) + ": " + listOfNotNull(p?.adapterDescription, p?.elmVersion).joinToString(" · "),
                getString(R.string.info_protocol) + ": " + (p?.description ?: "—"),
                p?.voltage?.let { getString(R.string.info_voltage) + ": %.1f V".format(it) },
                getString(R.string.info_vin) + ": " + (s.vin ?: getString(R.string.na)),
                getString(R.string.info_pids) + ": " + s.supported.size,
            ).joinToString("\n")
        }
    }

    private fun chooseSimulator() {
        val profiles = MockProfile.ALL
        AlertDialog.Builder(this)
            .setTitle(R.string.connect_sim)
            .setItems(profiles.map { it.label }.toTypedArray()) { _, i -> ObdSession.connect(MockTransport(profiles[i]), isSimulator = true) }
            .show()
    }

    private fun requestUsb() {
        val device = usb.deviceList.values.firstOrNull { UsbSerialTransport.isCandidate(it) }
        if (device == null) { toast(getString(R.string.no_usb_device)); return }
        if (usb.hasPermission(device)) { connectUsb(device); return }
        val flags = if (Build.VERSION.SDK_INT >= 31) PendingIntent.FLAG_MUTABLE else 0
        val pi = PendingIntent.getBroadcast(this, 0, Intent(ACTION_USB_PERMISSION).setPackage(packageName), flags)
        usb.requestPermission(device, pi)
    }

    private fun connectUsb(device: UsbDevice) {
        try {
            ObdSession.connect(UsbSerialTransport(usb, device), isSimulator = false)
        } catch (e: Exception) {
            toast(getString(R.string.status_error, e.message ?: ""))
        }
    }

    /** Opened by plugging the adapter in (device_filter.xml): Android already granted the permission. */
    private fun handleAttach(intent: Intent?) {
        if (intent?.action != UsbManager.ACTION_USB_DEVICE_ATTACHED) return
        val device = intent.usbDevice() ?: return
        if (ObdSession.status != ObdSession.Status.CONNECTED && usb.hasPermission(device)) {
            show(Tab.CONNECTION)
            connectUsb(device)
        }
    }

    // ------------------------------------------------------------------ live data
    private fun livePage(page: LinearLayout): () -> Unit {
        val startStop = button(getString(R.string.live_start), primary = true) {
            if (ObdSession.liveRunning) ObdSession.stopLive() else ObdSession.startLive()
        }
        page.addView(startStop)
        val hint = text(getString(R.string.live_need_connection), 14f, C.MUTED)
        page.addView(hint)

        val tilePids = listOf(0x0C, 0x0D, 0x05, ObdSession.VOLTAGE, 0x04, 0x10, TOTAL_B1, TOTAL_B2)
        val tiles = mutableMapOf<Int, Tile>()
        tilePids.chunked(2).forEach { row ->
            val line = LinearLayout(this).apply {
                orientation = LinearLayout.HORIZONTAL
                layoutParams = LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT)
                    .apply { bottomMargin = dp(8) }
            }
            row.forEachIndexed { i, pid ->
                val tile = Tile(this).apply {
                    label.text = tileLabel(pid)
                    layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
                        .apply { if (i == 0) marginEnd = dp(8) }
                }
                tiles[pid] = tile
                line.addView(tile)
            }
            page.addView(line)
        }

        val chartCard = card()
        chartCard.addView(text(getString(R.string.chart_title), 12f, C.MUTED))
        val chart = TrimChart(this).apply { capacity = ObdSession.HISTORY_POINTS }
        chartCard.addView(chart)
        chartCard.addView(text("— " + getString(R.string.bank1) + "    ", 12f, C.SKY).apply {
            append(android.text.SpannableString("— " + getString(R.string.bank2)).apply {
                setSpan(android.text.style.ForegroundColorSpan(C.GREEN), 0, length, 0)
            })
        })
        page.addView(chartCard)

        val patternCard = card()
        val patternTitle = text(getString(R.string.pattern_title), 15f, C.TEXT, bold = true)
        val patternText = text(size = 14f)
        val patternDetail = text(size = 13f, color = C.MUTED)
        patternCard.addView(patternTitle)
        patternCard.addView(patternText)
        patternCard.addView(patternDetail)
        patternCard.addView(text(getString(R.string.pattern_note), 12f, C.MUTED))
        page.addView(patternCard)
        page.addView(button(getString(R.string.live_reset)) { ObdSession.resetTrims() })

        return {
            val s = ObdSession
            val connected = s.status == ObdSession.Status.CONNECTED
            startStop.isEnabled = connected
            startStop.text = getString(if (s.liveRunning) R.string.live_stop else R.string.live_start)
            hint.visibility = if (connected) View.GONE else View.VISIBLE
            for ((pid, tile) in tiles) {
                val v = when (pid) {
                    TOTAL_B1 -> total(0x06, 0x07)
                    TOTAL_B2 -> total(0x08, 0x09)
                    else -> s.values[pid]
                }
                tile.value.text = v?.let { formatValue(pid, it) } ?: "—"
                tile.value.setTextColor(if ((pid == TOTAL_B1 || pid == TOTAL_B2) && v != null && kotlin.math.abs(v) > 10) C.AMBER else C.TEXT)
            }
            val points = s.history.toList()
            chart.series = listOf(points.map { it.totalB1 } to C.SKY, points.map { it.totalB2 } to C.GREEN)
            val summary = s.trims
            val (msg, color) = when (summary?.pattern) {
                null, TrimPattern.INSUFFICIENT_DATA -> getString(R.string.pattern_insufficient) to C.MUTED
                TrimPattern.WITHIN_SPEC -> getString(R.string.pattern_within) to C.GREEN
                TrimPattern.VACUUM_LEAK_SUSPECTED -> getString(R.string.pattern_vacuum) to C.AMBER
                TrimPattern.FUEL_DELIVERY_SUSPECTED -> getString(R.string.pattern_fuel) to C.AMBER
                TrimPattern.LEAN_OVERALL -> getString(R.string.pattern_lean) to C.AMBER
                TrimPattern.RICH_OVERALL -> getString(R.string.pattern_rich) to C.AMBER
            }
            patternText.text = msg
            patternText.setTextColor(color)
            patternDetail.text = summary?.banks?.filter { it.idle != null && it.load != null }?.joinToString("\n") {
                getString(R.string.pattern_detail, it.bank, it.idle, it.idleSamples, it.load, it.loadSamples)
            }.orEmpty()
        }
    }

    private fun total(stft: Int, ltft: Int): Double? {
        val a = ObdSession.values[stft]
        val b = ObdSession.values[ltft]
        return if (a == null && b == null) null else (a ?: 0.0) + (b ?: 0.0)
    }

    private fun tileLabel(pid: Int): String = when (pid) {
        ObdSession.VOLTAGE -> getString(R.string.info_voltage)
        TOTAL_B1 -> getString(R.string.total_trim) + " · " + getString(R.string.bank1)
        TOTAL_B2 -> getString(R.string.total_trim) + " · " + getString(R.string.bank2)
        else -> PID_TABLE[pid]?.names?.get(lang) ?: "%02X".format(pid)
    }

    private fun formatValue(pid: Int, v: Double): String = when (pid) {
        ObdSession.VOLTAGE -> "%.1f V".format(v)
        TOTAL_B1, TOTAL_B2 -> "%+.1f %%".format(v)
        0x0C -> "%.0f rpm".format(v)
        else -> PID_TABLE[pid]?.let { d -> (if (kotlin.math.abs(v) >= 100) "%.0f" else "%.1f").format(v) + " " + d.unit } ?: "%.1f".format(v)
    }

    // ------------------------------------------------------------------ codes
    private fun codesPage(page: LinearLayout): () -> Unit {
        val read = button(getString(R.string.codes_read), primary = true) { ObdSession.readCodes() }
        val clear = button(getString(R.string.codes_clear)) { confirmClear() }
        page.addView(read)
        page.addView(clear)
        val hint = text(getString(R.string.live_need_connection), 14f, C.MUTED)
        page.addView(hint)
        val summary = card()
        val mil = text(size = 15f, bold = true)
        val monitors = text(size = 13f, color = C.MUTED)
        summary.addView(mil)
        summary.addView(monitors)
        page.addView(summary)
        val list = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        page.addView(list)
        val error = text(size = 13f, color = C.RED)
        page.addView(error)
        page.addView(card().apply { addView(text(getString(R.string.codes_engine_only), 13f, C.MUTED)) })

        return {
            val s = ObdSession
            val connected = s.status == ObdSession.Status.CONNECTED
            read.isEnabled = connected
            clear.isEnabled = connected && s.dtcs != null
            hint.visibility = if (connected) View.GONE else View.VISIBLE
            val r = s.readiness
            summary.visibility = if (r == null && s.dtcs == null) View.GONE else View.VISIBLE
            mil.text = if (r?.milOn == true) getString(R.string.mil_on, r.dtcCount) else getString(R.string.mil_off)
            mil.setTextColor(if (r?.milOn == true) C.AMBER else C.GREEN)
            monitors.text = r?.let { getString(R.string.monitors, it.total - it.incomplete, it.total) }.orEmpty()
            list.removeAllViews()
            val dtcs = s.dtcs
            if (dtcs != null && dtcs.isEmpty()) list.addView(text(getString(R.string.codes_none), 15f, C.GREEN))
            dtcs?.forEach { d ->
                val c = card()
                val kind = getString(when (d.kind) {
                    DtcKind.STORED -> R.string.kind_stored
                    DtcKind.PENDING -> R.string.kind_pending
                    DtcKind.PERMANENT -> R.string.kind_permanent
                })
                c.addView(text("${d.code} · $kind", 17f, if (d.kind == DtcKind.PENDING) C.AMBER else C.TEXT, bold = true))
                c.addView(text(dtcDb.describe(d.code, lang) ?: getString(R.string.no_description), 14f))
                if (dtcDb.isManufacturerSpecific(d.code)) c.addView(text(getString(R.string.manufacturer_code), 12f, C.AMBER))
                list.addView(c)
            }
            error.text = s.codesError?.let { getString(R.string.error_generic, it) }.orEmpty()
        }
    }

    private fun confirmClear() {
        AlertDialog.Builder(this)
            .setTitle(R.string.clear_title)
            .setMessage(R.string.clear_message)
            .setNegativeButton(R.string.cancel, null)
            .setPositiveButton(R.string.clear_confirm) { _, _ ->
                toast(getString(R.string.cleared))
                ObdSession.clearCodes()
            }
            .show()
    }

    private fun toast(msg: String) = Toast.makeText(this, msg, Toast.LENGTH_LONG).show()

    private fun Intent.usbDevice(): UsbDevice? =
        if (Build.VERSION.SDK_INT >= 33) getParcelableExtra(UsbManager.EXTRA_DEVICE, UsbDevice::class.java)
        else @Suppress("DEPRECATION") getParcelableExtra(UsbManager.EXTRA_DEVICE)

    companion object {
        private const val ACTION_USB_PERMISSION = "io.github.adavidarevalo.vektorobd.USB_PERMISSION"
        private const val TOTAL_B1 = -2
        private const val TOTAL_B2 = -3
    }
}
