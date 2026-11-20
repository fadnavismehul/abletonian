cmake_minimum_required(VERSION 3.22)
project(moveusbaudio C CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

# libusb 1.0.30, vendored unmodified from the upstream release tarball
# (sha256 fea36f34f9156400209595e300840767ab1a385ede1dc7ee893015aea9c6dbaf).
# Only the Linux usbfs backend is built. LGPL 2.1, built as its own shared
# library so it can be replaced.
set(LIBUSB_DIR ${CMAKE_CURRENT_SOURCE_DIR}/third_party/libusb-1.0.30)
add_library(usb-1.0 SHARED
    ${LIBUSB_DIR}/libusb/core.c
    ${LIBUSB_DIR}/libusb/descriptor.c
    ${LIBUSB_DIR}/libusb/hotplug.c
    ${LIBUSB_DIR}/libusb/io.c
    ${LIBUSB_DIR}/libusb/sync.c
    ${LIBUSB_DIR}/libusb/strerror.c
    ${LIBUSB_DIR}/libusb/os/linux_usbfs.c
    ${LIBUSB_DIR}/libusb/os/linux_netlink.c
    ${LIBUSB_DIR}/libusb/os/events_posix.c
    ${LIBUSB_DIR}/libusb/os/threads_posix.c)
target_include_directories(usb-1.0
    PRIVATE ${LIBUSB_DIR}/android ${LIBUSB_DIR}/libusb ${LIBUSB_DIR}/libusb/os
    PUBLIC ${LIBUSB_DIR}/libusb)
target_compile_options(usb-1.0 PRIVATE -fvisibility=hidden -pthread -Wno-unused-parameter)
target_link_libraries(usb-1.0 log)

add_library(moveusbaudio SHARED
    jni_bridge.cpp
    move_streamer.cpp
    uac2.cpp)
target_compile_options(moveusbaudio PRIVATE -Wall -Wextra)
target_link_libraries(moveusbaudio usb-1.0 log)
