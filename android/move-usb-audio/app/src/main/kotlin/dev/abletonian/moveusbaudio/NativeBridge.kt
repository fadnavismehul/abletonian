package dev.abletonian.moveusbaudio

import java.nio.ByteBuffer

/** JNI calls into the libusb driver in app/src/main/cpp. */
object NativeBridge {
    init {
        System.loadLibrary("moveusbaudio")
    }

    external fun nativeOpen(fd: Int): Boolean
    external fun nativeStart(): Boolean
    external fun nativeStop()
    external fun nativeClose()
    external fun nativeInfo(): String
    external fun nativeLastError(): String
    external fun nativeSampleRate(): Int
    external fun nativeFreeFrames(): Int
    external fun nativeRingFillFrames(): Int
    external fun nativeTargetFillFrames(): Int
    external fun nativeSetGain(gainLinear: Float)
    external fun nativeSetMono(mono: Boolean)
    external fun nativeSetLatencyProfile(profile: Int)
    external fun nativeGetLogs(): String
    external fun nativeClearLogs()

    /**
     * [0] ringFill, [1] ringCapacity, [2] underruns, [3] overruns,
     * [4] packetsSent, [5] packetErrors, [6] feedbackActive,
     * [7] framesPerPacketMilli, [8] streaming, [9] sampleRate,
     * [10] peakLeftMilli, [11] peakRightMilli, [12] clipped,
     * [13] driftPpm, [14] targetFillFrames, [15] deviceLost,
     * [16] highSpeed, [17] channels, [18] bitResolution,
     * [19] subslotBytes, [20] feedbackPackets.
     */
    external fun nativeStats(): LongArray
    external fun nativeWriteShorts(data: ShortArray, frames: Int): Int
    external fun nativeWriteDirect(buffer: ByteBuffer, frames: Int): Int
}
