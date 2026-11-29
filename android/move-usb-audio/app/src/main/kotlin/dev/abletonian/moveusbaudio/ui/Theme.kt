package dev.abletonian.moveusbaudio.ui

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.sp

object MoveColors {
    val Background = Color(0xFF0D0E12)
    val Surface = Color(0xFF16181F)
    val SurfaceElevated = Color(0xFF1E212B)
    val Border = Color(0xFF2B2F3C)

    val TextPrimary = Color(0xFFF3F5F9)
    val TextSecondary = Color(0xFF9CA3B4)
    val TextMuted = Color(0xFF6B7285)

    val AccentOrange = Color(0xFFFF7A29)
    val Emerald = Color(0xFF2EE68A)
    val Amber = Color(0xFFFFB830)
    val Red = Color(0xFFF24C4C)
    val Blue = Color(0xFF4DA3FF)
}

private val MoveDarkColorScheme = darkColorScheme(
    primary = MoveColors.AccentOrange,
    onPrimary = Color(0xFF120C06),
    primaryContainer = Color(0xFF3A2112),
    onPrimaryContainer = Color(0xFFFFD8C0),
    secondary = MoveColors.Emerald,
    onSecondary = Color(0xFF041A10),
    secondaryContainer = Color(0xFF112C20),
    onSecondaryContainer = Color(0xFFA8F7CE),
    tertiary = MoveColors.Blue,
    background = MoveColors.Background,
    onBackground = MoveColors.TextPrimary,
    surface = MoveColors.Surface,
    onSurface = MoveColors.TextPrimary,
    surfaceVariant = MoveColors.SurfaceElevated,
    onSurfaceVariant = MoveColors.TextSecondary,
    outline = MoveColors.Border,
    error = MoveColors.Red,
    onError = Color.White,
)

private val MoveTypography = Typography(
    titleLarge = TextStyle(
        fontWeight = FontWeight.SemiBold,
        fontSize = 20.sp,
        letterSpacing = (-0.3).sp,
    ),
    titleMedium = TextStyle(
        fontWeight = FontWeight.SemiBold,
        fontSize = 16.sp,
    ),
    titleSmall = TextStyle(
        fontWeight = FontWeight.Medium,
        fontSize = 13.sp,
        letterSpacing = 0.4.sp,
    ),
    bodyMedium = TextStyle(
        fontWeight = FontWeight.Normal,
        fontSize = 14.sp,
        lineHeight = 20.sp,
    ),
    bodySmall = TextStyle(
        fontWeight = FontWeight.Normal,
        fontSize = 12.sp,
        lineHeight = 17.sp,
    ),
    labelMedium = TextStyle(
        fontFamily = FontFamily.Monospace,
        fontWeight = FontWeight.Medium,
        fontSize = 12.sp,
    ),
)

@Composable
fun MoveTheme(content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = MoveDarkColorScheme,
        typography = MoveTypography,
        content = content,
    )
}
