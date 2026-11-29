package dev.abletonian.moveusbaudio

import android.annotation.SuppressLint
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioPlaybackCaptureConfiguration
import android.media.AudioRecord
import android.media.MediaRecorder
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.net.Uri
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.Process
import java.nio.ByteBuffer
import java.util.concurrent.locks.LockSupport
import kotlin.math.PI
import kotlin.math.sin

/**
 * Unified foreground service that streams any selected audio source
 * (Phone Audio via MediaProjection, Microphone, Audio File, or 440 Hz Test Tone)
 * into MoveEngine's active AudioSink, with an ongoing notification and Stop action.
 */
class StreamingService : Service() {
    companion object {
        const val ACTION_START = "dev.abletonian.moveusbaudio.action.START"
        const val ACTION_STOP = "dev.abletonian.moveusbaudio.action.STOP"
        const val EXTRA_SOURCE = "source"
        const val EXTRA_RESULT_CODE = "resultCode"
        const val EXTRA_RESULT_DATA = "resultData"
        const val EXTRA_FILE_URI = "fileUri"

        private const val CHANNEL_ID = "streaming"
        private const val NOTIFICATION_ID = 101
        private const val FRAMES_PER_READ = 256

        fun startIntent(
            context: Context,
            source: AudioSource,
            resultCode: Int = 0,
            resultData: Intent? = null,
            fileUri: String? = null,
        ): Intent = Intent(context, StreamingService::class.java).apply {
            action = ACTION_START
            putExtra(EXTRA_SOURCE, source.id)
            if (resultData != null) {
                putExtra(EXTRA_RESULT_CODE, resultCode)
                putExtra(EXTRA_RESULT_DATA, resultData)
            }
            if (fileUri != null) {
                putExtra(EXTRA_FILE_URI, fileUri)
            }
        }

        fun stopIntent(context: Context): Intent =
            Intent(context, StreamingService::class.java).apply { action = ACTION_STOP }
    }

    private var projection: MediaProjection? = null
    private var record: AudioRecord? = null
    private var workerThread: Thread? = null
    @Volatile private var running = false

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        MoveEngine.init(this)
        if (intent?.action == ACTION_STOP) {
            AppLog.i("StreamingService received STOP action")
            MoveEngine.stopStreaming()
            stopSelf()
            return START_NOT_STICKY
        }

        val source = AudioSource.fromId(intent?.getStringExtra(EXTRA_SOURCE))
        val fgsType = when (source) {
            AudioSource.SYSTEM_AUDIO -> ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION
            AudioSource.MICROPHONE -> ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE
            AudioSource.AUDIO_FILE, AudioSource.TEST_TONE -> ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK
        }

        try {
            startForeground(NOTIFICATION_ID, buildNotification(source), fgsType)
        } catch (e: Exception) {
            AppLog.e("startForeground failed for $source", e)
            MoveEngine.setError("Could not start foreground service: ${e.message}")
            stopSelf()
            return START_NOT_STICKY
        }

        // Clean up any prior worker before starting the new one.
        stopWorkerOnly()

        val started = when (source) {
            AudioSource.SYSTEM_AUDIO -> startSystemAudio(intent)
            AudioSource.MICROPHONE -> startMicrophone()
            AudioSource.AUDIO_FILE -> startAudioFile(intent)
            AudioSource.TEST_TONE -> startTestTone()
        }
        if (!started) {
            stopSelf()
        }
        return START_NOT_STICKY
    }

    private fun buildNotification(source: AudioSource): Notification {
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(
            NotificationChannel(CHANNEL_ID, "USB Audio Streaming", NotificationManager.IMPORTANCE_LOW)
        )

        val openAppPi = PendingIntent.getActivity(
            this,
            1,
            Intent(this, MainActivity::class.java).apply {
                flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
            },
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        val stopPi = PendingIntent.getService(
            this,
            2,
            stopIntent(this),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )

        val rateText = AudioMath.formatSampleRate(MoveEngine.sampleRate)
        val deviceName = MoveEngine.state.value.deviceInfo?.name ?: "USB audio"
        return Notification.Builder(this, CHANNEL_ID)
            .setContentTitle("Streaming ${source.label} to $deviceName")
            .setContentText("$rateText · Tap to open, or stop below")
            .setSmallIcon(android.R.drawable.ic_media_play)
            .setContentIntent(openAppPi)
            .addAction(
                Notification.Action.Builder(
                    null,
                    "Stop",
                    stopPi
                ).build()
            )
            .setOngoing(true)
            .build()
    }

    @SuppressLint("MissingPermission")
    private fun startSystemAudio(intent: Intent?): Boolean {
        val code = intent?.getIntExtra(EXTRA_RESULT_CODE, 0) ?: 0
        val data: Intent? = if (Build.VERSION.SDK_INT >= 33) {
            intent?.getParcelableExtra(EXTRA_RESULT_DATA, Intent::class.java)
        } else {
            @Suppress("DEPRECATION") intent?.getParcelableExtra(EXTRA_RESULT_DATA)
        }
        if (data == null) {
            MoveEngine.setError("Screen capture consent is missing.")
            return false
        }
        val mpm = getSystemService(MediaProjectionManager::class.java)
        val proj = mpm.getMediaProjection(code, data)
        if (proj == null) {
            MoveEngine.setError("Could not acquire MediaProjection.")
            return false
        }
        projection = proj
        proj.registerCallback(object : MediaProjection.Callback() {
            override fun onStop() {
                AppLog.i("MediaProjection stopped by system")
                MoveEngine.stopStreaming()
                stopSelf()
            }
        }, Handler(Looper.getMainLooper()))

        val rate = MoveEngine.sampleRate
        if (rate <= 0) {
            MoveEngine.setError("No device sample rate; connect a USB audio device first.")
            return false
        }
        val config = AudioPlaybackCaptureConfiguration.Builder(proj)
            .addMatchingUsage(AudioAttributes.USAGE_MEDIA)
            .addMatchingUsage(AudioAttributes.USAGE_GAME)
            .addMatchingUsage(AudioAttributes.USAGE_UNKNOWN)
            .build()
        val format = AudioFormat.Builder()
            .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
            .setSampleRate(rate)
            .setChannelMask(AudioFormat.CHANNEL_IN_STEREO)
            .build()
        val minBuf = AudioRecord.getMinBufferSize(rate, AudioFormat.CHANNEL_IN_STEREO, AudioFormat.ENCODING_PCM_16BIT)
        val r = try {
            AudioRecord.Builder()
                .setAudioFormat(format)
                .setBufferSizeInBytes(maxOf(minBuf, FRAMES_PER_READ * 4 * 8))
                .setAudioPlaybackCaptureConfig(config)
                .build()
        } catch (e: Exception) {
            AppLog.e("Building playback AudioRecord failed", e)
            MoveEngine.setError("Could not start system audio capture: ${e.message}")
            return false
        }
        if (r.state != AudioRecord.STATE_INITIALIZED) {
            r.release()
            MoveEngine.setError("System audio capture failed to initialize.")
            return false
        }
        if (!MoveEngine.beginStreaming(AudioSource.SYSTEM_AUDIO)) {
            r.release()
            return false
        }
        record = r
        running = true
        r.startRecording()
        val sink = MoveEngine.currentSink()
        workerThread = Thread({
            Process.setThreadPriority(Process.THREAD_PRIORITY_URGENT_AUDIO)
            val buf = ByteBuffer.allocateDirect(FRAMES_PER_READ * 4)
            var total = 0L
            while (running) {
                buf.clear()
                val n = r.read(buf, buf.capacity(), AudioRecord.READ_BLOCKING)
                if (n < 0) {
                    AppLog.e("System AudioRecord.read returned $n")
                    break
                }
                if (n > 0) {
                    sink.writeDirect(buf, n / 4)
                    total += n / 4
                }
            }
            AppLog.i("System audio capture stopped after $total frames")
        }, "MoveCapture").apply { start() }
        MoveEngine.serviceStopper = { stopAllAndSelf() }
        return true
    }

    @SuppressLint("MissingPermission")
    private fun startMicrophone(): Boolean {
        val rate = MoveEngine.sampleRate
        if (rate <= 0) {
            MoveEngine.setError("Connect a USB audio device first.")
            return false
        }
        val sourcesToTry = listOf(
            MediaRecorder.AudioSource.UNPROCESSED,
            MediaRecorder.AudioSource.VOICE_RECOGNITION,
            MediaRecorder.AudioSource.MIC,
        )
        var built: AudioRecord? = null
        var usedChannelMask = AudioFormat.CHANNEL_IN_STEREO
        for (channelMask in listOf(AudioFormat.CHANNEL_IN_STEREO, AudioFormat.CHANNEL_IN_MONO)) {
            val minBuf = AudioRecord.getMinBufferSize(rate, channelMask, AudioFormat.ENCODING_PCM_16BIT)
            if (minBuf <= 0) continue
            for (src in sourcesToTry) {
                val candidate = try {
                    AudioRecord.Builder()
                        .setAudioSource(src)
                        .setAudioFormat(
                            AudioFormat.Builder()
                                .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                                .setSampleRate(rate)
                                .setChannelMask(channelMask)
                                .build()
                        )
                        .setBufferSizeInBytes(maxOf(minBuf, FRAMES_PER_READ * 4 * 8))
                        .build()
                } catch (_: Exception) {
                    null
                }
                if (candidate != null && candidate.state == AudioRecord.STATE_INITIALIZED) {
                    built = candidate
                    usedChannelMask = channelMask
                    AppLog.i("Microphone initialized: source=$src stereo=${channelMask == AudioFormat.CHANNEL_IN_STEREO} rate=${candidate.sampleRate}")
                    break
                } else {
                    candidate?.release()
                }
            }
            if (built != null) break
        }
        val r = built ?: run {
            MoveEngine.setError("Could not open phone microphone at $rate Hz.")
            return false
        }
        if (!MoveEngine.beginStreaming(AudioSource.MICROPHONE)) {
            r.release()
            return false
        }
        record = r
        running = true
        r.startRecording()
        val sink = MoveEngine.currentSink()
        val isStereo = usedChannelMask == AudioFormat.CHANNEL_IN_STEREO
        workerThread = Thread({
            Process.setThreadPriority(Process.THREAD_PRIORITY_URGENT_AUDIO)
            if (isStereo) {
                val buf = ByteBuffer.allocateDirect(FRAMES_PER_READ * 4)
                while (running) {
                    buf.clear()
                    val n = r.read(buf, buf.capacity(), AudioRecord.READ_BLOCKING)
                    if (n < 0) break
                    if (n > 0) sink.writeDirect(buf, n / 4)
                }
            } else {
                val monoBuf = ShortArray(FRAMES_PER_READ)
                val stereoBuf = ShortArray(FRAMES_PER_READ * 2)
                while (running) {
                    val n = r.read(monoBuf, 0, monoBuf.size, AudioRecord.READ_BLOCKING)
                    if (n < 0) break
                    if (n > 0) {
                        for (i in 0 until n) {
                            val s = monoBuf[i]
                            stereoBuf[i * 2] = s
                            stereoBuf[i * 2 + 1] = s
                        }
                        sink.writeShorts(stereoBuf, n)
                    }
                }
            }
            AppLog.i("Microphone thread stopped")
        }, "MoveMic").apply { start() }
        MoveEngine.serviceStopper = { stopAllAndSelf() }
        return true
    }

    private fun startAudioFile(intent: Intent?): Boolean {
        val uriStr = intent?.getStringExtra(EXTRA_FILE_URI)
            ?: MoveEngine.state.value.settings.selectedFileUri
        if (uriStr.isNullOrBlank()) {
            MoveEngine.setError("Choose an audio file first.")
            return false
        }
        val rate = MoveEngine.sampleRate
        if (rate <= 0) {
            MoveEngine.setError("Connect a USB audio device first.")
            return false
        }
        if (!MoveEngine.beginStreaming(AudioSource.AUDIO_FILE)) {
            return false
        }
        val uri = Uri.parse(uriStr)
        val sink = MoveEngine.currentSink()
        running = true
        workerThread = Thread({
            Process.setThreadPriority(Process.THREAD_PRIORITY_URGENT_AUDIO)
            AudioFileDecoder.streamFile(
                context = applicationContext,
                uri = uri,
                targetRate = rate,
                loop = { MoveEngine.state.value.settings.fileLoop },
                isRunning = { running },
                sink = sink,
                onError = { msg -> MoveEngine.setError(msg) },
            )
            if (running) {
                Handler(Looper.getMainLooper()).post {
                    MoveEngine.stopStreaming()
                    stopSelf()
                }
            }
        }, "MoveFile").apply { start() }
        MoveEngine.serviceStopper = { stopAllAndSelf() }
        return true
    }

    private fun startTestTone(): Boolean {
        val rate = MoveEngine.sampleRate
        if (rate <= 0) {
            MoveEngine.setError("Connect a USB audio device first.")
            return false
        }
        if (!MoveEngine.beginStreaming(AudioSource.TEST_TONE)) {
            return false
        }
        val sink = MoveEngine.currentSink()
        running = true
        workerThread = Thread({
            Process.setThreadPriority(Process.THREAD_PRIORITY_URGENT_AUDIO)
            val frames = FRAMES_PER_READ
            val buf = ShortArray(frames * 2)
            var phase = 0.0
            val step = 2.0 * PI * 440.0 / rate
            val chunkNanos = (frames.toLong() * 1_000_000_000L) / rate
            AppLog.i("Test tone thread started at $rate Hz")
            while (running) {
                val target = sink.targetFillFrames()
                val curFill = sink.ringFillFrames()
                if (curFill > target + frames) {
                    LockSupport.parkNanos((chunkNanos / 2).coerceIn(1_000_000L, 5_000_000L))
                    continue
                }
                for (i in 0 until frames) {
                    val v = (sin(phase) * 0.35 * Short.MAX_VALUE).toInt().toShort()
                    buf[2 * i] = v
                    buf[2 * i + 1] = v
                    phase += step
                    if (phase > 2.0 * PI) phase -= 2.0 * PI
                }
                sink.writeShorts(buf, frames)
            }
            AppLog.i("Test tone thread stopped")
        }, "MoveTone").apply { start() }
        MoveEngine.serviceStopper = { stopAllAndSelf() }
        return true
    }

    private fun stopWorkerOnly() {
        running = false
        record?.let {
            try { it.stop() } catch (_: IllegalStateException) {}
        }
        workerThread?.join(1000)
        workerThread = null
        record?.release()
        record = null
        projection?.stop()
        projection = null
    }

    private fun stopAllAndSelf() {
        stopWorkerOnly()
        stopSelf()
    }

    override fun onDestroy() {
        stopWorkerOnly()
        super.onDestroy()
    }
}
