// Allocation-free real-time audio DSP helpers: latency profile sizing,
// smoothed input gain + mono fold + peak/clip metering, PI-controlled 4-point
// Hermite drift-compensating resampler, and smoothed USB feedback tracker.
// Header only with no Android or libusb dependency so host-tests/ tests it.
#pragma once

#include <algorithm>
#include <atomic>
#include <cmath>
#include <cstdint>

#include "audio_buffer.h"

namespace moveaudio {

enum class LatencyProfile : int {
    Low = 0,
    Normal = 1,
    Safe = 2,
};

struct LatencyConfig {
    uint32_t ringCapacityFrames = 8192;
    uint32_t targetFillMs = 40;
    int outTransfers = 6;

    uint32_t targetFillFrames(uint32_t sampleRate) const {
        if (sampleRate == 0) return ringCapacityFrames / 4;
        const uint32_t target = static_cast<uint32_t>((static_cast<uint64_t>(sampleRate) * targetFillMs) / 1000);
        // Always stay comfortably inside [128, capacity/2] so there is headroom both ways.
        return std::max<uint32_t>(128, std::min<uint32_t>(target, ringCapacityFrames / 2));
    }
};

inline LatencyConfig latencyConfigFor(LatencyProfile profile) {
    switch (profile) {
        case LatencyProfile::Low:
            return LatencyConfig{4096, 20, 4};
        case LatencyProfile::Safe:
            return LatencyConfig{16384, 80, 8};
        case LatencyProfile::Normal:
        default:
            return LatencyConfig{8192, 40, 6};
    }
}

// Largest ring any profile uses. A ring allocated at this size never has to be
// reallocated when the latency profile changes.
inline uint32_t maxRingCapacityFrames() {
    return std::max({latencyConfigFor(LatencyProfile::Low).ringCapacityFrames,
                     latencyConfigFor(LatencyProfile::Normal).ringCapacityFrames,
                     latencyConfigFor(LatencyProfile::Safe).ringCapacityFrames});
}

// Applies smoothed linear gain and optional mono sum, clips cleanly to 16-bit
// PCM, and records atomic peak levels and clip flags for UI polling.
class GainAndMeterProcessor {
public:
    static constexpr float kMinGain = 0.0f;
    static constexpr float kMaxGain = 4.0f;  // +12.04 dB

    void setGainLinear(float gain) {
        const float clamped = std::max(kMinGain, std::min(kMaxGain, gain));
        targetGain_.store(clamped, std::memory_order_relaxed);
    }

    float gainLinear() const { return targetGain_.load(std::memory_order_relaxed); }

    void setMono(bool mono) { mono_.store(mono, std::memory_order_relaxed); }
    bool isMono() const { return mono_.load(std::memory_order_relaxed); }

    void reset() {
        currentGain_ = targetGain_.load(std::memory_order_relaxed);
        peakLeftMilli_.store(0, std::memory_order_relaxed);
        peakRightMilli_.store(0, std::memory_order_relaxed);
        clipped_.store(false, std::memory_order_relaxed);
    }

    // Processes `frames` stereo 16-bit samples from `in` to `out` (in-place safe).
    void process(const int16_t* in, int16_t* out, int frames) {
        if (frames <= 0) return;
        const float target = targetGain_.load(std::memory_order_relaxed);
        const bool mono = mono_.load(std::memory_order_relaxed);
        // ~4 ms smoothing constant at 48 kHz so gain sweeps are click-free.
        constexpr float kAlpha = 0.005f;

        float g = currentGain_;
        int maxL = 0;
        int maxR = 0;
        bool clip = false;

        for (int i = 0; i < frames; ++i) {
            g += (target - g) * kAlpha;
            float l = static_cast<float>(in[2 * i]);
            float r = static_cast<float>(in[2 * i + 1]);
            if (mono) {
                const float m = 0.5f * (l + r);
                l = m;
                r = m;
            }
            l *= g;
            r *= g;

            if (l >= 32767.0f) {
                l = 32767.0f;
                clip = true;
            } else if (l <= -32768.0f) {
                l = -32768.0f;
                clip = true;
            }
            if (r >= 32767.0f) {
                r = 32767.0f;
                clip = true;
            } else if (r <= -32768.0f) {
                r = -32768.0f;
                clip = true;
            }

            const int16_t outL = static_cast<int16_t>(std::lrintf(l));
            const int16_t outR = static_cast<int16_t>(std::lrintf(r));
            out[2 * i] = outL;
            out[2 * i + 1] = outR;

            const int absL = outL == -32768 ? 32768 : (outL < 0 ? -outL : outL);
            const int absR = outR == -32768 ? 32768 : (outR < 0 ? -outR : outR);
            if (absL > maxL) maxL = absL;
            if (absR > maxR) maxR = absR;
        }

        if (std::fabs(target - g) < 1e-5f) g = target;
        currentGain_ = g;

        const int peakLMilli = std::min(10000, static_cast<int>((static_cast<int64_t>(maxL) * 10000) / 32768));
        const int peakRMilli = std::min(10000, static_cast<int>((static_cast<int64_t>(maxR) * 10000) / 32768));
        atomicMax(peakLeftMilli_, peakLMilli);
        atomicMax(peakRightMilli_, peakRMilli);
        if (clip) clipped_.store(true, std::memory_order_relaxed);
    }

    // Reads and resets accumulated peaks since the previous poll.
    void consumeMeter(int& peakLeftMilli, int& peakRightMilli, bool& clipped) {
        peakLeftMilli = peakLeftMilli_.exchange(0, std::memory_order_relaxed);
        peakRightMilli = peakRightMilli_.exchange(0, std::memory_order_relaxed);
        clipped = clipped_.exchange(false, std::memory_order_relaxed);
    }

private:
    static void atomicMax(std::atomic<int>& dst, int val) {
        int cur = dst.load(std::memory_order_relaxed);
        while (val > cur && !dst.compare_exchange_weak(cur, val, std::memory_order_relaxed)) {
        }
    }

    std::atomic<float> targetGain_{1.0f};
    std::atomic<bool> mono_{false};
    float currentGain_ = 1.0f;

    std::atomic<int> peakLeftMilli_{0};
    std::atomic<int> peakRightMilli_{0};
    std::atomic<bool> clipped_{false};
};

// 4-point cubic Hermite drift-compensating resampler with a PI controller that
// locks the ring buffer fill to a target depth, preventing long-term underruns
// and overruns caused by crystal clock drift between the phone and USB device.
class DriftResampler {
public:
    static constexpr double kMaxDeltaRatio = 0.005;  // +/- 5000 ppm (+/- 0.5%)

    void reset(uint32_t targetFillFrames) {
        targetFill_ = targetFillFrames > 0 ? static_cast<double>(targetFillFrames) : 1024.0;
        smoothedFill_ = targetFill_;
        integral_ = 0.0;
        ratio_ = 1.0;
        phase_ = 0.0;
        seeded_ = false;
        for (int i = 0; i < 4; ++i) {
            histL_[i] = 0;
            histR_[i] = 0;
        }
    }

    // Updates the PI controller once per USB transfer (~1 ms).
    void updateControl(uint32_t currentFill, double dtSeconds) {
        if (dtSeconds <= 0.0 || targetFill_ <= 0.0) return;
        // Exponentially smooth ring fill to ignore packetization sawtooth jitter.
        const double alpha = std::min(1.0, dtSeconds / 0.15);
        smoothedFill_ += (static_cast<double>(currentFill) - smoothedFill_) * alpha;

        // Positive error => ring is fuller than target => consume slightly faster (ratio > 1).
        double err = (smoothedFill_ - targetFill_) / targetFill_;
        err = std::max(-1.0, std::min(1.0, err));

        // Critically damped PI gains (~0.45 rad/s natural frequency at 40 ms target):
        // converges to +/- 500 ppm clock drift within ~10 s with minimal overshoot
        // while keeping pitch shift below human audibility.
        constexpr double kKp = 0.030;
        constexpr double kKi = 0.008;
        integral_ += err * dtSeconds;
        const double maxInt = kMaxDeltaRatio / kKi;
        integral_ = std::max(-maxInt, std::min(maxInt, integral_));

        double delta = kKp * err + kKi * integral_;
        delta = std::max(-kMaxDeltaRatio, std::min(kMaxDeltaRatio, delta));
        ratio_ = 1.0 + delta;
    }

    double ratio() const { return ratio_; }
    int64_t driftPpm() const { return static_cast<int64_t>(std::llround((ratio_ - 1.0) * 1e6)); }

    // Produces `outFrames` stereo frames from `ring` into `out`.
    // Returns the number of valid output frames produced (remainder should be zero-padded).
    int pull(StereoRing& ring, int16_t* out, int outFrames) {
        if (outFrames <= 0) return 0;

        // Seed history with the first 4 frames on startup.
        if (!seeded_) {
            if (ring.fill() < 4) return 0;
            for (int i = 0; i < 4; ++i) {
                ring.popOne(histL_[i], histR_[i]);
            }
            phase_ = 0.0;
            seeded_ = true;
        }

        // Fast bypass when ratio is essentially unity and phase is zero.
        if (std::fabs(ratio_ - 1.0) < 1e-7 && phase_ < 1e-7) {
            int produced = 0;
            while (produced < outFrames) {
                out[2 * produced] = histL_[1];
                out[2 * produced + 1] = histR_[1];
                ++produced;
                int16_t nl = 0, nr = 0;
                if (!ring.popOne(nl, nr)) {
                    seeded_ = false;
                    return produced;
                }
                shiftIn(nl, nr);
            }
            return produced;
        }

        int produced = 0;
        while (produced < outFrames) {
            while (phase_ >= 1.0) {
                int16_t nl = 0, nr = 0;
                if (!ring.popOne(nl, nr)) {
                    seeded_ = false;
                    return produced;
                }
                shiftIn(nl, nr);
                phase_ -= 1.0;
            }
            const float t = static_cast<float>(phase_);
            out[2 * produced] = hermite(histL_, t);
            out[2 * produced + 1] = hermite(histR_, t);
            ++produced;
            phase_ += ratio_;
        }
        return produced;
    }

private:
    void shiftIn(int16_t l, int16_t r) {
        histL_[0] = histL_[1];
        histL_[1] = histL_[2];
        histL_[2] = histL_[3];
        histL_[3] = l;
        histR_[0] = histR_[1];
        histR_[1] = histR_[2];
        histR_[2] = histR_[3];
        histR_[3] = r;
    }

    static int16_t hermite(const int16_t y[4], float t) {
        const float y0 = static_cast<float>(y[0]);
        const float y1 = static_cast<float>(y[1]);
        const float y2 = static_cast<float>(y[2]);
        const float y3 = static_cast<float>(y[3]);
        const float c0 = y1;
        const float c1 = 0.5f * (y2 - y0);
        const float c2 = y0 - 2.5f * y1 + 2.0f * y2 - 0.5f * y3;
        const float c3 = 0.5f * (y3 - y0) + 1.5f * (y1 - y2);
        const float v = ((c3 * t + c2) * t + c1) * t + c0;
        if (v >= 32767.0f) return 32767;
        if (v <= -32768.0f) return -32768;
        return static_cast<int16_t>(std::lrintf(v));
    }

    double targetFill_ = 1920.0;
    double smoothedFill_ = 1920.0;
    double integral_ = 0.0;
    double ratio_ = 1.0;
    double phase_ = 0.0;
    bool seeded_ = false;
    int16_t histL_[4] = {};
    int16_t histR_[4] = {};
};

// Smooths decoded explicit feedback values with an EMA, rejects isolated
// single-packet spikes, and expires stale feedback after 500 ms.
class FeedbackTracker {
public:
    static constexpr int64_t kStaleTimeoutMs = 500;

    void reset(double nominalFramesPerPacket) {
        nominal_ = nominalFramesPerPacket;
        filtered_ = 0.0;
        pendingOutlier_ = 0.0;
        locked_ = false;
        lastUpdateMs_ = 0;
        outlierStreak_ = 0;
        validCount_ = 0;
        rejectedCount_ = 0;
    }

    // Returns true if the sample was accepted into the smoothed estimate.
    bool push(double framesPerPacket, int64_t nowMs) {
        if (nominal_ <= 0.0 || framesPerPacket <= 0.0) {
            ++rejectedCount_;
            return false;
        }
        // Reject samples outside +/- 25% of nominal.
        if (framesPerPacket < nominal_ * 0.75 || framesPerPacket > nominal_ * 1.25) {
            ++rejectedCount_;
            return false;
        }
        if (!locked_) {
            filtered_ = framesPerPacket;
            locked_ = true;
            lastUpdateMs_ = nowMs;
            outlierStreak_ = 0;
            pendingOutlier_ = 0.0;
            ++validCount_;
            return true;
        }
        // Reject isolated spikes > 2% away from the locked estimate unless 3
        // consecutive packets agree with each other within 1% (a genuine rate step).
        const double relDiff = std::fabs(framesPerPacket - filtered_) / filtered_;
        if (relDiff > 0.02) {
            if (outlierStreak_ > 0 &&
                std::fabs(framesPerPacket - pendingOutlier_) / pendingOutlier_ <= 0.01) {
                ++outlierStreak_;
            } else {
                pendingOutlier_ = framesPerPacket;
                outlierStreak_ = 1;
            }
            if (outlierStreak_ < 3) {
                ++rejectedCount_;
                return false;
            }
            // Three consecutive agreeing packets: re-lock cleanly.
            filtered_ = framesPerPacket;
            outlierStreak_ = 0;
            pendingOutlier_ = 0.0;
        } else {
            outlierStreak_ = 0;
            pendingOutlier_ = 0.0;
            constexpr double kAlpha = 0.25;
            filtered_ += (framesPerPacket - filtered_) * kAlpha;
        }
        lastUpdateMs_ = nowMs;
        ++validCount_;
        return true;
    }

    bool isActive(int64_t nowMs) const {
        return locked_ && (nowMs - lastUpdateMs_) <= kStaleTimeoutMs;
    }

    double framesPerPacket(int64_t nowMs) const {
        return isActive(nowMs) ? filtered_ : nominal_;
    }

    int64_t validCount() const { return validCount_; }
    int64_t rejectedCount() const { return rejectedCount_; }

private:
    double nominal_ = 0.0;
    double filtered_ = 0.0;
    double pendingOutlier_ = 0.0;
    bool locked_ = false;
    int64_t lastUpdateMs_ = 0;
    int outlierStreak_ = 0;
    int64_t validCount_ = 0;
    int64_t rejectedCount_ = 0;
};

}  // namespace moveaudio
