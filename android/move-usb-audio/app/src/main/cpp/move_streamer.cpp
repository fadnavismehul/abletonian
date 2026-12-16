#include "move_streamer.h"

#include <pthread.h>
#include <sys/resource.h>
#include <unistd.h>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdlib>
#include <cstring>
#include <sstream>

#include "libusb.h"
#include "log.h"

namespace moveaudio {
namespace {

constexpr int kFeedbackTransfers = 2;
constexpr unsigned kControlTimeoutMs = 1000;
constexpr uint8_t kReqTypeClassIfaceIn = 0xA1;   // device to host, class, interface
constexpr uint8_t kReqTypeClassIfaceOut = 0x21;  // host to device, class, interface
constexpr int64_t kMaxPreRollWaitMs = 120;

void logLines(const std::string& text) {
    std::istringstream in(text);
    std::string line;
    while (std::getline(in, line)) LOGI("%s", line.c_str());
}

const char* speedName(int s) {
    switch (s) {
        case LIBUSB_SPEED_LOW: return "low (1.5 Mbit/s)";
        case LIBUSB_SPEED_FULL: return "full (12 Mbit/s)";
        case LIBUSB_SPEED_HIGH: return "high (480 Mbit/s)";
        case LIBUSB_SPEED_SUPER: return "super (5 Gbit/s)";
        case LIBUSB_SPEED_SUPER_PLUS: return "super plus (10 Gbit/s)";
        default: return "unknown";
    }
}

const char* latencyName(LatencyProfile p) {
    switch (p) {
        case LatencyProfile::Low: return "low";
        case LatencyProfile::Safe: return "safe";
        case LatencyProfile::Normal:
        default: return "normal";
    }
}

uint32_t le32(const uint8_t* p) {
    return p[0] | (p[1] << 8) | (p[2] << 16) | (static_cast<uint32_t>(p[3]) << 24);
}

// Allocation-free hex formatter for real-time callbacks.
void formatHexStack(const uint8_t* data, int len, char* dst, size_t dstSize) {
    static constexpr char kDigits[] = "0123456789abcdef";
    size_t pos = 0;
    for (int i = 0; i < len && pos + 3 < dstSize; ++i) {
        if (i > 0) dst[pos++] = ' ';
        dst[pos++] = kDigits[data[i] >> 4];
        dst[pos++] = kDigits[data[i] & 0x0F];
    }
    if (dstSize > 0) dst[pos] = '\0';
}

}  // namespace

MoveStreamer::MoveStreamer()
    : latencyCfg_(latencyConfigFor(LatencyProfile::Normal)),
      ring_(latencyCfg_.ringCapacityFrames, maxRingCapacityFrames()) {}

MoveStreamer::~MoveStreamer() { close(); }

int64_t MoveStreamer::steadyNowMs() {
    const auto now = std::chrono::steady_clock::now().time_since_epoch();
    return std::chrono::duration_cast<std::chrono::milliseconds>(now).count();
}

void MoveStreamer::fail(const std::string& msg) {
    error_ = msg;
    LOGE("%s", msg.c_str());
}

std::string MoveStreamer::info() const {
    std::lock_guard<std::mutex> l(mu_);
    return info_;
}

std::string MoveStreamer::lastError() const {
    std::lock_guard<std::mutex> l(mu_);
    return error_;
}

void MoveStreamer::setLatencyProfile(LatencyProfile profile) {
    std::lock_guard<std::mutex> l(mu_);
    latencyProfile_ = profile;
    latencyCfg_ = latencyConfigFor(profile);
    const uint32_t target = latencyCfg_.targetFillFrames(rate_);
    targetFillFrames_.store(target, std::memory_order_relaxed);
    if (!running_.load()) {
        WriterGate::Quiesce quiesce(writerGate_);
        ring_.reset(latencyCfg_.ringCapacityFrames);
    }
    LOGI("latency profile set to %s (ring=%u frames, target=%u ms / %u frames, transfers=%d)",
         latencyName(profile), latencyCfg_.ringCapacityFrames, latencyCfg_.targetFillMs, target,
         latencyCfg_.outTransfers);
}

void MoveStreamer::releaseHandleLocked() {
    if (handle_) {
        for (int iface : claimed_) libusb_release_interface(handle_, iface);
        claimed_.clear();
        // For a wrapped device this does not close the fd; Java owns it.
        libusb_close(handle_);
        handle_ = nullptr;
    }
    if (ctx_) {
        libusb_exit(ctx_);
        ctx_ = nullptr;
    }
    rate_ = 0;
}

bool MoveStreamer::readConfigDescriptor(std::vector<uint8_t>& raw) {
    libusb_device* dev = libusb_get_device(handle_);
    int active = 0;
    int r = libusb_get_configuration(handle_, &active);
    if (r != 0) LOGW("libusb_get_configuration failed: %s", libusb_error_name(r));
    libusb_device_descriptor dd{};
    libusb_get_device_descriptor(dev, &dd);
    int index = 0;
    for (int i = 0; i < dd.bNumConfigurations; ++i) {
        libusb_config_descriptor* c = nullptr;
        if (libusb_get_config_descriptor(dev, i, &c) == 0) {
            if (c->bConfigurationValue == active) index = i;
            libusb_free_config_descriptor(c);
        }
    }
    uint8_t head[9];
    r = libusb_get_descriptor(handle_, LIBUSB_DT_CONFIG, index, head, sizeof head);
    if (r < 9) {
        fail(std::string("reading configuration descriptor header failed: ") + libusb_error_name(r));
        return false;
    }
    const int total = head[2] | (head[3] << 8);
    if (total < 9) {
        fail("configuration descriptor wTotalLength is smaller than header");
        return false;
    }
    raw.resize(total);
    r = libusb_get_descriptor(handle_, LIBUSB_DT_CONFIG, index, raw.data(), total);
    if (r != total) {
        fail("reading full configuration descriptor returned " + std::to_string(r) + " of " +
             std::to_string(total) + " bytes");
        return false;
    }
    LOGI("active configuration value %d, index %d, %d bytes", active, index, total);
    return true;
}

bool MoveStreamer::claim(int iface) {
    int r = libusb_kernel_driver_active(handle_, iface);
    LOGI("interface %d kernel driver active: %d", iface, r);
    if (r == 1) {
        r = libusb_detach_kernel_driver(handle_, iface);
        LOGI("detach kernel driver from interface %d: %s", iface, libusb_error_name(r));
    }
    r = libusb_claim_interface(handle_, iface);
    if (r != 0) {
        fail("claiming interface " + std::to_string(iface) + " failed: " + libusb_error_name(r));
        return false;
    }
    claimed_.push_back(iface);
    LOGI("claimed interface %d", iface);
    return true;
}

bool MoveStreamer::configureRate() {
    const uint16_t wIndex = static_cast<uint16_t>((clockId_ << 8) | cfg_.controlInterface);
    const uint16_t wValue = static_cast<uint16_t>(uac2::kCsSamFreqControl << 8);

    std::vector<uac2::RateRange> ranges;
    uint8_t buf[2 + 12 * 32] = {};
    int r = libusb_control_transfer(handle_, kReqTypeClassIfaceIn, uac2::kRequestRange, wValue, wIndex,
                                    buf, 2, kControlTimeoutMs);
    if (r == 2) {
        int n = buf[0] | (buf[1] << 8);
        if (n > 32) n = 32;
        const int want = 2 + 12 * n;
        r = libusb_control_transfer(handle_, kReqTypeClassIfaceIn, uac2::kRequestRange, wValue, wIndex,
                                    buf, static_cast<uint16_t>(want), kControlTimeoutMs);
        LOGI("RANGE sampling frequency (clock %d): %d bytes: %s", clockId_, r,
             r > 0 ? uac2::hex(buf, r).c_str() : libusb_error_name(r));
        if (r > 0) uac2::parseRangeResponse(buf, r, ranges);
    } else {
        LOGW("RANGE request on clock %d failed: %s", clockId_, r < 0 ? libusb_error_name(r) : "short");
    }
    for (const auto& rr : ranges) LOGI("  supported rate range min=%u max=%u res=%u", rr.min, rr.max, rr.res);

    uint8_t cur[4] = {};
    r = libusb_control_transfer(handle_, kReqTypeClassIfaceIn, uac2::kRequestCur, wValue, wIndex, cur, 4,
                                kControlTimeoutMs);
    const uint32_t current = r == 4 ? le32(cur) : 0;
    LOGI("GET_CUR sampling frequency before set: %u (%s)", current, r == 4 ? "ok" : libusb_error_name(r));

    uint32_t want = uac2::chooseRate(ranges);
    if (want == 0) {
        if (current == 0) {
            fail("device reported no usable sample rate (neither 48000 nor 44100, and GET_CUR failed)");
            return false;
        }
        LOGW("48000 and 44100 not in the reported ranges; keeping the current rate %u", current);
        want = current;
    }

    // bmControls bits D1..D0 of the clock source: 0b11 means the host can
    // program the frequency, 0b01 means read only (UAC2 spec 4.7.2.1).
    const auto& clk = cfg_.clocks[static_cast<uint8_t>(clockId_)];
    const bool programmable = (clk.controls & 0x03) == 0x03;
    if (programmable && want != current) {
        uint8_t set[4] = {static_cast<uint8_t>(want), static_cast<uint8_t>(want >> 8),
                          static_cast<uint8_t>(want >> 16), static_cast<uint8_t>(want >> 24)};
        r = libusb_control_transfer(handle_, kReqTypeClassIfaceOut, uac2::kRequestCur, wValue, wIndex, set, 4,
                                    kControlTimeoutMs);
        LOGI("SET_CUR sampling frequency %u: %s", want, r == 4 ? "ok" : libusb_error_name(r));
    } else {
        LOGI("not sending SET_CUR (programmable=%d, current=%u, wanted=%u)", programmable, current, want);
    }
    r = libusb_control_transfer(handle_, kReqTypeClassIfaceIn, uac2::kRequestCur, wValue, wIndex, cur, 4,
                                kControlTimeoutMs);
    const uint32_t after = r == 4 ? le32(cur) : 0;
    LOGI("GET_CUR sampling frequency after set: %u", after);
    if (after != 0 && after != want) {
        LOGW("device reports %u Hz instead of %u Hz; using what the device reports", after, want);
        want = after;
    }
    rate_ = want;
    return true;
}

bool MoveStreamer::open(int fd) {
    close();
    std::lock_guard<std::mutex> l(mu_);
    error_.clear();
    info_.clear();
    deviceLost_ = false;

    // libusb's own messages go to logcat under the tag "libusb".
    libusb_init_option opts[2];
    opts[0].option = LIBUSB_OPTION_NO_DEVICE_DISCOVERY;
    opts[0].value.ival = 0;
    opts[1].option = LIBUSB_OPTION_LOG_LEVEL;
    opts[1].value.ival = LIBUSB_LOG_LEVEL_WARNING;
    int r = libusb_init_context(&ctx_, opts, 2);
    if (r != 0) {
        fail(std::string("libusb_init_context failed: ") + libusb_error_name(r));
        ctx_ = nullptr;
        return false;
    }
    r = libusb_wrap_sys_device(ctx_, static_cast<intptr_t>(fd), &handle_);
    if (r != 0 || !handle_) {
        fail(std::string("libusb_wrap_sys_device failed: ") + libusb_error_name(r));
        releaseHandleLocked();
        return false;
    }

    libusb_device* dev = libusb_get_device(handle_);
    libusb_device_descriptor dd{};
    libusb_get_device_descriptor(dev, &dd);
    const int speed = libusb_get_device_speed(dev);
    highSpeed_ = speed >= LIBUSB_SPEED_HIGH;
    LOGI("device %04x:%04x bcdUSB=%x class=0x%02x configs=%u speed=%s", dd.idVendor, dd.idProduct,
         dd.bcdUSB, dd.bDeviceClass, dd.bNumConfigurations, speedName(speed));
    if (!highSpeed_) LOGW("device is not on a High Speed link; Move needs a High Speed host");

    std::vector<uint8_t> raw;
    if (!readConfigDescriptor(raw)) {
        releaseHandleLocked();
        return false;
    }
    LOGI("raw configuration descriptor:");
    for (size_t off = 0; off < raw.size(); off += 32) {
        const size_t n = std::min<size_t>(32, raw.size() - off);
        LOGI("  %04zx: %s", off, uac2::hex(raw.data() + off, n).c_str());
    }

    std::string err;
    if (!uac2::parseConfig(raw.data(), raw.size(), cfg_, &err)) {
        fail("descriptor parse failed: " + err);
        releaseHandleLocked();
        return false;
    }
    LOGI("parsed descriptors:");
    logLines(uac2::describe(cfg_));

    const uac2::AltSetting* alt = uac2::choosePlaybackAlt(cfg_);
    if (!alt) {
        fail("no UAC2 AudioStreaming alternate setting with a PCM isochronous OUT endpoint");
        releaseHandleLocked();
        return false;
    }
    alt_ = *alt;
    dataEp_ = *alt_.dataOut();
    const uac2::Endpoint* fb = alt_.feedbackIn();
    hasFeedbackEp_ = fb != nullptr;
    if (fb) fbEp_ = *fb;
    LOGI("playing into interface %u alt %u, endpoint 0x%02x, sync type %u, feedback endpoint %s",
         alt_.interfaceNumber, alt_.alternateSetting, dataEp_.address, dataEp_.syncType(),
         fb ? "present" : "none");
    if (!fb && dataEp_.syncType() == 1)
        LOGW("asynchronous endpoint without explicit feedback (maybe implicit feedback); "
             "using nominal rate with drift compensation");

    if (!claim(cfg_.controlInterface) || !claim(alt_.interfaceNumber)) {
        releaseHandleLocked();
        return false;
    }
    r = libusb_set_interface_alt_setting(handle_, alt_.interfaceNumber, 0);
    LOGI("set interface %u alt 0: %s", alt_.interfaceNumber, libusb_error_name(r));

    std::string path;
    auto selectorPin = [this](uint8_t id) -> int {
        uint8_t pin = 0;
        const uint16_t wIndex = static_cast<uint16_t>((id << 8) | cfg_.controlInterface);
        int rr = libusb_control_transfer(handle_, kReqTypeClassIfaceIn, uac2::kRequestCur,
                                         uac2::kCxClockSelectorControl << 8, wIndex, &pin, 1,
                                         kControlTimeoutMs);
        LOGI("clock selector %u current pin: %d (%s)", id, pin, rr == 1 ? "ok" : libusb_error_name(rr));
        return rr == 1 ? pin : 1;
    };
    clockId_ = uac2::resolveClockSource(cfg_, alt_.terminalLink, selectorPin, &path);
    LOGI("clock path: %s", path.c_str());
    if (clockId_ < 0) {
        fail("could not find the clock source for terminal " + std::to_string(alt_.terminalLink));
        releaseHandleLocked();
        return false;
    }
    if (!configureRate()) {
        releaseHandleLocked();
        return false;
    }

    fmt_.channels = alt_.channels;
    fmt_.subslotBytes = alt_.subslotSize;
    intervalUs_ = uac2::intervalMicros(dataEp_.interval, highSpeed_);
    const double packetsPerSecond = 1e6 / intervalUs_;
    nominalFramesPerPacket_ = rate_ / packetsPerSecond;
    maxFramesPerPacket_ = dataEp_.bytesPerInterval() / fmt_.bytesPerFrame();
    if (maxFramesPerPacket_ < static_cast<int>(std::ceil(nominalFramesPerPacket_))) {
        fail("endpoint max packet of " + std::to_string(dataEp_.bytesPerInterval()) +
             " bytes is too small for " + std::to_string(rate_) + " Hz");
        releaseHandleLocked();
        return false;
    }
    packetsPerTransfer_ = std::max(1, static_cast<int>(std::lround(1000.0 / intervalUs_)));
    scratch_.assign(static_cast<size_t>(maxFramesPerPacket_) * 2, 0);

    targetFillFrames_.store(latencyCfg_.targetFillFrames(rate_), std::memory_order_relaxed);
    {
        WriterGate::Quiesce quiesce(writerGate_);
        ring_.reset(latencyCfg_.ringCapacityFrames);
    }

    char buf[896];
    std::snprintf(buf, sizeof buf,
                  "Device %04x:%04x, %s speed\n"
                  "Interface %u alt %u, endpoint 0x%02x (sync type %u)\n"
                  "Format: %u ch, %u byte subslot, %u bit\n"
                  "Rate: %u Hz (clock source %d)\n"
                  "Packet every %.0f us, nominal %.4f frames, max %d frames\n"
                  "%d packets per transfer, %d transfers in flight (%s latency)\n"
                  "Feedback endpoint: %s",
                  dd.idVendor, dd.idProduct, highSpeed_ ? "High" : "NOT High", alt_.interfaceNumber,
                  alt_.alternateSetting, dataEp_.address, dataEp_.syncType(), alt_.channels, alt_.subslotSize,
                  alt_.bitResolution, rate_, clockId_, intervalUs_, nominalFramesPerPacket_,
                  maxFramesPerPacket_, packetsPerTransfer_, latencyCfg_.outTransfers,
                  latencyName(latencyProfile_),
                  hasFeedbackEp_ ? "yes" : "no (fractional accumulator)");
    if (hasFeedbackEp_) {
        char fbuf[96];
        std::snprintf(fbuf, sizeof fbuf, " 0x%02x, bInterval %u", fbEp_.address, fbEp_.interval);
        std::strncat(buf, fbuf, sizeof buf - std::strlen(buf) - 1);
    }
    info_ = buf;
    logLines(info_);
    return true;
}

void MoveStreamer::fillTransfer(libusb_transfer* t) {
    const int64_t nowMs = steadyNowMs();
    const bool fbActive = hasFeedbackEp_ && fbTracker_.isActive(nowMs);
    const double fpp = fbActive ? fbTracker_.framesPerPacket(nowMs) : nominalFramesPerPacket_;
    fbFramesPerPacketMicro_.store(fbActive ? static_cast<int64_t>(fpp * 1e6) : 0, std::memory_order_relaxed);

    // Pre-roll until the ring reaches the target fill (or kMaxPreRollWaitMs after first audio).
    bool primed = primed_.load(std::memory_order_relaxed);
    if (!primed && producerSeen_.load(std::memory_order_acquire)) {
        const uint32_t target = targetFillFrames_.load(std::memory_order_relaxed);
        const uint32_t fill = ring_.fill();
        if (firstProducerMs_ == 0) firstProducerMs_ = nowMs;
        if (fill >= target || (nowMs - firstProducerMs_) >= kMaxPreRollWaitMs) {
            primed = true;
            primed_.store(true, std::memory_order_relaxed);
        }
    }

    if (primed) {
        const uint32_t fill = ring_.fill();
        if (fill > 0) {
            const double transferSec = (static_cast<double>(t->num_iso_packets) * intervalUs_) / 1e6;
            resampler_.updateControl(fill, transferSec);
            driftPpm_.store(resampler_.driftPpm(), std::memory_order_relaxed);
        }
    }

    const int bpf = fmt_.bytesPerFrame();
    uint8_t* p = t->buffer;
    for (int i = 0; i < t->num_iso_packets; ++i) {
        const int n = clock_.next(fpp, maxFramesPerPacket_);
        int got = 0;
        if (primed) {
            got = resampler_.pull(ring_, scratch_.data(), n);
        }
        if (got < n) {
            std::memset(scratch_.data() + 2 * got, 0, static_cast<size_t>(n - got) * 2 * sizeof(int16_t));
            if (primed) underruns_.fetch_add(1, std::memory_order_relaxed);
        }
        convertFrames(scratch_.data(), n, fmt_, p);
        t->iso_packet_desc[i].length = static_cast<unsigned>(n * bpf);
        p += n * bpf;
    }
}

void MoveStreamer::outCallback(libusb_transfer* t) {
    auto* self = static_cast<MoveStreamer*>(t->user_data);
    for (int i = 0; i < t->num_iso_packets; ++i)
        if (t->iso_packet_desc[i].status != LIBUSB_TRANSFER_COMPLETED)
            self->packetErrors_.fetch_add(1, std::memory_order_relaxed);

    if (t->status == LIBUSB_TRANSFER_NO_DEVICE) {
        if (!self->deviceLost_.exchange(true)) {
            LOGE("USB device lost during OUT transfer");
        }
        self->running_.store(false);
        self->inFlight_.fetch_sub(1);
        return;
    }

    if (t->status == LIBUSB_TRANSFER_COMPLETED && self->running_.load()) {
        self->packets_.fetch_add(t->num_iso_packets, std::memory_order_relaxed);
        self->fillTransfer(t);
        int r = libusb_submit_transfer(t);
        if (r == 0) return;
        if (r == LIBUSB_ERROR_NO_DEVICE) {
            if (!self->deviceLost_.exchange(true)) {
                LOGE("USB device lost while resubmitting OUT transfer");
            }
            self->running_.store(false);
        } else {
            LOGE("resubmitting OUT transfer failed: %s", libusb_error_name(r));
        }
    } else if (t->status != LIBUSB_TRANSFER_CANCELLED) {
        LOGE("OUT transfer ended with status %s", libusb_error_name(t->status));
    }
    self->inFlight_.fetch_sub(1);
}

void MoveStreamer::feedbackCallback(libusb_transfer* t) {
    auto* self = static_cast<MoveStreamer*>(t->user_data);
    if (t->status == LIBUSB_TRANSFER_NO_DEVICE) {
        if (!self->deviceLost_.exchange(true)) {
            LOGE("USB device lost during feedback transfer");
        }
        self->running_.store(false);
        self->inFlight_.fetch_sub(1);
        return;
    }
    if (t->status == LIBUSB_TRANSFER_COMPLETED) {
        const auto& d = t->iso_packet_desc[0];
        if (d.status == LIBUSB_TRANSFER_COMPLETED && d.actual_length >= 3) {
            const uint8_t* b = libusb_get_iso_packet_buffer_simple(t, 0);
            const double unitUs = self->highSpeed_ ? 125.0 : 1000.0;
            const double nominalPerUnit = self->rate_ * unitUs / 1e6;
            double perUnit = 0;
            int shift = 0;
            const bool decoded = uac2::decodeFeedback(b, static_cast<int>(d.actual_length), nominalPerUnit,
                                                      &perUnit, &shift);
            bool accepted = false;
            if (decoded) {
                const double perPacket = perUnit * (self->intervalUs_ / unitUs);
                accepted = self->fbTracker_.push(perPacket, steadyNowMs());
                if (accepted) {
                    self->fbPackets_.fetch_add(1, std::memory_order_relaxed);
                }
            }
            if (self->fbLogBudget_.load(std::memory_order_relaxed) > 0) {
                self->fbLogBudget_.fetch_sub(1, std::memory_order_relaxed);
                char hexBuf[32];
                formatHexStack(b, static_cast<int>(d.actual_length), hexBuf, sizeof hexBuf);
                LOGI("feedback raw [%s] -> %s %.6f frames/unit (nominal %.6f, shift %d)",
                     hexBuf, accepted ? "ok" : (decoded ? "spike-rejected" : "rejected"), perUnit,
                     nominalPerUnit, shift);
            }
        }
        if (self->running_.load()) {
            int r = libusb_submit_transfer(t);
            if (r == 0) return;
            if (r == LIBUSB_ERROR_NO_DEVICE) {
                if (!self->deviceLost_.exchange(true)) {
                    LOGE("USB device lost while resubmitting feedback transfer");
                }
                self->running_.store(false);
            } else {
                LOGE("resubmitting feedback transfer failed: %s", libusb_error_name(r));
            }
        }
    } else if (t->status != LIBUSB_TRANSFER_CANCELLED) {
        LOGE("feedback transfer ended with status %s", libusb_error_name(t->status));
    }
    self->inFlight_.fetch_sub(1);
}

void MoveStreamer::eventLoop() {
    pthread_setname_np(pthread_self(), "MoveUsbEvent");
    // -19 is Android's urgent audio priority; fall back to -16 if restricted.
    int r = setpriority(PRIO_PROCESS, 0, -19);
    if (r != 0) r = setpriority(PRIO_PROCESS, 0, -16);
    LOGI("event thread started, setpriority result=%d, nice=%d", r, getpriority(PRIO_PROCESS, 0));
    while (eventRun_.load()) {
        timeval tv{0, 100000};
        libusb_handle_events_timeout_completed(ctx_, &tv, nullptr);
    }
    LOGI("event thread stopped");
}

bool MoveStreamer::start() {
    std::lock_guard<std::mutex> l(mu_);
    if (!handle_) {
        fail("start called with no device open");
        return false;
    }
    if (running_.load()) return true;

    int r = libusb_set_interface_alt_setting(handle_, alt_.interfaceNumber, alt_.alternateSetting);
    LOGI("set interface %u alt %u: %s", alt_.interfaceNumber, alt_.alternateSetting, libusb_error_name(r));
    if (r != 0) {
        fail(std::string("selecting the streaming alternate setting failed: ") + libusb_error_name(r));
        return false;
    }

    const uint32_t target = latencyCfg_.targetFillFrames(rate_);
    targetFillFrames_.store(target, std::memory_order_relaxed);
    {
        WriterGate::Quiesce quiesce(writerGate_);
        ring_.reset(latencyCfg_.ringCapacityFrames);
        dsp_.reset();
    }
    resampler_.reset(target);
    fbTracker_.reset(nominalFramesPerPacket_);

    primed_ = false;
    producerSeen_ = false;
    firstProducerMs_ = 0;
    deviceLost_ = false;
    underruns_ = 0;
    overruns_ = 0;
    packets_ = 0;
    packetErrors_ = 0;
    fbFramesPerPacketMicro_ = 0;
    fbPackets_ = 0;
    driftPpm_ = 0;
    fbLogBudget_ = 10;
    clock_.reset();

    const int outBytes = packetsPerTransfer_ * maxFramesPerPacket_ * fmt_.bytesPerFrame();
    for (int i = 0; i < latencyCfg_.outTransfers; ++i) {
        libusb_transfer* t = libusb_alloc_transfer(packetsPerTransfer_);
        auto* buf = static_cast<uint8_t*>(std::calloc(1, outBytes));
        libusb_fill_iso_transfer(t, handle_, dataEp_.address, buf, outBytes, packetsPerTransfer_, outCallback,
                                 this, 0);
        t->flags = LIBUSB_TRANSFER_FREE_BUFFER;
        fillTransfer(t);
        outTransfers_.push_back(t);
    }
    if (hasFeedbackEp_) {
        const int fbBytes = std::max(4, fbEp_.bytesPerInterval());
        for (int i = 0; i < kFeedbackTransfers; ++i) {
            libusb_transfer* t = libusb_alloc_transfer(1);
            auto* buf = static_cast<uint8_t*>(std::calloc(1, fbBytes));
            libusb_fill_iso_transfer(t, handle_, fbEp_.address, buf, fbBytes, 1, feedbackCallback, this, 0);
            libusb_set_iso_packet_lengths(t, fbBytes);
            t->flags = LIBUSB_TRANSFER_FREE_BUFFER;
            fbTransfers_.push_back(t);
        }
    }

    running_ = true;
    eventRun_ = true;
    eventThread_ = std::thread(&MoveStreamer::eventLoop, this);

    int submitted = 0;
    for (auto* t : fbTransfers_) {
        r = libusb_submit_transfer(t);
        if (r == 0) {
            inFlight_.fetch_add(1);
            ++submitted;
        } else {
            LOGE("submitting feedback transfer failed: %s", libusb_error_name(r));
        }
    }
    for (auto* t : outTransfers_) {
        r = libusb_submit_transfer(t);
        if (r == 0) {
            inFlight_.fetch_add(1);
            ++submitted;
        } else {
            LOGE("submitting OUT transfer failed: %s", libusb_error_name(r));
        }
    }
    if (submitted == 0) {
        fail("could not submit any USB isochronous transfers");
        running_ = false;
        eventRun_ = false;
        libusb_interrupt_event_handler(ctx_);
        if (eventThread_.joinable()) eventThread_.join();
        freeTransfers();
        libusb_set_interface_alt_setting(handle_, alt_.interfaceNumber, 0);
        return false;
    }
    LOGI("streaming started (%s latency, ring=%u, target=%u, %d transfers submitted)",
         latencyName(latencyProfile_), latencyCfg_.ringCapacityFrames, target, submitted);
    return true;
}

void MoveStreamer::freeTransfers() {
    for (auto* t : outTransfers_) libusb_free_transfer(t);
    for (auto* t : fbTransfers_) libusb_free_transfer(t);
    outTransfers_.clear();
    fbTransfers_.clear();
}

void MoveStreamer::stop() {
    std::lock_guard<std::mutex> l(mu_);
    if (!eventRun_.load()) return;
    running_ = false;
    for (auto* t : outTransfers_) libusb_cancel_transfer(t);
    for (auto* t : fbTransfers_) libusb_cancel_transfer(t);
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(2);
    while (inFlight_.load() > 0 && std::chrono::steady_clock::now() < deadline)
        std::this_thread::sleep_for(std::chrono::milliseconds(1));
    const int left = inFlight_.load();
    eventRun_ = false;
    libusb_interrupt_event_handler(ctx_);
    if (eventThread_.joinable()) eventThread_.join();
    if (left == 0) {
        freeTransfers();
    } else {
        // Freeing a transfer the kernel still owns is a use after free, so leak them.
        LOGE("%d transfers did not complete after cancel; leaking them", left);
        outTransfers_.clear();
        fbTransfers_.clear();
        inFlight_ = 0;
    }
    if (handle_ && !deviceLost_.load()) {
        int r = libusb_set_interface_alt_setting(handle_, alt_.interfaceNumber, 0);
        LOGI("set interface %u alt 0: %s", alt_.interfaceNumber, libusb_error_name(r));
    }
    {
        // The event thread is joined, so only Java writers can still touch these.
        WriterGate::Quiesce quiesce(writerGate_);
        ring_.clear();
        dsp_.reset();
    }
    LOGI("streaming stopped: packets=%lld underruns=%lld overruns=%lld packetErrors=%lld fbPackets=%lld",
         static_cast<long long>(packets_.load()), static_cast<long long>(underruns_.load()),
         static_cast<long long>(overruns_.load()), static_cast<long long>(packetErrors_.load()),
         static_cast<long long>(fbPackets_.load()));
}

void MoveStreamer::close() {
    stop();
    std::lock_guard<std::mutex> l(mu_);
    if (handle_ || ctx_) {
        releaseHandleLocked();
        LOGI("device closed");
    }
}

int MoveStreamer::write(const int16_t* interleavedStereo, int frames) {
    if (frames <= 0 || !interleavedStereo) return 0;
    // A reset in progress closes the gate; drop the frames rather than touch
    // the ring or the DSP state while they are being cleared or resized.
    if (!writerGate_.enter()) return 0;
    // Stack-allocated chunk buffer so write() stays completely allocation-free.
    constexpr int kChunkFrames = 256;
    int16_t processed[kChunkFrames * 2];
    int totalWritten = 0;
    int offset = 0;
    while (offset < frames) {
        const int batch = std::min(kChunkFrames, frames - offset);
        dsp_.process(interleavedStereo + 2 * offset, processed, batch);
        const int n = static_cast<int>(ring_.write(processed, static_cast<uint32_t>(batch)));
        totalWritten += n;
        if (n < batch) {
            overruns_.fetch_add(batch - n, std::memory_order_relaxed);
        }
        offset += batch;
    }
    if (totalWritten > 0) {
        producerSeen_.store(true, std::memory_order_release);
    }
    writerGate_.leave();
    return totalWritten;
}

Stats MoveStreamer::stats() {
    Stats s;
    s.ringFill = ring_.fill();
    s.ringCapacity = ring_.capacity();
    s.underruns = underruns_.load(std::memory_order_relaxed);
    s.overruns = overruns_.load(std::memory_order_relaxed);
    s.packetsSent = packets_.load(std::memory_order_relaxed);
    s.packetErrors = packetErrors_.load(std::memory_order_relaxed);
    const int64_t fb = fbFramesPerPacketMicro_.load(std::memory_order_relaxed);
    s.feedbackActive = fb > 0 ? 1 : 0;
    s.framesPerPacketMilli = fb > 0 ? fb / 1000 : static_cast<int64_t>(nominalFramesPerPacket_ * 1000);
    s.streaming = running_.load(std::memory_order_relaxed) ? 1 : 0;
    s.sampleRate = rate_;

    int peakL = 0, peakR = 0;
    bool clipped = false;
    dsp_.consumeMeter(peakL, peakR, clipped);
    s.peakLeftMilli = peakL;
    s.peakRightMilli = peakR;
    s.clipped = clipped ? 1 : 0;
    s.driftPpm = driftPpm_.load(std::memory_order_relaxed);
    s.targetFillFrames = targetFillFrames_.load(std::memory_order_relaxed);
    s.deviceLost = deviceLost_.load(std::memory_order_relaxed) ? 1 : 0;
    s.highSpeed = highSpeed_ ? 1 : 0;
    s.channels = fmt_.channels;
    s.bitResolution = alt_.bitResolution;
    s.subslotBytes = fmt_.subslotBytes;
    s.feedbackPackets = fbPackets_.load(std::memory_order_relaxed);
    return s;
}

}  // namespace moveaudio
