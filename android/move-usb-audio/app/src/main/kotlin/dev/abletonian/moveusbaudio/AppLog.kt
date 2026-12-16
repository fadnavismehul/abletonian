package dev.abletonian.moveusbaudio

import android.content.Context
import android.os.Build
import android.util.Log
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * Bounded in-memory log buffer for Kotlin app events, combined with the native
 * C++ DiagLog buffer so the diagnostics screen can always view and share a full
 * transcript (including raw UAC2 descriptors) without READ_LOGS permission.
 */
object AppLog {
    private const val MAX_LINES = 400
    private val lines = ArrayDeque<String>(MAX_LINES)
    private val timeFmt = SimpleDateFormat("HH:mm:ss.SSS", Locale.US)

    @Synchronized
    fun i(msg: String) {
        Log.i(TAG, msg)
        append('I', msg)
    }

    @Synchronized
    fun w(msg: String) {
        Log.w(TAG, msg)
        append('W', msg)
    }

    @Synchronized
    fun e(msg: String, err: Throwable? = null) {
        if (err != null) Log.e(TAG, msg, err) else Log.e(TAG, msg)
        val full = if (err != null) "$msg: ${err.javaClass.simpleName}: ${err.message}" else msg
        append('E', full)
    }

    private fun append(level: Char, msg: String) {
        val ts = timeFmt.format(Date())
        if (lines.size >= MAX_LINES) lines.removeFirst()
        lines.addLast("$ts $level/app: $msg")
    }

    @Synchronized
    fun appDump(): String = lines.joinToString("\n")

    @Synchronized
    fun clear() {
        lines.clear()
    }

    fun combinedReport(nativeLogs: String, state: UiState): String = buildString {
        appendLine("Move USB Audio diagnostic report")
        appendLine("App version: ${BuildConfig.VERSION_NAME} (${BuildConfig.VERSION_CODE})")
        appendLine("Device: ${Build.MANUFACTURER} ${Build.MODEL} (Android ${Build.VERSION.RELEASE}, API ${Build.VERSION.SDK_INT})")
        appendLine("Supported ABIs: ${Build.SUPPORTED_ABIS.joinToString(", ")}")
        appendLine("Connection state: ${state.connectionState} (simulator=${state.simulatorEnabled})")
        state.deviceInfo?.let { d ->
            appendLine("Audio device: ${d.name} | ${d.formatSummary} | ${d.sampleRateHz} Hz | ${d.linkSpeed}")
            if (d.rawInfo.isNotBlank()) {
                appendLine("--- Device Summary ---")
                appendLine(d.rawInfo.trimEnd())
            }
        }
        val st = state.stats
        appendLine(
            String.format(
                Locale.US,
                "Stats: fill=%d/%d (target=%d) underruns=%d overruns=%d packets=%d errors=%d fb=%s (%.3f f/p, %d pkts) drift=%d ppm",
                st.ringFill, st.ringCapacity, st.targetFillFrames, st.underruns, st.overruns,
                st.packetsSent, st.packetErrors, st.feedbackActive, st.framesPerPacket,
                st.feedbackPackets, st.driftPpm
            )
        )
        appendLine()
        appendLine("=== Native Driver Log (descriptors, clock, rate, feedback) ===")
        appendLine(nativeLogs.ifBlank { "(no native logs yet)" }.trimEnd())
        appendLine()
        appendLine("=== App Log ===")
        appendLine(appDump().ifBlank { "(no app logs yet)" })
    }

    fun writeShareableLogFile(context: Context, content: String): File {
        val dir = File(context.cacheDir, "logs").apply { mkdirs() }
        val stamp = SimpleDateFormat("yyyyMMdd-HHmmss", Locale.US).format(Date())
        val file = File(dir, "move-usb-audio-$stamp.txt")
        file.writeText(content)
        return file
    }
}
