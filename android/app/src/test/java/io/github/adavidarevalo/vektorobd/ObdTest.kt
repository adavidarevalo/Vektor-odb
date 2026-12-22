package io.github.adavidarevalo.vektorobd

import io.github.adavidarevalo.vektorobd.obd.DtcKind
import io.github.adavidarevalo.vektorobd.obd.Elm327
import io.github.adavidarevalo.vektorobd.obd.FuelTrimTracker
import io.github.adavidarevalo.vektorobd.obd.IsoTpException
import io.github.adavidarevalo.vektorobd.obd.MockProfile
import io.github.adavidarevalo.vektorobd.obd.MockTransport
import io.github.adavidarevalo.vektorobd.obd.NoDataException
import io.github.adavidarevalo.vektorobd.obd.TrimPattern
import io.github.adavidarevalo.vektorobd.obd.decodeDtcPayload
import io.github.adavidarevalo.vektorobd.obd.decodeMode01
import io.github.adavidarevalo.vektorobd.obd.decodeReadiness
import io.github.adavidarevalo.vektorobd.obd.decodeSupportedBitmap
import io.github.adavidarevalo.vektorobd.obd.discoverPids
import io.github.adavidarevalo.vektorobd.obd.dtcFromBytes
import io.github.adavidarevalo.vektorobd.obd.dtcToBytes
import io.github.adavidarevalo.vektorobd.obd.hexToBytes
import io.github.adavidarevalo.vektorobd.obd.isoTpAssemble
import io.github.adavidarevalo.vektorobd.obd.parseResponse
import io.github.adavidarevalo.vektorobd.obd.readVin
import io.github.adavidarevalo.vektorobd.obd.simulate
import io.github.adavidarevalo.vektorobd.obd.u
import io.github.adavidarevalo.vektorobd.obd.vinCheckDigit
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import kotlin.random.Random

class ObdTest {
    @Test fun parsesCan11WithHeaders() {
        val r = parseResponse("010C", "7E8 04 41 0C 1A F8\r7E9 04 41 0C 1A F0\r", "6", headersOn = true)
        assertEquals(2, r.messages.size)
        assertEquals("7E8", r.primary(0x01, 0x0C).ecu)
        assertEquals(1726.0, decodeMode01(r.primary(0x01, 0x0C).payload).value, 0.01)
    }

    @Test fun parsesSearchingAndHeadersOff() {
        val r = parseResponse("010D", "SEARCHING...\r41 0D 32\r", "6", headersOn = false)
        assertEquals(50.0, decodeMode01(r.messages.single().payload).value, 0.0)
    }

    @Test fun assemblesMultiframeVin() {
        val frames = listOf("10 14 49 02 01 31 48 47", "21 43 56 32 46 33 30", "22 4C 41 30 31 32 33", "23 34 35 00 00 00 00")
            .map { hexToBytes(it.replace(" ", "")) }
        val msg = isoTpAssemble(frames).single()
        assertEquals(20, msg.size)
        assertEquals(0x49, msg.u(0))
    }

    @Test fun rejectsWrongIsoTpSequence() {
        try {
            isoTpAssemble(listOf(hexToBytes("100A490201313233"), hexToBytes("2234353637383930")))
            fail()
        } catch (_: IsoTpException) {
        }
    }

    @Test fun noDataRaises() {
        try { parseResponse("0142", "NO DATA\r", "6", true); fail() } catch (_: NoDataException) {}
    }

    @Test fun dtcRoundTrip() {
        for (code in listOf("P0171", "C0035", "B1620", "U0100", "P2A00")) {
            val b = dtcToBytes(code)
            assertEquals(code, dtcFromBytes(b.u(0), b.u(1)))
        }
        val dtcs = decodeDtcPayload(hexToBytes("4302017101740000"), hasCountByte = true)
        assertEquals(listOf("P0171", "P0174"), dtcs.map { it.code })
        assertEquals(DtcKind.STORED, dtcs[0].kind)
    }

    @Test fun bitmapAndReadiness() {
        assertTrue(0x0C in decodeSupportedBitmap(0, hexToBytes("BE1FA813")))
        val r = decodeReadiness(hexToBytes("8207E505"))
        assertTrue(r.milOn)
        assertEquals(2, r.dtcCount)
    }

    @Test fun vinCheckDigitMatchesDesktop() {
        assertEquals('X', vinCheckDigit("1M8GDM9AXKP042788"))
    }

    @Test fun simulatorEndToEnd() {
        for (profile in MockProfile.ALL) {
            val transport = MockTransport(profile, latencyMs = 0).apply { open() }
            val elm = Elm327(transport)
            val info = elm.initialize()
            assertEquals(profile.protocolNumber, info.protocolNumber)
            val pids = discoverPids(elm)
            assertTrue(0x0C in pids && 0x05 in pids)
            assertFalse(0x00 in pids || 0x20 in pids)
            assertEquals(profile.vin, readVin(elm))
            val rpm = decodeMode01(elm.query(0x01, 0x0C).primary(0x01, 0x0C).payload).value
            assertTrue(rpm in 600.0..4000.0)
            val stored = decodeDtcPayload(elm.query(0x03).primary(0x03).payload, hasCountByte = true).map { it.code }
            assertEquals(profile.stored, stored)
            elm.close()
        }
    }

    @Test fun clearingCodesInSimulator() {
        val elm = Elm327(MockTransport(MockProfile.SUV_V6_MAF, latencyMs = 0).apply { open() })
        elm.initialize()
        assertEquals(0x44, elm.query(0x04).primary(0x04).payload.u(0))
        assertTrue(decodeDtcPayload(elm.query(0x03).primary(0x03).payload, true).isEmpty())
    }

    @Test fun simulatedLeakIsClassifiedAsVacuumLeak() {
        val profile = MockProfile.SUV_V6_MAF
        val rng = Random(7)
        val tracker = FuelTrimTracker()
        var t = 0.0
        while (t < 180.0) {
            val s = simulate(t, profile.displacementL, rng)
            tracker.add(listOf(0x04, 0x06, 0x07, 0x08, 0x09, 0x0C, 0x0D).associateWith { profile.pids.getValue(it)(s) })
            t += 0.25
        }
        val summary = tracker.summary()
        assertEquals(TrimPattern.VACUUM_LEAK_SUSPECTED, summary.pattern)
        assertTrue(summary.worst!!.idle!! > summary.worst!!.load!! + 5)
    }
}
