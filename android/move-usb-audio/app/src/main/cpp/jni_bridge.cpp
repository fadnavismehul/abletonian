// JNI entry points for dev.abletonian.moveusbaudio.NativeBridge.
#include <jni.h>

#include "diag_log.h"
#include "log.h"
#include "move_streamer.h"

namespace {
moveaudio::MoveStreamer& streamer() {
    static moveaudio::MoveStreamer s;
    return s;
}
}  // namespace

#define JNI_FN(name) Java_dev_abletonian_moveusbaudio_NativeBridge_##name

extern "C" {

JNIEXPORT jboolean JNICALL JNI_FN(nativeOpen)(JNIEnv*, jobject, jint fd) {
    LOGI("nativeOpen fd=%d", fd);
    return streamer().open(fd) ? JNI_TRUE : JNI_FALSE;
}

JNIEXPORT jboolean JNICALL JNI_FN(nativeStart)(JNIEnv*, jobject) {
    return streamer().start() ? JNI_TRUE : JNI_FALSE;
}

JNIEXPORT void JNICALL JNI_FN(nativeStop)(JNIEnv*, jobject) { streamer().stop(); }

JNIEXPORT void JNICALL JNI_FN(nativeClose)(JNIEnv*, jobject) { streamer().close(); }

JNIEXPORT jstring JNICALL JNI_FN(nativeInfo)(JNIEnv* env, jobject) {
    return env->NewStringUTF(streamer().info().c_str());
}

JNIEXPORT jstring JNICALL JNI_FN(nativeLastError)(JNIEnv* env, jobject) {
    return env->NewStringUTF(streamer().lastError().c_str());
}

JNIEXPORT jint JNICALL JNI_FN(nativeSampleRate)(JNIEnv*, jobject) {
    return static_cast<jint>(streamer().sampleRate());
}

JNIEXPORT jint JNICALL JNI_FN(nativeFreeFrames)(JNIEnv*, jobject) { return streamer().freeFrames(); }

JNIEXPORT jint JNICALL JNI_FN(nativeRingFillFrames)(JNIEnv*, jobject) {
    return streamer().ringFillFrames();
}

JNIEXPORT jint JNICALL JNI_FN(nativeTargetFillFrames)(JNIEnv*, jobject) {
    return streamer().targetFillFrames();
}

JNIEXPORT void JNICALL JNI_FN(nativeSetGain)(JNIEnv*, jobject, jfloat gainLinear) {
    streamer().setGainLinear(gainLinear);
}

JNIEXPORT void JNICALL JNI_FN(nativeSetMono)(JNIEnv*, jobject, jboolean mono) {
    streamer().setMono(mono == JNI_TRUE);
}

JNIEXPORT void JNICALL JNI_FN(nativeSetLatencyProfile)(JNIEnv*, jobject, jint profile) {
    moveaudio::LatencyProfile p = moveaudio::LatencyProfile::Normal;
    if (profile == 0) p = moveaudio::LatencyProfile::Low;
    else if (profile == 2) p = moveaudio::LatencyProfile::Safe;
    streamer().setLatencyProfile(p);
}

JNIEXPORT jstring JNICALL JNI_FN(nativeGetLogs)(JNIEnv* env, jobject) {
    const std::string dump = moveaudio::DiagLog::instance().dump();
    return env->NewStringUTF(dump.c_str());
}

JNIEXPORT void JNICALL JNI_FN(nativeClearLogs)(JNIEnv*, jobject) {
    moveaudio::DiagLog::instance().clear();
}

JNIEXPORT jlongArray JNICALL JNI_FN(nativeStats)(JNIEnv* env, jobject) {
    const moveaudio::Stats s = streamer().stats();
    const jlong v[] = {s.ringFill,
                       s.ringCapacity,
                       s.underruns,
                       s.overruns,
                       s.packetsSent,
                       s.packetErrors,
                       s.feedbackActive,
                       s.framesPerPacketMilli,
                       s.streaming,
                       s.sampleRate,
                       s.peakLeftMilli,
                       s.peakRightMilli,
                       s.clipped,
                       s.driftPpm,
                       s.targetFillFrames,
                       s.deviceLost,
                       s.highSpeed,
                       s.channels,
                       s.bitResolution,
                       s.subslotBytes,
                       s.feedbackPackets};
    const jsize n = sizeof v / sizeof v[0];
    jlongArray out = env->NewLongArray(n);
    env->SetLongArrayRegion(out, 0, n, v);
    return out;
}

JNIEXPORT jint JNICALL JNI_FN(nativeWriteShorts)(JNIEnv* env, jobject, jshortArray data, jint frames) {
    jshort* p = env->GetShortArrayElements(data, nullptr);
    const int n = streamer().write(reinterpret_cast<const int16_t*>(p), frames);
    env->ReleaseShortArrayElements(data, p, JNI_ABORT);
    return n;
}

JNIEXPORT jint JNICALL JNI_FN(nativeWriteDirect)(JNIEnv* env, jobject, jobject buffer, jint frames) {
    auto* p = static_cast<const int16_t*>(env->GetDirectBufferAddress(buffer));
    if (!p) return 0;
    return streamer().write(p, frames);
}

}  // extern "C"
