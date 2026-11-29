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
// Java tone, mic, file, or capture thread; the consumer is the libusb event thread.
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
            const uint32_t w = static_cast<uint16_t>(interleaved[2 * i]) |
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

    // Consumer side. Pops a single stereo frame, returning false when empty.
    bool popOne(int16_t& l, int16_t& r) {
        const uint32_t tail = tail_.load(std::memory_order_relaxed);
        const uint32_t head = head_.load(std::memory_order_acquire);
        if (head == tail) return false;
        const uint32_t w = buf_[tail & mask_];
        l = static_cast<int16_t>(w & 0xFFFF);
        r = static_cast<int16_t>(w >> 16);
        tail_.store(tail + 1, std::memory_order_release);
        return true;
    }

    // Only safe while neither side is running.
    void clear() {
        head_.store(0, std::memory_order_relaxed);
        tail_.store(0, std::memory_order_relaxed);
    }

    // Only safe while neither side is running. capacityPow2 must be a power of 2.
    void reset(uint32_t capacityPow2) {
        buf_.assign(capacityPow2, 0);
        mask_ = capacityPow2 - 1;
        clear();
    }

private:
    std::vector<uint32_t> buf_;
    uint32_t mask_;
    // Separate cache lines so producer and consumer do not false-share.
    alignas(64) std::atomic<uint32_t> head_{0};
    alignas(64) std::atomic<uint32_t> tail_{0};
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
    if (frames <= 0) return;
    // Fast paths for the common 2-channel UAC2 formats without redundant memset.
    if (f.channels == 2) {
        if (f.subslotBytes == 2) {
            std::memcpy(out, in, static_cast<size_t>(frames) * 4);
            return;
        }
        if (f.subslotBytes == 3) {
            uint8_t* p = out;
            for (int i = 0; i < frames; ++i) {
                const uint16_t l = static_cast<uint16_t>(in[2 * i]);
                const uint16_t r = static_cast<uint16_t>(in[2 * i + 1]);
                p[0] = 0;
                p[1] = static_cast<uint8_t>(l & 0xFF);
                p[2] = static_cast<uint8_t>(l >> 8);
                p[3] = 0;
                p[4] = static_cast<uint8_t>(r & 0xFF);
                p[5] = static_cast<uint8_t>(r >> 8);
                p += 6;
            }
            return;
        }
        if (f.subslotBytes == 4) {
            uint8_t* p = out;
            for (int i = 0; i < frames; ++i) {
                const uint16_t l = static_cast<uint16_t>(in[2 * i]);
                const uint16_t r = static_cast<uint16_t>(in[2 * i + 1]);
                p[0] = 0;
                p[1] = 0;
                p[2] = static_cast<uint8_t>(l & 0xFF);
                p[3] = static_cast<uint8_t>(l >> 8);
                p[4] = 0;
                p[5] = 0;
                p[6] = static_cast<uint8_t>(r & 0xFF);
                p[7] = static_cast<uint8_t>(r >> 8);
                p += 8;
            }
            return;
        }
    }

    const int bpf = f.bytesPerFrame();
    std::memset(out, 0, static_cast<size_t>(frames) * bpf);
    for (int i = 0; i < frames; ++i) {
        const int16_t l = in[2 * i];
        const int16_t r = in[2 * i + 1];
        uint8_t* frame = out + static_cast<size_t>(i) * bpf;
        auto put = [&](int ch, int16_t v) {
            uint8_t* s = frame + ch * f.subslotBytes;
            const uint16_t u = static_cast<uint16_t>(v);
            s[f.subslotBytes - 2] = static_cast<uint8_t>(u & 0xFF);
            s[f.subslotBytes - 1] = static_cast<uint8_t>(u >> 8);
        };
        if (f.subslotBytes == 1) {
            frame[0] = static_cast<uint8_t>(
                static_cast<uint16_t>(f.channels == 1 ? (static_cast<int>(l) + r) / 2 : l) >> 8);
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
