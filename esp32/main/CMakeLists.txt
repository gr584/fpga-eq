idf_component_register(
    SRCS "main.c" "board.c" "wifi.c"
    INCLUDE_DIRS "."
    PRIV_REQUIRES esp_wifi esp_netif esp_event nvs_flash esp_driver_gpio esp_timer esp_app_format app_update esp_partition
                 espcoredump  # not called, but MINIMAL_BUILD leaves it out otherwise
)

# Wi-Fi credentials come from main/wifi_secrets.h, which git ignores. Without it the
# firmware still builds and runs, but stays off the network and says so on the console.
# The check runs when CMake configures; listing the file as a configure dependency makes
# the build reconfigure when it is created or deleted (a missing one reconfigures on
# every build, which is harmless).
if(NOT CMAKE_BUILD_EARLY_EXPANSION)
    set(secrets "${CMAKE_CURRENT_LIST_DIR}/wifi_secrets.h")
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${secrets}")
    if(NOT EXISTS "${secrets}")
        message(WARNING "esp32/main/wifi_secrets.h not found: building without Wi-Fi "
                        "credentials. Copy wifi_secrets.h.example to wifi_secrets.h and fill it in.")
        target_compile_definitions(${COMPONENT_LIB} PRIVATE EQ_NO_WIFI_SECRETS)
    endif()
endif()
