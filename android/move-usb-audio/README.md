# Move USB Audio (Android)

An Android app that sends audio from a phone to an Ableton Move over USB-C so
Move can sample it. It is separate from the Python MCP server in this repository
and shares no code with it.

## Why it exists

Ableton Move (firmware 1.3 and later) can sample audio over USB-C. In standalone
mode it acts as a USB Audio Class 2.0 (UAC2) device, and the phone acts as the
USB host. Most Android phones cannot route audio to Move through Android's
built-in audio stack.

This app bypasses Android's audio stack. It opens the USB device through
Android's USB host API, passes the file descriptor to native code, and streams
isochronous audio with libusb. Move needs a High Speed USB host. The app checks
and displays the link speed it detects.

## Features

- **One-handed dark interface**: Built with Jetpack Compose and Material 3 for
  use next to a Move. Shows connection state (no device, permission needed,
  connected, streaming, or error), device name, format, sample rate, link speed,
  live stereo LED level meters with peak hold and a tap-to-clear clip indicator,
  live stream health (buffer depth, underruns, feedback rate, and clock drift),
  and a pinned start/stop button at the bottom.
- **Four audio sources**:
  - **Phone Audio**: Captures audio playing in other apps via
    `AudioPlaybackCaptureConfiguration` (`MediaProjection`). Apps that opt out
    of playback capture (such as Spotify) stay silent.
  - **Microphone**: Captures live audio from the phone microphone directly into
    Move.
  - **Audio File**: Plays a local WAV, MP3, M4A, FLAC, or OGG file chosen from
    the phone, with on-the-fly resampling to the device rate and a loop switch.
  - **Test Tone**: Generates a steady 440 Hz sine wave to verify the USB link.
- **Signal and latency controls**: Smoothed input gain (-24 dB to +12 dB) with
  mute and 0 dB reset, stereo or mono sum toggle, and selectable latency
  profiles (Low ~24 ms, Normal ~46 ms, Safe ~88 ms). All settings are remembered
  between sessions.
- **Background streaming and Quick Settings tile**: Every source runs inside
  `StreamingService` with an ongoing notification and a Stop action. You can
  also add the **Move Audio** tile to Android Quick Settings.
- **Plug-in automation**: Optional auto-connect when a UAC2 device is plugged
  in, and optional auto-start for sources that do not require an interactive
  screen capture consent prompt.
- **First-run guide and diagnostics**: Includes a short setup checklist and a
  Diagnostics screen that displays both native UAC2 descriptor logs and app logs
  and shares them as a `.txt` file.

## How the native driver works

1. `MoveEngine.kt` looks for any USB device with a UAC2 AudioStreaming interface
   (class `0x01`, subclass `0x02`, protocol `0x20`) that has an isochronous OUT
   endpoint. Nothing about Move's vendor or product ID is hardcoded. It requests
   USB permission, opens a `UsbDeviceConnection`, claims audio interfaces with
   `force = true` (detaching the kernel `snd-usb-audio` driver), and passes the
   file descriptor to native code.
2. `move_streamer.cpp` initializes libusb with
   `LIBUSB_OPTION_NO_DEVICE_DISCOVERY` and wraps the file descriptor with
   `libusb_wrap_sys_device`.
3. It reads the raw configuration descriptor and parses it in `uac2.cpp`,
   finding the AudioControl interface, best PCM AudioStreaming alternate
   setting, clock source (following selectors and multipliers), and any explicit
   feedback IN endpoint. Both the raw hex bytes and parsed tree are written to
   logcat and to the in-memory diagnostic log.
4. It queries the clock source with `RANGE`, prefers 48 kHz then 44.1 kHz, sets
   the rate with `SET_CUR` if programmable, and reads back `GET_CUR`.
5. Before writing into the cache-line-aligned lock-free stereo ring buffer,
   `GainAndMeterProcessor` applies click-free smoothed gain, optional mono fold,
   16-bit clipping, and atomic peak/clip metering with zero heap allocations.
6. The libusb event thread (`MoveUsbEvent`, urgent audio priority) waits for
   ring pre-roll to reach the configured target depth, then pulls frames through
   `DriftResampler` (a PI-controlled 4-point cubic Hermite resampler that
   compensates for crystal clock drift between the phone and Move). Explicit
   feedback packets pass through `FeedbackTracker` (EMA smoothing, agreeing
   outlier rejection, and 500 ms stale fallback).
7. On `LIBUSB_TRANSFER_NO_DEVICE`, streaming stops immediately and signals the
   UI layer to close cleanly.

## Screenshots

Captured on the Android 37 Pixel 8 Pro emulator using the built-in loopback USB
simulator:

| First-run guide | Connected | Streaming (440 Hz tone) |
| --- | --- | --- |
| ![First-run guide](docs/screenshots/01-first-run-guide.png) | ![Connected](docs/screenshots/03-main-connected.png) | ![Streaming](docs/screenshots/04-main-streaming-tone.png) |

| Clip indicator (+11 dB) | Foreground notification | Diagnostics and logs |
| --- | --- | --- |
| ![Clip indicator](docs/screenshots/05-main-streaming-clip.png) | ![Notification](docs/screenshots/06-streaming-notification.png) | ![Diagnostics](docs/screenshots/07-diagnostics-logs.png) |

## Build

You need JDK 17, Android SDK Platform 37, CMake 3.31.6, and NDK 29.0.14206865.
Debug builds include both `arm64-v8a` (Pixel 8 Pro) and `x86_64` (Android
emulator). Release builds include `arm64-v8a` only with R8 code shrinking and
resource shrinking enabled.

```bash
cd android/move-usb-audio
export ANDROID_HOME=/path/to/android/sdk
./gradlew assembleDebug
```

On Windows PowerShell (if the toolchain is installed under `D:\Android`):

```powershell
$env:JAVA_HOME = "D:\Android\jdk\jdk-17.0.21.1+2"
$env:ANDROID_HOME = "D:\Android\sdk"
cd android\move-usb-audio
.\gradlew.bat assembleDebug
```

The debug APK is written to `app/build/outputs/apk/debug/app-debug.apk`.

### Release signing

To build a signed release APK locally, create `android/move-usb-audio/keystore.properties`
(this file is gitignored and must never be committed):

```properties
storeFile=/path/to/release.keystore
storePassword=your-store-password
keyAlias=your-key-alias
keyPassword=your-key-password
```

Then run `./gradlew assembleRelease`. Without `keystore.properties`, Gradle
builds an unsigned release APK at
`app/build/outputs/apk/release/app-release-unsigned.apk`.

## Install and run

```bash
adb install -r app/build/outputs/apk/debug/app-debug.apk
```

1. Put Move in standalone mode (firmware 1.3 or later) and select USB-C as the
   sampling input.
2. Connect the phone to Move with a USB-C cable that carries data.
3. Open Move USB Audio and approve the USB permission prompt. The connection
   card displays the parsed format, sample rate, and link speed.
4. Select **Test Tone** and tap **Start Test Tone**. Confirm Move hears the
   440 Hz tone.
5. Stop the test tone, switch to **Phone Audio**, **Microphone**, or **Audio
   File**, and start streaming.

## Diagnostics and logs

Open the terminal icon in the top bar to view the combined native and app log,
including Move's raw configuration descriptor in hex, parsed descriptors, clock
path, `RANGE` response, and feedback values. Tap **Share Log File (.txt)** to
export the log without needing `adb`.

You can also read logcat directly:

```bash
adb logcat -s MoveUsbAudio:V libusb:V
```

## Tests

### Host C++ unit tests

Tests the UAC2 descriptor parser, rate and feedback helpers, ring buffer, format
conversion, latency profiles, gain/mono/clip DSP, PI Hermite drift resampler,
feedback spike rejection, and diagnostic log ring:

```bash
./host-tests/run.sh
```

### JVM unit tests

Tests dB/meter math, native stats parsing, `LoopbackAudioSink`, and
`LinearStereoResampler`:

```bash
./gradlew testDebugUnitTest
```

### Instrumented Compose UI tests

Runs against a connected device or emulator (`connectedDebugAndroidTest`):

```bash
./gradlew connectedDebugAndroidTest
```

## What has been tested

**Tested automatically and on the Android 37 Pixel 8 Pro emulator:**

- Debug (`arm64-v8a` + `x86_64`) and Release (`arm64-v8a` + R8) builds succeed
  with zero Kotlin warnings.
- Host C++ unit tests pass (112 checks, 0 failures) with AddressSanitizer and
  UndefinedBehaviorSanitizer in WSL2 Ubuntu 24.04 and with MSVC on Windows.
- JVM unit tests pass (11 tests).
- Compose instrumented UI tests (`MoveUiTest`) pass on the Android 37 emulator.
- All screens, connection states, live 440 Hz loopback streaming, stereo LED
  metering, clip latching, foreground notification with Stop action, and
  diagnostics log screen were verified on the emulator using `LoopbackAudioSink`.

**Still needs testing on a real phone and Move:**

- Real USB host permission flow, kernel driver detach, and `libusb_wrap_sys_device`
  with the updated native pipeline.
- Capturing Move's real UAC2 configuration descriptor log via Diagnostics and
  confirming clock negotiation, explicit feedback stability, and drift
  compensation over a long session.
- Real `MediaProjection` system audio capture, real microphone capture, real
  audio file decoding on device, cable pull and reconnect recovery, and Quick
  Settings tile behavior from another app.

## Known limits

- One audio function per device is assumed: the first UAC2 AudioControl
  interface is used for clock requests.
- Implicit feedback (a data IN endpoint used as the clock) is not supported.
  Such a device plays at the nominal rate with ring-fill drift compensation.
- Apps that opt out of Android playback capture (including Spotify) stay silent
  when using Phone Audio. Use Audio File or Microphone as an alternative.
- Auto-start cannot automatically launch Phone Audio because Android requires an
  interactive user confirmation dialog for every `MediaProjection` session.

## Third party code

`app/src/main/cpp/third_party/libusb-1.0.30/` is libusb 1.0.30, copied unchanged
from the upstream release tarball (SHA-256
`fea36f34f9156400209595e300840767ab1a385ede1dc7ee893015aea9c6dbaf`). Only the
files for the Linux usbfs backend are included. libusb is licensed under the GNU
LGPL 2.1 (see `COPYING` there) and is built as its own shared library,
`libusb-1.0.so`.
