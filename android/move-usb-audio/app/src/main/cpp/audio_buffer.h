// Lock free ring buffer and sample format conversion. Header only, no
// Android or libusb dependency, so host-tests/ can build it.
#pragma once

#include <atomic>
#include <cstdint>
#include <cstring>
#include <vector>

namespace moveaudio {

// Single producer, single consumer ring of 16 bit stereo frames. Each frame
// is stored as one 32 bit word so a frame is never split. The producer is the
// Java tone or capture thread; the consumer is the libusb event thread.
class StereoRing {
public:
    explicit StereoRing(uint32_t capacityPow2) : buf_(capacityPow2), mask_(capacityPow2 - 1) {}

    uint32_t capacity() const { return mask_ + 1; }
    uint32_t fill() const {
        return head_.load(std::memory_order_acquire) - tail_.load(std::memory_order_acquire);
    }
    uint32_t space() const { return capacity() - fill(); }

    // Producer side. Writes up to frames, returns how many fit.
    uint32_t write(const int16_t* interleaved, uint32_t frames) {
        const uint32_t head = head_.load(std::memory_order_relaxed);
        const uint32_t tail = tail_.load(std::memory_order_acquire);
        uint32_t n = capacity() - (head - tail);
        if (frames < n) n = frames;
        for (uint32_t i = 0; i < n; ++i) {
            uint32_t w = static_cast<uint16_t>(interleaved[2 * i]) |
                         (static_cast<uint32_t>(static_cast<uint16_t>(interleaved[2 * i + 1])) << 16);
            buf_[(head + i) & mask_] = w;
        }
        head_.store(head + n, std::memory_order_release);
        return n;
    }

    // Consumer side. Reads up to frames into interleaved, returns how many.
    uint32_t read(int16_t* interleaved, uint32_t frames) {
        const uint32_t tail = tail_.load(std::memory_order_relaxed);
        const uint32_t head = head_.load(std::memory_order_acquire);
        uint32_t n = head - tail;
        if (frames < n) n = frames;
        for (uint32_t i = 0; i < n; ++i) {
            const uint32_t w = buf_[(tail + i) & mask_];
            interleaved[2 * i] = static_cast<int16_t>(w & 0xFFFF);
            interleaved[2 * i + 1] = static_cast<int16_t>(w >> 16);
        }
        tail_.store(tail + n, std::memory_order_release);
        return n;
    }

    // Only safe while neither side is running.
    void clear() { tail_.store(head_.load()); }

private:
    std::vector<uint32_t> buf_;
    const uint32_t mask_;
    std::atomic<uint32_t> head_{0};
    std::atomic<uint32_t> tail_{0};
};

struct OutFormat {
    int channels = 2;
    int subslotBytes = 2;
    int bytesPerFrame() const { return channels * subslotBytes; }
};

// Converts 16 bit stereo to the device format. UAC samples are little endian
// and MSB justified within the subslot (Audio Data Formats 2.0 spec 2.3.1.6),
// so the 16 bit value goes in the top bytes. Stereo goes to the first two
// channels, the rest are zero. A mono device gets the average of left and right.
inline void convertFrames(const int16_t* in, int frames, const OutFormat& f, uint8_t* out) {
    const int bpf = f.bytesPerFrame();
    std::memset(out, 0, static_cast<size_t>(frames) * bpf);
    for (int i = 0; i < frames; ++i) {
        int16_t l = in[2 * i], r = in[2 * i + 1];
        uint8_t* frame = out + static_cast<size_t>(i) * bpf;
        auto put = [&](int ch, int16_t v) {
            uint8_t* s = frame + ch * f.subslotBytes;
            const uint16_t u = static_cast<uint16_t>(v);
            s[f.subslotBytes - 2] = static_cast<uint8_t>(u & 0xFF);
            s[f.subslotBytes - 1] = static_cast<uint8_t>(u >> 8);
        };
        if (f.subslotBytes == 1) {
            // 8 bit subslots: keep the top byte only.
            frame[0] = static_cast<uint8_t>(static_cast<uint16_t>(f.channels == 1 ? (l + r) / 2 : l) >> 8);
            if (f.channels > 1) frame[1] = static_cast<uint8_t>(static_cast<uint16_t>(r) >> 8);
            continue;
        }
        if (f.channels == 1) {
            put(0, static_cast<int16_t>((static_cast<int>(l) + r) / 2));
        } else {
            put(0, l);
            put(1, r);
        }
    }
}

}  // namespace moveaudio
