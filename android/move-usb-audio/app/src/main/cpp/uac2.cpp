#include "uac2.h"

#include <cmath>
#include <cstdio>

namespace uac2 {
namespace {

uint16_t le16(const uint8_t* p) { return static_cast<uint16_t>(p[0] | (p[1] << 8)); }
uint32_t le32(const uint8_t* p) {
    return static_cast<uint32_t>(p[0]) | (static_cast<uint32_t>(p[1]) << 8) |
           (static_cast<uint32_t>(p[2]) << 16) | (static_cast<uint32_t>(p[3]) << 24);
}

enum class Current { None, Other, Control, Streaming };

void parseControl(const uint8_t* d, uint8_t len, ConfigInfo& out) {
    if (len < 3) return;
    const uint8_t subtype = d[2];
    switch (subtype) {
        case kAcInputTerminal:  // UAC2 spec 4.7.2.4, 17 bytes
            if (len >= 17) {
                Terminal t;
                t.id = d[3];
                t.subtype = subtype;
                t.type = le16(d + 4);
                t.clockSourceId = d[7];
                t.channels = d[8];
                out.terminals[t.id] = t;
            }
            break;
        case kAcOutputTerminal:  // UAC2 spec 4.7.2.5, 12 bytes
            if (len >= 12) {
                Terminal t;
                t.id = d[3];
                t.subtype = subtype;
                t.type = le16(d + 4);
                t.clockSourceId = d[8];
                out.terminals[t.id] = t;
            }
            break;
        case kAcClockSource:  // UAC2 spec 4.7.2.1, 8 bytes
            if (len >= 8) {
                ClockEntity c;
                c.id = d[3];
                c.subtype = subtype;
                c.attributes = d[4];
                c.controls = d[5];
                out.clocks[c.id] = c;
            }
            break;
        case kAcClockSelector:  // UAC2 spec 4.7.2.2, 7 + p bytes
            if (len >= 5 && len >= 5 + d[4]) {
                ClockEntity c;
                c.id = d[3];
                c.subtype = subtype;
                for (int i = 0; i < d[4]; ++i) c.sources.push_back(d[5 + i]);
                if (len > 5 + d[4]) c.controls = d[5 + d[4]];
                out.clocks[c.id] = c;
            }
            break;
        case kAcClockMultiplier:  // UAC2 spec 4.7.2.3, 7 bytes
            if (len >= 7) {
                ClockEntity c;
                c.id = d[3];
                c.subtype = subtype;
                c.sources.push_back(d[4]);
                c.controls = d[5];
                out.clocks[c.id] = c;
            }
            break;
        default:
            break;
    }
}

void parseStreaming(const uint8_t* d, uint8_t len, AltSetting& alt) {
    if (len < 3) return;
    if (d[2] == kAsGeneral && len >= 16) {  // UAC2 spec 4.9.2
        alt.hasGeneral = true;
        alt.terminalLink = d[3];
        alt.formatType = d[5];
        alt.formats = le32(d + 6);
        alt.channels = d[10];
        alt.channelConfig = le32(d + 11);
    } else if (d[2] == kAsFormatType && len >= 6 && d[3] == kFormatTypeI) {
        // Type I format descriptor: Audio Data Formats 2.0 spec 2.3.1.6
        alt.hasFormat = true;
        alt.subslotSize = d[4];
        alt.bitResolution = d[5];
    }
}

}  // namespace

const Endpoint* AltSetting::dataOut() const {
    for (const auto& e : endpoints)
        if (!e.isIn() && e.transferType() == 1 && e.usageType() == 0) return &e;
    return nullptr;
}

const Endpoint* AltSetting::feedbackIn() const {
    for (const auto& e : endpoints)
        if (e.isIn() && e.transferType() == 1 && e.usageType() == 1) return &e;
    return nullptr;
}

bool parseConfig(const uint8_t* data, size_t len, ConfigInfo& out, std::string* err) {
    out = ConfigInfo();
    if (len < 9 || data[1] != kDtConfig) {
        if (err) *err = "not a configuration descriptor";
        return false;
    }
    const size_t total = le16(data + 2);
    if (total > len) {
        if (err) *err = "wTotalLength is larger than the buffer";
        return false;
    }
    out.configurationValue = data[5];

    Current cur = Current::None;
    AltSetting* alt = nullptr;
    size_t pos = 0;
    while (pos + 2 <= total) {
        const uint8_t* d = data + pos;
        const uint8_t dlen = d[0];
        if (dlen < 2 || pos + dlen > total) {
            if (err) *err = "descriptor length runs past the end at offset " + std::to_string(pos);
            return false;
        }
        const uint8_t type = d[1];
        if (type == kDtInterface && dlen >= 9) {
            const uint8_t cls = d[5], sub = d[6], proto = d[7];
            alt = nullptr;
            if (cls == kClassAudio && proto == kProtocolUac2 && sub == kSubclassAudioControl) {
                cur = Current::Control;
                if (out.controlInterface < 0) out.controlInterface = d[2];
            } else if (cls == kClassAudio && proto == kProtocolUac2 && sub == kSubclassAudioStreaming) {
                cur = Current::Streaming;
                out.streamingAlts.emplace_back();
                alt = &out.streamingAlts.back();
                alt->interfaceNumber = d[2];
                alt->alternateSetting = d[3];
            } else {
                cur = Current::Other;
            }
        } else if (type == kDtCsInterface) {
            if (cur == Current::Control) parseControl(d, dlen, out);
            if (cur == Current::Streaming && alt) parseStreaming(d, dlen, *alt);
        } else if (type == kDtEndpoint && dlen >= 7 && cur == Current::Streaming && alt) {
            Endpoint e;
            e.address = d[2];
            e.attributes = d[3];
            e.maxPacketRaw = le16(d + 4);
            e.interval = d[6];
            alt->endpoints.push_back(e);
        }
        pos += dlen;
    }
    if (out.controlInterface < 0) {
        if (err) *err = "no UAC2 AudioControl interface";
        return false;
    }
    return true;
}

const AltSetting* choosePlaybackAlt(const ConfigInfo& cfg) {
    const AltSetting* best = nullptr;
    auto score = [](const AltSetting& a) {
        return (a.channels == 2 ? 1000 : 0) + a.bitResolution;
    };
    for (const auto& a : cfg.streamingAlts) {
        if (!a.hasGeneral || !a.hasFormat) continue;
        if (a.formatType != kFormatTypeI || (a.formats & kFormatPcm) == 0) continue;
        if (a.channels == 0 || a.subslotSize < 1 || a.subslotSize > 4) continue;
        const Endpoint* out = a.dataOut();
        if (!out || out->bytesPerInterval() < a.subslotSize * a.channels) continue;
        if (!best || score(a) > score(*best)) best = &a;
    }
    return best;
}

int resolveClockSource(const ConfigInfo& cfg, uint8_t terminalId,
                       const std::function<int(uint8_t)>& selectorPin, std::string* path) {
    auto t = cfg.terminals.find(terminalId);
    if (t == cfg.terminals.end()) {
        if (path) *path = "terminal " + std::to_string(terminalId) + " not found";
        return -1;
    }
    std::string p = "terminal " + std::to_string(terminalId);
    uint8_t id = t->second.clockSourceId;
    for (int hop = 0; hop < 8; ++hop) {
        auto c = cfg.clocks.find(id);
        if (c == cfg.clocks.end()) {
            if (path) *path = p + " -> clock " + std::to_string(id) + " not found";
            return -1;
        }
        const ClockEntity& e = c->second;
        if (e.subtype == kAcClockSource) {
            p += " -> clock source " + std::to_string(id);
            if (path) *path = p;
            return id;
        }
        if (e.sources.empty()) break;
        if (e.subtype == kAcClockSelector) {
            int pin = selectorPin ? selectorPin(id) : 1;
            if (pin < 1 || pin > static_cast<int>(e.sources.size())) pin = 1;
            p += " -> clock selector " + std::to_string(id) + " pin " + std::to_string(pin);
            id = e.sources[pin - 1];
        } else {
            p += " -> clock multiplier " + std::to_string(id);
            id = e.sources[0];
        }
    }
    if (path) *path = p + " -> no clock source";
    return -1;
}

bool parseRangeResponse(const uint8_t* data, size_t len, std::vector<RateRange>& out) {
    out.clear();
    if (len < 2) return false;
    const size_t n = le16(data);
    if (n == 0 || len < 2 + n * 12) return false;
    for (size_t i = 0; i < n; ++i) {
        const uint8_t* p = data + 2 + i * 12;
        out.push_back({le32(p), le32(p + 4), le32(p + 8)});
    }
    return true;
}

bool rangeContains(const std::vector<RateRange>& ranges, uint32_t rate) {
    for (const auto& r : ranges) {
        if (rate < r.min || rate > r.max) continue;
        if (r.res == 0) {
            if (rate == r.min || rate == r.max) return true;
        } else if ((rate - r.min) % r.res == 0) {
            return true;
        }
    }
    return false;
}

uint32_t chooseRate(const std::vector<RateRange>& ranges) {
    if (rangeContains(ranges, 48000)) return 48000;
    if (rangeContains(ranges, 44100)) return 44100;
    return 0;
}

double intervalMicros(uint8_t bInterval, bool highSpeed) {
    if (bInterval < 1) bInterval = 1;
    if (bInterval > 16) bInterval = 16;
    const double unit = highSpeed ? 125.0 : 1000.0;
    return unit * std::ldexp(1.0, bInterval - 1);
}

bool decodeFeedback(const uint8_t* data, int len, double nominalPerUnit,
                    double* framesPerUnit, int* shift) {
    if (len < 3 || nominalPerUnit <= 0) return false;
    uint32_t raw = data[0] | (data[1] << 8) | (data[2] << 16);
    double base;
    if (len >= 4) {
        raw |= static_cast<uint32_t>(data[3]) << 24;
        base = raw / 65536.0;
    } else {
        base = raw / 16384.0;
    }
    static const int kOrder[] = {0, 1, -1, 2, -2, 3, -3, 4, -4};
    for (int s : kOrder) {
        const double v = std::ldexp(base, s);
        if (v > nominalPerUnit * 0.75 && v < nominalPerUnit * 1.25) {
            *framesPerUnit = v;
            *shift = s;
            return true;
        }
    }
    return false;
}

std::string describe(const ConfigInfo& cfg) {
    std::string s;
    char buf[256];
    std::snprintf(buf, sizeof buf, "config %u, AudioControl interface %d\n",
                  cfg.configurationValue, cfg.controlInterface);
    s += buf;
    for (const auto& kv : cfg.clocks) {
        const ClockEntity& c = kv.second;
        const char* kind = c.subtype == kAcClockSource     ? "source"
                           : c.subtype == kAcClockSelector ? "selector"
                                                           : "multiplier";
        std::snprintf(buf, sizeof buf, "  clock %s id=%u attrs=0x%02x controls=0x%02x sources=%zu\n",
                      kind, c.id, c.attributes, c.controls, c.sources.size());
        s += buf;
    }
    for (const auto& kv : cfg.terminals) {
        const Terminal& t = kv.second;
        std::snprintf(buf, sizeof buf, "  %s terminal id=%u type=0x%04x clock=%u channels=%u\n",
                      t.subtype == kAcInputTerminal ? "input" : "output", t.id, t.type,
                      t.clockSourceId, t.channels);
        s += buf;
    }
    for (const auto& a : cfg.streamingAlts) {
        std::snprintf(buf, sizeof buf,
                      "  AS if=%u alt=%u link=%u fmtType=%u formats=0x%08x ch=%u subslot=%u bits=%u\n",
                      a.interfaceNumber, a.alternateSetting, a.terminalLink, a.formatType, a.formats,
                      a.channels, a.subslotSize, a.bitResolution);
        s += buf;
        for (const auto& e : a.endpoints) {
            std::snprintf(buf, sizeof buf,
                          "    ep 0x%02x %s attrs=0x%02x sync=%u usage=%u maxPacket=0x%04x (%d B) bInterval=%u\n",
                          e.address, e.isIn() ? "IN" : "OUT", e.attributes, e.syncType(), e.usageType(),
                          e.maxPacketRaw, e.bytesPerInterval(), e.interval);
            s += buf;
        }
    }
    return s;
}

std::string hex(const uint8_t* data, size_t len) {
    std::string s;
    char b[4];
    for (size_t i = 0; i < len; ++i) {
        std::snprintf(b, sizeof b, "%02x", data[i]);
        if (i) s += ' ';
        s += b;
    }
    return s;
}

}  // namespace uac2
