// Host unit tests for the descriptor parser, rate and feedback helpers, ring
// buffer and format conversion. Run with ./host-tests/run.sh.
//
// The configuration descriptors below are SYNTHETIC. They are shaped like what
// the Linux f_uac2 USB gadget function (drivers/usb/gadget/function/f_uac2.c)
// produces, because Move probably uses that gadget. That is a GUESS, not
// something read from a real Move. The app logs Move's real descriptors to
// logcat; once captured, add them here as a fixture.
#include <cstdio>
#include <cstring>
#include <vector>

#include "../app/src/main/cpp/audio_buffer.h"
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
    std::printf("%d checks, %d failures\n", g_checks, g_failures);
    return g_failures == 0 ? 0 : 1;
}
