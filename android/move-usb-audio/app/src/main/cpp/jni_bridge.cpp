// JNI entry points for dev.abletonian.moveusbaudio.NativeBridge.
#include <jni.h>

#include <memory>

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

JNIEXPORT jlongArray JNICALL JNI_FN(nativeStats)(JNIEnv* env, jobject) {
    const moveaudio::Stats s = streamer().stats();
    const jlong v[] = {s.ringFill,     s.ringCapacity,   s.underruns,
                       s.overruns,     s.packetsSent,    s.packetErrors,
                       s.feedbackActive, s.framesPerPacketMilli, s.streaming,
                       s.sampleRate};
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
