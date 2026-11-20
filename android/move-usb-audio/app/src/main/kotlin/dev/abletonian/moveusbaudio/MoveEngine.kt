package dev.abletonian.moveusbaudio

import android.hardware.usb.UsbConstants
import android.hardware.usb.UsbDevice
import android.hardware.usb.UsbDeviceConnection
import android.hardware.usb.UsbManager
import android.util.Log
import kotlin.math.PI
import kotlin.math.sin

const val TAG = "MoveUsbAudio"

/**
 * Process-wide owner of the USB connection and the active audio source. It
 * lives outside the activity so capture keeps running while another app is
 * in front.
 */
object MoveEngine {
    enum class Source { NONE, TONE, CAPTURE }

    private const val UAC2_PROTOCOL = 0x20

    @Volatile var source = Source.NONE
        private set
    @Volatile var deviceName: String? = null
        private set

    private var connection: UsbDeviceConnection? = null

    /** Set by CaptureService; stops and joins its AudioRecord thread. */
    @Volatile var captureStopper: (() -> Unit)? = null
    private var toneThread: Thread? = null
    @Volatile private var toneRunning = false

    val isOpen: Boolean get() = connection != null

    /** Finds a device with a UAC2 AudioStreaming interface that has an isochronous OUT endpoint. */
    fun findDevice(usb: UsbManager): UsbDevice? =
        usb.deviceList.values.firstOrNull { isUac2Playback(it) }

    fun isUac2Playback(device: UsbDevice): Boolean {
        for (i in 0 until device.interfaceCount) {
            val intf = device.getInterface(i)
            if (intf.interfaceClass != UsbConstants.USB_CLASS_AUDIO) continue
            if (intf.interfaceSubclass != 2 || intf.interfaceProtocol != UAC2_PROTOCOL) continue
            for (e in 0 until intf.endpointCount) {
                val ep = intf.getEndpoint(e)
                if (ep.direction == UsbConstants.USB_DIR_OUT &&
                    ep.type == UsbConstants.USB_ENDPOINT_XFER_ISOC
                ) return true
            }
        }
        return false
    }

    fun describe(device: UsbDevice): String = buildString {
        append(String.format("%04x:%04x %s %s", device.vendorId, device.productId,
            device.manufacturerName ?: "", device.productName ?: ""))
        for (i in 0 until device.interfaceCount) {
            val f = device.getInterface(i)
            append(String.format("\n  if %d alt %d class %d sub %d proto 0x%02x eps %d",
                f.id, f.alternateSetting, f.interfaceClass, f.interfaceSubclass,
                f.interfaceProtocol, f.endpointCount))
        }
    }

    /** Opens the device, detaches kernel drivers from its audio interfaces and hands the fd to native code. */
    @Synchronized
    fun open(usb: UsbManager, device: UsbDevice): Boolean {
        close()
        Log.i(TAG, "opening ${describe(device)}")
        val conn = usb.openDevice(device) ?: run {
            Log.e(TAG, "openDevice returned null")
            return false
        }
        val claimed = HashSet<Int>()
        for (i in 0 until device.interfaceCount) {
            val intf = device.getInterface(i)
            if (intf.interfaceClass != UsbConstants.USB_CLASS_AUDIO || !claimed.add(intf.id)) continue
            // force = true disconnects the kernel's snd-usb-audio driver.
            val ok = conn.claimInterface(intf, true)
            Log.i(TAG, "Java claimInterface(${intf.id}, force=true) = $ok")
        }
        val raw = conn.rawDescriptors
        Log.i(TAG, "rawDescriptors from Android: ${raw?.size ?: 0} bytes")
        if (!NativeBridge.nativeOpen(conn.fileDescriptor)) {
            Log.e(TAG, "native open failed: ${NativeBridge.nativeLastError()}")
            NativeBridge.nativeClose()
            conn.close()
            return false
        }
        connection = conn
        deviceName = device.productName ?: device.deviceName
        return true
    }

    @Synchronized
    fun close() {
        stopSource()
        if (connection != null) {
            NativeBridge.nativeClose()
            connection?.close()
            connection = null
            deviceName = null
            Log.i(TAG, "connection closed")
        }
    }

    val sampleRate: Int get() = NativeBridge.nativeSampleRate()

    @Synchronized
    fun startTone(): Boolean {
        stopSource()
        if (!isOpen || !NativeBridge.nativeStart()) return false
        val rate = sampleRate
        toneRunning = true
        source = Source.TONE
        toneThread = Thread({
            val frames = 256
            val buf = ShortArray(frames * 2)
            var phase = 0.0
            val step = 2.0 * PI * 440.0 / rate
            Log.i(TAG, "tone thread started at $rate Hz")
            while (toneRunning) {
                if (NativeBridge.nativeFreeFrames() < frames) {
                    Thread.sleep(2)
                    continue
                }
                for (i in 0 until frames) {
                    val v = (sin(phase) * 0.25 * Short.MAX_VALUE).toInt().toShort()
                    buf[2 * i] = v
                    buf[2 * i + 1] = v
                    phase += step
                    if (phase > 2 * PI) phase -= 2 * PI
                }
                NativeBridge.nativeWriteShorts(buf, frames)
            }
            Log.i(TAG, "tone thread stopped")
        }, "MoveTone").apply { priority = Thread.MAX_PRIORITY; start() }
        return true
    }

    /** Called by CaptureService once its AudioRecord is running. */
    @Synchronized
    fun beginCapture(): Boolean {
        stopSource()
        if (!isOpen || !NativeBridge.nativeStart()) return false
        source = Source.CAPTURE
        return true
    }

    @Synchronized
    fun stopSource() {
        captureStopper?.let {
            captureStopper = null
            it()
        }
        if (toneRunning) {
            toneRunning = false
            toneThread?.join(500)
            toneThread = null
        }
        if (source != Source.NONE) {
            NativeBridge.nativeStop()
            source = Source.NONE
        }
    }
}
