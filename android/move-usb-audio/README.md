# Move USB Audio (Android)

A small Android app that sends audio from a phone to an Ableton Move over
USB-C, so Move can sample it. It is a proof of concept. It is separate from
the Python MCP server in this repository and shares no code with it.

Status: built and unit tested on a Mac. **Not yet run on a phone or a Move.**
See "What has been tested" below.

## Why it exists

Move (firmware 1.3 and later) can sample audio over USB-C. In standalone mode
it acts as a USB Audio Class 2.0 (UAC2) device and the phone is the USB host.
Ableton says most Android phones cannot send it audio, because Android's audio
stack does not route output to it.

This app does not use Android's audio stack. It takes the USB device through
Android's USB host API, hands the file descriptor to native code, and streams
isochronous audio to Move with libusb. USB Audio Player PRO does something
similar, which suggests the approach can work.

Move needs a High Speed USB host. The app logs the link speed it sees.

## How it works

1. `MoveEngine.kt` looks for any USB device with an AudioStreaming interface
   (class 0x01, subclass 0x02, protocol 0x20) that has an isochronous OUT
   endpoint. It does not look for Move's vendor or product ID. It asks for
   USB permission, opens a `UsbDeviceConnection`, claims every audio interface
   with `force = true` (this detaches the kernel's `snd-usb-audio` driver),
   and passes the file descriptor to native code.
2. `move_streamer.cpp` starts libusb with `LIBUSB_OPTION_NO_DEVICE_DISCOVERY`
   and wraps the descriptor with `libusb_wrap_sys_device`.
3. It reads the raw configuration descriptor from the device and parses it in
   `uac2.cpp`. Nothing about Move is hardcoded. The parser finds the
   AudioControl interface, the AudioStreaming alternate setting with a PCM
   isochronous OUT endpoint, its channel count, subslot size and bit depth,
   the clock source (following clock selectors and multipliers), and any
   explicit feedback IN endpoint. The raw bytes and the parsed result are
   written to logcat.
4. It asks the clock source for its supported rates with a RANGE request,
   picks 48 kHz, then 44.1 kHz, and sets it with SET_CUR. It reads the rate
   back with GET_CUR and uses what the device reports.
5. On start it selects the streaming alternate setting and keeps 8 isochronous
   OUT transfers in flight. A dedicated event thread runs libusb's event loop.
   Each transfer holds about 1 ms of packets, worked out from the endpoint's
   bInterval (at High Speed, one packet every 2^(bInterval-1) x 125 us).
6. If the device has a feedback endpoint, its value (16.16 frames per
   microframe at High Speed) decides how many frames go in each packet. If not,
   a fractional accumulator spreads the nominal rate over packets (for
   example 44.1 kHz at 8000 packets per second alternates 5 and 6 frames).
7. A lock free single producer, single consumer ring of 16 bit stereo frames
   sits between Java and native code. When it runs dry the packet is padded
   with silence and counted as an underrun. Samples are converted to the
   device's format: stereo goes on the first two channels and the rest are
   zero.

There are two sources:

- **Test tone**: a 440 Hz sine written by a Kotlin thread. Use it first to
  check the driver on its own. It runs only while the app is in front.
- **System audio capture**: `CaptureService` is a foreground service of type
  `mediaProjection`. It uses `AudioPlaybackCaptureConfiguration` and records
  at the device's sample rate, so Android does any resampling. It needs the
  RECORD_AUDIO permission and the screen capture consent. Pick "Entire
  screen" if Android asks.

**Apps that block playback capture stay silent.** Spotify is one. Android only
captures apps that allow it. By Android's rules, an app that targets
Android 10 or later allows capture of media and game audio unless it opts out,
so most apps work, but check each app you want to sample.

## Build

You need JDK 17, the Android SDK with platform 37, and NDK 29.0.14206865.
Gradle and CMake versions are pinned in the build files, and the Gradle
wrapper downloads Gradle itself.

```bash
cd android/move-usb-audio
export ANDROID_HOME=/path/to/android/sdk
./gradlew assembleDebug
```

The APK is `app/build/outputs/apk/debug/app-debug.apk`. It is built for
arm64-v8a only, which covers the Pixel 8 Pro.

## Install and run

```bash
adb install -r app/build/outputs/apk/debug/app-debug.apk
```

1. Put Move in standalone mode and connect it to the phone with a USB-C cable
   that carries data.
2. Open Move USB Audio. Android may offer to open the app when Move is
   plugged in; accept, and tick "always" if you like.
3. Tap **Connect** and grant USB permission. The screen shows the parsed
   format, rate and whether feedback is in use.
4. Tap **Start test tone**. Move should hear a 440 Hz tone on its USB input.
5. Tap **Stop test tone**, then **Start system audio capture**, accept the
   prompts, and play something in another app.

## Logs

Everything the app logs uses the tag `MoveUsbAudio`. libusb's own warnings use
the tag `libusb`.

```bash
adb logcat -s MoveUsbAudio:V libusb:V
```

After **Connect**, the log has the device and link speed, the raw
configuration descriptor in hex, the parsed descriptors, the clock path, the
RANGE response, the rate set, and the first feedback values. Please save that
log from a real Move. It is what turns the synthetic test fixture into a real
one.

## Host unit tests

The descriptor parser, rate and feedback helpers, ring buffer and format
conversion are plain C++ and are tested on the computer:

```bash
./host-tests/run.sh
```

The test descriptors are synthetic. They are shaped like what the Linux
`f_uac2` USB gadget function produces, because Move probably uses that gadget.
That is a guess and has not been checked against a real Move.

## What has been tested

- The APK builds (AGP 9.5.1, Gradle 9.9.2, compileSdk and targetSdk 37,
  minSdk 29).
- The host unit tests pass, with AddressSanitizer and UndefinedBehaviorSanitizer.
- **Not tested on a phone or on Move.** No device was connected while this was
  written, so the USB permission flow, kernel driver detach, rate setting,
  isochronous streaming, feedback handling and playback capture are all
  unverified.

## Known limits

- One audio function per device is assumed: the first UAC2 AudioControl
  interface is used for clock requests.
- Implicit feedback (a data IN endpoint used as the clock) is not supported.
  Such a device would play at the nominal rate.
- The phone's capture clock and Move's clock drift apart. The ring absorbs
  this for a while; after that the app either drops frames (counted as
  overruns) or pads with silence (counted as underruns). There is no
  resampling to correct drift.
- The test tone does not run in a foreground service, so it stops when the app
  goes to the background.

## Third party code

`app/src/main/cpp/third_party/libusb-1.0.30/` is libusb 1.0.30, copied
unchanged from the upstream release tarball (SHA-256
`fea36f34f9156400209595e300840767ab1a385ede1dc7ee893015aea9c6dbaf`). Only the
files for the Linux usbfs backend are included. libusb is licensed under the
GNU LGPL 2.1 (see `COPYING` there) and is built as its own shared library,
`libusb-1.0.so`.
