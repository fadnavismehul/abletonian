# Keep JNI entry points referenced by native C++ code (jni_bridge.cpp).
-keep class dev.abletonian.moveusbaudio.NativeBridge {
    native <methods>;
}
