package dev.abletonian.moveusbaudio.ui

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import dev.abletonian.moveusbaudio.AudioMath
import kotlin.math.max

@Composable
fun StereoLevelMeterCard(
    meterLeft: Float,
    meterRight: Float,
    peakHoldLeft: Float,
    peakHoldRight: Float,
    clipLatched: Boolean,
    isStreaming: Boolean,
    isMono: Boolean,
    onClearClip: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val maxPeak = max(meterLeft, meterRight)
    val dbDisplay = if (!isStreaming || maxPeak <= 0.001f) {
        "-inf dB"
    } else {
        val db = AudioMath.METER_FLOOR_DB + maxPeak * (0f - AudioMath.METER_FLOOR_DB)
        String.format("%.1f dB", db)
    }

    Column(
        modifier = modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(14.dp))
            .background(MoveColors.Surface)
            .border(1.dp, MoveColors.Border, RoundedCornerShape(14.dp))
            .padding(horizontal = 12.dp, vertical = 10.dp),
        verticalArrangement = Arrangement.spacedBy(5.dp),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    text = "OUTPUT LEVEL",
                    color = MoveColors.TextSecondary,
                    fontSize = 11.sp,
                    fontWeight = FontWeight.SemiBold,
                    letterSpacing = 0.8.sp,
                )
                if (isMono) {
                    Spacer(Modifier.width(8.dp))
                    Text(
                        text = "MONO SUM",
                        color = MoveColors.AccentOrange,
                        fontSize = 10.sp,
                        fontFamily = FontFamily.Monospace,
                        fontWeight = FontWeight.Bold,
                    )
                }
            }
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Text(
                    text = dbDisplay,
                    color = MoveColors.TextPrimary,
                    fontSize = 12.sp,
                    fontFamily = FontFamily.Monospace,
                )
                Box(
                    modifier = Modifier
                        .testTag("clip_indicator")
                        .clip(RoundedCornerShape(6.dp))
                        .background(if (clipLatched) MoveColors.Red else MoveColors.SurfaceElevated)
                        .border(
                            1.dp,
                            if (clipLatched) MoveColors.Red else MoveColors.Border,
                            RoundedCornerShape(6.dp),
                        )
                        .clickable(enabled = clipLatched, onClick = onClearClip)
                        .padding(horizontal = 8.dp, vertical = 2.dp),
                ) {
                    Text(
                        text = "CLIP",
                        color = if (clipLatched) Color.White else MoveColors.TextMuted,
                        fontSize = 10.sp,
                        fontFamily = FontFamily.Monospace,
                        fontWeight = FontWeight.Bold,
                    )
                }
            }
        }

        MeterBarRow(label = "L", level = meterLeft, peakHold = peakHoldLeft)
        MeterBarRow(label = "R", level = meterRight, peakHold = peakHoldRight)

        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(start = 20.dp),
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            listOf("-48", "-36", "-24", "-12", "-6", "0").forEach { mark ->
                Text(
                    text = mark,
                    color = MoveColors.TextMuted,
                    fontSize = 9.sp,
                    fontFamily = FontFamily.Monospace,
                )
            }
        }
    }
}

@Composable
private fun MeterBarRow(
    label: String,
    level: Float,
    peakHold: Float,
) {
    Row(
        modifier = Modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            text = label,
            color = MoveColors.TextSecondary,
            fontSize = 11.sp,
            fontFamily = FontFamily.Monospace,
            fontWeight = FontWeight.Bold,
            modifier = Modifier.width(20.dp),
        )
        Canvas(
            modifier = Modifier
                .weight(1f)
                .height(11.dp),
        ) {
            val segments = 32
            val gap = 2.5.dp.toPx()
            val segWidth = (size.width - gap * (segments - 1)) / segments
            val radius = CornerRadius(2.dp.toPx(), 2.dp.toPx())
            val litCount = (level.coerceIn(0f, 1f) * segments).toInt()
            val holdIdx = if (peakHold > 0.02f) {
                ((peakHold.coerceIn(0f, 1f) * segments).toInt() - 1).coerceIn(0, segments - 1)
            } else {
                -1
            }

            for (i in 0 until segments) {
                val frac = (i + 1).toFloat() / segments
                val activeColor = when {
                    frac > 0.90f -> MoveColors.Red
                    frac > 0.72f -> MoveColors.Amber
                    else -> MoveColors.Emerald
                }
                val isLit = i < litCount || i == holdIdx
                val color = if (isLit) activeColor else Color(0xFF232631)
                drawRoundRect(
                    color = color,
                    topLeft = Offset(i * (segWidth + gap), 0f),
                    size = Size(segWidth, size.height),
                    cornerRadius = radius,
                )
            }
        }
    }
}
