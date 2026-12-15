/* Seeed XIAO ESP32C6 board pins, from Seeed's "Getting Started with Seeed Studio XIAO
 * ESP32C6" wiki page (read 2026-12-07):
 *   GPIO3  RF switch power: low enables the RF switch.
 *   GPIO14 RF switch port: low = ceramic antenna on the board (default), high = U.FL.
 *   GPIO15 user LED (orange), active low: the page does not say, checked on the board
 *          2026-12-07.
 * GPIO15 is also a strapping pin; driving it after boot is fine.
 *
 * The temperature sensor is the ESP32-C6's own (on the die, not the board's air): it
 * reads some degrees above the room, more while the Wi-Fi transmits.
 */
#include "board.h"

#include "driver/gpio.h"
#include "driver/temperature_sensor.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "sdkconfig.h"

#define PIN_RF_SWITCH_POWER GPIO_NUM_3
#define PIN_ANTENNA_SELECT  GPIO_NUM_14
#define PIN_LED             GPIO_NUM_15
#define LED_ON_LEVEL        0

static const char *TAG = "board";

static temperature_sensor_handle_t s_tsens;

static void start_temperature(void)
{
    const temperature_sensor_config_t cfg = TEMPERATURE_SENSOR_CONFIG_DEFAULT(-10, 80);
    esp_err_t err = temperature_sensor_install(&cfg, &s_tsens);
    if (err == ESP_OK) {
        err = temperature_sensor_enable(s_tsens);
    }
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "temperature sensor: %s", esp_err_to_name(err));
        s_tsens = NULL;
    }
}

bool board_temperature(float *celsius)
{
    return s_tsens && temperature_sensor_get_celsius(s_tsens, celsius) == ESP_OK;
}

void board_init(void)
{
    const gpio_config_t out = {
        .pin_bit_mask = (1ULL << PIN_RF_SWITCH_POWER) | (1ULL << PIN_ANTENNA_SELECT) |
                        (1ULL << PIN_LED),
        .mode = GPIO_MODE_OUTPUT,
    };
    ESP_ERROR_CHECK(gpio_config(&out));

    board_led(false);
    ESP_ERROR_CHECK(gpio_set_level(PIN_RF_SWITCH_POWER, 0));
    vTaskDelay(pdMS_TO_TICKS(100)); /* Seeed's example waits 100 ms before selecting */
#if CONFIG_EQ_EXTERNAL_ANTENNA
    ESP_ERROR_CHECK(gpio_set_level(PIN_ANTENNA_SELECT, 1));
    ESP_LOGI(TAG, "antenna: external (U.FL)");
#else
    ESP_ERROR_CHECK(gpio_set_level(PIN_ANTENNA_SELECT, 0));
    ESP_LOGI(TAG, "antenna: ceramic, on the board");
#endif
    start_temperature();
}

void board_led(bool on)
{
    gpio_set_level(PIN_LED, on ? LED_ON_LEVEL : !LED_ON_LEVEL);
}
