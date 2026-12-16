#!/bin/sh
# Builds and runs the host unit tests with the system C++ compiler.
# SANITIZE selects the sanitizers (default address,undefined). Use
# SANITIZE=thread to check the producer/reset tests for data races; thread
# cannot be combined with address.
set -e
cd "$(dirname "$0")"
mkdir -p build
${CXX:-c++} -std=c++17 -Wall -Wextra -O1 -g -pthread -fsanitize="${SANITIZE:-address,undefined}" \
    test_main.cpp ../app/src/main/cpp/uac2.cpp -o build/host_tests
./build/host_tests
