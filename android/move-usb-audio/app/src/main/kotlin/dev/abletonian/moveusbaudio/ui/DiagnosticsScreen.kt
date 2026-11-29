package dev.abletonian.moveusbaudio.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.horizontalScroll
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
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.rounded.ArrowBack
import androidx.compose.material.icons.rounded.ContentCopy
import androidx.compose.material.icons.rounded.DeleteOutline
import androidx.compose.material.icons.rounded.Refresh
import androidx.compose.material.icons.rounded.Share
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import dev.abletonian.moveusbaudio.BuildConfig
import dev.abletonian.moveusbaudio.ConnectionState
import dev.abletonian.moveusbaudio.UiState

@Composable
fun DiagnosticsScreen(
    uiState: UiState,
    logText: String,
    onBack: () -> Unit,
    onRefreshLogs: () -> Unit,
    onShareLogFile: () -> Unit,
    onCopyLogs: () -> Unit,
    onClearLogs: () -> Unit,
    onToggleSimulator: (Boolean) -> Unit,
    onSimulateState: (ConnectionState) -> Unit,
) {
    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(MoveColors.Background)
            .statusBarsPadding(),
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 8.dp, vertical = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                IconButton(onClick = onBack, modifier = Modifier.testTag("btn_diag_back")) {
                    Icon(
                        imageVector = Icons.AutoMirrored.Rounded.ArrowBack,
                        contentDescription = "Back",
                        tint = MoveColors.TextPrimary,
                    )
                }
                Text(
                    text = "Diagnostics & Logs",
                    color = MoveColors.TextPrimary,
                    fontSize = 18.sp,
                    fontWeight = FontWeight.SemiBold,
                )
            }
            Row {
                IconButton(onClick = onRefreshLogs) {
                    Icon(
                        imageVector = Icons.Rounded.Refresh,
                        contentDescription = "Refresh logs",
                        tint = MoveColors.TextSecondary,
                    )
                }
                IconButton(onClick = onCopyLogs) {
                    Icon(
                        imageVector = Icons.Rounded.ContentCopy,
                        contentDescription = "Copy logs",
                        tint = MoveColors.TextSecondary,
                    )
                }
                IconButton(onClick = onClearLogs) {
                    Icon(
                        imageVector = Icons.Rounded.DeleteOutline,
                        contentDescription = "Clear logs",
                        tint = MoveColors.TextSecondary,
                    )
                }
            }
        }

        Column(
            modifier = Modifier
                .weight(1f)
                .padding(horizontal = 16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            if (BuildConfig.DEBUG) {
                SimulatorControlCard(
                    enabled = uiState.simulatorEnabled,
                    onToggle = onToggleSimulator,
                    onSimulateState = onSimulateState,
                )
            }

            // Log output box
            Column(
                modifier = Modifier
                    .weight(1f)
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(14.dp))
                    .background(MoveColors.Surface)
                    .border(1.dp, MoveColors.Border, RoundedCornerShape(14.dp))
                    .padding(12.dp),
            ) {
                Text(
                    text = "USB DESCRIPTORS & RUNTIME LOG",
                    color = MoveColors.TextSecondary,
                    fontSize = 11.sp,
                    fontWeight = FontWeight.SemiBold,
                    letterSpacing = 0.7.sp,
                )
                Spacer(Modifier.height(8.dp))
                Box(
                    modifier = Modifier
                        .weight(1f)
                        .fillMaxWidth()
                        .verticalScroll(rememberScrollState())
                        .horizontalScroll(rememberScrollState()),
                ) {
                    SelectionContainer {
                        Text(
                            text = logText,
                            color = MoveColors.TextPrimary,
                            fontFamily = FontFamily.Monospace,
                            fontSize = 11.sp,
                            lineHeight = 16.sp,
                            modifier = Modifier.testTag("diag_log_text"),
                        )
                    }
                }
            }
        }

        Box(
            modifier = Modifier
                .fillMaxWidth()
                .navigationBarsPadding()
                .padding(16.dp),
        ) {
            Button(
                onClick = onShareLogFile,
                colors = ButtonDefaults.buttonColors(
                    containerColor = MoveColors.AccentOrange,
                    contentColor = Color(0xFF140D07),
                ),
                shape = RoundedCornerShape(14.dp),
                modifier = Modifier
                    .fillMaxWidth()
                    .height(54.dp)
                    .testTag("btn_share_log"),
            ) {
                Icon(imageVector = Icons.Rounded.Share, contentDescription = null, modifier = Modifier.size(18.dp))
                Spacer(Modifier.width(8.dp))
                Text("Share Log File (.txt)", fontSize = 15.sp, fontWeight = FontWeight.Bold)
            }
        }
    }
}

@Composable
private fun SimulatorControlCard(
    enabled: Boolean,
    onToggle: (Boolean) -> Unit,
    onSimulateState: (ConnectionState) -> Unit,
) {
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(14.dp))
            .background(MoveColors.Surface)
            .border(1.dp, MoveColors.Blue.copy(alpha = 0.4f), RoundedCornerShape(14.dp))
            .padding(12.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Column(modifier = Modifier.weight(1f)) {
                Text(
                    text = "Debug USB Simulator",
                    color = MoveColors.TextPrimary,
                    fontSize = 14.sp,
                    fontWeight = FontWeight.SemiBold,
                )
                Text(
                    text = "Exercise UI and loopback audio without a physical Move.",
                    color = MoveColors.TextSecondary,
                    fontSize = 11.sp,
                )
            }
            Switch(
                checked = enabled,
                onCheckedChange = onToggle,
                modifier = Modifier.testTag("switch_simulator"),
                colors = SwitchDefaults.colors(
                    checkedThumbColor = MoveColors.Background,
                    checkedTrackColor = MoveColors.Blue,
                ),
            )
        }
        if (enabled) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                SimChip("Perm", { onSimulateState(ConnectionState.PERMISSION_NEEDED) }, Modifier.weight(1f))
                SimChip("Ready", { onSimulateState(ConnectionState.CONNECTED) }, Modifier.weight(1f))
                SimChip("Error", { onSimulateState(ConnectionState.ERROR) }, Modifier.weight(1f))
            }
        }
    }
}

@Composable
private fun SimChip(
    label: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
) {
    OutlinedButton(
        onClick = onClick,
        shape = RoundedCornerShape(8.dp),
        contentPadding = PaddingValues(horizontal = 6.dp, vertical = 4.dp),
        modifier = modifier.height(34.dp),
    ) {
        Text(text = label, fontSize = 11.sp)
    }
}
