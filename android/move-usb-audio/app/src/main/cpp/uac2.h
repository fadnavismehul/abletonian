// USB Audio Class 2.0 descriptor parsing and the small pieces of math the
// streamer needs. Nothing in this file talks to USB, so it builds and runs on
// the host (see host-tests/).
//
// Source for every constant and layout: USB Device Class Definition for Audio
// Devices, Release 2.0 (the "UAC2 spec"), sections 4.7 to 4.10 and 5.2.
#pragma once

#include <cstddef>
#include <cstdint>
#include <functional>
#include <map>
#include <string>
#include <vector>

namespace uac2 {

// Descriptor types (USB 2.0 spec table 9-5, UAC2 spec appendix A.8).
constexpr uint8_t kDtConfig = 0x02;
constexpr uint8_t kDtInterface = 0x04;
constexpr uint8_t kDtEndpoint = 0x05;
constexpr uint8_t kDtIad = 0x0B;
constexpr uint8_t kDtCsInterface = 0x24;
constexpr uint8_t kDtCsEndpoint = 0x25;

// Interface class codes (UAC2 spec appendix A.4 to A.6).
constexpr uint8_t kClassAudio = 0x01;
constexpr uint8_t kSubclassAudioControl = 0x01;
constexpr uint8_t kSubclassAudioStreaming = 0x02;
constexpr uint8_t kProtocolUac2 = 0x20;

// AudioControl descriptor subtypes (UAC2 spec appendix A.9).
constexpr uint8_t kAcHeader = 0x01;
constexpr uint8_t kAcInputTerminal = 0x02;
constexpr uint8_t kAcOutputTerminal = 0x03;
constexpr uint8_t kAcClockSource = 0x0A;
constexpr uint8_t kAcClockSelector = 0x0B;
constexpr uint8_t kAcClockMultiplier = 0x0C;

// AudioStreaming descriptor subtypes (UAC2 spec appendix A.10).
constexpr uint8_t kAsGeneral = 0x01;
constexpr uint8_t kAsFormatType = 0x02;

constexpr uint8_t kFormatTypeI = 0x01;
constexpr uint32_t kFormatPcm = 0x00000001;  // bmFormats bit D0

// Class-specific requests (UAC2 spec appendix A.14 and A.17.1).
constexpr uint8_t kRequestCur = 0x01;
constexpr uint8_t kRequestRange = 0x02;
constexpr uint8_t kCsSamFreqControl = 0x01;
constexpr uint8_t kCxClockSelectorControl = 0x01;

struct Endpoint {
    uint8_t address = 0;
    uint8_t attributes = 0;
    uint16_t maxPacketRaw = 0;
    uint8_t interval = 0;

    bool isIn() const { return (address & 0x80) != 0; }
    uint8_t transferType() const { return attributes & 0x03; }      // 1 = isochronous
    uint8_t syncType() const { return (attributes >> 2) & 0x03; }   // 1 async, 2 adaptive, 3 sync
    uint8_t usageType() const { return (attributes >> 4) & 0x03; }  // 0 data, 1 feedback, 2 implicit
    // Bytes per service interval. At High Speed bits 11..12 add transactions.
    int bytesPerInterval() const {
        return (maxPacketRaw & 0x7FF) * (1 + ((maxPacketRaw >> 11) & 0x03));
    }
};

struct AltSetting {
    uint8_t interfaceNumber = 0;
    uint8_t alternateSetting = 0;
    bool hasGeneral = false;
    bool hasFormat = false;
    uint8_t terminalLink = 0;
    uint8_t formatType = 0;
    uint32_t formats = 0;
    uint8_t channels = 0;
    uint32_t channelConfig = 0;
    uint8_t subslotSize = 0;
    uint8_t bitResolution = 0;
    std::vector<Endpoint> endpoints;

    const Endpoint* dataOut() const;
    const Endpoint* feedbackIn() const;
};

struct ClockEntity {
    uint8_t id = 0;
    uint8_t subtype = 0;  // kAcClockSource, kAcClockSelector or kAcClockMultiplier
    uint8_t attributes = 0;
    uint8_t controls = 0;
    std::vector<uint8_t> sources;  // selector pins, or the multiplier's single source
};

struct Terminal {
    uint8_t id = 0;
    uint8_t subtype = 0;
    uint16_t type = 0;
    uint8_t clockSourceId = 0;
    uint8_t channels = 0;
};

struct ConfigInfo {
    uint8_t configurationValue = 0;
    int controlInterface = -1;
    std::vector<AltSetting> streamingAlts;  // UAC2 AudioStreaming alternate settings
    std::map<uint8_t, ClockEntity> clocks;
    std::map<uint8_t, Terminal> terminals;
};

// Parses a full configuration descriptor (as returned by GET_DESCRIPTOR
// CONFIGURATION, wTotalLength bytes). Returns false and sets err on malformed input.
bool parseConfig(const uint8_t* data, size_t len, ConfigInfo& out, std::string* err);

// Picks the alternate setting to play into: Type I PCM with an isochronous
// data OUT endpoint. Prefers two channels, then the highest bit resolution.
const AltSetting* choosePlaybackAlt(const ConfigInfo& cfg);

// Follows a terminal's clock reference through selectors and multipliers to a
// Clock Source. selectorPin returns the 1-based selected pin for a selector ID
// (for example from a GET_CUR request); when empty, pin 1 is used.
// Returns the Clock Source ID, or -1. path describes the walk for logging.
int resolveClockSource(const ConfigInfo& cfg, uint8_t terminalId,
                       const std::function<int(uint8_t)>& selectorPin, std::string* path);

struct RateRange {
    uint32_t min = 0;
    uint32_t max = 0;
    uint32_t res = 0;
};

// Parses the layout-3 parameter block of a RANGE request on the sampling
// frequency control (UAC2 spec 5.2.3.3): wNumSubRanges, then dMIN, dMAX, dRES.
bool parseRangeResponse(const uint8_t* data, size_t len, std::vector<RateRange>& out);
bool rangeContains(const std::vector<RateRange>& ranges, uint32_t rate);
// 48000 if supported, else 44100, else 0.
uint32_t chooseRate(const std::vector<RateRange>& ranges);

// Length of one service interval in microseconds. High Speed counts in
// 125 us microframes, Full Speed in 1 ms frames (USB 2.0 spec 9.6.6).
double intervalMicros(uint8_t bInterval, bool highSpeed);

// Decodes an explicit feedback value. The spec format is 16.16 frames per
// microframe at High Speed (4 bytes) and 10.14 frames per frame at Full Speed
// (3 bytes). Some devices use other shifts, so a value far from nominal is
// retried at shifts of up to 4 bits either way, as Linux snd-usb-audio does.
// Returns false if no shift lands within 25% of nominal.
bool decodeFeedback(const uint8_t* data, int len, double nominalPerUnit,
                    double* framesPerUnit, int* shift);

// Spreads a fractional frames-per-packet value over whole packets.
class PacketClock {
public:
    void reset() { acc_ = 0.0; }
    int next(double framesPerPacket, int maxFrames) {
        acc_ += framesPerPacket;
        int n = static_cast<int>(acc_);
        acc_ -= n;
        if (n > maxFrames) n = maxFrames;
        if (n < 0) n = 0;
        return n;
    }

private:
    double acc_ = 0.0;
};

std::string describe(const ConfigInfo& cfg);
std::string hex(const uint8_t* data, size_t len);

}  // namespace uac2
