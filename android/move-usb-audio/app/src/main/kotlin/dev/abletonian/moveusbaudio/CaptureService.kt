package dev.abletonian.moveusbaudio

import android.annotation.SuppressLint
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Intent
import android.content.pm.ServiceInfo
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioPlaybackCaptureConfiguration
import android.media.AudioRecord
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.util.Log
import java.nio.ByteBuffer

/**
 * Foreground service of type mediaProjection that captures system playback
 * with AudioPlaybackCaptureConfiguration and feeds it to the native ring.
 * Capture is requested at the device's sample rate so Android resamples.
 */
class CaptureService : Service() {
    companion object {
        const val EXTRA_RESULT_CODE = "resultCode"
        const val EXTRA_RESULT_DATA = "resultData"
        private const val CHANNEL_ID = "capture"
        private const val NOTIFICATION_ID = 1
        private const val FRAMES_PER_READ = 256
    }

    private var projection: MediaProjection? = null
    private var record: AudioRecord? = null
    private var thread: Thread? = null
    @Volatile private var running = false

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(
            NotificationChannel(CHANNEL_ID, "Audio capture", NotificationManager.IMPORTANCE_LOW))
        val notification = Notification.Builder(this, CHANNEL_ID)
            .setContentTitle("Sending phone audio to Move")
            .setSmallIcon(android.R.drawable.ic_media_play)
            .setOngoing(true)
            .build()
        startForeground(NOTIFICATION_ID, notification,
            ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION)

        val code = intent?.getIntExtra(EXTRA_RESULT_CODE, 0) ?: 0
        val data: Intent? = if (Build.VERSION.SDK_INT >= 33) {
            intent?.getParcelableExtra(EXTRA_RESULT_DATA, Intent::class.java)
        } else {
            @Suppress("DEPRECATION") intent?.getParcelableExtra(EXTRA_RESULT_DATA)
        }
        if (data == null) {
            Log.e(TAG, "capture service started without projection data")
            stopSelf()
            return START_NOT_STICKY
        }
        val mpm = getSystemService(MediaProjectionManager::class.java)
        val p = mpm.getMediaProjection(code, data)
        if (p == null) {
            Log.e(TAG, "getMediaProjection returned null")
            stopSelf()
            return START_NOT_STICKY
        }
        projection = p
        p.registerCallback(object : MediaProjection.Callback() {
            override fun onStop() {
                Log.i(TAG, "media projection stopped")
                if (MoveEngine.source == MoveEngine.Source.CAPTURE) MoveEngine.stopSource()
                stopSelf()
            }
        }, Handler(Looper.getMainLooper()))
        if (!startCapture(p)) {
            stopSelf()
        }
        return START_NOT_STICKY
    }

    @SuppressLint("MissingPermission") // MainActivity checks RECORD_AUDIO first
    private fun startCapture(p: MediaProjection): Boolean {
        val rate = MoveEngine.sampleRate
        if (rate <= 0) {
            Log.e(TAG, "no device sample rate; connect to Move first")
            return false
        }
        val config = AudioPlaybackCaptureConfiguration.Builder(p)
            .addMatchingUsage(AudioAttributes.USAGE_MEDIA)
            .addMatchingUsage(AudioAttributes.USAGE_GAME)
            .addMatchingUsage(AudioAttributes.USAGE_UNKNOWN)
            .build()
        val format = AudioFormat.Builder()
            .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
            .setSampleRate(rate)
            .setChannelMask(AudioFormat.CHANNEL_IN_STEREO)
            .build()
        val minBuf = AudioRecord.getMinBufferSize(rate, AudioFormat.CHANNEL_IN_STEREO,
            AudioFormat.ENCODING_PCM_16BIT)
        val r = try {
            AudioRecord.Builder()
                .setAudioFormat(format)
                .setBufferSizeInBytes(maxOf(minBuf, FRAMES_PER_READ * 4 * 8))
                .setAudioPlaybackCaptureConfig(config)
                .build()
        } catch (e: Exception) {
            Log.e(TAG, "building AudioRecord failed", e)
            return false
        }
        if (r.state != AudioRecord.STATE_INITIALIZED) {
            Log.e(TAG, "AudioRecord not initialized")
            r.release()
            return false
        }
        Log.i(TAG, "AudioRecord for playback capture: requested $rate Hz, got ${r.sampleRate} Hz, " +
            "minBuf $minBuf bytes")
        if (!MoveEngine.beginCapture()) {
            Log.e(TAG, "native start failed: ${NativeBridge.nativeLastError()}")
            r.release()
            return false
        }
        record = r
        running = true
        r.startRecording()
        thread = Thread({
            val buf = ByteBuffer.allocateDirect(FRAMES_PER_READ * 4)
            var total = 0L
            while (running) {
                buf.clear()
                val n = r.read(buf, buf.capacity(), AudioRecord.READ_BLOCKING)
                if (n < 0) {
                    Log.e(TAG, "AudioRecord.read returned $n")
                    break
                }
                if (n > 0) {
                    NativeBridge.nativeWriteDirect(buf, n / 4)
                    total += n / 4
                }
            }
            Log.i(TAG, "capture thread stopped after $total frames")
        }, "MoveCapture").apply { priority = Thread.MAX_PRIORITY; start() }
        MoveEngine.captureStopper = { stopCapture() }
        return true
    }

    private fun stopCapture() {
        if (!running && record == null) return
        running = false
        record?.let {
            try { it.stop() } catch (_: IllegalStateException) {}
        }
        thread?.join(1000)
        thread = null
        record?.release()
        record = null
        projection?.stop()
        projection = null
        stopSelf()
    }

    override fun onDestroy() {
        if (MoveEngine.source == MoveEngine.Source.CAPTURE) MoveEngine.stopSource()
        stopCapture()
        super.onDestroy()
    }
}
