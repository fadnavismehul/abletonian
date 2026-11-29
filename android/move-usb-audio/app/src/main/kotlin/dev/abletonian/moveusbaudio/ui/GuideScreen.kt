package dev.abletonian.moveusbaudio.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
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
import androidx.compose.material.icons.automirrored.rounded.ArrowBack
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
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

@Composable
fun GuideScreen(
    onDismiss: () -> Unit,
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
        ) {
            IconButton(onClick = onDismiss) {
                Icon(
                    imageVector = Icons.AutoMirrored.Rounded.ArrowBack,
                    contentDescription = "Back",
                    tint = MoveColors.TextPrimary,
                )
            }
            Text(
                text = "Quick Setup Guide",
                color = MoveColors.TextPrimary,
                fontSize = 18.sp,
                fontWeight = FontWeight.SemiBold,
            )
        }

        Column(
            modifier = Modifier
                .weight(1f)
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Text(
                text = "Send audio from your phone straight into Ableton Move over USB-C so you can sample it.",
                color = MoveColors.TextSecondary,
                fontSize = 14.sp,
                lineHeight = 20.sp,
            )

            GuideStepCard(
                step = "1",
                title = "Put Move in standalone mode",
                body = "Make sure Move runs firmware 1.3 or later and is in standalone mode, not Control Live mode. Select USB-C as the sampling input on Move.",
            )
            GuideStepCard(
                step = "2",
                title = "Connect with a data USB-C cable",
                body = "Plug your phone directly into Move's USB-C port using a cable that carries data. Some charging cables carry power only and will not show up.",
            )
            GuideStepCard(
                step = "3",
                title = "Approve USB and capture permissions",
                body = "Accept the USB access dialog so this app can claim Move's audio interface. For Phone Audio capture, also grant microphone permission and pick Entire screen when Android asks.",
            )
            GuideStepCard(
                step = "4",
                title = "Note on apps that block capture",
                body = "Android only captures audio from apps that allow playback capture. Some streaming apps, including Spotify, opt out and will sound silent. Use the Audio File or Microphone source when you need audio outside playback capture.",
                accent = MoveColors.Amber,
            )
            GuideStepCard(
                step = "5",
                title = "Tip: Quick Settings tile and test tone",
                body = "Start with the 440 Hz Test Tone to confirm Move hears audio. You can also add the Move Audio tile to Quick Settings to stop or start streaming from any app.",
                accent = MoveColors.Emerald,
            )

            Spacer(Modifier.height(12.dp))
        }

        Box(
            modifier = Modifier
                .fillMaxWidth()
                .navigationBarsPadding()
                .padding(16.dp),
        ) {
            Button(
                onClick = onDismiss,
                colors = ButtonDefaults.buttonColors(
                    containerColor = MoveColors.AccentOrange,
                    contentColor = Color(0xFF140D07),
                ),
                shape = RoundedCornerShape(14.dp),
                modifier = Modifier
                    .fillMaxWidth()
                    .height(54.dp)
                    .testTag("btn_guide_done"),
            ) {
                Text("Got it", fontSize = 15.sp, fontWeight = FontWeight.Bold)
            }
        }
    }
}

@Composable
private fun GuideStepCard(
    step: String,
    title: String,
    body: String,
    accent: Color = MoveColors.AccentOrange,
) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(14.dp))
            .background(MoveColors.Surface)
            .border(1.dp, MoveColors.Border, RoundedCornerShape(14.dp))
            .padding(14.dp),
        verticalAlignment = Alignment.Top,
    ) {
        Box(
            modifier = Modifier
                .size(28.dp)
                .clip(CircleShape)
                .background(accent.copy(alpha = 0.18f))
                .border(1.dp, accent.copy(alpha = 0.55f), CircleShape),
            contentAlignment = Alignment.Center,
        ) {
            Text(
                text = step,
                color = accent,
                fontSize = 13.sp,
                fontFamily = FontFamily.Monospace,
                fontWeight = FontWeight.Bold,
            )
        }
        Spacer(Modifier.width(12.dp))
        Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text(
                text = title,
                color = MoveColors.TextPrimary,
                fontSize = 15.sp,
                fontWeight = FontWeight.SemiBold,
            )
            Text(
                text = body,
                color = MoveColors.TextSecondary,
                fontSize = 13.sp,
                lineHeight = 19.sp,
            )
        }
    }
}
