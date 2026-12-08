# EQ control firmware for the Seeed XIAO ESP32C6 (ESP-IDF v6.1.1).
# Design: docs/control-design.md; build and flash: esp32/README.md.
cmake_minimum_required(VERSION 3.22)

include($ENV{IDF_PATH}/tools/cmake/project.cmake)
idf_build_set_property(MINIMAL_BUILD ON)
project(eq_ctl)
