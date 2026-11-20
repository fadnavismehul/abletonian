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
    int64_t feedbackActive = 0;  // 1 when a valid feedback value is in use
    int64_t framesPerPacketMilli = 0;
    int64_t streaming = 0;
    int64_t sampleRate = 0;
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

    // Producer side of the ring. Returns frames accepted; the rest are dropped
    // and counted as overruns.
    int write(const int16_t* interleavedStereo, int frames);
    int freeFrames() const { return static_cast<int>(ring_.space()); }

    uint32_t sampleRate() const { return rate_; }
    std::string info() const;
    std::string lastError() const;
    Stats stats() const;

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

    StereoRing ring_;
    uac2::PacketClock clock_;
    std::vector<int16_t> scratch_;

    std::vector<libusb_transfer*> outTransfers_;
    std::vector<libusb_transfer*> fbTransfers_;
    std::atomic<int> inFlight_{0};
    std::atomic<bool> running_{false};
    std::atomic<bool> eventRun_{false};
    std::thread eventThread_;

    std::atomic<bool> primed_{false};
    std::atomic<int64_t> underruns_{0};
    std::atomic<int64_t> overruns_{0};
    std::atomic<int64_t> packets_{0};
    std::atomic<int64_t> packetErrors_{0};
    std::atomic<int64_t> fbFramesPerPacketMicro_{0};  // 0 = no valid feedback yet
    std::atomic<int> fbLogBudget_{10};
};

}  // namespace moveaudio
