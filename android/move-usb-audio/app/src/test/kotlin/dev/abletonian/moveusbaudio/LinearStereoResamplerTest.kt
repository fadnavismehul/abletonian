package dev.abletonian.moveusbaudio

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.math.PI
import kotlin.math.sin

class LinearStereoResamplerTest {

    @Test
    fun sameRateCopiesExactly() {
        val r = LinearStereoResampler(48000, 48000)
        val input = shortArrayOf(100, -200, 300, -400, 500, -600)
        val out = ShortArray(6)
        assertEquals(3, r.process(input, 3, out))
        assertTrue(input.contentEquals(out))
    }

    @Test
    fun upsamples44100To48000Accurately() {
        val r = LinearStereoResampler(44100, 48000)
        val inFrames = 4410 // 100 ms
        val input = ShortArray(inFrames * 2)
        for (i in 0 until inFrames) {
            val v = (sin(2.0 * PI * 440.0 * i / 44100.0) * 16000.0).toInt().toShort()
            input[i * 2] = v
            input[i * 2 + 1] = (-v).toShort()
        }
        val out = ShortArray(5000 * 2)
        val written = r.process(input, inFrames, out)
        // Expected ~4800 frames for 100 ms at 48 kHz.
        assertTrue("expected ~4800 frames, got $written", written in 4798..4802)
        // Left and right remain anti-phase.
        assertEquals(-out[2000].toInt(), out[2001].toInt())
    }

    @Test
    fun downsamples96000To48000() {
        val r = LinearStereoResampler(96000, 48000)
        val input = ShortArray(200 * 2) { 4000 }
        val out = ShortArray(200 * 2)
        val written = r.process(input, 200, out)
        assertEquals(100, written)
        assertEquals(4000.toShort(), out[50 * 2])
    }
}
