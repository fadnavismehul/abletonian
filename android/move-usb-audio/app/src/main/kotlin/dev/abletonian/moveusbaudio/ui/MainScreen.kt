package dev.abletonian.moveusbaudio.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.rounded.HelpOutline
import androidx.compose.material.icons.automirrored.rounded.VolumeOff
import androidx.compose.material.icons.automirrored.rounded.VolumeUp
import androidx.compose.material.icons.rounded.AudioFile
import androidx.compose.material.icons.rounded.ExpandLess
import androidx.compose.material.icons.rounded.ExpandMore
import androidx.compose.material.icons.rounded.GraphicEq
import androidx.compose.material.icons.rounded.Mic
import androidx.compose.material.icons.rounded.MusicNote
import androidx.compose.material.icons.rounded.PlayArrow
import androidx.compose.material.icons.rounded.Stop
import androidx.compose.material.icons.rounded.Terminal
import androidx.compose.material.icons.rounded.Usb
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Slider
import androidx.compose.material3.SliderDefaults
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import dev.abletonian.moveusbaudio.AudioMath
import dev.abletonian.moveusbaudio.AudioSource
import dev.abletonian.moveusbaudio.BuildConfig
import dev.abletonian.moveusbaudio.ConnectionState
import dev.abletonian.moveusbaudio.LatencyProfile
import dev.abletonian.moveusbaudio.UiState

@Composable
fun MainScreen(
    uiState: UiState,
    onConnectClick: () -> Unit,
    onStartStopClick: () -> Unit,
    onSelectSource: (AudioSource) -> Unit,
    onPickFileClick: () -> Unit,
    onToggleFileLoop: (Boolean) -> Unit,
    onGainChange: (Float) -> Unit,
    onGainReset: () -> Unit,
    onToggleMute: () -> Unit,
    onToggleMono: (Boolean) -> Unit,
    onSelectLatency: (LatencyProfile) -> Unit,
    onToggleAutoConnect: (Boolean) -> Unit,
    onToggleAutoStart: (Boolean) -> Unit,
    onClearClip: () -> Unit,
    onToggleSimulator: (Boolean) -> Unit,
    onOpenGuide: () -> Unit,
    onOpenDiagnostics: () -> Unit,
) {
    val scrollState = rememberScrollState()
    var showAutomation by remember { mutableStateOf(false) }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(MoveColors.Background)
            .statusBarsPadding(),
    ) {
        // Top bar
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 14.dp, vertical = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Box(
                    modifier = Modifier
                        .size(10.dp)
                        .clip(CircleShape)
                        .background(statusDotColor(uiState.connectionState)),
                )
                Spacer(Modifier.width(10.dp))
                Text(
                    text = "Move USB Audio",
                    color = MoveColors.TextPrimary,
                    fontSize = 19.sp,
                    fontWeight = FontWeight.SemiBold,
                )
            }
            Row(verticalAlignment = Alignment.CenterVertically) {
                IconButton(
                    onClick = onOpenGuide,
                    modifier = Modifier.testTag("btn_guide"),
                ) {
                    Icon(
                        imageVector = Icons.AutoMirrored.Rounded.HelpOutline,
                        contentDescription = "Setup guide",
                        tint = MoveColors.TextSecondary,
                    )
                }
                IconButton(
                    onClick = onOpenDiagnostics,
                    modifier = Modifier.testTag("btn_diagnostics"),
                ) {
                    Icon(
                        imageVector = Icons.Rounded.Terminal,
                        contentDescription = "Diagnostics and logs",
                        tint = MoveColors.TextSecondary,
                    )
                }
            }
        }

        // Main scrollable content
        Column(
            modifier = Modifier
                .weight(1f)
                .verticalScroll(scrollState)
                .padding(horizontal = 14.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            ConnectionCard(
                uiState = uiState,
                onConnectClick = onConnectClick,
                onToggleSimulator = onToggleSimulator,
            )

            StereoLevelMeterCard(
                meterLeft = uiState.meterLeft,
                meterRight = uiState.meterRight,
                peakHoldLeft = uiState.peakHoldLeft,
                peakHoldRight = uiState.peakHoldRight,
                clipLatched = uiState.clipLatched,
                isStreaming = uiState.connectionState == ConnectionState.STREAMING,
                isMono = uiState.settings.mono,
                onClearClip = onClearClip,
            )

            SourcePickerCard(
                selectedSource = uiState.settings.source,
                isStreaming = uiState.connectionState == ConnectionState.STREAMING,
                selectedFileName = uiState.settings.selectedFileName,
                fileLoop = uiState.settings.fileLoop,
                onSelectSource = onSelectSource,
                onPickFileClick = onPickFileClick,
                onToggleFileLoop = onToggleFileLoop,
            )

            InputControlsCard(
                uiState = uiState,
                showAutomation = showAutomation,
                onToggleShowAutomation = { showAutomation = !showAutomation },
                onGainChange = onGainChange,
                onGainReset = onGainReset,
                onToggleMute = onToggleMute,
                onToggleMono = onToggleMono,
                onSelectLatency = onSelectLatency,
                onToggleAutoConnect = onToggleAutoConnect,
                onToggleAutoStart = onToggleAutoStart,
            )

            HealthStripCard(uiState = uiState)

            Spacer(Modifier.height(8.dp))
        }

        // Pinned one-handed thumb-zone primary action bar
        BottomPrimaryControlBar(
            uiState = uiState,
            onConnectClick = onConnectClick,
            onStartStopClick = onStartStopClick,
        )
    }
}

@Composable
private fun ConnectionCard(
    uiState: UiState,
    onConnectClick: () -> Unit,
    onToggleSimulator: (Boolean) -> Unit,
) {
    val badgeColor = statusDotColor(uiState.connectionState)
    val badgeText = when (uiState.connectionState) {
        ConnectionState.NO_DEVICE -> "NO DEVICE"
        ConnectionState.PERMISSION_NEEDED -> "PERMISSION NEEDED"
        ConnectionState.CONNECTED -> "CONNECTED"
        ConnectionState.STREAMING -> "STREAMING"
        ConnectionState.ERROR -> "ERROR"
    }

    val titleText = when {
        uiState.deviceInfo != null -> uiState.deviceInfo.name
        uiState.pendingDeviceName != null -> uiState.pendingDeviceName
        else -> "No USB audio device"
    }

    Column(
        modifier = Modifier
            .fillMaxWidth()
            .testTag("connection_card")
            .clip(RoundedCornerShape(14.dp))
            .background(MoveColors.Surface)
            .border(
                1.dp,
                if (uiState.connectionState == ConnectionState.STREAMING) {
                    MoveColors.AccentOrange.copy(alpha = 0.6f)
                } else {
                    MoveColors.Border
                },
                RoundedCornerShape(14.dp),
            )
            .padding(horizontal = 12.dp, vertical = 10.dp),
        verticalArrangement = Arrangement.spacedBy(7.dp),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Box(
                    modifier = Modifier
                        .testTag("status_badge")
                        .clip(RoundedCornerShape(999.dp))
                        .background(badgeColor.copy(alpha = 0.16f))
                        .border(1.dp, badgeColor.copy(alpha = 0.5f), RoundedCornerShape(999.dp))
                        .padding(horizontal = 10.dp, vertical = 3.dp),
                ) {
                    Text(
                        text = badgeText,
                        color = badgeColor,
                        fontSize = 11.sp,
                        fontFamily = FontFamily.Monospace,
                        fontWeight = FontWeight.Bold,
                    )
                }
                if (uiState.simulatorEnabled) {
                    Box(
                        modifier = Modifier
                            .clip(RoundedCornerShape(999.dp))
                            .background(MoveColors.Blue.copy(alpha = 0.15f))
                            .padding(horizontal = 8.dp, vertical = 3.dp),
                    ) {
                        Text(
                            text = "SIMULATED",
                            color = MoveColors.Blue,
                            fontSize = 10.sp,
                            fontFamily = FontFamily.Monospace,
                            fontWeight = FontWeight.Bold,
                        )
                    }
                }
            }
            if (BuildConfig.DEBUG && uiState.connectionState == ConnectionState.NO_DEVICE) {
                Text(
                    text = "Try simulator",
                    color = MoveColors.Blue,
                    fontSize = 12.sp,
                    fontWeight = FontWeight.Medium,
                    modifier = Modifier
                        .testTag("btn_try_simulator")
                        .clip(RoundedCornerShape(8.dp))
                        .clickable { onToggleSimulator(true) }
                        .padding(horizontal = 6.dp, vertical = 2.dp),
                )
            }
        }

        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Column(modifier = Modifier.weight(1f)) {
                Text(
                    text = titleText,
                    color = MoveColors.TextPrimary,
                    fontSize = 17.sp,
                    fontWeight = FontWeight.SemiBold,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Spacer(Modifier.height(2.dp))
                Text(
                    text = uiState.errorMessage ?: uiState.statusMessage,
                    color = if (uiState.connectionState == ConnectionState.ERROR) {
                        MoveColors.Red
                    } else {
                        MoveColors.TextSecondary
                    },
                    fontSize = 12.sp,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            if (uiState.connectionState == ConnectionState.PERMISSION_NEEDED ||
                uiState.connectionState == ConnectionState.ERROR
            ) {
                Spacer(Modifier.width(10.dp))
                OutlinedButton(
                    onClick = onConnectClick,
                    contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp),
                    shape = RoundedCornerShape(10.dp),
                ) {
                    Text(
                        text = if (uiState.connectionState == ConnectionState.ERROR) "Retry" else "Connect",
                        fontSize = 12.sp,
                    )
                }
            }
        }

        uiState.deviceInfo?.let { dev ->
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                SpecChip(text = dev.formatSummary, modifier = Modifier.weight(1.2f))
                SpecChip(text = AudioMath.formatSampleRate(dev.sampleRateHz), modifier = Modifier.weight(0.75f))
                SpecChip(
                    text = if (dev.highSpeed) "USB High" else "USB Full",
                    accent = !dev.highSpeed,
                    modifier = Modifier.weight(0.85f),
                )
            }
        }
    }
}

@Composable
private fun SpecChip(
    text: String,
    accent: Boolean = false,
    modifier: Modifier = Modifier,
) {
    Box(
        modifier = modifier
            .clip(RoundedCornerShape(8.dp))
            .background(MoveColors.SurfaceElevated)
            .padding(horizontal = 8.dp, vertical = 6.dp),
        contentAlignment = Alignment.Center,
    ) {
        Text(
            text = text,
            color = if (accent) MoveColors.Amber else MoveColors.TextPrimary,
            fontSize = 11.sp,
            fontFamily = FontFamily.Monospace,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

@Composable
private fun SourcePickerCard(
    selectedSource: AudioSource,
    isStreaming: Boolean,
    selectedFileName: String?,
    fileLoop: Boolean,
    onSelectSource: (AudioSource) -> Unit,
    onPickFileClick: () -> Unit,
    onToggleFileLoop: (Boolean) -> Unit,
) {
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(14.dp))
            .background(MoveColors.Surface)
            .border(1.dp, MoveColors.Border, RoundedCornerShape(14.dp))
            .padding(horizontal = 12.dp, vertical = 10.dp),
        verticalArrangement = Arrangement.spacedBy(7.dp),
    ) {
        Text(
            text = "AUDIO SOURCE",
            color = MoveColors.TextSecondary,
            fontSize = 11.sp,
            fontWeight = FontWeight.SemiBold,
            letterSpacing = 0.8.sp,
        )

        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            SourceTile(
                source = AudioSource.SYSTEM_AUDIO,
                icon = Icons.Rounded.MusicNote,
                selected = selectedSource == AudioSource.SYSTEM_AUDIO,
                enabled = !isStreaming,
                onClick = { onSelectSource(AudioSource.SYSTEM_AUDIO) },
                modifier = Modifier.weight(1f),
            )
            SourceTile(
                source = AudioSource.MICROPHONE,
                icon = Icons.Rounded.Mic,
                selected = selectedSource == AudioSource.MICROPHONE,
                enabled = !isStreaming,
                onClick = { onSelectSource(AudioSource.MICROPHONE) },
                modifier = Modifier.weight(1f),
            )
        }
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            SourceTile(
                source = AudioSource.AUDIO_FILE,
                icon = Icons.Rounded.AudioFile,
                selected = selectedSource == AudioSource.AUDIO_FILE,
                enabled = !isStreaming,
                onClick = { onSelectSource(AudioSource.AUDIO_FILE) },
                modifier = Modifier.weight(1f),
            )
            SourceTile(
                source = AudioSource.TEST_TONE,
                icon = Icons.Rounded.GraphicEq,
                selected = selectedSource == AudioSource.TEST_TONE,
                enabled = !isStreaming,
                onClick = { onSelectSource(AudioSource.TEST_TONE) },
                modifier = Modifier.weight(1f),
            )
        }

        when (selectedSource) {
            AudioSource.SYSTEM_AUDIO -> Text(
                text = "Captures audio playing in other apps. Apps that opt out (such as Spotify) stay silent.",
                color = MoveColors.TextSecondary,
                fontSize = 12.sp,
            )
            AudioSource.MICROPHONE -> Text(
                text = "Sends live phone microphone input directly to Move for sampling.",
                color = MoveColors.TextSecondary,
                fontSize = 12.sp,
            )
            AudioSource.TEST_TONE -> Text(
                text = "Generates a clean 440 Hz sine wave to verify the USB audio link.",
                color = MoveColors.TextSecondary,
                fontSize = 12.sp,
            )
            AudioSource.AUDIO_FILE -> {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(RoundedCornerShape(10.dp))
                        .background(MoveColors.SurfaceElevated)
                        .padding(horizontal = 10.dp, vertical = 8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                ) {
                    Column(modifier = Modifier.weight(1f)) {
                        Text(
                            text = selectedFileName ?: "No audio file chosen",
                            color = if (selectedFileName != null) MoveColors.TextPrimary else MoveColors.TextMuted,
                            fontSize = 13.sp,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Text(
                                text = "Loop",
                                color = MoveColors.TextSecondary,
                                fontSize = 11.sp,
                            )
                            Spacer(Modifier.width(6.dp))
                            Switch(
                                checked = fileLoop,
                                onCheckedChange = onToggleFileLoop,
                                colors = SwitchDefaults.colors(
                                    checkedThumbColor = MoveColors.Background,
                                    checkedTrackColor = MoveColors.AccentOrange,
                                ),
                            )
                        }
                    }
                    Spacer(Modifier.width(8.dp))
                    OutlinedButton(
                        onClick = onPickFileClick,
                        enabled = !isStreaming,
                        shape = RoundedCornerShape(10.dp),
                        contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp),
                    ) {
                        Text(if (selectedFileName == null) "Pick file" else "Change", fontSize = 12.sp)
                    }
                }
            }
        }
    }
}

@Composable
private fun SourceTile(
    source: AudioSource,
    icon: ImageVector,
    selected: Boolean,
    enabled: Boolean,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val bg = when {
        selected -> MoveColors.AccentOrange.copy(alpha = 0.16f)
        else -> MoveColors.SurfaceElevated
    }
    val borderColor = when {
        selected -> MoveColors.AccentOrange
        else -> MoveColors.Border
    }
    Row(
        modifier = modifier
            .testTag("source_${source.id}")
            .height(42.dp)
            .clip(RoundedCornerShape(10.dp))
            .background(bg)
            .border(1.dp, borderColor, RoundedCornerShape(10.dp))
            .clickable(enabled = enabled, onClick = onClick)
            .padding(horizontal = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Icon(
            imageVector = icon,
            contentDescription = null,
            tint = if (selected) MoveColors.AccentOrange else MoveColors.TextSecondary,
            modifier = Modifier.size(18.dp),
        )
        Text(
            text = source.label,
            color = if (selected) MoveColors.TextPrimary else MoveColors.TextSecondary,
            fontSize = 13.sp,
            fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Medium,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

@Composable
private fun InputControlsCard(
    uiState: UiState,
    showAutomation: Boolean,
    onToggleShowAutomation: () -> Unit,
    onGainChange: (Float) -> Unit,
    onGainReset: () -> Unit,
    onToggleMute: () -> Unit,
    onToggleMono: (Boolean) -> Unit,
    onSelectLatency: (LatencyProfile) -> Unit,
    onToggleAutoConnect: (Boolean) -> Unit,
    onToggleAutoStart: (Boolean) -> Unit,
) {
    val settings = uiState.settings
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(14.dp))
            .background(MoveColors.Surface)
            .border(1.dp, MoveColors.Border, RoundedCornerShape(14.dp))
            .padding(horizontal = 12.dp, vertical = 10.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        // Gain header
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Text(
                text = "INPUT GAIN",
                color = MoveColors.TextSecondary,
                fontSize = 11.sp,
                fontWeight = FontWeight.SemiBold,
                letterSpacing = 0.8.sp,
            )
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Box(
                    modifier = Modifier
                        .testTag("gain_value")
                        .clip(RoundedCornerShape(8.dp))
                        .background(MoveColors.SurfaceElevated)
                        .clickable(onClick = onGainReset)
                        .padding(horizontal = 8.dp, vertical = 3.dp),
                ) {
                    Text(
                        text = AudioMath.formatGainDb(settings.gainDb, settings.muted),
                        color = if (settings.muted) MoveColors.Red else MoveColors.TextPrimary,
                        fontSize = 12.sp,
                        fontFamily = FontFamily.Monospace,
                        fontWeight = FontWeight.SemiBold,
                    )
                }
                Box(
                    modifier = Modifier
                        .testTag("btn_mute")
                        .clip(RoundedCornerShape(8.dp))
                        .background(if (settings.muted) MoveColors.Red.copy(alpha = 0.2f) else MoveColors.SurfaceElevated)
                        .border(
                            1.dp,
                            if (settings.muted) MoveColors.Red else MoveColors.Border,
                            RoundedCornerShape(8.dp),
                        )
                        .clickable(onClick = onToggleMute)
                        .padding(6.dp),
                ) {
                    Icon(
                        imageVector = if (settings.muted) {
                            Icons.AutoMirrored.Rounded.VolumeOff
                        } else {
                            Icons.AutoMirrored.Rounded.VolumeUp
                        },
                        contentDescription = if (settings.muted) "Unmute" else "Mute",
                        tint = if (settings.muted) MoveColors.Red else MoveColors.TextSecondary,
                        modifier = Modifier.size(16.dp),
                    )
                }
            }
        }

        Slider(
            value = settings.gainDb,
            onValueChange = onGainChange,
            valueRange = AudioMath.MIN_GAIN_DB..AudioMath.MAX_GAIN_DB,
            colors = SliderDefaults.colors(
                thumbColor = MoveColors.AccentOrange,
                activeTrackColor = MoveColors.AccentOrange,
                inactiveTrackColor = MoveColors.SurfaceElevated,
            ),
            modifier = Modifier
                .fillMaxWidth()
                .height(34.dp)
                .testTag("gain_slider"),
        )

        // Stereo/Mono and Latency selectors
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Column(modifier = Modifier.weight(0.95f), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Text(
                    text = "CHANNELS",
                    color = MoveColors.TextSecondary,
                    fontSize = 10.sp,
                    fontWeight = FontWeight.SemiBold,
                    letterSpacing = 0.7.sp,
                )
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(RoundedCornerShape(10.dp))
                        .background(MoveColors.SurfaceElevated)
                        .padding(3.dp),
                ) {
                    SegmentedItem(
                        label = "Stereo",
                        selected = !settings.mono,
                        onClick = { onToggleMono(false) },
                        modifier = Modifier
                            .weight(1f)
                            .testTag("btn_stereo"),
                    )
                    SegmentedItem(
                        label = "Mono",
                        selected = settings.mono,
                        onClick = { onToggleMono(true) },
                        modifier = Modifier
                            .weight(1f)
                            .testTag("btn_mono"),
                    )
                }
            }

            Column(modifier = Modifier.weight(1.3f), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Text(
                    text = "LATENCY",
                    color = MoveColors.TextSecondary,
                    fontSize = 10.sp,
                    fontWeight = FontWeight.SemiBold,
                    letterSpacing = 0.7.sp,
                )
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(RoundedCornerShape(10.dp))
                        .background(MoveColors.SurfaceElevated)
                        .padding(3.dp),
                ) {
                    LatencyProfile.entries.forEach { profile ->
                        SegmentedItem(
                            label = profile.label,
                            selected = settings.latency == profile,
                            enabled = uiState.connectionState != ConnectionState.STREAMING,
                            onClick = { onSelectLatency(profile) },
                            modifier = Modifier
                                .weight(1f)
                                .testTag("latency_${profile.label.lowercase()}"),
                        )
                    }
                }
            }
        }

        // Collapsible plug-in automation settings
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .clip(RoundedCornerShape(8.dp))
                .clickable(onClick = onToggleShowAutomation)
                .padding(vertical = 2.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Text(
                text = "Plug-in behavior · ${settings.latency.summary}",
                color = MoveColors.TextSecondary,
                fontSize = 12.sp,
            )
            Icon(
                imageVector = if (showAutomation) Icons.Rounded.ExpandLess else Icons.Rounded.ExpandMore,
                contentDescription = null,
                tint = MoveColors.TextSecondary,
                modifier = Modifier.size(18.dp),
            )
        }

        if (showAutomation) {
            Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                SettingSwitchRow(
                    title = "Auto-connect on USB attach",
                    subtitle = "Open the device automatically when Move is plugged in.",
                    checked = settings.autoConnect,
                    onCheckedChange = onToggleAutoConnect,
                )
                SettingSwitchRow(
                    title = "Auto-start non-capture sources",
                    subtitle = "Start Microphone, Audio File, or Test Tone right after connecting.",
                    checked = settings.autoStart,
                    onCheckedChange = onToggleAutoStart,
                )
            }
        }
    }
}

@Composable
private fun SegmentedItem(
    label: String,
    selected: Boolean,
    enabled: Boolean = true,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
) {
    Box(
        modifier = modifier
            .clip(RoundedCornerShape(8.dp))
            .background(if (selected) MoveColors.AccentOrange else Color.Transparent)
            .clickable(enabled = enabled, onClick = onClick)
            .padding(vertical = 7.dp),
        contentAlignment = Alignment.Center,
    ) {
        Text(
            text = label,
            color = when {
                selected -> Color(0xFF140D07)
                enabled -> MoveColors.TextSecondary
                else -> MoveColors.TextMuted
            },
            fontSize = 12.sp,
            fontWeight = if (selected) FontWeight.Bold else FontWeight.Medium,
            maxLines = 1,
        )
    }
}

@Composable
private fun SettingSwitchRow(
    title: String,
    subtitle: String,
    checked: Boolean,
    onCheckedChange: (Boolean) -> Unit,
) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(10.dp))
            .background(MoveColors.SurfaceElevated)
            .padding(horizontal = 12.dp, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.SpaceBetween,
    ) {
        Column(modifier = Modifier.weight(1f)) {
            Text(text = title, color = MoveColors.TextPrimary, fontSize = 13.sp, fontWeight = FontWeight.Medium)
            Text(text = subtitle, color = MoveColors.TextSecondary, fontSize = 11.sp)
        }
        Spacer(Modifier.width(10.dp))
        Switch(
            checked = checked,
            onCheckedChange = onCheckedChange,
            colors = SwitchDefaults.colors(
                checkedThumbColor = MoveColors.Background,
                checkedTrackColor = MoveColors.AccentOrange,
            ),
        )
    }
}

@Composable
private fun HealthStripCard(uiState: UiState) {
    val st = uiState.stats
    val bufferText = if (st.sampleRate > 0) {
        String.format("%.0f ms", st.bufferMs)
    } else {
        "0 ms"
    }
    val fbText = when {
        st.feedbackActive -> String.format("%.3f f/p", st.framesPerPacket)
        st.streaming -> "Nominal"
        else -> "Idle"
    }
    val driftText = when {
        !st.streaming -> "0 ppm"
        st.driftPpm > 0 -> "+${st.driftPpm} ppm"
        else -> "${st.driftPpm} ppm"
    }

    Column(
        modifier = Modifier
            .fillMaxWidth()
            .testTag("health_card")
            .clip(RoundedCornerShape(14.dp))
            .background(MoveColors.Surface)
            .border(1.dp, MoveColors.Border, RoundedCornerShape(14.dp))
            .padding(horizontal = 12.dp, vertical = 10.dp),
        verticalArrangement = Arrangement.spacedBy(7.dp),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                text = "STREAM HEALTH",
                color = MoveColors.TextSecondary,
                fontSize = 11.sp,
                fontWeight = FontWeight.SemiBold,
                letterSpacing = 0.8.sp,
            )
            Text(
                text = "${st.packetsSent} pkts · ${st.overruns} dropped",
                color = MoveColors.TextMuted,
                fontSize = 11.sp,
                fontFamily = FontFamily.Monospace,
            )
        }

        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            HealthMetricCell(
                label = "BUFFER",
                value = bufferText,
                valueColor = MoveColors.TextPrimary,
                modifier = Modifier.weight(1f),
            )
            HealthMetricCell(
                label = "UNDERRUNS",
                value = st.underruns.toString(),
                valueColor = if (st.underruns > 0) MoveColors.Amber else MoveColors.Emerald,
                modifier = Modifier.weight(1f),
            )
            HealthMetricCell(
                label = "FEEDBACK",
                value = fbText,
                valueColor = if (st.feedbackActive) MoveColors.Emerald else MoveColors.TextPrimary,
                modifier = Modifier.weight(1.1f),
            )
            HealthMetricCell(
                label = "DRIFT",
                value = driftText,
                valueColor = MoveColors.TextPrimary,
                modifier = Modifier.weight(0.95f),
            )
        }

        LinearProgressIndicator(
            progress = { st.fillRatio },
            color = when {
                st.fillRatio > 0.9f -> MoveColors.Amber
                st.fillRatio < 0.05f && st.streaming -> MoveColors.Red
                else -> MoveColors.Emerald
            },
            trackColor = MoveColors.SurfaceElevated,
            modifier = Modifier
                .fillMaxWidth()
                .height(5.dp)
                .clip(RoundedCornerShape(999.dp)),
        )
    }
}

@Composable
private fun HealthMetricCell(
    label: String,
    value: String,
    valueColor: Color,
    modifier: Modifier = Modifier,
) {
    Column(
        modifier = modifier
            .clip(RoundedCornerShape(10.dp))
            .background(MoveColors.SurfaceElevated)
            .padding(horizontal = 8.dp, vertical = 8.dp),
        verticalArrangement = Arrangement.spacedBy(2.dp),
    ) {
        Text(
            text = label,
            color = MoveColors.TextMuted,
            fontSize = 9.sp,
            fontWeight = FontWeight.SemiBold,
            letterSpacing = 0.5.sp,
        )
        Text(
            text = value,
            color = valueColor,
            fontSize = 12.sp,
            fontFamily = FontFamily.Monospace,
            fontWeight = FontWeight.SemiBold,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

@Composable
private fun BottomPrimaryControlBar(
    uiState: UiState,
    onConnectClick: () -> Unit,
    onStartStopClick: () -> Unit,
) {
    val isStreaming = uiState.connectionState == ConnectionState.STREAMING
    val isConnected = uiState.connectionState == ConnectionState.CONNECTED || isStreaming

    val buttonText = when {
        isStreaming -> "Stop Streaming"
        isConnected -> "Start ${uiState.settings.source.label}"
        uiState.connectionState == ConnectionState.PERMISSION_NEEDED -> "Connect USB Audio Device"
        else -> "Scan for USB Audio Device"
    }
    val containerColor = when {
        isStreaming -> MoveColors.Red
        isConnected -> MoveColors.AccentOrange
        else -> MoveColors.SurfaceElevated
    }
    val contentColor = when {
        isStreaming -> Color.White
        isConnected -> Color(0xFF140D07)
        else -> MoveColors.TextPrimary
    }
    val icon = when {
        isStreaming -> Icons.Rounded.Stop
        isConnected -> Icons.Rounded.PlayArrow
        else -> Icons.Rounded.Usb
    }

    Box(
        modifier = Modifier
            .fillMaxWidth()
            .background(MoveColors.Background)
            .border(1.dp, MoveColors.Border)
            .navigationBarsPadding()
            .padding(horizontal = 14.dp, vertical = 10.dp),
    ) {
        Button(
            onClick = if (isConnected) onStartStopClick else onConnectClick,
            colors = ButtonDefaults.buttonColors(
                containerColor = containerColor,
                contentColor = contentColor,
            ),
            shape = RoundedCornerShape(14.dp),
            modifier = Modifier
                .fillMaxWidth()
                .height(56.dp)
                .testTag("btn_primary_action"),
        ) {
            Icon(imageVector = icon, contentDescription = null, modifier = Modifier.size(24.dp))
            Spacer(Modifier.width(10.dp))
            Text(
                text = buttonText,
                fontSize = 16.sp,
                fontWeight = FontWeight.Bold,
            )
        }
    }
}

private fun statusDotColor(state: ConnectionState): Color = when (state) {
    ConnectionState.NO_DEVICE -> MoveColors.TextMuted
    ConnectionState.PERMISSION_NEEDED -> MoveColors.Amber
    ConnectionState.CONNECTED -> MoveColors.Emerald
    ConnectionState.STREAMING -> MoveColors.AccentOrange
    ConnectionState.ERROR -> MoveColors.Red
}
