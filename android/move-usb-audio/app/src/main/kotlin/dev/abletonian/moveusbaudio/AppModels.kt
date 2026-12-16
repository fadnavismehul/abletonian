package dev.abletonian.moveusbaudio

import kotlin.math.ln
import kotlin.math.max
import kotlin.math.min
import kotlin.math.pow

enum class ConnectionState {
    NO_DEVICE,
    PERMISSION_NEEDED,
    CONNECTED,
    STREAMING,
    ERROR,
}

enum class AudioSource(val id: String, val label: String, val shortLabel: String) {
    SYSTEM_AUDIO("system_audio", "Phone Audio", "Phone"),
    MICROPHONE("microphone", "Microphone", "Mic"),
    AUDIO_FILE("audio_file", "Audio File", "File"),
    TEST_TONE("test_tone", "Test Tone", "Tone");

    companion object {
        fun fromId(id: String?): AudioSource =
            entries.firstOrNull { it.id == id } ?: SYSTEM_AUDIO
    }
}

enum class LatencyProfile(val id: Int, val label: String, val targetMs: Int, val summary: String) {
    LOW(0, "Low", 20, "~24 ms · Live playing"),
    NORMAL(1, "Normal", 40, "~46 ms · Balanced"),
    SAFE(2, "Safe", 80, "~88 ms · Heavy load");

    companion object {
        fun fromId(id: Int): LatencyProfile =
            entries.firstOrNull { it.id == id } ?: NORMAL
    }
}

data class DeviceInfo(
    val name: String,
    val formatSummary: String,
    val sampleRateHz: Int,
    val linkSpeed: String,
    val channels: Int = 2,
    val bitResolution: Int = 16,
    val subslotBytes: Int = 2,
    val highSpeed: Boolean = true,
    val hasFeedback: Boolean = false,
    val rawInfo: String = "",
    val isSimulated: Boolean = false,
)

data class StreamStats(
    val ringFill: Long = 0,
    val ringCapacity: Long = 0,
    val underruns: Long = 0,
    val overruns: Long = 0,
    val packetsSent: Long = 0,
    val packetErrors: Long = 0,
    val feedbackActive: Boolean = false,
    val framesPerPacket: Double = 0.0,
    val streaming: Boolean = false,
    val sampleRate: Int = 0,
    val peakLeft: Float = 0f,
    val peakRight: Float = 0f,
    val clipped: Boolean = false,
    val driftPpm: Long = 0,
    val targetFillFrames: Long = 0,
    val deviceLost: Boolean = false,
    val highSpeed: Boolean = false,
    val channels: Int = 0,
    val bitResolution: Int = 0,
    val subslotBytes: Int = 0,
    val feedbackPackets: Long = 0,
) {
    val fillRatio: Float
        get() = if (ringCapacity > 0) (ringFill.toFloat() / ringCapacity.toFloat()).coerceIn(0f, 1f) else 0f

    val bufferMs: Float
        get() = if (sampleRate > 0) (ringFill * 1000f) / sampleRate else 0f

    val targetMs: Float
        get() = if (sampleRate > 0) (targetFillFrames * 1000f) / sampleRate else 0f

    companion object {
        fun fromNativeArray(s: LongArray): StreamStats {
            if (s.size < 10) return StreamStats()
            return StreamStats(
                ringFill = s[0],
                ringCapacity = s[1],
                underruns = s[2],
                overruns = s[3],
                packetsSent = s[4],
                packetErrors = s[5],
                feedbackActive = s[6] == 1L,
                framesPerPacket = s[7] / 1000.0,
                streaming = s[8] == 1L,
                sampleRate = s[9].toInt(),
                peakLeft = if (s.size > 10) (s[10] / 10000f).coerceIn(0f, 1f) else 0f,
                peakRight = if (s.size > 11) (s[11] / 10000f).coerceIn(0f, 1f) else 0f,
                clipped = if (s.size > 12) s[12] == 1L else false,
                driftPpm = if (s.size > 13) s[13] else 0L,
                targetFillFrames = if (s.size > 14) s[14] else 0L,
                deviceLost = if (s.size > 15) s[15] == 1L else false,
                highSpeed = if (s.size > 16) s[16] == 1L else false,
                channels = if (s.size > 17) s[17].toInt() else 0,
                bitResolution = if (s.size > 18) s[18].toInt() else 0,
                subslotBytes = if (s.size > 19) s[19].toInt() else 0,
                feedbackPackets = if (s.size > 20) s[20] else 0L,
            )
        }
    }
}

data class AppSettings(
    val source: AudioSource = AudioSource.SYSTEM_AUDIO,
    val gainDb: Float = 0f,
    val muted: Boolean = false,
    val mono: Boolean = false,
    val latency: LatencyProfile = LatencyProfile.NORMAL,
    val autoConnect: Boolean = true,
    val autoStart: Boolean = false,
    val fileLoop: Boolean = true,
    val selectedFileUri: String? = null,
    val selectedFileName: String? = null,
    val hasSeenGuide: Boolean = false,
) {
    val effectiveGainLinear: Float
        get() = if (muted) 0f else AudioMath.dbToLinear(gainDb)
}

data class UiState(
    val connectionState: ConnectionState = ConnectionState.NO_DEVICE,
    val deviceInfo: DeviceInfo? = null,
    val pendingDeviceName: String? = null,
    val stats: StreamStats = StreamStats(),
    val settings: AppSettings = AppSettings(),
    val activeSource: AudioSource? = null,
    val statusMessage: String = "Plug in a USB Audio Class 2.0 device such as Ableton Move.",
    val errorMessage: String? = null,
    val simulatorEnabled: Boolean = false,
    val meterLeft: Float = 0f,
    val meterRight: Float = 0f,
    val peakHoldLeft: Float = 0f,
    val peakHoldRight: Float = 0f,
    val clipLatched: Boolean = false,
)

object AudioMath {
    const val MIN_GAIN_DB = -24f
    const val MAX_GAIN_DB = 12f
    const val METER_FLOOR_DB = -48f

    fun dbToLinear(db: Float): Float {
        val clamped = db.coerceIn(MIN_GAIN_DB, MAX_GAIN_DB)
        return 10.0.pow(clamped / 20.0).toFloat()
    }

    fun linearToDb(linear: Float): Float {
        if (linear <= 1e-6f) return METER_FLOOR_DB
        val db = (20.0 * ln(linear.toDouble()) / ln(10.0)).toFloat()
        return max(METER_FLOOR_DB, min(0f, db))
    }

    /** Maps a linear amplitude [0, 1] to a meter bar fraction [0, 1] on a -48..0 dB log scale. */
    fun linearToMeterFraction(linear: Float): Float {
        if (linear <= 1e-5f) return 0f
        val db = linearToDb(linear)
        return ((db - METER_FLOOR_DB) / (0f - METER_FLOOR_DB)).coerceIn(0f, 1f)
    }

    fun formatGainDb(db: Float, muted: Boolean): String {
        if (muted) return "MUTE"
        val rounded = if (kotlin.math.abs(db) < 0.05f) 0f else db
        return if (rounded > 0f) String.format("+%.1f dB", rounded) else String.format("%.1f dB", rounded)
    }

    fun formatSampleRate(hz: Int): String = when {
        hz <= 0 -> "Unknown"
        hz % 1000 == 0 -> "${hz / 1000} kHz"
        else -> String.format("%.1f kHz", hz / 1000.0)
    }

    fun formatDeviceFormat(channels: Int, bitResolution: Int, subslotBytes: Int): String {
        if (channels <= 0) return "PCM"
        val bits = if (bitResolution > 0) bitResolution else subslotBytes * 8
        val chLabel = when (channels) {
            1 -> "Mono"
            2 -> "Stereo"
            else -> "$channels ch"
        }
        return "$chLabel · $bits-bit PCM"
    }

    /** Fast attack, smooth release meter ballistics. */
    fun smoothMeter(current: Float, incoming: Float, dtSec: Float, releasePerSec: Float = 1.6f): Float {
        if (incoming >= current) return incoming.coerceIn(0f, 1f)
        val decayed = current - releasePerSec * dtSec
        return max(incoming, max(0f, decayed)).coerceIn(0f, 1f)
    }
}
