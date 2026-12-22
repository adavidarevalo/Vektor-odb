package io.github.adavidarevalo.vektorobd.usb

import android.hardware.usb.UsbConstants
import android.hardware.usb.UsbDevice
import android.hardware.usb.UsbDeviceConnection
import android.hardware.usb.UsbEndpoint
import android.hardware.usb.UsbInterface
import android.hardware.usb.UsbManager
import io.github.adavidarevalo.vektorobd.obd.StreamTransport
import io.github.adavidarevalo.vektorobd.obd.TransportDisconnectedException
import io.github.adavidarevalo.vektorobd.obd.TransportException

/**
 * USB OTG link to the vLinker FS USB through Android's USB host API, without root or drivers.
 *
 * Android does not expose the adapter as a serial port, so this class speaks the USB-serial chip's
 * own protocol: FTDI (FT232R/FT230X, the vLinker FS USB), Silicon Labs CP210x, or a standard
 * CDC-ACM interface. CH340/CH9102 and PL2303 clones are not supported yet.
 */
class UsbSerialTransport(
    private val manager: UsbManager,
    private val device: UsbDevice,
    private val baudrate: Int = 115_200,
) : StreamTransport() {

    enum class Chip { FTDI, CP210X, CDC_ACM }

    private var connection: UsbDeviceConnection? = null
    private var dataInterface: UsbInterface? = null
    private var inEp: UsbEndpoint? = null
    private var outEp: UsbEndpoint? = null
    private val chip: Chip = chipOf(device) ?: throw TransportException("Unsupported USB chip %04X:%04X".format(device.vendorId, device.productId))
    private val buffer = ByteArray(4096)

    override val name: String get() = "USB ${chip.name} %04X:%04X".format(device.vendorId, device.productId)
    override val isOpen: Boolean get() = connection != null

    override fun open() {
        val conn = manager.openDevice(device) ?: throw TransportException("Android did not allow opening the USB device")
        val iface = findDataInterface(device) ?: run { conn.close(); throw TransportException("No bulk interface on the USB device") }
        if (!conn.claimInterface(iface, true)) { conn.close(); throw TransportException("Could not claim the USB interface") }
        connection = conn
        dataInterface = iface
        for (i in 0 until iface.endpointCount) {
            val ep = iface.getEndpoint(i)
            if (ep.type != UsbConstants.USB_ENDPOINT_XFER_BULK) continue
            if (ep.direction == UsbConstants.USB_DIR_IN) inEp = ep else outEp = ep
        }
        if (inEp == null || outEp == null) { close(); throw TransportException("USB bulk endpoints not found") }
        try {
            when (chip) {
                Chip.FTDI -> setupFtdi(conn)
                Chip.CP210X -> setupCp210x(conn)
                Chip.CDC_ACM -> setupCdcAcm(conn)
            }
        } catch (e: TransportException) {
            close(); throw e
        }
        // The vLinker may send garbage while enumerating: drop it.
        while (read(30).isNotEmpty()) { /* drain */ }
    }

    override fun close() {
        connection?.let { c -> dataInterface?.let { c.releaseInterface(it) }; c.close() }
        connection = null
        dataInterface = null
        inEp = null
        outEp = null
    }

    override fun write(data: ByteArray) {
        val conn = connection ?: throw TransportDisconnectedException("USB closed")
        val sent = conn.bulkTransfer(outEp, data, data.size, 2_000)
        if (sent < 0) throw TransportDisconnectedException("USB write failed (adapter unplugged?)")
    }

    override fun read(timeoutMs: Int): ByteArray {
        val conn = connection ?: throw TransportDisconnectedException("USB closed")
        val ep = inEp ?: throw TransportDisconnectedException("USB closed")
        val n = conn.bulkTransfer(ep, buffer, buffer.size, timeoutMs)
        if (n <= 0) return ByteArray(0)
        if (chip != Chip.FTDI) return buffer.copyOf(n)
        // FTDI prepends 2 modem-status bytes to every max-packet-size block.
        val packet = ep.maxPacketSize
        val out = java.io.ByteArrayOutputStream(n)
        var i = 0
        while (i < n) {
            val end = minOf(i + packet, n)
            if (end - i > 2) out.write(buffer, i + 2, end - i - 2)
            i += packet
        }
        return out.toByteArray()
    }

    // ------------------------------------------------------------------ chip setup
    private fun control(conn: UsbDeviceConnection, type: Int, request: Int, value: Int, index: Int, data: ByteArray? = null) {
        val r = conn.controlTransfer(type, request, value, index, data, data?.size ?: 0, 1_000)
        if (r < 0) throw TransportException("USB control request 0x%02X failed".format(request))
    }

    private fun setupFtdi(conn: UsbDeviceConnection) {
        val out = UsbConstants.USB_TYPE_VENDOR or UsbConstants.USB_DIR_OUT
        val port = 0 // single-port chips (FT232R, FT230X)
        control(conn, out, 0x00, 0, port)                  // reset
        control(conn, out, 0x04, 0x0008, port)             // 8 data bits, no parity, 1 stop bit
        control(conn, out, 0x02, 0, port)                  // no flow control
        val (value, index) = ftdiDivisor(baudrate)
        control(conn, out, 0x03, value, index or port)     // baud rate
        control(conn, out, 0x01, 0x0303, port)             // DTR and RTS on
        control(conn, out, 0x09, 1, port)                  // latency timer 1 ms: ELM replies are short
    }

    private fun setupCp210x(conn: UsbDeviceConnection) {
        val out = 0x41 // vendor, interface, host to device
        val iface = dataInterface?.id ?: 0
        control(conn, out, 0x00, 0x0001, iface)            // IFC_ENABLE
        control(conn, out, 0x03, 0x0800, iface)            // SET_LINE_CTL: 8N1
        control(conn, out, 0x07, 0x0303, iface)            // SET_MHS: DTR and RTS on
        val b = baudrate
        control(conn, out, 0x1E, 0, iface, byteArrayOf(b.toByte(), (b shr 8).toByte(), (b shr 16).toByte(), (b shr 24).toByte()))
    }

    private fun setupCdcAcm(conn: UsbDeviceConnection) {
        val type = UsbConstants.USB_TYPE_CLASS or 0x01 // class, interface
        val control = controlInterfaceId(device)
        val b = baudrate
        // SET_LINE_CODING: baud, 1 stop bit, no parity, 8 data bits.
        control(conn, type, 0x20, 0, control, byteArrayOf(b.toByte(), (b shr 8).toByte(), (b shr 16).toByte(), (b shr 24).toByte(), 0, 0, 8))
        control(conn, type, 0x22, 0x0003, control)       // SET_CONTROL_LINE_STATE: DTR and RTS
    }

    companion object {
        /** VID:PID of the USB-serial bridges used by ELM327/vLinker adapters (same list as the desktop app). */
        private val KNOWN = mapOf(
            (0x0403 to 0x6001) to Chip.FTDI, (0x0403 to 0x6015) to Chip.FTDI,
            (0x10C4 to 0xEA60) to Chip.CP210X,
        )

        fun chipOf(device: UsbDevice): Chip? {
            KNOWN[device.vendorId to device.productId]?.let { return it }
            if (device.vendorId == 0x0403) return Chip.FTDI
            for (i in 0 until device.interfaceCount) {
                if (device.getInterface(i).interfaceClass == UsbConstants.USB_CLASS_COMM) return Chip.CDC_ACM
            }
            return null
        }

        fun isCandidate(device: UsbDevice): Boolean = chipOf(device) != null

        private fun findDataInterface(device: UsbDevice): UsbInterface? {
            for (i in 0 until device.interfaceCount) {
                val iface = device.getInterface(i)
                val bulk = (0 until iface.endpointCount).count { iface.getEndpoint(it).type == UsbConstants.USB_ENDPOINT_XFER_BULK }
                if (bulk >= 2) return iface
            }
            return null
        }

        private fun controlInterfaceId(device: UsbDevice): Int {
            for (i in 0 until device.interfaceCount) {
                val iface = device.getInterface(i)
                if (iface.interfaceClass == UsbConstants.USB_CLASS_COMM) return iface.id
            }
            return 0
        }

        /**
         * FTDI baud-rate request (value, index) for FT232R/FT230X: the divisor of the 3 MHz clock in eighths,
         * with the fraction spread over value bits 14-15 and index bit 0, as the Linux ftdi_sio driver does.
         */
        fun ftdiDivisor(baud: Int): Pair<Int, Int> {
            if (baud >= 2_500_000) return 0 to 0
            if (baud >= 1_750_000) return 1 to 0
            val divisor8 = (24_000_000 * 2 / baud + 1) shr 1
            val (bits, index) = when (divisor8 and 7) {
                1 -> 0xC000 to 0; 2 -> 0x8000 to 0; 3 -> 0 to 1; 4 -> 0x4000 to 0
                5 -> 0x4000 to 1; 6 -> 0x8000 to 1; 7 -> 0xC000 to 1; else -> 0 to 0
            }
            return ((divisor8 shr 3) or bits) to index
        }
    }
}
