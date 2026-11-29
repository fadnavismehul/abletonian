// Bounded, allocation-free in-memory diagnostic log ring so the Android app
// can display and share native logs (including Move's raw UAC2 descriptors)
// without requiring READ_LOGS permission.
#pragma once

#include <array>
#include <chrono>
#include <cstdarg>
#include <cstdio>
#include <mutex>
#include <string>

namespace moveaudio {

class DiagLog {
public:
    static constexpr size_t kMaxLines = 512;
    static constexpr size_t kMaxLineLen = 256;

    static DiagLog& instance() {
        static DiagLog log;
        return log;
    }

    void append(char level, const char* fmt, ...) {
        char msg[kMaxLineLen - 32];
        va_list ap;
        va_start(ap, fmt);
        std::vsnprintf(msg, sizeof msg, fmt, ap);
        va_end(ap);

        const auto now = std::chrono::steady_clock::now().time_since_epoch();
        const auto ms = std::chrono::duration_cast<std::chrono::milliseconds>(now).count();
        const long long sec = (ms / 1000) % 100000;
        const long long rem = ms % 1000;

        std::lock_guard<std::mutex> lock(mu_);
        char* slot = lines_[writeIdx_ % kMaxLines].data();
        std::snprintf(slot, kMaxLineLen, "%5lld.%03lld %c/native: %s", sec, rem, level, msg);
        ++writeIdx_;
        if (count_ < kMaxLines) ++count_;
    }

    std::string dump() const {
        std::lock_guard<std::mutex> lock(mu_);
        std::string out;
        out.reserve(count_ * 80);
        const size_t start = writeIdx_ >= count_ ? writeIdx_ - count_ : 0;
        for (size_t i = 0; i < count_; ++i) {
            out += lines_[(start + i) % kMaxLines].data();
            out += '\n';
        }
        return out;
    }

    void clear() {
        std::lock_guard<std::mutex> lock(mu_);
        writeIdx_ = 0;
        count_ = 0;
    }

private:
    DiagLog() = default;
    mutable std::mutex mu_;
    std::array<std::array<char, kMaxLineLen>, kMaxLines> lines_{};
    size_t writeIdx_ = 0;
    size_t count_ = 0;
};

}  // namespace moveaudio
