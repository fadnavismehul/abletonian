package dev.abletonian.moveusbaudio

import android.Manifest
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.hardware.usb.UsbDevice
import android.hardware.usb.UsbManager
import android.media.projection.MediaProjectionConfig
import android.media.projection.MediaProjectionManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.OpenableColumns
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.SystemBarStyle
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.core.content.FileProvider
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import dev.abletonian.moveusbaudio.ui.DiagnosticsScreen
import dev.abletonian.moveusbaudio.ui.GuideScreen
import dev.abletonian.moveusbaudio.ui.MainScreen
import dev.abletonian.moveusbaudio.ui.MoveTheme
import kotlinx.coroutines.delay

class MainActivity : ComponentActivity() {
    companion object {
        private const val ACTION_USB_PERMISSION = "dev.abletonian.moveusbaudio.USB_PERMISSION"
        const val EXTRA_TRIGGER_START = "trigger_start"
        // Debug-only intent extras for automated emulator runs and screenshots.
        const val EXTRA_SIMULATOR = "simulator"
        const val EXTRA_SIM_STATE = "sim_state"
        const val EXTRA_SCREEN = "screen"
        const val EXTRA_SOURCE = "source"
        const val EXTRA_GAIN_DB = "gain_db"
    }

    private enum class Screen { MAIN, GUIDE, DIAGNOSTICS }

    private lateinit var usb: UsbManager
    private var pendingSourceAfterPermission: AudioSource? = null
    private val currentScreen = mutableStateOf(Screen.MAIN)
    private val diagLogText = mutableStateOf("")

    private val permissionLauncher = registerForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions()
    ) {
        val pending = pendingSourceAfterPermission ?: return@registerForActivityResult
        pendingSourceAfterPermission = null
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
            launchSelectedSource(pending)
        } else {
            MoveEngine.setStatusMessage("Microphone permission is needed for ${pending.label}.")
        }
    }

    private val projectionLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) { result ->
        val data = result.data
        if (result.resultCode != RESULT_OK || data == null) {
            MoveEngine.setStatusMessage("Screen capture consent was declined.")
            return@registerForActivityResult
        }
        startForegroundService(
            StreamingService.startIntent(
                context = this,
                source = AudioSource.SYSTEM_AUDIO,
                resultCode = result.resultCode,
                resultData = data,
            )
        )
    }

    private val filePickerLauncher = registerForActivityResult(
        ActivityResultContracts.OpenDocument()
    ) { uri: Uri? ->
        if (uri == null) return@registerForActivityResult
        try {
            contentResolver.takePersistableUriPermission(uri, Intent.FLAG_GRANT_READ_URI_PERMISSION)
        } catch (_: SecurityException) {
        }
        val name = queryDisplayName(uri) ?: uri.lastPathSegment ?: "Audio file"
        MoveEngine.updateSettings {
            it.copy(
                source = AudioSource.AUDIO_FILE,
                selectedFileUri = uri.toString(),
                selectedFileName = name,
            )
        }
        AppLog.i("Selected audio file: $name")
    }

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
                    AppLog.i("USB permission granted=$granted for ${device?.deviceName}")
                    if (granted && device != null) {
                        openAndMaybeAutoStart(device)
                    } else {
                        MoveEngine.setStatusMessage("USB permission was denied.")
                    }
                }
                UsbManager.ACTION_USB_DEVICE_DETACHED -> {
                    AppLog.i("USB device detached: ${device?.deviceName}")
                    if (!MoveEngine.state.value.simulatorEnabled) {
                        MoveEngine.closeDevice("Move disconnected.")
                        MoveEngine.refreshUsbState(usb)
                    }
                }
                UsbManager.ACTION_USB_DEVICE_ATTACHED -> {
                    AppLog.i("USB device attached: ${device?.deviceName}")
                    if (!MoveEngine.state.value.simulatorEnabled) {
                        MoveEngine.refreshUsbState(usb)
                        if (MoveEngine.state.value.settings.autoConnect) {
                            connectOrRequestPermission()
                        }
                    }
                }
            }
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge(
            statusBarStyle = SystemBarStyle.dark(android.graphics.Color.TRANSPARENT),
            navigationBarStyle = SystemBarStyle.dark(android.graphics.Color.TRANSPARENT),
        )
        MoveEngine.init(this)
        usb = getSystemService(UsbManager::class.java)

        val filter = IntentFilter().apply {
            addAction(ACTION_USB_PERMISSION)
            addAction(UsbManager.ACTION_USB_DEVICE_DETACHED)
            addAction(UsbManager.ACTION_USB_DEVICE_ATTACHED)
        }
        if (Build.VERSION.SDK_INT >= 33) {
            registerReceiver(usbReceiver, filter, RECEIVER_NOT_EXPORTED)
        } else {
            registerReceiver(usbReceiver, filter)
        }

        if (!MoveEngine.state.value.settings.hasSeenGuide) {
            currentScreen.value = Screen.GUIDE
        }

        handleIntent(intent)

        setContent {
            MoveTheme {
                val uiState by MoveEngine.state.collectAsStateWithLifecycle()
                val screen by remember { currentScreen }
                val logs by remember { diagLogText }

                // Battery-friendly polling: 20 Hz while streaming for fluid meters, 2 Hz when idle.
                LaunchedEffect(uiState.connectionState, uiState.simulatorEnabled) {
                    while (true) {
                        MoveEngine.pollStats()
                        delay(if (uiState.connectionState == ConnectionState.STREAMING) 50L else 500L)
                    }
                }

                when (screen) {
                    Screen.GUIDE -> GuideScreen(
                        onDismiss = {
                            MoveEngine.updateSettings { it.copy(hasSeenGuide = true) }
                            currentScreen.value = Screen.MAIN
                        },
                    )
                    Screen.DIAGNOSTICS -> DiagnosticsScreen(
                        uiState = uiState,
                        logText = logs,
                        onBack = { currentScreen.value = Screen.MAIN },
                        onRefreshLogs = { diagLogText.value = MoveEngine.getDiagnosticReport() },
                        onShareLogFile = { shareDiagnosticLog() },
                        onCopyLogs = { copyDiagnosticLog() },
                        onClearLogs = {
                            MoveEngine.clearDiagnosticLogs()
                            diagLogText.value = MoveEngine.getDiagnosticReport()
                        },
                        onToggleSimulator = { enabled ->
                            MoveEngine.setSimulatorMode(enabled)
                            if (!enabled) MoveEngine.refreshUsbState(usb)
                            diagLogText.value = MoveEngine.getDiagnosticReport()
                        },
                        onSimulateState = { target ->
                            MoveEngine.simulateState(target)
                            diagLogText.value = MoveEngine.getDiagnosticReport()
                        },
                    )
                    Screen.MAIN -> MainScreen(
                        uiState = uiState,
                        onConnectClick = { connectOrRequestPermission() },
                        onStartStopClick = {
                            if (MoveEngine.isStreaming) {
                                MoveEngine.stopStreaming()
                            } else {
                                startSelectedSource()
                            }
                        },
                        onSelectSource = { src ->
                            MoveEngine.updateSettings { it.copy(source = src) }
                        },
                        onPickFileClick = {
                            filePickerLauncher.launch(arrayOf("audio/*"))
                        },
                        onToggleFileLoop = { loop ->
                            MoveEngine.updateSettings { it.copy(fileLoop = loop) }
                        },
                        onGainChange = { db ->
                            MoveEngine.updateSettings { it.copy(gainDb = db, muted = false) }
                        },
                        onGainReset = {
                            MoveEngine.updateSettings { it.copy(gainDb = 0f, muted = false) }
                        },
                        onToggleMute = {
                            MoveEngine.updateSettings { it.copy(muted = !it.muted) }
                        },
                        onToggleMono = { mono ->
                            MoveEngine.updateSettings { it.copy(mono = mono) }
                        },
                        onSelectLatency = { profile ->
                            MoveEngine.updateSettings { it.copy(latency = profile) }
                        },
                        onToggleAutoConnect = { auto ->
                            MoveEngine.updateSettings { it.copy(autoConnect = auto) }
                        },
                        onToggleAutoStart = { auto ->
                            MoveEngine.updateSettings { it.copy(autoStart = auto) }
                        },
                        onClearClip = { MoveEngine.clearClipLatch() },
                        onToggleSimulator = { enabled ->
                            MoveEngine.setSimulatorMode(enabled)
                            if (!enabled) MoveEngine.refreshUsbState(usb)
                        },
                        onOpenGuide = { currentScreen.value = Screen.GUIDE },
                        onOpenDiagnostics = {
                            diagLogText.value = MoveEngine.getDiagnosticReport()
                            currentScreen.value = Screen.DIAGNOSTICS
                        },
                    )
                }
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        handleIntent(intent)
    }

    override fun onDestroy() {
        unregisterReceiver(usbReceiver)
        super.onDestroy()
    }

    private fun handleIntent(intent: Intent?) {
        if (intent == null) {
            MoveEngine.refreshUsbState(usb)
            return
        }

        if (BuildConfig.DEBUG) {
            if (intent.hasExtra(EXTRA_SIMULATOR)) {
                val sim = intent.getBooleanExtra(EXTRA_SIMULATOR, false)
                MoveEngine.setSimulatorMode(sim)
                MoveEngine.updateSettings { it.copy(hasSeenGuide = true) }
            }
            intent.getStringExtra(EXTRA_SOURCE)?.let { srcId ->
                MoveEngine.updateSettings { it.copy(source = AudioSource.fromId(srcId)) }
            }
            if (intent.hasExtra(EXTRA_GAIN_DB)) {
                val db = intent.getFloatExtra(EXTRA_GAIN_DB, 0f)
                MoveEngine.updateSettings { it.copy(gainDb = db, muted = false) }
            }
            when (intent.getStringExtra(EXTRA_SIM_STATE)) {
                "no_device" -> MoveEngine.simulateState(ConnectionState.NO_DEVICE)
                "permission" -> MoveEngine.simulateState(ConnectionState.PERMISSION_NEEDED)
                "connected" -> MoveEngine.simulateState(ConnectionState.CONNECTED)
                "error" -> MoveEngine.simulateState(ConnectionState.ERROR)
                "streaming" -> {
                    MoveEngine.simulateState(ConnectionState.CONNECTED)
                    val src = MoveEngine.state.value.settings.source
                    val streamSrc = if (src == AudioSource.SYSTEM_AUDIO) AudioSource.TEST_TONE else src
                    MoveEngine.updateSettings { it.copy(source = streamSrc) }
                    startForegroundService(StreamingService.startIntent(this, streamSrc))
                }
            }
            when (intent.getStringExtra(EXTRA_SCREEN)) {
                "main" -> {
                    MoveEngine.updateSettings { it.copy(hasSeenGuide = true) }
                    currentScreen.value = Screen.MAIN
                }
                "guide" -> currentScreen.value = Screen.GUIDE
                "diagnostics" -> {
                    MoveEngine.updateSettings { it.copy(hasSeenGuide = true) }
                    diagLogText.value = MoveEngine.getDiagnosticReport()
                    currentScreen.value = Screen.DIAGNOSTICS
                }
            }
        }

        if (!MoveEngine.state.value.simulatorEnabled) {
            MoveEngine.refreshUsbState(usb)
            if (intent.action == UsbManager.ACTION_USB_DEVICE_ATTACHED ||
                MoveEngine.state.value.settings.autoConnect
            ) {
                val device = MoveEngine.findDevice(usb)
                if (device != null && !MoveEngine.isOpen && usb.hasPermission(device)) {
                    openAndMaybeAutoStart(device)
                }
            }
        }

        if (intent.getBooleanExtra(EXTRA_TRIGGER_START, false) && MoveEngine.isOpen && !MoveEngine.isStreaming) {
            startSelectedSource()
        }
    }

    private fun connectOrRequestPermission() {
        if (MoveEngine.state.value.simulatorEnabled) {
            MoveEngine.simulateState(ConnectionState.CONNECTED)
            return
        }
        val device = MoveEngine.findDevice(usb) ?: run {
            MoveEngine.refreshUsbState(usb)
            MoveEngine.setStatusMessage("No UAC2 audio device found. Check that Move is in standalone mode with a data cable.")
            return
        }
        if (usb.hasPermission(device)) {
            openAndMaybeAutoStart(device)
            return
        }
        val permIntent = Intent(ACTION_USB_PERMISSION).setPackage(packageName)
        val pi = PendingIntent.getBroadcast(this, 0, permIntent, PendingIntent.FLAG_MUTABLE)
        usb.requestPermission(device, pi)
        MoveEngine.setStatusMessage("Waiting for USB permission...")
    }

    private fun openAndMaybeAutoStart(device: UsbDevice) {
        val ok = MoveEngine.openUsb(usb, device)
        if (!ok) return
        val settings = MoveEngine.state.value.settings
        if (settings.autoStart && !MoveEngine.isStreaming) {
            when (settings.source) {
                AudioSource.TEST_TONE -> launchSelectedSource(AudioSource.TEST_TONE)
                AudioSource.AUDIO_FILE -> if (!settings.selectedFileUri.isNullOrBlank()) {
                    launchSelectedSource(AudioSource.AUDIO_FILE)
                }
                AudioSource.MICROPHONE -> if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
                    launchSelectedSource(AudioSource.MICROPHONE)
                }
                AudioSource.SYSTEM_AUDIO -> {
                    // System audio requires a fresh MediaProjection consent dialog per Android policy.
                }
            }
        }
    }

    private fun startSelectedSource() {
        val source = MoveEngine.state.value.settings.source
        if (!MoveEngine.isOpen) {
            MoveEngine.setStatusMessage("Connect a USB audio device first.")
            return
        }
        if (source == AudioSource.AUDIO_FILE && MoveEngine.state.value.settings.selectedFileUri.isNullOrBlank()) {
            filePickerLauncher.launch(arrayOf("audio/*"))
            return
        }
        val needed = mutableListOf<String>()
        if (source == AudioSource.SYSTEM_AUDIO || source == AudioSource.MICROPHONE) {
            needed += Manifest.permission.RECORD_AUDIO
        }
        if (Build.VERSION.SDK_INT >= 33) {
            needed += Manifest.permission.POST_NOTIFICATIONS
        }
        val missing = needed.filter { checkSelfPermission(it) != PackageManager.PERMISSION_GRANTED }
        if (Manifest.permission.RECORD_AUDIO in missing) {
            pendingSourceAfterPermission = source
            permissionLauncher.launch(missing.toTypedArray())
            return
        }
        if (missing.isNotEmpty()) {
            permissionLauncher.launch(missing.toTypedArray())
        }
        launchSelectedSource(source)
    }

    private fun launchSelectedSource(source: AudioSource) {
        when (source) {
            AudioSource.SYSTEM_AUDIO -> {
                val mpm = getSystemService(MediaProjectionManager::class.java)
                val captureIntent = if (Build.VERSION.SDK_INT >= 34) {
                    mpm.createScreenCaptureIntent(MediaProjectionConfig.createConfigForDefaultDisplay())
                } else {
                    mpm.createScreenCaptureIntent()
                }
                projectionLauncher.launch(captureIntent)
            }
            AudioSource.MICROPHONE, AudioSource.AUDIO_FILE, AudioSource.TEST_TONE -> {
                startForegroundService(
                    StreamingService.startIntent(
                        context = this,
                        source = source,
                        fileUri = MoveEngine.state.value.settings.selectedFileUri,
                    )
                )
            }
        }
    }

    private fun shareDiagnosticLog() {
        val report = MoveEngine.getDiagnosticReport()
        diagLogText.value = report
        try {
            val file = AppLog.writeShareableLogFile(this, report)
            val uri = FileProvider.getUriForFile(this, "$packageName.fileprovider", file)
            val send = Intent(Intent.ACTION_SEND).apply {
                type = "text/plain"
                putExtra(Intent.EXTRA_SUBJECT, "Move USB Audio diagnostic log")
                putExtra(Intent.EXTRA_STREAM, uri)
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            }
            startActivity(Intent.createChooser(send, "Share diagnostic log"))
        } catch (e: Exception) {
            AppLog.e("Could not share log file", e)
            Toast.makeText(this, "Could not share log: ${e.message}", Toast.LENGTH_SHORT).show()
        }
    }

    private fun copyDiagnosticLog() {
        val report = MoveEngine.getDiagnosticReport()
        diagLogText.value = report
        val cm = getSystemService(ClipboardManager::class.java)
        cm.setPrimaryClip(ClipData.newPlainText("Move USB Audio Log", report))
        Toast.makeText(this, "Diagnostic log copied", Toast.LENGTH_SHORT).show()
    }

    private fun queryDisplayName(uri: Uri): String? {
        return try {
            contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
                if (c.moveToFirst()) c.getString(0) else null
            }
        } catch (_: Exception) {
            null
        }
    }
}
