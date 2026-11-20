package dev.abletonian.moveusbaudio

import android.Manifest
import android.app.Activity
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.hardware.usb.UsbDevice
import android.hardware.usb.UsbManager
import android.media.projection.MediaProjectionConfig
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.util.Log
import android.view.ViewGroup
import android.widget.Button
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView

class MainActivity : Activity() {
    companion object {
        private const val ACTION_USB_PERMISSION = "dev.abletonian.moveusbaudio.USB_PERMISSION"
        private const val REQUEST_PROJECTION = 1
        private const val REQUEST_PERMISSIONS = 2
    }

    private lateinit var usb: UsbManager
    private lateinit var deviceText: TextView
    private lateinit var infoText: TextView
    private lateinit var statsText: TextView
    private lateinit var messageText: TextView
    private val handler = Handler(Looper.getMainLooper())

    private val usbReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            val device: UsbDevice? = if (Build.VERSION.SDK_INT >= 33) {
                intent.getParcelableExtra(UsbManager.EXTRA_DEVICE, UsbDevice::class.java)
            } else {
                @Suppress("DEPRECATION") intent.getParcelableExtra(UsbManager.EXTRA_DEVICE)
            }
            when (intent.action) {
                ACTION_USB_PERMISSION -> {
                    val granted = intent.getBooleanExtra(UsbManager.EXTRA_PERMISSION_GRANTED, false)
                    Log.i(TAG, "USB permission granted=$granted")
                    if (granted && device != null) openDevice(device) else message("USB permission denied")
                }
                UsbManager.ACTION_USB_DEVICE_DETACHED -> {
                    Log.i(TAG, "USB device detached: ${device?.deviceName}")
                    MoveEngine.close()
                    message("Device detached")
                    refresh()
                }
                UsbManager.ACTION_USB_DEVICE_ATTACHED -> refresh()
            }
        }
    }

    private val poll = object : Runnable {
        override fun run() {
            updateStats()
            handler.postDelayed(this, 250)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        usb = getSystemService(UsbManager::class.java)
        buildUi()
        val filter = IntentFilter().apply {
            addAction(ACTION_USB_PERMISSION)
            addAction(UsbManager.ACTION_USB_DEVICE_DETACHED)
            addAction(UsbManager.ACTION_USB_DEVICE_ATTACHED)
        }
        if (Build.VERSION.SDK_INT >= 33) {
            registerReceiver(usbReceiver, filter, Context.RECEIVER_NOT_EXPORTED)
        } else {
            registerReceiver(usbReceiver, filter)
        }
        refresh()
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        refresh()
    }

    override fun onResume() {
        super.onResume()
        handler.post(poll)
    }

    override fun onPause() {
        handler.removeCallbacks(poll)
        super.onPause()
    }

    override fun onDestroy() {
        unregisterReceiver(usbReceiver)
        super.onDestroy()
    }

    private fun buildUi() {
        val pad = (16 * resources.displayMetrics.density).toInt()
        val col = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, pad, pad, pad)
        }
        fun text(size: Float = 14f) = TextView(this).apply {
            textSize = size
            setTextIsSelectable(true)
            setPadding(0, pad / 2, 0, pad / 2)
        }
        fun button(label: String, onClick: () -> Unit) = Button(this).apply {
            text = label
            setOnClickListener { onClick() }
        }
        deviceText = text(16f)
        infoText = text(12f).apply { typeface = android.graphics.Typeface.MONOSPACE }
        statsText = text(12f).apply { typeface = android.graphics.Typeface.MONOSPACE }
        messageText = text()
        col.addView(deviceText)
        col.addView(button("Connect") { connect() })
        col.addView(infoText)
        col.addView(statsText)
        col.addView(button("Start test tone (440 Hz)") { startTone() })
        col.addView(button("Stop test tone") { stopSource() })
        col.addView(button("Start system audio capture") { startCapture() })
        col.addView(button("Stop system audio capture") { stopSource() })
        col.addView(messageText)
        setContentView(ScrollView(this).apply {
            addView(col, ViewGroup.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT))
        })
    }

    private fun message(text: String) {
        Log.i(TAG, "UI: $text")
        messageText.text = text
    }

    private fun refresh() {
        val device = MoveEngine.findDevice(usb)
        deviceText.text = when {
            MoveEngine.isOpen -> "Connected: ${MoveEngine.deviceName}"
            device != null -> "Found UAC2 device: ${device.productName ?: device.deviceName} (not connected)"
            else -> "No UAC2 playback device found. Plug in Move (standalone mode)."
        }
        infoText.text = if (MoveEngine.isOpen) NativeBridge.nativeInfo() else ""
        if (device != null) Log.i(TAG, "found ${MoveEngine.describe(device)}")
    }

    private fun connect() {
        val device = MoveEngine.findDevice(usb) ?: run {
            message("No UAC2 playback device found")
            refresh()
            return
        }
        if (usb.hasPermission(device)) {
            openDevice(device)
            return
        }
        val intent = Intent(ACTION_USB_PERMISSION).setPackage(packageName)
        val pi = PendingIntent.getBroadcast(this, 0, intent, PendingIntent.FLAG_MUTABLE)
        usb.requestPermission(device, pi)
        message("Asking for USB permission")
    }

    private fun openDevice(device: UsbDevice) {
        val ok = MoveEngine.open(usb, device)
        message(if (ok) "Connected" else "Open failed: ${NativeBridge.nativeLastError()}")
        refresh()
    }

    private fun startTone() {
        if (!MoveEngine.isOpen) return message("Connect first")
        message(if (MoveEngine.startTone()) "Test tone playing" else
            "Start failed: ${NativeBridge.nativeLastError()}")
    }

    private fun stopSource() {
        MoveEngine.stopSource()
        message("Stopped")
    }

    private fun startCapture() {
        if (!MoveEngine.isOpen) return message("Connect first")
        val needed = mutableListOf(Manifest.permission.RECORD_AUDIO)
        if (Build.VERSION.SDK_INT >= 33) needed += Manifest.permission.POST_NOTIFICATIONS
        val missing = needed.filter { checkSelfPermission(it) != PackageManager.PERMISSION_GRANTED }
        if (Manifest.permission.RECORD_AUDIO in missing) {
            requestPermissions(missing.toTypedArray(), REQUEST_PERMISSIONS)
            return
        }
        val mpm = getSystemService(MediaProjectionManager::class.java)
        val intent = if (Build.VERSION.SDK_INT >= 34) {
            // Whole display, so playback from every app is captured.
            mpm.createScreenCaptureIntent(MediaProjectionConfig.createConfigForDefaultDisplay())
        } else {
            mpm.createScreenCaptureIntent()
        }
        @Suppress("DEPRECATION")
        startActivityForResult(intent, REQUEST_PROJECTION)
    }

    override fun onRequestPermissionsResult(code: Int, perms: Array<out String>, results: IntArray) {
        super.onRequestPermissionsResult(code, perms, results)
        if (code != REQUEST_PERMISSIONS) return
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
            startCapture()
        } else {
            message("RECORD_AUDIO is needed for system audio capture")
        }
    }

    @Deprecated("Plain Activity result API")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode != REQUEST_PROJECTION) return
        if (resultCode != RESULT_OK || data == null) return message("Screen capture consent declined")
        val svc = Intent(this, CaptureService::class.java)
            .putExtra(CaptureService.EXTRA_RESULT_CODE, resultCode)
            .putExtra(CaptureService.EXTRA_RESULT_DATA, data)
        startForegroundService(svc)
        message("Capturing system audio. Apps that block capture (for example Spotify) stay silent.")
    }

    private fun updateStats() {
        if (!MoveEngine.isOpen) {
            statsText.text = ""
            return
        }
        val s = NativeBridge.nativeStats()
        val fillPct = if (s[1] > 0) 100.0 * s[0] / s[1] else 0.0
        statsText.text = String.format(
            "Source: %s\nStreaming: %s at %d Hz\nBuffer: %d / %d frames (%.0f%%)\n" +
                "Underruns: %d   Overruns (dropped frames): %d\n" +
                "Packets: %d   Packet errors: %d\nFeedback in use: %s   frames/packet %.3f",
            MoveEngine.source, if (s[8] == 1L) "yes" else "no", s[9], s[0], s[1], fillPct,
            s[2], s[3], s[4], s[5], if (s[6] == 1L) "yes" else "no", s[7] / 1000.0)
    }
}
