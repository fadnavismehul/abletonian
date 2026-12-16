#pragma once

// Everything the app logs uses this one logcat tag and is also mirrored to
// DiagLog so the in-app diagnostics screen can display and export it.
#define MOVE_LOG_TAG "MoveUsbAudio"

#include "diag_log.h"

#ifdef __ANDROID__
#include <android/log.h>
#define LOGI(...)                                                        \
    do {                                                                 \
        __android_log_print(ANDROID_LOG_INFO, MOVE_LOG_TAG, __VA_ARGS__); \
        moveaudio::DiagLog::instance().append('I', __VA_ARGS__);         \
    } while (0)
#define LOGW(...)                                                        \
    do {                                                                 \
        __android_log_print(ANDROID_LOG_WARN, MOVE_LOG_TAG, __VA_ARGS__); \
        moveaudio::DiagLog::instance().append('W', __VA_ARGS__);         \
    } while (0)
#define LOGE(...)                                                         \
    do {                                                                  \
        __android_log_print(ANDROID_LOG_ERROR, MOVE_LOG_TAG, __VA_ARGS__); \
        moveaudio::DiagLog::instance().append('E', __VA_ARGS__);          \
    } while (0)
#else
#include <cstdio>
#define LOGI(...)                                            \
    do {                                                     \
        std::fprintf(stderr, __VA_ARGS__);                   \
        std::fputc('\n', stderr);                            \
        moveaudio::DiagLog::instance().append('I', __VA_ARGS__); \
    } while (0)
#define LOGW(...) LOGI(__VA_ARGS__)
#define LOGE(...) LOGI(__VA_ARGS__)
#endif
