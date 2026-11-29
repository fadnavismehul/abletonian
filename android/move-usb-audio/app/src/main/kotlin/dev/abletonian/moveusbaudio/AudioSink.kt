package dev.abletonian.moveusbaudio

import android.hardware.usb.UsbConstants
import android.hardware.usb.UsbDevice
import android.hardware.usb.UsbDeviceConnection
import android.hardware.usb.UsbManager
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicLong
import kotlin.math.abs
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt

/**
 * Abstraction over the USB audio output driver so the real libusb native driver
 * and the emulator/test loopback simulator share one code path.
 */
interface AudioSink {
    val isOpen: Boolean
    val isSimulated: Boolean
    val sampleRate: Int
    val deviceInfo: DeviceInfo?
    val lastError: String

    fun start(): Boolean
    fun stop()
    fun close()

    fun freeFrames(): Int
    fun ringFillFrames(): Int
    fun targetFillFrames(): Int
    fun writeShorts(data: ShortArray, frames: Int): Int
    fun writeDirect(buffer: ByteBuffer, frames: Int): Int

    fun setGainLinear(gainLinear: Float)
    fun setMono(mono: Boolean)
    fun setLatencyProfile(profile: LatencyProfile)

    fun readStats(): StreamStats
    fun readLogs(): String
    fun clearLogs()
}

/** Real USB Host + libusb UAC2 driver backed by NativeBridge. */
class NativeUsbAudioSink : AudioSink {
    private var connection: UsbDeviceConnection? = null
    private var info: DeviceInfo? = null

    override val isOpen: Boolean get() = connection != null
    override val isSimulated: Boolean = false
    override val sampleRate: Int get() = if (isOpen) NativeBridge.nativeSampleRate() else 0
    override val deviceInfo: DeviceInfo? get() = info
    override val lastError: String get() = NativeBridge.nativeLastError()

    @Synchronized
    fun openUsbDevice(usb: UsbManager, device: UsbDevice, settings: AppSettings): Boolean {
        close()
        AppLog.i("opening ${MoveEngine.describe(device)}")
        val conn = usb.openDevice(device) ?: run {
            AppLog.e("UsbManager.openDevice returned null")
            return false
        }
        val claimed = HashSet<Int>()
        for (i in 0 until device.interfaceCount) {
            val intf = device.getInterface(i)
            if (intf.interfaceClass != UsbConstants.USB_CLASS_AUDIO || !claimed.add(intf.id)) continue
            val ok = conn.claimInterface(intf, true)
            AppLog.i("Java claimInterface(${intf.id}, force=true) = $ok")
        }
        val raw = conn.rawDescriptors
        AppLog.i("rawDescriptors from Android: ${raw?.size ?: 0} bytes")

        NativeBridge.nativeSetLatencyProfile(settings.latency.id)
        NativeBridge.nativeSetGain(settings.effectiveGainLinear)
        NativeBridge.nativeSetMono(settings.mono)

        if (!NativeBridge.nativeOpen(conn.fileDescriptor)) {
            AppLog.e("native open failed: ${NativeBridge.nativeLastError()}")
            NativeBridge.nativeClose()
            conn.close()
            return false
        }
        connection = conn
        val rawInfo = NativeBridge.nativeInfo()
        val st = StreamStats.fromNativeArray(NativeBridge.nativeStats())
        val name = device.productName?.takeIf { it.isNotBlank() } ?: device.deviceName
        info = DeviceInfo(
            name = name,
            formatSummary = AudioMath.formatDeviceFormat(st.channels, st.bitResolution, st.subslotBytes),
            sampleRateHz = st.sampleRate,
            linkSpeed = if (st.highSpeed) "High Speed (480 Mb/s)" else "Full Speed (12 Mb/s)",
            channels = st.channels,
            bitResolution = st.bitResolution,
            subslotBytes = st.subslotBytes,
            highSpeed = st.highSpeed,
            hasFeedback = rawInfo.contains("Feedback endpoint: yes"),
            rawInfo = rawInfo,
            isSimulated = false,
        )
        return true
    }

    override fun start(): Boolean = isOpen && NativeBridge.nativeStart()
    override fun stop() {
        if (isOpen) NativeBridge.nativeStop()
    }

    @Synchronized
    override fun close() {
        if (connection != null) {
            NativeBridge.nativeClose()
            connection?.close()
            connection = null
            info = null
            AppLog.i("USB connection closed")
        }
    }

    override fun freeFrames(): Int = if (isOpen) NativeBridge.nativeFreeFrames() else 0
    override fun ringFillFrames(): Int = if (isOpen) NativeBridge.nativeRingFillFrames() else 0
    override fun targetFillFrames(): Int = if (isOpen) NativeBridge.nativeTargetFillFrames() else 1920
    override fun writeShorts(data: ShortArray, frames: Int): Int =
        if (isOpen) NativeBridge.nativeWriteShorts(data, frames) else 0

    override fun writeDirect(buffer: ByteBuffer, frames: Int): Int =
        if (isOpen) NativeBridge.nativeWriteDirect(buffer, frames) else 0

    override fun setGainLinear(gainLinear: Float) = NativeBridge.nativeSetGain(gainLinear)
    override fun setMono(mono: Boolean) = NativeBridge.nativeSetMono(mono)
    override fun setLatencyProfile(profile: LatencyProfile) = NativeBridge.nativeSetLatencyProfile(profile.id)

    override fun readStats(): StreamStats =
        if (isOpen) StreamStats.fromNativeArray(NativeBridge.nativeStats()) else StreamStats()

    override fun readLogs(): String = NativeBridge.nativeGetLogs()
    override fun clearLogs() = NativeBridge.nativeClearLogs()
}

/**
 * Simulated UAC2 loopback sink for emulator runs, UI screenshots, and JVM unit
 * tests. Drains written PCM frames at a real 48 kHz cadence, applies gain/mono
 * and peak/clip metering, and generates realistic descriptor/feedback logs.
 */
class LoopbackAudioSink(
    private val simulatedRate: Int = 48000,
    private val simulatedName: String = "Simulated Move (UAC2)",
    private val runDrainThread: Boolean = true,
) : AudioSink {

    private val openFlag = AtomicBoolean(false)
    private val streamingFlag = AtomicBoolean(false)
    private val deviceLostFlag = AtomicBoolean(false)
    private val primedFlag = AtomicBoolean(false)

    @Volatile private var gainLinear = 1f
    @Volatile private var mono = false
    @Volatile private var profile = LatencyProfile.NORMAL
    @Volatile private var error = ""

    private val ringCapacity = AtomicInteger(8192)
    private val ringFill = AtomicInteger(0)
    private val underruns = AtomicLong(0)
    private val overruns = AtomicLong(0)
    private val packetsSent = AtomicLong(0)
    private val packetErrors = AtomicLong(0)
    private val feedbackPackets = AtomicLong(0)
    private val peakLeftMilli = AtomicInteger(0)
    private val peakRightMilli = AtomicInteger(0)
    private val clippedFlag = AtomicBoolean(false)

    private var drainThread: Thread? = null
    private val simLogs = ArrayList<String>()

    override val isOpen: Boolean get() = openFlag.get()
    override val isSimulated: Boolean = true
    override val sampleRate: Int get() = if (isOpen) simulatedRate else 0
    override val lastError: String get() = error

    override val deviceInfo: DeviceInfo?
        get() = if (!isOpen) null else DeviceInfo(
            name = simulatedName,
            formatSummary = AudioMath.formatDeviceFormat(2, 24, 3),
            sampleRateHz = simulatedRate,
            linkSpeed = "High Speed (480 Mb/s)",
            channels = 2,
            bitResolution = 24,
            subslotBytes = 3,
            highSpeed = true,
            hasFeedback = true,
            rawInfo = buildSimulatedInfo(),
            isSimulated = true,
        )

    private fun buildSimulatedInfo(): String =
        "Device 2982:0000 (SIMULATED), High speed\n" +
            "Interface 1 alt 1, endpoint 0x01 (sync type 1)\n" +
            "Format: 2 ch, 3 byte subslot, 24 bit\n" +
            "Rate: $simulatedRate Hz (clock source 2)\n" +
            "Packet every 125 us, nominal 6.0000 frames, max 8 frames\n" +
            "8 packets per transfer, ${outTransfersFor(profile)} transfers in flight (${profile.label.lowercase()} latency)\n" +
            "Feedback endpoint: yes 0x81, bInterval 4"

    private fun outTransfersFor(p: LatencyProfile): Int = when (p) {
        LatencyProfile.LOW -> 4
        LatencyProfile.NORMAL -> 6
        LatencyProfile.SAFE -> 8
    }

    private fun capacityFor(p: LatencyProfile): Int = when (p) {
        LatencyProfile.LOW -> 4096
        LatencyProfile.NORMAL -> 8192
        LatencyProfile.SAFE -> 16384
    }

    @Synchronized
    fun openSimulated(settings: AppSettings) {
        close()
        profile = settings.latency
        gainLinear = settings.effectiveGainLinear
        mono = settings.mono
        ringCapacity.set(capacityFor(profile))
        ringFill.set(0)
        deviceLostFlag.set(false)
        error = ""
        openFlag.set(true)
        synchronized(simLogs) {
            simLogs.clear()
            simLogs += "0.010 I/sim: opened loopback UAC2 sink ($simulatedName)"
            simLogs += "0.012 I/sim: device 2982:0000 bcdUSB=200 class=0xef configs=1 speed=high (480 Mbit/s)"
            simLogs += "0.014 I/sim: raw configuration descriptor (synthetic f_uac2-shaped fixture):"
            simLogs += "0.015 I/sim:   0000: 09 02 c4 00 03 01 00 80 32 08 0b 00 03 01 00 20"
            simLogs += "0.017 I/sim: parsed descriptors: config 1, AudioControl interface 0, AS if=1 alt=1 2ch 24-bit"
            simLogs += "0.019 I/sim: clock path: terminal 3 -> clock source 2"
            simLogs += "0.021 I/sim: SET_CUR sampling frequency $simulatedRate: ok"
            simLogs += "0.022 I/sim: feedback endpoint 0x81 present, nominal 6.0000 frames/uframe"
        }
    }

    fun simulateDeviceLost() {
        deviceLostFlag.set(true)
        streamingFlag.set(false)
        synchronized(simLogs) {
            simLogs += "sim E/sim: simulated USB device disconnect (LIBUSB_TRANSFER_NO_DEVICE)"
        }
    }

    fun simulateError(message: String) {
        error = message
        synchronized(simLogs) {
            simLogs += "sim E/sim: $message"
        }
    }

    @Synchronized
    override fun start(): Boolean {
        if (!isOpen) {
            error = "start called with no device open"
            return false
        }
        if (streamingFlag.get()) return true
        ringCapacity.set(capacityFor(profile))
        ringFill.set(0)
        underruns.set(0)
        overruns.set(0)
        packetsSent.set(0)
        packetErrors.set(0)
        feedbackPackets.set(0)
        peakLeftMilli.set(0)
        peakRightMilli.set(0)
        clippedFlag.set(false)
        primedFlag.set(false)
        deviceLostFlag.set(false)
        streamingFlag.set(true)
        synchronized(simLogs) {
            simLogs += "sim I/sim: streaming started (${profile.label.lowercase()} latency, target=${targetFillFrames()} frames)"
        }
        if (runDrainThread) {
            drainThread = Thread({
                val tickMs = 10L
                val framesPerTick = (simulatedRate * tickMs / 1000L).toInt()
                val packetsPerTick = tickMs * 8L
                var fbTick = 0
                while (streamingFlag.get()) {
                    Thread.sleep(tickMs)
                    if (!streamingFlag.get()) break
                    drainFrames(framesPerTick, packetsPerTick)
                    fbTick++
                    if (fbTick % 2 == 0) feedbackPackets.incrementAndGet()
                }
            }, "MoveSimDrain").apply { isDaemon = true; start() }
        }
        return true
    }

    /** Exposed for deterministic JVM unit tests without sleeping. */
    fun drainFrames(frames: Int, packets: Long = 8L) {
        if (!streamingFlag.get()) return
        packetsSent.addAndGet(packets)
        val cur = ringFill.get()
        if (!primedFlag.get()) {
            if (cur >= targetFillFrames()) {
                primedFlag.set(true)
            } else {
                return
            }
        }
        if (cur >= frames) {
            ringFill.addAndGet(-frames)
        } else {
            ringFill.set(0)
            underruns.incrementAndGet()
        }
    }

    @Synchronized
    override fun stop() {
        if (!streamingFlag.getAndSet(false)) return
        drainThread?.join(300)
        drainThread = null
        ringFill.set(0)
        peakLeftMilli.set(0)
        peakRightMilli.set(0)
        clippedFlag.set(false)
        synchronized(simLogs) {
            simLogs += "sim I/sim: streaming stopped (packets=${packetsSent.get()}, underruns=${underruns.get()})"
        }
    }

    @Synchronized
    override fun close() {
        stop()
        openFlag.set(false)
    }

    override fun freeFrames(): Int = max(0, ringCapacity.get() - ringFill.get())
    override fun ringFillFrames(): Int = ringFill.get()

    override fun targetFillFrames(): Int {
        val target = (simulatedRate.toLong() * profile.targetMs / 1000L).toInt()
        return target.coerceIn(128, ringCapacity.get() / 2)
    }

    override fun writeShorts(data: ShortArray, frames: Int): Int {
        if (!isOpen || frames <= 0) return 0
        val count = min(frames, data.size / 2)
        meterShorts(data, count)
        return pushToRing(count)
    }

    override fun writeDirect(buffer: ByteBuffer, frames: Int): Int {
        if (!isOpen || frames <= 0) return 0
        val dup = buffer.duplicate().order(ByteOrder.LITTLE_ENDIAN)
        dup.rewind()
        val maxFrames = min(frames, dup.remaining() / 4)
        val tmp = ShortArray(maxFrames * 2)
        dup.asShortBuffer().get(tmp)
        meterShorts(tmp, maxFrames)
        return pushToRing(maxFrames)
    }

    private fun meterShorts(samples: ShortArray, frames: Int) {
        val g = gainLinear
        val isMono = mono
        var maxL = 0
        var maxR = 0
        var clip = false
        for (i in 0 until frames) {
            var l = samples[2 * i].toFloat()
            var r = samples[2 * i + 1].toFloat()
            if (isMono) {
                val m = 0.5f * (l + r)
                l = m
                r = m
            }
            l *= g
            r *= g
            if (l >= 32767f || l <= -32768f) {
                l = l.coerceIn(-32768f, 32767f)
                clip = true
            }
            if (r >= 32767f || r <= -32768f) {
                r = r.coerceIn(-32768f, 32767f)
                clip = true
            }
            val aL = abs(l.roundToInt())
            val aR = abs(r.roundToInt())
            if (aL > maxL) maxL = aL
            if (aR > maxR) maxR = aR
        }
        val pL = min(10000, ((maxL.toLong() * 10000L) / 32768L).toInt())
        val pR = min(10000, ((maxR.toLong() * 10000L) / 32768L).toInt())
        atomicMax(peakLeftMilli, pL)
        atomicMax(peakRightMilli, pR)
        if (clip) clippedFlag.set(true)
    }

    private fun atomicMax(dst: AtomicInteger, value: Int) {
        var cur = dst.get()
        while (value > cur && !dst.compareAndSet(cur, value)) {
            cur = dst.get()
        }
    }

    private fun pushToRing(frames: Int): Int {
        val cap = ringCapacity.get()
        val cur = ringFill.get()
        val space = max(0, cap - cur)
        val accepted = min(frames, space)
        if (accepted > 0) ringFill.addAndGet(accepted)
        if (accepted < frames) overruns.addAndGet((frames - accepted).toLong())
        return accepted
    }

    override fun setGainLinear(gainLinear: Float) {
        this.gainLinear = gainLinear.coerceIn(0f, 4f)
    }

    override fun setMono(mono: Boolean) {
        this.mono = mono
    }

    override fun setLatencyProfile(profile: LatencyProfile) {
        this.profile = profile
        if (!streamingFlag.get()) {
            ringCapacity.set(capacityFor(profile))
        }
    }

    override fun readStats(): StreamStats {
        val pL = peakLeftMilli.getAndSet(0) / 10000f
        val pR = peakRightMilli.getAndSet(0) / 10000f
        val clipped = clippedFlag.getAndSet(false)
        val streaming = streamingFlag.get()
        val pkts = packetsSent.get()
        // Subtle realistic feedback jitter around 6.000 frames/uframe (48 kHz HS).
        val fbFpp = if (streaming) 6.0 + ((pkts % 7) - 3) * 0.0002 else 6.0
        val drift = if (streaming) ((pkts % 5) - 2) * 3L else 0L
        return StreamStats(
            ringFill = ringFill.get().toLong(),
            ringCapacity = ringCapacity.get().toLong(),
            underruns = underruns.get(),
            overruns = overruns.get(),
            packetsSent = pkts,
            packetErrors = packetErrors.get(),
            feedbackActive = streaming && feedbackPackets.get() > 0,
            framesPerPacket = fbFpp,
            streaming = streaming,
            sampleRate = simulatedRate,
            peakLeft = pL,
            peakRight = pR,
            clipped = clipped,
            driftPpm = drift,
            targetFillFrames = targetFillFrames().toLong(),
            deviceLost = deviceLostFlag.get(),
            highSpeed = true,
            channels = 2,
            bitResolution = 24,
            subslotBytes = 3,
            feedbackPackets = feedbackPackets.get(),
        )
    }

    override fun readLogs(): String = synchronized(simLogs) { simLogs.joinToString("\n") }
    override fun clearLogs() = synchronized(simLogs) { simLogs.clear() }
}
