// Host unit tests for the descriptor parser, rate and feedback helpers, ring
// buffer and format conversion. Run with ./host-tests/run.sh.
//
// The configuration descriptors below are SYNTHETIC. They are shaped like what
// the Linux f_uac2 USB gadget function (drivers/usb/gadget/function/f_uac2.c)
// produces, because Move probably uses that gadget. That is a GUESS, not
// something read from a real Move. The app logs Move's real descriptors to
// logcat; once captured, add them here as a fixture.
#include <atomic>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <thread>
#include <vector>

#include "../app/src/main/cpp/audio_buffer.h"
#include "../app/src/main/cpp/audio_dsp.h"
#include "../app/src/main/cpp/diag_log.h"
#include "../app/src/main/cpp/uac2.h"

static int g_failures = 0;
static int g_checks = 0;
#define CHECK(cond)                                                            \
    do {                                                                       \
        ++g_checks;                                                            \
        if (!(cond)) {                                                         \
            ++g_failures;                                                      \
            std::fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); \
        }                                                                      \
    } while (0)

using Bytes = std::vector<uint8_t>;

static void add(Bytes& b, std::initializer_list<int> v) {
    for (int x : v) b.push_back(static_cast<uint8_t>(x));
}

// IDs follow the f_uac2 layout: USB_OUT_CLK_ID, USB_OUT_IT_ID, IO_IN_OT_ID and
// so on. The exact numbers are arbitrary; the parser must not care.
enum : uint8_t {
    kInClk = 1,     // clock for gadget playback (device to host)
    kOutClk = 2,    // clock for gadget capture (host to device, what we use)
    kUsbOutIt = 3,  // USB streaming input terminal for host to device
    kIoOutOt = 4,
    kIoInIt = 5,
    kUsbInOt = 6,
    kSelector = 9,
};

struct BlobOptions {
    uint8_t outInterval = 4;   // f_uac2 hs_epout bInterval (assumed)
    uint16_t outMaxPacket = 200;
    bool feedback = true;
    uint8_t subslot = 2;
    uint8_t bits = 16;
    uint8_t channels = 2;
    bool clockSelector = false;
    uint8_t clockControls = 0x03;  // host programmable frequency
};

static Bytes makeFUac2Like(const BlobOptions& o) {
    Bytes b;
    // Configuration descriptor header; wTotalLength patched at the end.
    add(b, {9, 0x02, 0, 0, 3, 1, 0, 0x80, 50});
    // Interface association: audio function, UAC2.
    add(b, {8, 0x0B, 0, 3, 0x01, 0x00, 0x20, 0});
    // Standard AudioControl interface 0.
    add(b, {9, 0x04, 0, 0, 0, 0x01, 0x01, 0x20, 0});
    const size_t acHeader = b.size();
    add(b, {9, 0x24, 0x01, 0x00, 0x02, 0x08, 0, 0, 0x00});
    // Clock sources.
    add(b, {8, 0x24, 0x0A, kInClk, 0x01, o.clockControls, 0, 0});
    add(b, {8, 0x24, 0x0A, kOutClk, 0x01, o.clockControls, 0, 0});
    uint8_t itClock = kOutClk;
    if (o.clockSelector) {
        // Selector with two pins: pin 1 = in clock, pin 2 = out clock.
        add(b, {9, 0x24, 0x0B, kSelector, 2, kInClk, kOutClk, 0x03, 0});
        itClock = kSelector;
    }
    // USB streaming input terminal (host to device).
    add(b, {17, 0x24, 0x02, kUsbOutIt, 0x01, 0x01, 0, itClock, o.channels, 0x03, 0, 0, 0, 0, 0, 0, 0});
    // Output terminal on the device side.
    add(b, {12, 0x24, 0x03, kIoOutOt, 0x00, 0x03, 0, kUsbOutIt, kOutClk, 0, 0, 0});
    // Device to host path.
    add(b, {17, 0x24, 0x02, kIoInIt, 0x00, 0x02, 0, kInClk, 2, 0x03, 0, 0, 0, 0, 0, 0, 0});
    add(b, {12, 0x24, 0x03, kUsbInOt, 0x01, 0x01, 0, kIoInIt, kInClk, 0, 0, 0});
    const size_t acTotal = b.size() - acHeader;
    b[acHeader + 6] = static_cast<uint8_t>(acTotal);
    b[acHeader + 7] = static_cast<uint8_t>(acTotal >> 8);

    // AudioStreaming interface 1 (host to device): alt 0 zero bandwidth, alt 1 streaming.
    add(b, {9, 0x04, 1, 0, 0, 0x01, 0x02, 0x20, 0});
    add(b, {9, 0x04, 1, 1, o.feedback ? 2 : 1, 0x01, 0x02, 0x20, 0});
    add(b, {16, 0x24, 0x01, kUsbOutIt, 0, 0x01, 0x01, 0, 0, 0, o.channels, 0x03, 0, 0, 0, 0});
    add(b, {6, 0x24, 0x02, 0x01, o.subslot, o.bits});
    add(b, {7, 0x05, 0x01, 0x05, o.outMaxPacket & 0xFF, o.outMaxPacket >> 8, o.outInterval});
    add(b, {8, 0x25, 0x01, 0, 0, 0, 0, 0});
    if (o.feedback) add(b, {7, 0x05, 0x81, 0x11, 4, 0, 4});

    // AudioStreaming interface 2 (device to host). Must not be picked.
    add(b, {9, 0x04, 2, 0, 0, 0x01, 0x02, 0x20, 0});
    add(b, {9, 0x04, 2, 1, 1, 0x01, 0x02, 0x20, 0});
    add(b, {16, 0x24, 0x01, kUsbInOt, 0, 0x01, 0x01, 0, 0, 0, 2, 0x03, 0, 0, 0, 0});
    add(b, {6, 0x24, 0x02, 0x01, 2, 16});
    add(b, {7, 0x05, 0x82, 0x05, 200, 0, 4});
    add(b, {8, 0x25, 0x01, 0, 0, 0, 0, 0});

    b[2] = static_cast<uint8_t>(b.size());
    b[3] = static_cast<uint8_t>(b.size() >> 8);
    return b;
}

static void testFUac2Like() {
    Bytes blob = makeFUac2Like({});
    uac2::ConfigInfo cfg;
    std::string err;
    CHECK(uac2::parseConfig(blob.data(), blob.size(), cfg, &err));
    CHECK(cfg.controlInterface == 0);
    CHECK(cfg.streamingAlts.size() == 4);
    CHECK(cfg.clocks.size() == 2);
    CHECK(cfg.terminals.size() == 4);

    const uac2::AltSetting* alt = uac2::choosePlaybackAlt(cfg);
    CHECK(alt != nullptr);
    if (!alt) return;
    CHECK(alt->interfaceNumber == 1);
    CHECK(alt->alternateSetting == 1);
    CHECK(alt->channels == 2);
    CHECK(alt->subslotSize == 2);
    CHECK(alt->bitResolution == 16);
    CHECK(alt->terminalLink == kUsbOutIt);
    CHECK(alt->dataOut() && alt->dataOut()->address == 0x01);
    CHECK(alt->dataOut() && alt->dataOut()->syncType() == 1);
    CHECK(alt->feedbackIn() && alt->feedbackIn()->address == 0x81);

    std::string path;
    CHECK(uac2::resolveClockSource(cfg, alt->terminalLink, nullptr, &path) == kOutClk);
}

static void testNoFeedbackAndHighBandwidth() {
    BlobOptions o;
    o.feedback = false;
    o.outInterval = 1;
    o.outMaxPacket = 0x0800 | 48;  // one additional transaction: 2 x 48 bytes
    Bytes blob = makeFUac2Like(o);
    uac2::ConfigInfo cfg;
    CHECK(uac2::parseConfig(blob.data(), blob.size(), cfg, nullptr));
    const uac2::AltSetting* alt = uac2::choosePlaybackAlt(cfg);
    CHECK(alt && alt->feedbackIn() == nullptr);
    CHECK(alt && alt->dataOut()->bytesPerInterval() == 96);
}

static void testClockSelector() {
    BlobOptions o;
    o.clockSelector = true;
    Bytes blob = makeFUac2Like(o);
    uac2::ConfigInfo cfg;
    CHECK(uac2::parseConfig(blob.data(), blob.size(), cfg, nullptr));
    CHECK(cfg.clocks.size() == 3);
    std::string path;
    // Default pin 1 leads to the in clock; the device says pin 2.
    CHECK(uac2::resolveClockSource(cfg, kUsbOutIt, nullptr, &path) == kInClk);
    CHECK(uac2::resolveClockSource(cfg, kUsbOutIt, [](uint8_t) { return 2; }, &path) == kOutClk);
    CHECK(path.find("selector") != std::string::npos);
}

static void testFormatPreference() {
    BlobOptions o;
    o.subslot = 4;
    o.bits = 24;
    o.channels = 4;
    Bytes blob = makeFUac2Like(o);
    uac2::ConfigInfo cfg;
    CHECK(uac2::parseConfig(blob.data(), blob.size(), cfg, nullptr));
    const uac2::AltSetting* alt = uac2::choosePlaybackAlt(cfg);
    CHECK(alt && alt->channels == 4 && alt->subslotSize == 4 && alt->bitResolution == 24);
}

static void testMalformed() {
    Bytes blob = makeFUac2Like({});
    uac2::ConfigInfo cfg;
    std::string err;
    Bytes bad = blob;
    bad[9 + 8] = 200;  // AudioControl interface length runs past the end
    CHECK(!uac2::parseConfig(bad.data(), bad.size(), cfg, &err));
    CHECK(!err.empty());
    Bytes truncated(blob.begin(), blob.begin() + 20);
    CHECK(!uac2::parseConfig(truncated.data(), truncated.size(), cfg, &err));
    const uint8_t notConfig[9] = {9, 0x01, 9, 0, 0, 0, 0, 0, 0};
    CHECK(!uac2::parseConfig(notConfig, sizeof notConfig, cfg, &err));
}

static Bytes rangeBlob(std::initializer_list<uac2::RateRange> ranges) {
    Bytes b;
    add(b, {static_cast<int>(ranges.size()), 0});
    for (const auto& r : ranges)
        for (uint32_t v : {r.min, r.max, r.res})
            add(b, {static_cast<int>(v & 0xFF), static_cast<int>((v >> 8) & 0xFF),
                    static_cast<int>((v >> 16) & 0xFF), static_cast<int>(v >> 24)});
    return b;
}

static void testRates() {
    std::vector<uac2::RateRange> r;
    Bytes b = rangeBlob({{44100, 44100, 0}, {48000, 48000, 0}});
    CHECK(uac2::parseRangeResponse(b.data(), b.size(), r));
    CHECK(r.size() == 2);
    CHECK(uac2::chooseRate(r) == 48000);

    b = rangeBlob({{44100, 44100, 0}});
    CHECK(uac2::parseRangeResponse(b.data(), b.size(), r));
    CHECK(uac2::chooseRate(r) == 44100);

    b = rangeBlob({{8000, 96000, 1}});
    CHECK(uac2::parseRangeResponse(b.data(), b.size(), r));
    CHECK(uac2::chooseRate(r) == 48000);

    b = rangeBlob({{96000, 96000, 0}});
    CHECK(uac2::parseRangeResponse(b.data(), b.size(), r));
    CHECK(uac2::chooseRate(r) == 0);

    b = rangeBlob({{48000, 48000, 0}});
    CHECK(!uac2::parseRangeResponse(b.data(), b.size() - 1, r));
}

static void testTiming() {
    CHECK(uac2::intervalMicros(1, true) == 125.0);
    CHECK(uac2::intervalMicros(4, true) == 1000.0);
    CHECK(uac2::intervalMicros(1, false) == 1000.0);

    // 44.1 kHz at one packet per microframe: exactly 44100 frames per 8000 packets.
    uac2::PacketClock c;
    long total = 0;
    int lo = 99, hi = 0;
    for (int i = 0; i < 8000; ++i) {
        int n = c.next(44100.0 / 8000.0, 100);
        total += n;
        lo = n < lo ? n : lo;
        hi = n > hi ? n : hi;
    }
    CHECK(total == 44100 || total == 44099);
    CHECK(lo == 5 && hi == 6);
    uac2::PacketClock c2;
    CHECK(c2.next(10.0, 7) == 7);  // clamped to the endpoint maximum
}

static void testFeedback() {
    double v = 0;
    int shift = 99;
    // 48 kHz at High Speed: 6 frames per microframe.
    const uint8_t q1616[4] = {0x00, 0x00, 0x06, 0x00};
    CHECK(uac2::decodeFeedback(q1616, 4, 6.0, &v, &shift));
    CHECK(v == 6.0 && shift == 0);
    // Slightly fast device: 6.0625.
    const uint8_t fast[4] = {0x00, 0x10, 0x06, 0x00};
    CHECK(uac2::decodeFeedback(fast, 4, 6.0, &v, &shift) && v == 6.0625);
    // 10.14 value sent in 4 bytes, as some devices do: needs a shift of 2.
    const uint8_t q1014in4[4] = {0x00, 0x80, 0x01, 0x00};
    CHECK(uac2::decodeFeedback(q1014in4, 4, 6.0, &v, &shift));
    CHECK(v == 6.0 && shift == 2);
    // Full Speed 10.14 in 3 bytes: 48 frames per 1 ms frame.
    const uint8_t fs[3] = {0x00, 0x00, 0x0C};
    CHECK(uac2::decodeFeedback(fs, 3, 48.0, &v, &shift) && v == 48.0);
    // Garbage is rejected.
    const uint8_t zero[4] = {0, 0, 0, 0};
    CHECK(!uac2::decodeFeedback(zero, 4, 6.0, &v, &shift));
}

static void testRing() {
    moveaudio::StereoRing ring(8);
    int16_t in[32], out[32];
    for (int i = 0; i < 32; ++i) in[i] = static_cast<int16_t>(i * 1000 - 9000);
    CHECK(ring.write(in, 6) == 6);
    CHECK(ring.fill() == 6);
    CHECK(ring.read(out, 4) == 4);
    CHECK(std::memcmp(in, out, 8 * sizeof(int16_t)) == 0);
    CHECK(ring.write(in + 12, 10) == 6);  // wraps; only 6 frames of space
    CHECK(ring.fill() == 8);
    CHECK(ring.read(out, 10) == 8);
    CHECK(out[0] == in[8] && out[3] == in[11]);  // frames 4 and 5 of the first write
    CHECK(out[4] == in[12] && out[15] == in[23]);
    CHECK(ring.fill() == 0);
    CHECK(ring.read(out, 1) == 0);
}

static void testConvert() {
    const int16_t in[4] = {0x1234, -2, 0x7FFF, -32768};
    uint8_t out[64];

    moveaudio::OutFormat s16{2, 2};
    moveaudio::convertFrames(in, 2, s16, out);
    const uint8_t want16[] = {0x34, 0x12, 0xFE, 0xFF, 0xFF, 0x7F, 0x00, 0x80};
    CHECK(std::memcmp(out, want16, sizeof want16) == 0);

    // 24 bit in 3 byte subslots, 4 channels: stereo on 1 and 2, zeros on 3 and 4.
    moveaudio::OutFormat s24{4, 3};
    moveaudio::convertFrames(in, 1, s24, out);
    const uint8_t want24[] = {0x00, 0x34, 0x12, 0x00, 0xFE, 0xFF, 0, 0, 0, 0, 0, 0};
    CHECK(std::memcmp(out, want24, sizeof want24) == 0);

    // 24 bit in 3 byte subslots, 2 channels (fast path).
    moveaudio::OutFormat s24Stereo{2, 3};
    moveaudio::convertFrames(in, 2, s24Stereo, out);
    const uint8_t want24Stereo[] = {0x00, 0x34, 0x12, 0x00, 0xFE, 0xFF,
                                    0x00, 0xFF, 0x7F, 0x00, 0x00, 0x80};
    CHECK(std::memcmp(out, want24Stereo, sizeof want24Stereo) == 0);

    // 32 bit subslots.
    moveaudio::OutFormat s32{2, 4};
    moveaudio::convertFrames(in, 1, s32, out);
    const uint8_t want32[] = {0, 0, 0x34, 0x12, 0, 0, 0xFE, 0xFF};
    CHECK(std::memcmp(out, want32, sizeof want32) == 0);

    // Mono gets the average.
    const int16_t lr[2] = {1000, 3000};
    moveaudio::OutFormat mono{1, 2};
    moveaudio::convertFrames(lr, 1, mono, out);
    CHECK(out[0] == (2000 & 0xFF) && out[1] == (2000 >> 8));
}

static void testLatencyProfiles() {
    auto low = moveaudio::latencyConfigFor(moveaudio::LatencyProfile::Low);
    auto norm = moveaudio::latencyConfigFor(moveaudio::LatencyProfile::Normal);
    auto safe = moveaudio::latencyConfigFor(moveaudio::LatencyProfile::Safe);
    CHECK(low.ringCapacityFrames == 4096 && low.targetFillMs == 20 && low.outTransfers == 4);
    CHECK(norm.ringCapacityFrames == 8192 && norm.targetFillMs == 40 && norm.outTransfers == 6);
    CHECK(safe.ringCapacityFrames == 16384 && safe.targetFillMs == 80 && safe.outTransfers == 8);
    CHECK(low.targetFillFrames(48000) == 960);
    CHECK(norm.targetFillFrames(48000) == 1920);
    CHECK(safe.targetFillFrames(48000) == 3840);
    // Clamps cleanly for extreme sample rates.
    CHECK(low.targetFillFrames(384000) == low.ringCapacityFrames / 2);
}

static void testGainMonoAndMeter() {
    moveaudio::GainAndMeterProcessor dsp;
    dsp.setGainLinear(1.0f);
    dsp.setMono(false);
    dsp.reset();

    int16_t in[8] = {1000, -2000, 16384, -16384, 0, 0, 500, 500};
    int16_t out[8] = {};
    dsp.process(in, out, 4);
    CHECK(std::memcmp(in, out, sizeof in) == 0);

    int peakL = 0, peakR = 0;
    bool clipped = false;
    dsp.consumeMeter(peakL, peakR, clipped);
    CHECK(peakL == 5000 && peakR == 5000 && !clipped);

    // Second consume should read zero after reset.
    dsp.consumeMeter(peakL, peakR, clipped);
    CHECK(peakL == 0 && peakR == 0 && !clipped);

    // Mono fold averages L and R.
    dsp.setMono(true);
    int16_t stereo[4] = {4000, 0, -2000, 6000};
    dsp.process(stereo, out, 2);
    CHECK(out[0] == 2000 && out[1] == 2000);
    CHECK(out[2] == 2000 && out[3] == 2000);

    // Gain boost to 2x triggers clipping on full-scale signal.
    dsp.setMono(false);
    dsp.setGainLinear(2.0f);
    dsp.reset();
    int16_t hot[4] = {20000, -20000, 20000, -20000};
    dsp.process(hot, out, 2);
    CHECK(out[0] == 32767 && out[1] == -32768);
    dsp.consumeMeter(peakL, peakR, clipped);
    CHECK(clipped && peakL >= 9999 && peakR == 10000);
}

static void testDriftResamplerConvergence() {
    // Simulate +200 ppm producer clock drift (producer runs faster than consumer)
    // over 12 seconds at 48 kHz with a Normal ring (8192 cap, target 1920).
    // Without drift compensation, +200 ppm over 12 s adds 115 frames/sec -> ~1380 frames
    // and would eventually overflow; with PI Hermite resampling, fill stays locked near target.
    for (double ppm : {200.0, -200.0}) {
        moveaudio::StereoRing ring(8192);
        moveaudio::DriftResampler resampler;
        const uint32_t target = 1920;
        resampler.reset(target);

        // Pre-fill ring to target with a 440 Hz sine.
        double phase = 0.0;
        const double step = 2.0 * 3.14159265358979323846 * 440.0 / 48000.0;
        auto pushSine = [&](int n) -> int {
            std::vector<int16_t> buf(static_cast<size_t>(n) * 2);
            for (int i = 0; i < n; ++i) {
                const int16_t v = static_cast<int16_t>(std::sin(phase) * 16000.0);
                buf[2 * i] = v;
                buf[2 * i + 1] = static_cast<int16_t>(-v);
                phase += step;
            }
            return static_cast<int>(ring.write(buf.data(), static_cast<uint32_t>(n)));
        };
        CHECK(pushSine(static_cast<int>(target)) == static_cast<int>(target));

        double prodAcc = 0.0;
        const double prodPerMs = 48.0 * (1.0 + ppm / 1e6);
        int16_t out[48 * 2];
        int underruns = 0;
        int overruns = 0;

        // Run 15,000 ms (15 seconds).
        for (int ms = 0; ms < 15000; ++ms) {
            prodAcc += prodPerMs;
            const int toPush = static_cast<int>(prodAcc);
            prodAcc -= toPush;
            const int wrote = pushSine(toPush);
            if (wrote < toPush) overruns += (toPush - wrote);

            resampler.updateControl(ring.fill(), 0.001);
            const int got = resampler.pull(ring, out, 48);
            if (got < 48) ++underruns;
        }
        CHECK(underruns == 0);
        CHECK(overruns == 0);
        const int fillDiff = std::abs(static_cast<int>(ring.fill()) - static_cast<int>(target));
        CHECK(fillDiff < 250);
        const int64_t estPpm = resampler.driftPpm();
        CHECK(std::abs(estPpm - static_cast<int64_t>(ppm)) < 80);
    }
}

static void testFeedbackTracker() {
    moveaudio::FeedbackTracker fb;
    fb.reset(48.0);
    CHECK(!fb.isActive(100));
    CHECK(fb.framesPerPacket(100) == 48.0);

    // Initial lock.
    CHECK(fb.push(48.04, 100));
    CHECK(fb.isActive(100));
    CHECK(std::fabs(fb.framesPerPacket(100) - 48.04) < 1e-6);

    // EMA smooths toward 48.00.
    CHECK(fb.push(48.00, 110));
    CHECK(std::fabs(fb.framesPerPacket(110) - 48.03) < 1e-6);

    // Single-packet spike > 2% away is rejected.
    CHECK(!fb.push(52.0, 120));
    CHECK(fb.rejectedCount() == 1);
    CHECK(std::fabs(fb.framesPerPacket(120) - 48.03) < 1e-6);

    // Three consecutive packets at a new valid rate (50.0) re-lock.
    CHECK(!fb.push(50.0, 130));
    CHECK(!fb.push(50.0, 140));
    CHECK(fb.push(50.0, 150));
    CHECK(std::fabs(fb.framesPerPacket(150) - 50.0) < 1e-6);

    // Stale after > 500 ms -> falls back to nominal.
    CHECK(!fb.isActive(700));
    CHECK(fb.framesPerPacket(700) == 48.0);
}

// Regression for the ring reset/resize race: Java producer threads call
// MoveStreamer::write() while setLatencyProfile(), start() and stop() clear or
// resize the ring and reset the DSP state. This mirrors those paths with the
// same pieces MoveStreamer uses (StereoRing, WriterGate, GainAndMeterProcessor).
// The main thread plays the resetter and the consumer, as it does in the app,
// where the event thread is stopped before a reset. Run it under
// SANITIZE=thread ./host-tests/run.sh to check for data races.
static void testConcurrentResetsAndWrites() {
    using moveaudio::StereoRing;
    using moveaudio::WriterGate;
    constexpr uint32_t kCaps[] = {4096, 8192, 16384};
    StereoRing ring(8192, 16384);  // allocated once at the largest profile
    WriterGate gate;
    moveaudio::GainAndMeterProcessor dsp;
    dsp.setGainLinear(1.0f);
    dsp.setMono(false);
    dsp.reset();
    CHECK(ring.maxCapacity() == 16384);

    std::atomic<bool> stopWriter{false};
    std::atomic<long> accepted{0};     // frames the ring took
    std::atomic<long> dropped{0};      // write() calls the gate turned away
    std::atomic<long> overCount{0};    // a write reported more frames than requested
    std::atomic<long> calls{0};

    // Same shape as MoveStreamer::write(): gate, 256 frame chunks, DSP, ring.
    std::thread writer([&] {
        constexpr int kChunk = 256;
        int16_t in[kChunk * 2];
        int16_t processed[kChunk * 2];
        uint32_t seq = 0;
        while (!stopWriter.load(std::memory_order_relaxed)) {
            for (int i = 0; i < kChunk; ++i) {
                // Right is the bitwise inverse of left, so a torn frame is detectable.
                const int16_t l = static_cast<int16_t>(seq++ & 0xFFFF);
                in[2 * i] = l;
                in[2 * i + 1] = static_cast<int16_t>(~l);
            }
            calls.fetch_add(1, std::memory_order_relaxed);
            if (!gate.enter()) {
                dropped.fetch_add(1, std::memory_order_relaxed);
                std::this_thread::yield();
                continue;
            }
            dsp.process(in, processed, kChunk);
            const int n = static_cast<int>(ring.write(processed, kChunk));
            gate.leave();
            if (n < 0 || n > kChunk) overCount.fetch_add(1, std::memory_order_relaxed);
            accepted.fetch_add(n, std::memory_order_relaxed);
            if (n < kChunk) std::this_thread::yield();  // ring full; let the consumer catch up
        }
    });

    long tornFrames = 0;
    long overCapacity = 0;
    long badAfterReset = 0;
    long drained = 0;
    int16_t out[512 * 2];
    for (int iter = 0; iter < 3000; ++iter) {
        const uint32_t cap = kCaps[iter % 3];
        switch (iter % 3) {
            case 0: {  // setLatencyProfile() while stopped: resize and clear
                WriterGate::Quiesce q(gate);
                ring.reset(cap);
                dsp.reset();
                CHECK(ring.fill() == 0);
                if (ring.capacity() != cap || ring.fill() != 0) ++badAfterReset;
                break;
            }
            case 1: {  // start(): clear and reset DSP
                WriterGate::Quiesce q(gate);
                ring.reset(cap);
                dsp.reset();
                if (ring.fill() != 0) ++badAfterReset;
                break;
            }
            default: {  // stop(): clear only
                WriterGate::Quiesce q(gate);
                ring.clear();
                dsp.reset();
                if (ring.fill() != 0) ++badAfterReset;
                break;
            }
        }
        // Consume what the producer wrote since the reset, as the event thread would.
        for (int pass = 0; pass < 4; ++pass) {
            if (ring.fill() > ring.capacity()) ++overCapacity;
            const uint32_t n = ring.read(out, 512);
            drained += n;
            for (uint32_t i = 0; i < n; ++i)
                if (out[2 * i + 1] != static_cast<int16_t>(~out[2 * i])) ++tornFrames;
            if (n == 0) std::this_thread::yield();
        }
    }
    stopWriter.store(true);
    writer.join();

    CHECK(badAfterReset == 0);
    CHECK(overCapacity == 0);
    CHECK(tornFrames == 0);
    CHECK(overCount.load() == 0);
    CHECK(calls.load() > 0 && accepted.load() > 0 && drained > 0);
    // After the writer is gone the ring must still honour its capacity.
    CHECK(ring.fill() <= ring.capacity());
    CHECK(ring.capacity() == 4096 || ring.capacity() == 8192 || ring.capacity() == 16384);
    std::printf("  concurrent resets: %ld writes accepted, %ld calls gated, %ld frames drained\n",
                accepted.load(), dropped.load(), drained);
}

static void testRingCapacityIsFixed() {
    moveaudio::StereoRing ring(4096, 16384);
    CHECK(ring.capacity() == 4096 && ring.maxCapacity() == 16384);
    ring.reset(16384);
    CHECK(ring.capacity() == 16384);
    ring.reset(1u << 20);  // above the allocation: clamped, never grown
    CHECK(ring.capacity() == 16384 && ring.maxCapacity() == 16384);
    ring.reset(8192);
    CHECK(ring.capacity() == 8192 && ring.fill() == 0);
    int16_t in[2 * 9000] = {};
    CHECK(ring.write(in, 9000) == 8192);  // never accepts more than the capacity
    CHECK(moveaudio::maxRingCapacityFrames() == 16384);
}

static void testDiagLog() {
    auto& log = moveaudio::DiagLog::instance();
    log.clear();
    log.append('I', "hello %d", 42);
    log.append('W', "warn %s", "test");
    const std::string dump = log.dump();
    CHECK(dump.find("I/native: hello 42") != std::string::npos);
    CHECK(dump.find("W/native: warn test") != std::string::npos);
    log.clear();
    CHECK(log.dump().empty());
}

int main() {
    testFUac2Like();
    testNoFeedbackAndHighBandwidth();
    testClockSelector();
    testFormatPreference();
    testMalformed();
    testRates();
    testTiming();
    testFeedback();
    testRing();
    testConvert();
    testLatencyProfiles();
    testGainMonoAndMeter();
    testDriftResamplerConvergence();
    testRingCapacityIsFixed();
    testConcurrentResetsAndWrites();
    testFeedbackTracker();
    testDiagLog();
    std::printf("%d checks, %d failures\n", g_checks, g_failures);
    return g_failures == 0 ? 0 : 1;
}
