package dev.abletonian.moveusbaudio

import android.app.PendingIntent
import android.content.Intent
import android.os.Build
import android.service.quicksettings.Tile
import android.service.quicksettings.TileService

/**
 * Quick Settings tile to start or stop streaming to Move from any app.
 * If streaming is active, tapping stops immediately. If connected with a
 * source that does not need an interactive screen capture consent dialog,
 * tapping starts immediately; otherwise it opens the app.
 */
class MoveTileService : TileService() {

    override fun onStartListening() {
        super.onStartListening()
        MoveEngine.init(this)
        updateTile()
    }

    override fun onClick() {
        super.onClick()
        MoveEngine.init(this)
        val ui = MoveEngine.state.value
        when (ui.connectionState) {
            ConnectionState.STREAMING -> {
                MoveEngine.stopStreaming()
                updateTile()
            }
            ConnectionState.CONNECTED -> {
                val src = ui.settings.source
                val canStartDirectly = src == AudioSource.TEST_TONE ||
                    (src == AudioSource.AUDIO_FILE && !ui.settings.selectedFileUri.isNullOrBlank())
                if (canStartDirectly) {
                    startForegroundService(StreamingService.startIntent(this, src))
                    updateTile()
                } else {
                    launchMainActivity(autoTriggerStart = true)
                }
            }
            else -> launchMainActivity(autoTriggerStart = false)
        }
    }

    private fun launchMainActivity(autoTriggerStart: Boolean) {
        val intent = Intent(this, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP
            if (autoTriggerStart) putExtra(MainActivity.EXTRA_TRIGGER_START, true)
        }
        if (Build.VERSION.SDK_INT >= 34) {
            val pi = PendingIntent.getActivity(
                this,
                10,
                intent,
                PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
            )
            startActivityAndCollapse(pi)
        } else {
            @Suppress("DEPRECATION")
            startActivityAndCollapse(intent)
        }
    }

    private fun updateTile() {
        val tile = qsTile ?: return
        val ui = MoveEngine.state.value
        when (ui.connectionState) {
            ConnectionState.STREAMING -> {
                tile.state = Tile.STATE_ACTIVE
                tile.label = "Move Audio"
                if (Build.VERSION.SDK_INT >= 29) {
                    tile.subtitle = ui.activeSource?.shortLabel ?: "Streaming"
                }
            }
            ConnectionState.CONNECTED -> {
                tile.state = Tile.STATE_INACTIVE
                tile.label = "Move Audio"
                if (Build.VERSION.SDK_INT >= 29) {
                    tile.subtitle = "Ready"
                }
            }
            else -> {
                tile.state = Tile.STATE_UNAVAILABLE
                tile.label = "Move Audio"
                if (Build.VERSION.SDK_INT >= 29) {
                    tile.subtitle = "No device"
                }
            }
        }
        tile.updateTile()
    }
}
