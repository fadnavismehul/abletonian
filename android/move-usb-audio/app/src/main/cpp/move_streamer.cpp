#include "move_streamer.h"

#include <sys/resource.h>
#include <unistd.h>

#include <chrono>
#include <cmath>
#include <cstdlib>
#include <cstring>
#include <sstream>

#include "libusb.h"
#include "log.h"

namespace moveaudio {
namespace {

constexpr uint32_t kRingFrames = 8192;  // about 170 ms at 48 kHz
constexpr int kOutTransfers = 8;
constexpr int kFeedbackTransfers = 2;
constexpr unsigned kControlTimeoutMs = 1000;
constexpr uint8_t kReqTypeClassIfaceIn = 0xA1;   // device to host, class, interface
constexpr uint8_t kReqTypeClassIfaceOut = 0x21;  // host to device, class, interface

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

uint32_t le32(const uint8_t* p) {
    return p[0] | (p[1] << 8) | (p[2] << 16) | (static_cast<uint32_t>(p[3]) << 24);
}

}  // namespace

MoveStreamer::MoveStreamer() : ring_(kRingFrames) {}

MoveStreamer::~MoveStreamer() { close(); }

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
        libusb_exit(ctx_);
        ctx_ = nullptr;
        handle_ = nullptr;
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
    if (!readConfigDescriptor(raw)) return false;
    LOGI("raw configuration descriptor:");
    for (size_t off = 0; off < raw.size(); off += 32) {
        const size_t n = std::min<size_t>(32, raw.size() - off);
        LOGI("  %04zx: %s", off, uac2::hex(raw.data() + off, n).c_str());
    }

    std::string err;
    if (!uac2::parseConfig(raw.data(), raw.size(), cfg_, &err)) {
        fail("descriptor parse failed: " + err);
        return false;
    }
    LOGI("parsed descriptors:");
    logLines(uac2::describe(cfg_));

    const uac2::AltSetting* alt = uac2::choosePlaybackAlt(cfg_);
    if (!alt) {
        fail("no UAC2 AudioStreaming alternate setting with a PCM isochronous OUT endpoint");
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
             "using the nominal rate");

    if (!claim(cfg_.controlInterface) || !claim(alt_.interfaceNumber)) return false;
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
        return false;
    }
    if (!configureRate()) return false;

    fmt_.channels = alt_.channels;
    fmt_.subslotBytes = alt_.subslotSize;
    intervalUs_ = uac2::intervalMicros(dataEp_.interval, highSpeed_);
    const double packetsPerSecond = 1e6 / intervalUs_;
    nominalFramesPerPacket_ = rate_ / packetsPerSecond;
    maxFramesPerPacket_ = dataEp_.bytesPerInterval() / fmt_.bytesPerFrame();
    if (maxFramesPerPacket_ < static_cast<int>(std::ceil(nominalFramesPerPacket_))) {
        fail("endpoint max packet of " + std::to_string(dataEp_.bytesPerInterval()) +
             " bytes is too small for " + std::to_string(rate_) + " Hz");
        return false;
    }
    packetsPerTransfer_ = std::max(1, static_cast<int>(std::lround(1000.0 / intervalUs_)));
    scratch_.assign(static_cast<size_t>(maxFramesPerPacket_) * 2, 0);

    char buf[768];
    std::snprintf(buf, sizeof buf,
                  "Device %04x:%04x, %s speed\n"
                  "Interface %u alt %u, endpoint 0x%02x (sync type %u)\n"
                  "Format: %u ch, %u byte subslot, %u bit\n"
                  "Rate: %u Hz (clock source %d)\n"
                  "Packet every %.0f us, nominal %.4f frames, max %d frames\n"
                  "%d packets per transfer, %d transfers in flight\n"
                  "Feedback endpoint: %s",
                  dd.idVendor, dd.idProduct, highSpeed_ ? "High" : "NOT High", alt_.interfaceNumber,
                  alt_.alternateSetting, dataEp_.address, dataEp_.syncType(), alt_.channels, alt_.subslotSize,
                  alt_.bitResolution, rate_, clockId_, intervalUs_, nominalFramesPerPacket_,
                  maxFramesPerPacket_, packetsPerTransfer_, kOutTransfers,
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
    const int64_t fbMicro = fbFramesPerPacketMicro_.load(std::memory_order_relaxed);
    const double fpp = fbMicro > 0 ? fbMicro / 1e6 : nominalFramesPerPacket_;
    const int bpf = fmt_.bytesPerFrame();
    uint8_t* p = t->buffer;
    for (int i = 0; i < t->num_iso_packets; ++i) {
        const int n = clock_.next(fpp, maxFramesPerPacket_);
        const int got = static_cast<int>(ring_.read(scratch_.data(), static_cast<uint32_t>(n)));
        if (got < n) {
            std::memset(scratch_.data() + 2 * got, 0, static_cast<size_t>(n - got) * 2 * sizeof(int16_t));
            if (primed_.load(std::memory_order_relaxed)) underruns_.fetch_add(1, std::memory_order_relaxed);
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
    if (t->status == LIBUSB_TRANSFER_COMPLETED && self->running_.load()) {
        self->packets_.fetch_add(t->num_iso_packets, std::memory_order_relaxed);
        self->fillTransfer(t);
        int r = libusb_submit_transfer(t);
        if (r == 0) return;
        LOGE("resubmitting OUT transfer failed: %s", libusb_error_name(r));
    } else if (t->status != LIBUSB_TRANSFER_CANCELLED) {
        LOGE("OUT transfer ended with status %s", libusb_error_name(t->status));
    }
    self->inFlight_.fetch_sub(1);
}

void MoveStreamer::feedbackCallback(libusb_transfer* t) {
    auto* self = static_cast<MoveStreamer*>(t->user_data);
    if (t->status == LIBUSB_TRANSFER_COMPLETED) {
        const auto& d = t->iso_packet_desc[0];
        if (d.status == LIBUSB_TRANSFER_COMPLETED && d.actual_length >= 3) {
            const uint8_t* b = libusb_get_iso_packet_buffer_simple(t, 0);
            const double unitUs = self->highSpeed_ ? 125.0 : 1000.0;
            const double nominalPerUnit = self->rate_ * unitUs / 1e6;
            double perUnit = 0;
            int shift = 0;
            const bool ok = uac2::decodeFeedback(b, static_cast<int>(d.actual_length), nominalPerUnit,
                                                 &perUnit, &shift);
            if (self->fbLogBudget_.load() > 0) {
                self->fbLogBudget_.fetch_sub(1);
                LOGI("feedback raw [%s] -> %s %.6f frames/unit (nominal %.6f, shift %d)",
                     uac2::hex(b, d.actual_length).c_str(), ok ? "ok" : "rejected", perUnit, nominalPerUnit,
                     shift);
            }
            if (ok) {
                const double perPacket = perUnit * (self->intervalUs_ / unitUs);
                self->fbFramesPerPacketMicro_.store(static_cast<int64_t>(perPacket * 1e6));
            }
        }
        if (self->running_.load()) {
            int r = libusb_submit_transfer(t);
            if (r == 0) return;
            LOGE("resubmitting feedback transfer failed: %s", libusb_error_name(r));
        }
    } else if (t->status != LIBUSB_TRANSFER_CANCELLED) {
        LOGE("feedback transfer ended with status %s", libusb_error_name(t->status));
    }
    self->inFlight_.fetch_sub(1);
}

void MoveStreamer::eventLoop() {
    // -19 is Android's urgent audio priority. Apps may not be allowed it;
    // the result is logged either way.
    int r = setpriority(PRIO_PROCESS, 0, -19);
    LOGI("event thread started, setpriority(-19) = %d, nice now %d", r, getpriority(PRIO_PROCESS, 0));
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

    primed_ = false;
    underruns_ = 0;
    overruns_ = 0;
    packets_ = 0;
    packetErrors_ = 0;
    fbFramesPerPacketMicro_ = 0;
    fbLogBudget_ = 10;
    clock_.reset();

    const int outBytes = packetsPerTransfer_ * maxFramesPerPacket_ * fmt_.bytesPerFrame();
    for (int i = 0; i < kOutTransfers; ++i) {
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
    LOGI("streaming started, %d transfers submitted", submitted);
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
    if (handle_) {
        int r = libusb_set_interface_alt_setting(handle_, alt_.interfaceNumber, 0);
        LOGI("set interface %u alt 0: %s", alt_.interfaceNumber, libusb_error_name(r));
    }
    ring_.clear();
    LOGI("streaming stopped: packets=%lld underruns=%lld overruns=%lld packetErrors=%lld",
         static_cast<long long>(packets_.load()), static_cast<long long>(underruns_.load()),
         static_cast<long long>(overruns_.load()), static_cast<long long>(packetErrors_.load()));
}

void MoveStreamer::close() {
    stop();
    std::lock_guard<std::mutex> l(mu_);
    if (handle_) {
        for (int iface : claimed_) libusb_release_interface(handle_, iface);
        claimed_.clear();
        // For a wrapped device this does not close the fd; Java owns it.
        libusb_close(handle_);
        handle_ = nullptr;
        LOGI("device closed");
    }
    if (ctx_) {
        libusb_exit(ctx_);
        ctx_ = nullptr;
    }
    rate_ = 0;
}

int MoveStreamer::write(const int16_t* interleavedStereo, int frames) {
    if (frames <= 0) return 0;
    const int n = static_cast<int>(ring_.write(interleavedStereo, static_cast<uint32_t>(frames)));
    if (n < frames) overruns_.fetch_add(frames - n, std::memory_order_relaxed);
    if (n > 0) primed_.store(true, std::memory_order_relaxed);
    return n;
}

Stats MoveStreamer::stats() const {
    Stats s;
    s.ringFill = ring_.fill();
    s.ringCapacity = ring_.capacity();
    s.underruns = underruns_.load();
    s.overruns = overruns_.load();
    s.packetsSent = packets_.load();
    s.packetErrors = packetErrors_.load();
    const int64_t fb = fbFramesPerPacketMicro_.load();
    s.feedbackActive = fb > 0 ? 1 : 0;
    s.framesPerPacketMilli = fb > 0 ? fb / 1000 : static_cast<int64_t>(nominalFramesPerPacket_ * 1000);
    s.streaming = running_.load() ? 1 : 0;
    s.sampleRate = rate_;
    return s;
}

}  // namespace moveaudio
