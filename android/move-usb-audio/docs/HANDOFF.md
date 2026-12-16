# Move USB Audio Handoff

Summary of unattended work completed on branch `feat/android-move-usb-audio` in
`android/move-usb-audio/`. No files outside `android/move-usb-audio/` were
modified.

## What was built

### 1. Local Windows toolchain (on drive D)

- Installed Eclipse Temurin JDK 17 at `D:\Android\jdk\jdk-17.0.21.1+2`.
- Installed Android SDK command-line tools, `platform-tools` (`adb`),
  `platforms;android-37.0`, `build-tools;37.0.0` (and `36.0.0`),
  `ndk;29.0.14206865`, `cmake;3.31.6`, `emulator`, and
  `system-images;android-37.0;google_apis;x86_64` under `D:\Android\sdk`.
- Created the `pixel_move_test` (`pixel_8_pro`, Android 37.0 x86_64) AVD under
  `D:\Android\avd`.
- Created gitignored `android/move-usb-audio/local.properties` pointing to
  `D:\Android\sdk`.
- Installed `g++` in WSL2 `Ubuntu-24.04` so host C++ tests run with
  AddressSanitizer and UndefinedBehaviorSanitizer.
- Left global `JAVA_HOME` untouched so existing JDK 8 tooling on `C:` was not
  disrupted.

### 2. Native C++ audio and USB pipeline optimizations

- Added `audio_dsp.h` (header-only, allocation-free, host-tested):
  - `GainAndMeterProcessor`: per-frame exponentially smoothed linear gain
    (zipper-free sweeps from mute to +12 dB), optional mono fold `(L + R) / 2`,
    16-bit clipping, and atomic peak/clip registers consumed on UI poll.
  - `DriftResampler`: PI-controlled 4-point cubic Hermite resampler locked to
    the ring buffer's target fill, eliminating long-term underruns and overruns
    from crystal clock drift between the phone and Move (clamped to +/- 5000 ppm).
  - `FeedbackTracker`: exponential moving average (alpha 0.25) with
    agreeing-outlier rejection (ignores isolated spikes > 2% unless 3
    consecutive packets agree) and 500 ms stale fallback to nominal rate.
  - `LatencyProfile`: Low (20 ms target, 4096 ring, 4 OUT transfers), Normal
    (40 ms target, 8192 ring, 6 OUT transfers), and Safe (80 ms target, 16384
    ring, 8 OUT transfers), with pre-roll buffering before streaming starts.
- Updated `audio_buffer.h`: cache-line-aligned (`alignas(64)`) producer/consumer
  indices in `StereoRing` and fast-path 2-channel 16-bit, 24-bit, and 32-bit
  sample conversion without redundant `memset`.
- Updated `move_streamer.cpp` and `move_streamer.h`:
  - Made `feedbackCallback` completely allocation-free using a stack hex buffer.
  - Added immediate `LIBUSB_TRANSFER_NO_DEVICE` / `LIBUSB_ERROR_NO_DEVICE`
    detection (`deviceLost` flag) for fast cable-pull teardown.
  - Fixed partial `open()` failure paths to release handles and contexts cleanly.
  - Named the libusb thread `MoveUsbEvent` and set nice priority `-19` with
    `-16` fallback.
- Added `diag_log.h` and updated `log.h`: mirrors native `LOGI`/`LOGW`/`LOGE`
  calls into a bounded 512-line ring buffer exposed to Kotlin via
  `nativeGetLogs()`, so Move's raw UAC2 descriptor dump is always available in
  the in-app Diagnostics screen without `READ_LOGS` permission.
- Kept UAC2 descriptor parsing completely general with nothing hardcoded for
  Move.

### 3. Modern Compose UI and musician features

- Replaced the plain View screen with a dark-theme Material 3 Jetpack Compose UI
  designed for one-handed operation next to Move (`ui/Theme.kt`,
  `ui/LevelMeter.kt`, `ui/MainScreen.kt`, `ui/GuideScreen.kt`,
  `ui/DiagnosticsScreen.kt`).
- Added custom vector adaptive launcher icon and monochrome audio icon for the
  notification and Quick Settings tile.
- Replaced `CaptureService` with unified `StreamingService` supporting four
  sources with `Process.THREAD_PRIORITY_URGENT_AUDIO` and a persistent
  foreground notification with a Stop action:
  1. **Phone Audio** (`MediaProjection` + `AudioPlaybackCaptureConfiguration`).
  2. **Microphone** (`AudioRecord`, preferring `UNPROCESSED` with fallbacks).
  3. **Audio File** (`AudioFileDecoder.kt` using `MediaExtractor`, `MediaCodec`,
     `LinearStereoResampler`, and seamless looping).
  4. **Test Tone** (440 Hz sine wave running in the foreground service).
- Added `MoveTileService` Quick Settings tile to start or stop streaming from
  any app.
- Added `AppPreferences` persistence for source, gain, mute, mono/stereo,
  latency profile, auto-connect, auto-start, selected audio file, file loop, and
  first-run guide status.
- Added `AudioSink` interface with `NativeUsbAudioSink` and `LoopbackAudioSink`
  (debug simulator) so all UI states and the streaming pipeline can be exercised
  without a physical Move.
- Configured Debug builds for `arm64-v8a` + `x86_64`, and Release builds for
  `arm64-v8a` with R8 shrinking, ProGuard JNI keep rules, and optional local
  `keystore.properties` signing.

### 4. Tests and emulator screenshots

- Extended C++ host tests (`host-tests/test_main.cpp`) from 68 to 112 checks.
- Added JVM unit tests (`AudioMathAndModelsTest`, `LoopbackAudioSinkTest`,
  `LinearStereoResamplerTest`).
- Added Compose instrumented UI tests (`MoveUiTest`).
- Captured 7 emulator screenshots in `android/move-usb-audio/docs/screenshots/`
  and visually inspected every screenshot.

## What was tested and how

| Check | Command / Environment | Result |
| --- | --- | --- |
| Baseline build (pre-change) | `gradlew.bat assembleDebug` | Passed |
| Host C++ tests (ASan + UBSan) | WSL2 Ubuntu 24.04 `g++ -fsanitize=address,undefined` | 112 checks, 0 failures |
| Host C++ tests (Windows) | Visual Studio 2017 `cl /std:c++17 /W4` | 112 checks, 0 failures |
| JVM unit tests | `gradlew.bat testDebugUnitTest` | 11 tests, 0 failures |
| Compose instrumented UI tests | `gradlew.bat connectedDebugAndroidTest` on `pixel_move_test` (Android 37) | 3 tests, 0 failures |
| Debug APK (`arm64-v8a` + `x86_64`) | `gradlew.bat assembleDebug` | Passed, zero warnings |
| Release APK (`arm64-v8a` + R8 + lintVital) | `gradlew.bat assembleRelease` | Passed, zero warnings |
| Emulator UI + simulator streaming | `adb` walkthrough + 7 screenshots | Verified visually |

Note on Espresso and Android 37: Compose BOM `2025.05.00` pulled an older
Espresso version that crashed on Android 37 due to the removal of
`InputManager.getInstance()`. Bumping `androidx.test.espresso:espresso-core` to
`3.7.0` and `androidx.test:runner` to `1.7.0` resolved it cleanly.

## What is unfinished or needs real hardware

No real Pixel 8 Pro or Ableton Move was connected during this session. All USB
hardware paths, real UAC2 descriptor parsing on Move, real `MediaProjection`
capture from other apps, real phone microphone recording, and real-device
Quick Settings tile interactions still require hands-on verification with Move.
The test descriptors in `host-tests/test_main.cpp` remain synthetic until a real
Move log is exported from the Diagnostics screen.

## How to install the APK on your phone over adb

Connect your Pixel 8 Pro with USB debugging enabled, then run from PowerShell:

```powershell
# Optional: rebuild fresh debug APK first
$env:JAVA_HOME = "D:\Android\jdk\jdk-17.0.21.1+2"
$env:ANDROID_HOME = "D:\Android\sdk"
$env:GRADLE_USER_HOME = "D:\Android\gradle"
cd D:\Code\abletonian-move\android\move-usb-audio
.\gradlew.bat assembleDebug

# Install onto the connected phone
D:\Android\sdk\platform-tools\adb.exe install -r app\build\outputs\apk\debug\app-debug.apk
```

## Real Move testing checklist

1. **First run and connection**: Open Move USB Audio, read and dismiss the Quick
   Setup Guide, put Move in standalone mode (firmware 1.3 or later, USB-C input
   selected), and connect with a data USB-C cable. Verify USB permission prompt
   and confirm the connection card shows Move's name, format, sample rate, and
   `USB High`.
2. **Export the real Move descriptor log**: Tap the terminal icon in the top bar
   to open Diagnostics, confirm the raw hex configuration descriptor and parsed
   clock/feedback lines appear, and tap **Share Log File (.txt)** to save it so
   we can add Move's real descriptor bytes as a fixture in `host-tests/`.
3. **Test Tone and DSP**: Select **Test Tone**, tap **Start Test Tone**, and
   confirm Move receives a clean 440 Hz tone. Sweep **Input Gain** (check smooth
   volume change with no clicks and confirm **CLIP** lights up at high gain and
   clears on tap), toggle **Mono / Stereo**, and check **Mute**.
4. **Notification and Quick Settings tile**: Pull down the notification shade
   while streaming and tap **Stop** on the notification. Add the **Move Audio**
   Quick Settings tile and test toggling streaming from another app.
5. **Phone Audio, Microphone, and Audio File**: Test capturing audio from
   YouTube or a browser (remember Spotify blocks capture), test live Microphone
   sampling into Move, and pick a local WAV or MP3 with **Audio File** (with
   Loop enabled).
6. **Latency, drift, and cable pull**: Test Low, Normal, and Safe latency
   profiles while watching Underruns, Feedback, and Drift (ppm) over several
   minutes. Unplug the USB-C cable mid-stream to verify clean disconnect without
   crashing, then plug Move back in to verify auto-connect.
