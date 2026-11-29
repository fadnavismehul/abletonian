package dev.abletonian.moveusbaudio

import android.content.ComponentName
import android.content.Context
import android.hardware.usb.UsbConstants
import android.hardware.usb.UsbDevice
import android.hardware.usb.UsbManager
import android.service.quicksettings.TileService
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update

const val TAG = "MoveUsbAudio"

/**
 * Process-wide owner of the USB (or simulated loopback) audio sink, settings,
 * and observable UI state. Lives outside Activity so streaming keeps running
 * while the musician switches to another app to sample into Move.
 */
object MoveEngine {
    private const val UAC2_PROTOCOL = 0x20

    private val nativeSink = NativeUsbAudioSink()
    private val loopbackSink = LoopbackAudioSink()

    @Volatile private var activeSink: AudioSink = nativeSink
    @Volatile private var prefs: AppPreferences? = null
    @Volatile private var appContext: Context? = null
    @Volatile var serviceStopper: (() -> Unit)? = null

    private val _state = MutableStateFlow(UiState())
    val state: StateFlow<UiState> = _state.asStateFlow()

    val isOpen: Boolean get() = activeSink.isOpen
    val sampleRate: Int get() = activeSink.sampleRate
    val isStreaming: Boolean get() = _state.value.connectionState == ConnectionState.STREAMING

    private var lastPollNanos = System.nanoTime()
    private var peakHoldLeftExpiryNanos = 0L
    private var peakHoldRightExpiryNanos = 0L
    private const val PEAK_HOLD_NANOS = 1_200_000_000L

    @Synchronized
    fun init(context: Context) {
        if (prefs != null) return
        val ctx = context.applicationContext
        appContext = ctx
        val p = AppPreferences(ctx)
        prefs = p
        val loaded = p.load()
        _state.update { it.copy(settings = loaded) }
        AppLog.i("MoveEngine initialized (source=${loaded.source}, latency=${loaded.latency}, autoConnect=${loaded.autoConnect})")
    }

    fun currentSink(): AudioSink = activeSink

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
        append(
            String.format(
                "%04x:%04x %s %s",
                device.vendorId,
                device.productId,
                device.manufacturerName ?: "",
                device.productName ?: ""
            )
        )
        for (i in 0 until device.interfaceCount) {
            val f = device.getInterface(i)
            append(
                String.format(
                    "\n  if %d alt %d class %d sub %d proto 0x%02x eps %d",
                    f.id, f.alternateSetting, f.interfaceClass, f.interfaceSubclass,
                    f.interfaceProtocol, f.endpointCount
                )
            )
        }
    }

    /** Refreshes device detection when using real USB mode. */
    @Synchronized
    fun refreshUsbState(usb: UsbManager) {
        if (_state.value.simulatorEnabled) return
        if (nativeSink.isOpen) {
            val st = nativeSink.readStats()
            if (st.deviceLost) {
                handleDeviceLost("USB audio device disconnected")
                return
            }
            return
        }
        val device = findDevice(usb)
        if (device == null) {
            _state.update {
                it.copy(
                    connectionState = ConnectionState.NO_DEVICE,
                    deviceInfo = null,
                    pendingDeviceName = null,
                    errorMessage = null,
                    statusMessage = "Plug in Move (standalone mode) with a data USB-C cable.",
                )
            }
        } else {
            val devName = device.productName?.takeIf { it.isNotBlank() } ?: device.deviceName
            val hasPerm = usb.hasPermission(device)
            _state.update {
                it.copy(
                    connectionState = ConnectionState.PERMISSION_NEEDED,
                    pendingDeviceName = devName,
                    errorMessage = null,
                    statusMessage = if (hasPerm) {
                        "Found $devName. Tap Connect to open."
                    } else {
                        "Found $devName. USB permission is needed."
                    },
                )
            }
        }
        notifyTileChanged()
    }

    @Synchronized
    fun openUsb(usb: UsbManager, device: UsbDevice): Boolean {
        if (_state.value.simulatorEnabled) {
            setSimulatorMode(false)
        }
        stopStreaming()
        val settings = _state.value.settings
        val ok = nativeSink.openUsbDevice(usb, device, settings)
        if (ok) {
            activeSink = nativeSink
            _state.update {
                it.copy(
                    connectionState = ConnectionState.CONNECTED,
                    deviceInfo = nativeSink.deviceInfo,
                    pendingDeviceName = null,
                    errorMessage = null,
                    statusMessage = "Connected and ready to stream.",
                )
            }
        } else {
            val err = nativeSink.lastError.ifBlank { "Could not open USB audio device" }
            _state.update {
                it.copy(
                    connectionState = ConnectionState.ERROR,
                    deviceInfo = null,
                    errorMessage = err,
                    statusMessage = err,
                )
            }
        }
        notifyTileChanged()
        return ok
    }

    /** Switches between real USB and the simulated Move loopback device. */
    @Synchronized
    fun setSimulatorMode(enabled: Boolean) {
        stopStreaming()
        if (enabled) {
            nativeSink.close()
            loopbackSink.openSimulated(_state.value.settings)
            activeSink = loopbackSink
            AppLog.i("Simulator mode enabled")
            _state.update {
                it.copy(
                    simulatorEnabled = true,
                    connectionState = ConnectionState.CONNECTED,
                    deviceInfo = loopbackSink.deviceInfo,
                    pendingDeviceName = null,
                    errorMessage = null,
                    statusMessage = "Simulated Move connected (loopback mode).",
                )
            }
        } else {
            loopbackSink.close()
            activeSink = nativeSink
            AppLog.i("Simulator mode disabled")
            _state.update {
                it.copy(
                    simulatorEnabled = false,
                    connectionState = ConnectionState.NO_DEVICE,
                    deviceInfo = null,
                    pendingDeviceName = null,
                    errorMessage = null,
                    stats = StreamStats(),
                    meterLeft = 0f,
                    meterRight = 0f,
                    peakHoldLeft = 0f,
                    peakHoldRight = 0f,
                    clipLatched = false,
                    statusMessage = "Plug in Move (standalone mode) with a data USB-C cable.",
                )
            }
        }
        notifyTileChanged()
    }

    /** Allows diagnostics or tests to simulate a specific UI connection state in simulator mode. */
    @Synchronized
    fun simulateState(target: ConnectionState, message: String? = null) {
        if (!_state.value.simulatorEnabled && target != ConnectionState.NO_DEVICE) {
            setSimulatorMode(true)
        }
        when (target) {
            ConnectionState.NO_DEVICE -> {
                setSimulatorMode(false)
            }
            ConnectionState.PERMISSION_NEEDED -> {
                stopStreaming()
                loopbackSink.close()
                _state.update {
                    it.copy(
                        simulatorEnabled = true,
                        connectionState = ConnectionState.PERMISSION_NEEDED,
                        deviceInfo = null,
                        pendingDeviceName = "Simulated Move (UAC2)",
                        errorMessage = null,
                        statusMessage = message ?: "Tap Connect to approve USB access.",
                    )
                }
            }
            ConnectionState.CONNECTED -> {
                stopStreaming()
                loopbackSink.openSimulated(_state.value.settings)
                activeSink = loopbackSink
                _state.update {
                    it.copy(
                        simulatorEnabled = true,
                        connectionState = ConnectionState.CONNECTED,
                        deviceInfo = loopbackSink.deviceInfo,
                        pendingDeviceName = null,
                        errorMessage = null,
                        statusMessage = message ?: "Simulated Move connected and ready.",
                    )
                }
            }
            ConnectionState.ERROR -> {
                stopStreaming()
                val err = message ?: "Simulated USB transfer error (device disconnected)"
                loopbackSink.simulateError(err)
                _state.update {
                    it.copy(
                        simulatorEnabled = true,
                        connectionState = ConnectionState.ERROR,
                        errorMessage = err,
                        statusMessage = err,
                    )
                }
            }
            ConnectionState.STREAMING -> {
                // Handled by starting StreamingService normally.
            }
        }
        notifyTileChanged()
    }

    @Synchronized
    fun closeDevice(reason: String = "Device disconnected") {
        stopStreaming()
        activeSink.close()
        _state.update {
            it.copy(
                connectionState = ConnectionState.NO_DEVICE,
                deviceInfo = null,
                pendingDeviceName = null,
                stats = StreamStats(),
                activeSource = null,
                meterLeft = 0f,
                meterRight = 0f,
                peakHoldLeft = 0f,
                peakHoldRight = 0f,
                clipLatched = false,
                errorMessage = null,
                statusMessage = reason,
            )
        }
        notifyTileChanged()
    }

    @Synchronized
    fun beginStreaming(source: AudioSource): Boolean {
        if (!activeSink.isOpen) {
            setError("Connect a USB audio device before starting.")
            return false
        }
        val settings = _state.value.settings
        activeSink.setLatencyProfile(settings.latency)
        activeSink.setGainLinear(settings.effectiveGainLinear)
        activeSink.setMono(settings.mono)
        if (!activeSink.start()) {
            setError(activeSink.lastError.ifBlank { "Could not start USB streaming" })
            return false
        }
        _state.update {
            it.copy(
                connectionState = ConnectionState.STREAMING,
                activeSource = source,
                errorMessage = null,
                clipLatched = false,
                statusMessage = when (source) {
                    AudioSource.SYSTEM_AUDIO -> "Streaming phone audio. Apps that block capture stay silent."
                    AudioSource.MICROPHONE -> "Streaming live microphone input."
                    AudioSource.AUDIO_FILE -> "Streaming ${settings.selectedFileName ?: "audio file"}."
                    AudioSource.TEST_TONE -> "Streaming 440 Hz test tone."
                },
            )
        }
        notifyTileChanged()
        return true
    }

    @Synchronized
    fun stopStreaming() {
        val stopper = serviceStopper
        serviceStopper = null
        stopper?.invoke()

        if (activeSink.isOpen) {
            activeSink.stop()
        }
        _state.update { cur ->
            val nextConn = when {
                activeSink.isOpen -> ConnectionState.CONNECTED
                cur.connectionState == ConnectionState.STREAMING -> ConnectionState.NO_DEVICE
                else -> cur.connectionState
            }
            cur.copy(
                connectionState = nextConn,
                activeSource = null,
                meterLeft = 0f,
                meterRight = 0f,
                peakHoldLeft = 0f,
                peakHoldRight = 0f,
                statusMessage = if (nextConn == ConnectionState.CONNECTED) {
                    "Stopped. Ready to stream."
                } else {
                    cur.statusMessage
                },
            )
        }
        notifyTileChanged()
    }

    @Synchronized
    fun setError(message: String) {
        AppLog.e("Engine error: $message")
        _state.update {
            it.copy(
                connectionState = ConnectionState.ERROR,
                errorMessage = message,
                statusMessage = message,
            )
        }
        notifyTileChanged()
    }

    fun setStatusMessage(message: String) {
        AppLog.i("Status: $message")
        _state.update { it.copy(statusMessage = message) }
    }

    fun updateSettings(transform: (AppSettings) -> AppSettings) {
        val updated = transform(_state.value.settings)
        prefs?.save(updated)
        activeSink.setGainLinear(updated.effectiveGainLinear)
        activeSink.setMono(updated.mono)
        if (updated.latency != _state.value.settings.latency) {
            activeSink.setLatencyProfile(updated.latency)
        }
        _state.update {
            it.copy(
                settings = updated,
                deviceInfo = activeSink.deviceInfo ?: it.deviceInfo,
            )
        }
    }

    fun clearClipLatch() {
        _state.update { it.copy(clipLatched = false) }
    }

    /** Called periodically while UI is visible to refresh stats and meter ballistics. */
    fun pollStats() {
        if (!activeSink.isOpen) return
        val st = activeSink.readStats()
        if (st.deviceLost) {
            handleDeviceLost("Cable unplugged or USB device lost.")
            return
        }
        val now = System.nanoTime()
        val dtSec = ((now - lastPollNanos) / 1e9f).coerceIn(0.01f, 0.25f)
        lastPollNanos = now

        val cur = _state.value
        val targetL = if (st.streaming) AudioMath.linearToMeterFraction(st.peakLeft) else 0f
        val targetR = if (st.streaming) AudioMath.linearToMeterFraction(st.peakRight) else 0f
        val nextL = AudioMath.smoothMeter(cur.meterLeft, targetL, dtSec)
        val nextR = AudioMath.smoothMeter(cur.meterRight, targetR, dtSec)

        var holdL = cur.peakHoldLeft
        if (nextL >= holdL) {
            holdL = nextL
            peakHoldLeftExpiryNanos = now + PEAK_HOLD_NANOS
        } else if (now > peakHoldLeftExpiryNanos) {
            holdL = AudioMath.smoothMeter(holdL, nextL, dtSec, releasePerSec = 0.8f)
        }

        var holdR = cur.peakHoldRight
        if (nextR >= holdR) {
            holdR = nextR
            peakHoldRightExpiryNanos = now + PEAK_HOLD_NANOS
        } else if (now > peakHoldRightExpiryNanos) {
            holdR = AudioMath.smoothMeter(holdR, nextR, dtSec, releasePerSec = 0.8f)
        }

        _state.update {
            it.copy(
                stats = st,
                meterLeft = nextL,
                meterRight = nextR,
                peakHoldLeft = holdL,
                peakHoldRight = holdR,
                clipLatched = it.clipLatched || st.clipped,
            )
        }
    }

    private fun handleDeviceLost(reason: String) {
        AppLog.w(reason)
        stopStreaming()
        activeSink.close()
        _state.update {
            it.copy(
                connectionState = ConnectionState.NO_DEVICE,
                deviceInfo = null,
                pendingDeviceName = null,
                stats = StreamStats(),
                activeSource = null,
                meterLeft = 0f,
                meterRight = 0f,
                peakHoldLeft = 0f,
                peakHoldRight = 0f,
                statusMessage = reason,
            )
        }
        notifyTileChanged()
    }

    fun getDiagnosticReport(): String {
        val nativeLogs = try {
            activeSink.readLogs()
        } catch (e: Throwable) {
            "Could not read native logs: ${e.message}"
        }
        return AppLog.combinedReport(nativeLogs, _state.value)
    }

    fun clearDiagnosticLogs() {
        AppLog.clear()
        try {
            activeSink.clearLogs()
        } catch (_: Throwable) {
        }
    }

    private fun notifyTileChanged() {
        val ctx = appContext ?: return
        try {
            TileService.requestListeningState(ctx, ComponentName(ctx, MoveTileService::class.java))
        } catch (_: Exception) {
        }
    }
}
