package dev.abletonian.moveusbaudio

import android.content.Context
import android.content.SharedPreferences

class AppPreferences(context: Context) {
    private val prefs: SharedPreferences =
        context.applicationContext.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)

    fun load(): AppSettings = AppSettings(
        source = AudioSource.fromId(prefs.getString(KEY_SOURCE, AudioSource.SYSTEM_AUDIO.id)),
        gainDb = prefs.getFloat(KEY_GAIN_DB, 0f).coerceIn(AudioMath.MIN_GAIN_DB, AudioMath.MAX_GAIN_DB),
        muted = prefs.getBoolean(KEY_MUTED, false),
        mono = prefs.getBoolean(KEY_MONO, false),
        latency = LatencyProfile.fromId(prefs.getInt(KEY_LATENCY, LatencyProfile.NORMAL.id)),
        autoConnect = prefs.getBoolean(KEY_AUTO_CONNECT, true),
        autoStart = prefs.getBoolean(KEY_AUTO_START, false),
        fileLoop = prefs.getBoolean(KEY_FILE_LOOP, true),
        selectedFileUri = prefs.getString(KEY_FILE_URI, null),
        selectedFileName = prefs.getString(KEY_FILE_NAME, null),
        hasSeenGuide = prefs.getBoolean(KEY_SEEN_GUIDE, false),
    )

    fun save(settings: AppSettings) {
        prefs.edit()
            .putString(KEY_SOURCE, settings.source.id)
            .putFloat(KEY_GAIN_DB, settings.gainDb)
            .putBoolean(KEY_MUTED, settings.muted)
            .putBoolean(KEY_MONO, settings.mono)
            .putInt(KEY_LATENCY, settings.latency.id)
            .putBoolean(KEY_AUTO_CONNECT, settings.autoConnect)
            .putBoolean(KEY_AUTO_START, settings.autoStart)
            .putBoolean(KEY_FILE_LOOP, settings.fileLoop)
            .putString(KEY_FILE_URI, settings.selectedFileUri)
            .putString(KEY_FILE_NAME, settings.selectedFileName)
            .putBoolean(KEY_SEEN_GUIDE, settings.hasSeenGuide)
            .apply()
    }

    companion object {
        private const val PREFS_NAME = "move_usb_audio_prefs"
        private const val KEY_SOURCE = "source"
        private const val KEY_GAIN_DB = "gain_db"
        private const val KEY_MUTED = "muted"
        private const val KEY_MONO = "mono"
        private const val KEY_LATENCY = "latency"
        private const val KEY_AUTO_CONNECT = "auto_connect"
        private const val KEY_AUTO_START = "auto_start"
        private const val KEY_FILE_LOOP = "file_loop"
        private const val KEY_FILE_URI = "file_uri"
        private const val KEY_FILE_NAME = "file_name"
        private const val KEY_SEEN_GUIDE = "seen_guide"
    }
}
