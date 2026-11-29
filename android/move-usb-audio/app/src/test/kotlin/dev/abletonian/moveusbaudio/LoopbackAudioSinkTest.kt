package dev.abletonian.moveusbaudio

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.nio.ByteBuffer
import java.nio.ByteOrder

class LoopbackAudioSinkTest {

    @Test
    fun lifecycleLatencyAndDrain() {
        val sink = LoopbackAudioSink(simulatedRate = 48000, runDrainThread = false)
        assertFalse(sink.isOpen)
        assertNull(sink.deviceInfo)

        sink.openSimulated(AppSettings(latency = LatencyProfile.LOW))
        assertTrue(sink.isOpen)
        assertEquals(48000, sink.sampleRate)
        assertNotNull(sink.deviceInfo)
        assertEquals(960, sink.targetFillFrames())
        assertTrue(sink.readLogs().contains("raw configuration descriptor"))

        assertTrue(sink.start())
        // Below targetFill (960): pre-roll holds frames without underrunning.
        val half = ShortArray(500 * 2) { 8192 }
        assertEquals(500, sink.writeShorts(half, 500))
        sink.drainFrames(480, packets = 8)
        assertEquals(500, sink.ringFillFrames())
        assertEquals(0L, sink.readStats().underruns)

        // Crossing targetFill (1000 >= 960): pre-roll finishes and drain consumes 480 frames.
        assertEquals(500, sink.writeShorts(half, 500))
        assertEquals(1000, sink.ringFillFrames())
        sink.drainFrames(480, packets = 8)
        assertEquals(520, sink.ringFillFrames())
        assertEquals(0L, sink.readStats().underruns)

        // Draining past empty records an underrun.
        sink.drainFrames(600, packets = 8)
        assertEquals(0, sink.ringFillFrames())
        assertEquals(1L, sink.readStats().underruns)

        sink.stop()
        assertFalse(sink.readStats().streaming)
        sink.close()
        assertFalse(sink.isOpen)
    }

    @Test
    fun gainMonoAndClipMeteringAcrossShortsAndDirectBuffer() {
        val sink = LoopbackAudioSink(runDrainThread = false)
        sink.openSimulated(AppSettings())
        sink.start()

        // Stereo test: left=16384 (~0.5), right=0.
        val stereo = shortArrayOf(16384, 0, 16384, 0)
        sink.writeShorts(stereo, 2)
        val s1 = sink.readStats()
        assertEquals(0.5f, s1.peakLeft, 0.01f)
        assertEquals(0.0f, s1.peakRight, 0.01f)
        assertFalse(s1.clipped)

        // Mono fold averages L+R to 8192 on both channels.
        sink.setMono(true)
        val bb = ByteBuffer.allocateDirect(8).order(ByteOrder.LITTLE_ENDIAN)
        bb.putShort(16384).putShort(0).putShort(16384).putShort(0)
        bb.rewind()
        assertEquals(2, sink.writeDirect(bb, 2))
        val s2 = sink.readStats()
        assertEquals(0.25f, s2.peakLeft, 0.01f)
        assertEquals(0.25f, s2.peakRight, 0.01f)

        // Gain boost of 3x on 20000 clips and latches clip flag.
        sink.setMono(false)
        sink.setGainLinear(3.0f)
        sink.writeShorts(shortArrayOf(20000, -20000), 1)
        val s3 = sink.readStats()
        assertTrue(s3.clipped)
        assertTrue(s3.peakLeft >= 0.99f)
        assertTrue(s3.peakRight >= 0.99f)
    }

    @Test
    fun simulatedDeviceLossAndLogsClear() {
        val sink = LoopbackAudioSink(runDrainThread = false)
        sink.openSimulated(AppSettings())
        sink.start()
        sink.simulateDeviceLost()
        val st = sink.readStats()
        assertTrue(st.deviceLost)
        assertFalse(st.streaming)
        sink.clearLogs()
        assertEquals("", sink.readLogs())
    }
}
