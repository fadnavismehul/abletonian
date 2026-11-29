package dev.abletonian.moveusbaudio

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.math.abs

class AudioMathAndModelsTest {

    @Test
    fun dbAndLinearConversions() {
        assertEquals(1.0f, AudioMath.dbToLinear(0f), 1e-4f)
        assertEquals(2.0f, AudioMath.dbToLinear(6.0206f), 1e-3f)
        assertEquals(0.5f, AudioMath.dbToLinear(-6.0206f), 1e-3f)
        // Clamps to valid range.
        assertEquals(AudioMath.dbToLinear(12f), AudioMath.dbToLinear(30f), 1e-4f)
        assertEquals(AudioMath.dbToLinear(-24f), AudioMath.dbToLinear(-80f), 1e-4f)

        assertEquals(0f, AudioMath.linearToDb(1.0f), 1e-3f)
        assertEquals(-6.02f, AudioMath.linearToDb(0.5f), 0.05f)
        assertEquals(AudioMath.METER_FLOOR_DB, AudioMath.linearToDb(0f), 1e-3f)
    }

    @Test
    fun meterFractionAndBallistics() {
        assertEquals(0f, AudioMath.linearToMeterFraction(0f), 1e-4f)
        assertEquals(1f, AudioMath.linearToMeterFraction(1f), 1e-4f)
        assertTrue(AudioMath.linearToMeterFraction(0.5f) in 0.85f..0.90f)

        // Instant attack when incoming exceeds current.
        assertEquals(0.9f, AudioMath.smoothMeter(0.2f, 0.9f, 0.05f), 1e-4f)
        // Smooth decay when incoming drops below current.
        val decayed = AudioMath.smoothMeter(0.9f, 0.0f, 0.1f, releasePerSec = 1.5f)
        assertEquals(0.75f, decayed, 1e-4f)
    }

    @Test
    fun formattingHelpers() {
        assertEquals("MUTE", AudioMath.formatGainDb(6f, muted = true))
        assertEquals("0.0 dB", AudioMath.formatGainDb(0.01f, muted = false))
        assertEquals("+6.0 dB", AudioMath.formatGainDb(6f, muted = false))
        assertEquals("-12.5 dB", AudioMath.formatGainDb(-12.5f, muted = false))

        assertEquals("48 kHz", AudioMath.formatSampleRate(48000))
        assertEquals("44.1 kHz", AudioMath.formatSampleRate(44100))
        assertEquals("Unknown", AudioMath.formatSampleRate(0))

        assertEquals("Stereo · 24-bit PCM", AudioMath.formatDeviceFormat(2, 24, 3))
        assertEquals("Mono · 16-bit PCM", AudioMath.formatDeviceFormat(1, 16, 2))
        assertEquals("4 ch · 32-bit PCM", AudioMath.formatDeviceFormat(4, 32, 4))
    }

    @Test
    fun streamStatsParsesFullNativeArray() {
        val raw = longArrayOf(
            1920, 8192, 2, 5, 1000, 1, 1, 6002, 1, 48000,
            5000, 7500, 1, -18, 1920, 0, 1, 2, 24, 3, 250
        )
        val st = StreamStats.fromNativeArray(raw)
        assertEquals(1920L, st.ringFill)
        assertEquals(8192L, st.ringCapacity)
        assertEquals(2L, st.underruns)
        assertEquals(5L, st.overruns)
        assertEquals(1000L, st.packetsSent)
        assertEquals(1L, st.packetErrors)
        assertTrue(st.feedbackActive)
        assertEquals(6.002, st.framesPerPacket, 1e-4)
        assertTrue(st.streaming)
        assertEquals(48000, st.sampleRate)
        assertEquals(0.5f, st.peakLeft, 1e-4f)
        assertEquals(0.75f, st.peakRight, 1e-4f)
        assertTrue(st.clipped)
        assertEquals(-18L, st.driftPpm)
        assertEquals(1920L, st.targetFillFrames)
        assertFalse(st.deviceLost)
        assertTrue(st.highSpeed)
        assertEquals(2, st.channels)
        assertEquals(24, st.bitResolution)
        assertEquals(3, st.subslotBytes)
        assertEquals(250L, st.feedbackPackets)
        assertEquals(40f, st.bufferMs, 0.1f)
    }

    @Test
    fun settingsEffectiveGainAndEnumLookups() {
        val base = AppSettings(gainDb = 6f, muted = false)
        assertTrue(abs(base.effectiveGainLinear - 1.995f) < 0.01f)
        assertEquals(0f, base.copy(muted = true).effectiveGainLinear, 1e-5f)

        assertEquals(AudioSource.MICROPHONE, AudioSource.fromId("microphone"))
        assertEquals(AudioSource.SYSTEM_AUDIO, AudioSource.fromId("unknown_source"))
        assertEquals(LatencyProfile.LOW, LatencyProfile.fromId(0))
        assertEquals(LatencyProfile.SAFE, LatencyProfile.fromId(2))
        assertEquals(LatencyProfile.NORMAL, LatencyProfile.fromId(99))
    }
}
