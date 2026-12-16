// Userspace UAC2 playback driver: takes a USB file descriptor from Android,
// configures the device from its own descriptors and streams isochronous OUT
// transfers with libusb. Android's audio stack is not involved.
#pragma once

#include <atomic>
#include <cstdint>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

#include "audio_buffer.h"
#include "audio_dsp.h"
#include "uac2.h"

struct libusb_context;
struct libusb_device_handle;
struct libusb_transfer;

namespace moveaudio {

struct Stats {
    int64_t ringFill = 0;
    int64_t ringCapacity = 0;
    int64_t underruns = 0;       // packets that went out with silence padding
    int64_t overruns = 0;        // frames dropped because the ring was full
    int64_t packetsSent = 0;
    int64_t packetErrors = 0;
    int64_t feedbackActive = 0;  // 1 when a fresh valid feedback value is in use
    int64_t framesPerPacketMilli = 0;
    int64_t streaming = 0;
    int64_t sampleRate = 0;
    int64_t peakLeftMilli = 0;   // 0..10000 since last stats poll
    int64_t peakRightMilli = 0;  // 0..10000 since last stats poll
    int64_t clipped = 0;         // 1 if clipping occurred since last stats poll
    int64_t driftPpm = 0;        // active drift resampler adjustment in ppm
    int64_t targetFillFrames = 0;
    int64_t deviceLost = 0;      // 1 if USB transfer reported NO_DEVICE
    int64_t highSpeed = 0;
    int64_t channels = 0;
    int64_t bitResolution = 0;
    int64_t subslotBytes = 0;
    int64_t feedbackPackets = 0;
};

class MoveStreamer {
public:
    MoveStreamer();
    ~MoveStreamer();

    // Wraps the fd, reads and logs descriptors, claims interfaces and sets
    // the sample rate. Returns false with a reason in lastError().
    bool open(int fd);
    bool start();
    void stop();
    void close();

    // Producer side of the ring. Applies smoothed gain, optional mono fold,
    // and metering before writing. Returns frames accepted; the rest are
    // dropped and counted as overruns.
    int write(const int16_t* interleavedStereo, int frames);
    int freeFrames() const { return static_cast<int>(ring_.space()); }
    int ringFillFrames() const { return static_cast<int>(ring_.fill()); }
    int targetFillFrames() const { return static_cast<int>(targetFillFrames_.load(std::memory_order_relaxed)); }

    void setGainLinear(float gain) { dsp_.setGainLinear(gain); }
    void setMono(bool mono) { dsp_.setMono(mono); }
    void setLatencyProfile(LatencyProfile profile);

    uint32_t sampleRate() const { return rate_; }
    std::string info() const;
    std::string lastError() const;
    Stats stats();

private:
    static void outCallback(libusb_transfer* t);
    static void feedbackCallback(libusb_transfer* t);
    void fillTransfer(libusb_transfer* t);
    void eventLoop();
    bool readConfigDescriptor(std::vector<uint8_t>& raw);
    bool claim(int iface);
    bool configureRate();
    void fail(const std::string& msg);
    void freeTransfers();
    void releaseHandleLocked();
    static int64_t steadyNowMs();

    mutable std::mutex mu_;  // guards open/start/stop/close and the strings
    libusb_context* ctx_ = nullptr;
    libusb_device_handle* handle_ = nullptr;
    bool highSpeed_ = false;
    std::string info_;
    std::string error_;

    uac2::ConfigInfo cfg_;
    uac2::AltSetting alt_;
    uac2::Endpoint dataEp_;
    uac2::Endpoint fbEp_;
    bool hasFeedbackEp_ = false;
    int clockId_ = -1;
    std::vector<int> claimed_;

    uint32_t rate_ = 0;
    OutFormat fmt_;
    int maxFramesPerPacket_ = 0;
    double intervalUs_ = 0;
    double nominalFramesPerPacket_ = 0;
    int packetsPerTransfer_ = 1;

    LatencyProfile latencyProfile_ = LatencyProfile::Normal;
    LatencyConfig latencyCfg_{};
    std::atomic<uint32_t> targetFillFrames_{1920};

    // write() runs on arbitrary Java threads while open/start/stop/
    // setLatencyProfile reset the ring and DSP state. Every reset holds a
    // WriterGate::Quiesce (always under mu_, so they never nest).
    WriterGate writerGate_;
    StereoRing ring_;
    GainAndMeterProcessor dsp_;
    DriftResampler resampler_;
    FeedbackTracker fbTracker_;
    uac2::PacketClock clock_;
    std::vector<int16_t> scratch_;

    std::vector<libusb_transfer*> outTransfers_;
    std::vector<libusb_transfer*> fbTransfers_;
    std::atomic<int> inFlight_{0};
    std::atomic<bool> running_{false};
    std::atomic<bool> eventRun_{false};
    std::atomic<bool> deviceLost_{false};
    std::thread eventThread_;

    std::atomic<bool> primed_{false};
    std::atomic<bool> producerSeen_{false};
    int64_t firstProducerMs_ = 0;
    std::atomic<int64_t> underruns_{0};
    std::atomic<int64_t> overruns_{0};
    std::atomic<int64_t> packets_{0};
    std::atomic<int64_t> packetErrors_{0};
    std::atomic<int64_t> fbFramesPerPacketMicro_{0};  // 0 = no active feedback
    std::atomic<int64_t> fbPackets_{0};
    std::atomic<int64_t> driftPpm_{0};
    std::atomic<int> fbLogBudget_{10};
};

}  // namespace moveaudio
