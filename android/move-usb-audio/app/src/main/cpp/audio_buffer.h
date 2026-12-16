// Lock free ring buffer and sample format conversion. Header only, no
// Android or libusb dependency, so host-tests/ can build it.
#pragma once

#include <algorithm>
#include <atomic>
#include <cstdint>
#include <cstring>
#include <thread>
#include <vector>

namespace moveaudio {

// Single producer, single consumer ring of 16 bit stereo frames. Each frame
// is stored as one 32 bit word so a frame is never split. The producer is the
// Java tone, mic, file, or capture thread; the consumer is the libusb event thread.
class StereoRing {
public:
    // The backing store is allocated once at maxCapacityPow2 (default: the
    // initial capacity) and never reallocated, so a later reset() to any
    // capacity up to that maximum only changes the index mask. A reader or
    // writer that races a reset can then see stale data but can never touch
    // freed or out of range memory. Callers still must not run both sides
    // during a reset if they need the contents to be meaningful.
    explicit StereoRing(uint32_t capacityPow2, uint32_t maxCapacityPow2 = 0)
        : buf_(std::max(capacityPow2, maxCapacityPow2)), mask_(capacityPow2 - 1) {}

    uint32_t capacity() const { return mask_.load(std::memory_order_relaxed) + 1; }
    uint32_t maxCapacity() const { return static_cast<uint32_t>(buf_.size()); }
    uint32_t fill() const {
        return head_.load(std::memory_order_acquire) - tail_.load(std::memory_order_acquire);
    }
    uint32_t space() const { return capacity() - fill(); }

    // Producer side. Writes up to frames, returns how many fit.
    uint32_t write(const int16_t* interleaved, uint32_t frames) {
        const uint32_t mask = mask_.load(std::memory_order_relaxed);
        const uint32_t head = head_.load(std::memory_order_relaxed);
        const uint32_t tail = tail_.load(std::memory_order_acquire);
        const uint32_t used = head - tail;
        // Defensive: a racing reset can make head - tail look larger than the capacity.
        uint32_t n = used > mask ? 0 : (mask + 1) - used;
        if (frames < n) n = frames;
        for (uint32_t i = 0; i < n; ++i) {
            const uint32_t w = static_cast<uint16_t>(interleaved[2 * i]) |
                               (static_cast<uint32_t>(static_cast<uint16_t>(interleaved[2 * i + 1])) << 16);
            buf_[(head + i) & mask] = w;
        }
        head_.store(head + n, std::memory_order_release);
        return n;
    }

    // Consumer side. Reads up to frames into interleaved, returns how many.
    uint32_t read(int16_t* interleaved, uint32_t frames) {
        const uint32_t tail = tail_.load(std::memory_order_relaxed);
        const uint32_t head = head_.load(std::memory_order_acquire);
        const uint32_t mask = mask_.load(std::memory_order_relaxed);
        uint32_t n = head - tail;
        if (n > mask + 1) n = 0;  // racing reset; see write()
        if (frames < n) n = frames;
        for (uint32_t i = 0; i < n; ++i) {
            const uint32_t w = buf_[(tail + i) & mask];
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
        const uint32_t w = buf_[tail & mask_.load(std::memory_order_relaxed)];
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

    // Meaningful only while neither side is running (MoveStreamer quiesces the
    // producer first). capacityPow2 must be a power of 2 and at most
    // maxCapacity(); the backing store is never reallocated, so a stray
    // concurrent access stays in bounds.
    void reset(uint32_t capacityPow2) {
        if (capacityPow2 > buf_.size()) capacityPow2 = static_cast<uint32_t>(buf_.size());
        std::fill(buf_.begin(), buf_.begin() + capacityPow2, 0u);
        mask_.store(capacityPow2 - 1, std::memory_order_relaxed);
        clear();
    }

private:
    std::vector<uint32_t> buf_;  // fixed size after construction
    std::atomic<uint32_t> mask_;
    // Separate cache lines so producer and consumer do not false-share.
    alignas(64) std::atomic<uint32_t> head_{0};
    alignas(64) std::atomic<uint32_t> tail_{0};
};

// Gate between producer threads (Java, arbitrary count) and a resetter that
// clears or resizes the ring and DSP state. A producer calls enter() before it
// touches shared state and leave() after, only if enter() returned true. The
// resetter holds a Quiesce: it closes the gate, then waits until every
// producer that got in has left. Producers that arrive meanwhile get false
// and drop their frames. Producers never block and never take a lock.
// Both sides use seq_cst so either the producer sees the closed gate or the
// resetter sees the producer's count (the usual store/load handshake).
class WriterGate {
public:
    bool enter() {
        active_.fetch_add(1, std::memory_order_seq_cst);
        if (open_.load(std::memory_order_seq_cst)) return true;
        active_.fetch_sub(1, std::memory_order_seq_cst);
        return false;
    }
    void leave() { active_.fetch_sub(1, std::memory_order_seq_cst); }

    // Resetters must be serialized by the caller (MoveStreamer holds mu_).
    class Quiesce {
    public:
        explicit Quiesce(WriterGate& g) : g_(g) {
            g_.open_.store(false, std::memory_order_seq_cst);
            // A producer holds the count for one write() call only, so this is short.
            while (g_.active_.load(std::memory_order_seq_cst) > 0) std::this_thread::yield();
        }
        ~Quiesce() { g_.open_.store(true, std::memory_order_seq_cst); }
        Quiesce(const Quiesce&) = delete;
        Quiesce& operator=(const Quiesce&) = delete;

    private:
        WriterGate& g_;
    };

private:
    std::atomic<bool> open_{true};
    std::atomic<int> active_{0};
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
