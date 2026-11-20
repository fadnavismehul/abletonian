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

    /**
     * ringFill, ringCapacity, underruns, overruns, packetsSent, packetErrors,
     * feedbackActive, framesPerPacketMilli, streaming, sampleRate.
     */
    external fun nativeStats(): LongArray
    external fun nativeWriteShorts(data: ShortArray, frames: Int): Int
    external fun nativeWriteDirect(buffer: ByteBuffer, frames: Int): Int
}
