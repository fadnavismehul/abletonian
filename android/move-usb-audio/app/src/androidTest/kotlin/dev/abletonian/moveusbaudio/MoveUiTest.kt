package dev.abletonian.moveusbaudio

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertTextContains
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.test.ext.junit.runners.AndroidJUnit4
import dev.abletonian.moveusbaudio.ui.DiagnosticsScreen
import dev.abletonian.moveusbaudio.ui.GuideScreen
import dev.abletonian.moveusbaudio.ui.MainScreen
import dev.abletonian.moveusbaudio.ui.MoveTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class MoveUiTest {

    @get:Rule
    val composeRule = createComposeRule()

    @Test
    fun mainScreenDisplaysAllConnectionStatesAndControls() {
        var state by mutableStateOf(
            UiState(
                connectionState = ConnectionState.NO_DEVICE,
                statusMessage = "Plug in Move (standalone mode) with a data USB-C cable.",
            )
        )
        var clipCleared = false

        composeRule.setContent {
            MoveTheme {
                MainScreen(
                    uiState = state,
                    onConnectClick = {},
                    onStartStopClick = {},
                    onSelectSource = { src -> state = state.copy(settings = state.settings.copy(source = src)) },
                    onPickFileClick = {},
                    onToggleFileLoop = {},
                    onGainChange = {},
                    onGainReset = { state = state.copy(settings = state.settings.copy(gainDb = 0f, muted = false)) },
                    onToggleMute = { state = state.copy(settings = state.settings.copy(muted = !state.settings.muted)) },
                    onToggleMono = { mono -> state = state.copy(settings = state.settings.copy(mono = mono)) },
                    onSelectLatency = { lat -> state = state.copy(settings = state.settings.copy(latency = lat)) },
                    onToggleAutoConnect = {},
                    onToggleAutoStart = {},
                    onClearClip = {
                        clipCleared = true
                        state = state.copy(clipLatched = false)
                    },
                    onToggleSimulator = {},
                    onOpenGuide = {},
                    onOpenDiagnostics = {},
                )
            }
        }

        composeRule.onNodeWithText("NO DEVICE").assertIsDisplayed()
        composeRule.onNodeWithTag("btn_primary_action").assertTextContains("Scan for USB Audio Device")

        // Switch source to Test Tone, toggle Mono, Mute, and Safe latency.
        composeRule.onNodeWithTag("source_test_tone").performScrollTo().performClick()
        assertEquals(AudioSource.TEST_TONE, state.settings.source)

        composeRule.onNodeWithTag("btn_mono").performScrollTo().performClick()
        assertTrue(state.settings.mono)

        composeRule.onNodeWithTag("btn_mute").performScrollTo().performClick()
        assertTrue(state.settings.muted)
        composeRule.onNodeWithTag("gain_value").assertTextContains("MUTE")

        composeRule.onNodeWithTag("gain_value").performClick()
        assertFalse(state.settings.muted)

        composeRule.onNodeWithTag("latency_safe").performScrollTo().performClick()
        assertEquals(LatencyProfile.SAFE, state.settings.latency)

        // Transition to STREAMING with clip latched and verify CLIP tap clears it.
        state = state.copy(
            connectionState = ConnectionState.STREAMING,
            deviceInfo = DeviceInfo(
                name = "Simulated Move (UAC2)",
                formatSummary = "Stereo · 24-bit PCM",
                sampleRateHz = 48000,
                linkSpeed = "High Speed (480 Mb/s)",
                highSpeed = true,
                hasFeedback = true,
                isSimulated = true,
            ),
            stats = StreamStats(
                ringFill = 1920,
                ringCapacity = 8192,
                underruns = 0,
                packetsSent = 500,
                feedbackActive = true,
                framesPerPacket = 6.000,
                streaming = true,
                sampleRate = 48000,
            ),
            meterLeft = 0.85f,
            meterRight = 0.85f,
            clipLatched = true,
        )

        composeRule.onNodeWithText("STREAMING").assertIsDisplayed()
        composeRule.onNodeWithTag("btn_primary_action").assertTextContains("Stop Streaming")
        composeRule.onNodeWithTag("clip_indicator").performScrollTo().performClick()
        assertTrue(clipCleared)
    }

    @Test
    fun guideScreenShowsKeyStepsAndDismisses() {
        var dismissed = false
        composeRule.setContent {
            MoveTheme {
                GuideScreen(onDismiss = { dismissed = true })
            }
        }
        composeRule.onNodeWithText("Put Move in standalone mode").assertIsDisplayed()
        composeRule.onNodeWithText("Note on apps that block capture").assertIsDisplayed()
        composeRule.onNodeWithTag("btn_guide_done").performClick()
        assertTrue(dismissed)
    }

    @Test
    fun diagnosticsScreenShowsLogsAndShareAction() {
        var shared = false
        composeRule.setContent {
            MoveTheme {
                DiagnosticsScreen(
                    uiState = UiState(simulatorEnabled = true),
                    logText = "raw configuration descriptor: 09 02 c4 00",
                    onBack = {},
                    onRefreshLogs = {},
                    onShareLogFile = { shared = true },
                    onCopyLogs = {},
                    onClearLogs = {},
                    onToggleSimulator = {},
                    onSimulateState = {},
                )
            }
        }
        composeRule.onNodeWithTag("diag_log_text")
            .assertTextContains("raw configuration descriptor", substring = true)
        composeRule.onNodeWithTag("btn_share_log").performClick()
        assertTrue(shared)
    }
}
