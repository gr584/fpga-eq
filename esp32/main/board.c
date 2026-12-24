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
 *
 * The rails: D1 (GPIO1, ADC1 channel 1) and D2 (GPIO2, channel 2) each measure half of
 * their rail, through 10 k / 10 k with 100 nF at the pin (docs/control-board.md). Total
 * error after calibration, from the ESP32-C6 datasheet v1.6, table 5-6: +/-40 mV at
 * 12 dB (0..3.3 V), +/-23 mV at 6 dB (0..1.9 V), so the 3.3 V rail uses 6 dB.
 */
#include "board.h"

#include "driver/gpio.h"
#include "driver/temperature_sensor.h"
#include "esp_adc/adc_cali_scheme.h"
#include "esp_adc/adc_oneshot.h"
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

#define RAIL_ROUNDS 100 /* one per tick (10 ms): one second */
#define RAIL_BURST  4   /* samples of each rail per round */

static const struct {
    const char *name;
    adc_channel_t chan;
    adc_atten_t atten;
    float divider; /* rail / pin: 2 for 10 k / 10 k, times the correction for this XIAO's
                      ADC, from a multimeter at the pins (2026-12-24: 2.378 and 1.643 V,
                      the ADC 2.345 and 1.623 V) */
} RAILS[] = {
    [BOARD_RAIL_5V] = {"5 V", ADC_CHANNEL_1, ADC_ATTEN_DB_12, 2.028f},
    [BOARD_RAIL_3V3] = {"3.3 V", ADC_CHANNEL_2, ADC_ATTEN_DB_6, 2.025f},
};
#define N_RAILS (sizeof RAILS / sizeof RAILS[0])

static adc_oneshot_unit_handle_t s_adc;
static adc_cali_handle_t s_cali[N_RAILS]; /* NULL: the rail is not available */
static volatile uint32_t s_rail_uv[N_RAILS]; /* at the pin, uV + 1; 0: no reading */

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

static esp_err_t start_rail(size_t i)
{
    const adc_oneshot_chan_cfg_t chan = {
        .atten = RAILS[i].atten,
        .bitwidth = ADC_BITWIDTH_DEFAULT,
    };
    esp_err_t err = adc_oneshot_config_channel(s_adc, RAILS[i].chan, &chan);
    if (err != ESP_OK) {
        return err;
    }
    const adc_cali_curve_fitting_config_t cali = {
        .unit_id = ADC_UNIT_1,
        .chan = RAILS[i].chan,
        .atten = RAILS[i].atten,
        .bitwidth = ADC_BITWIDTH_DEFAULT,
    };
    return adc_cali_create_scheme_curve_fitting(&cali, &s_cali[i]);
}

/* Reads the rails all the time, the two pins in turn, and publishes the average of each
 * second. The ADC carries a slow periodic disturbance of about +/-25 mV at the pin
 * (measured 2026-12-24): 64 samples in a row caught one part of its cycle, and scattered
 * by 25 mV on VU. */
static void rails_task(void *arg)
{
    for (;;) {
        int sum_mv[N_RAILS] = {0}, n[N_RAILS] = {0};
        for (int k = 0; k < RAIL_ROUNDS; k++) {
            for (int j = 0; j < RAIL_BURST; j++) {
                for (size_t i = 0; i < N_RAILS; i++) {
                    int mv;
                    if (s_cali[i] && adc_oneshot_get_calibrated_result(
                                         s_adc, s_cali[i], RAILS[i].chan, &mv) == ESP_OK) {
                        sum_mv[i] += mv;
                        n[i]++;
                    }
                }
            }
            vTaskDelay(1);
        }
        for (size_t i = 0; i < N_RAILS; i++) {
            /* 0: no reading. A 32-bit store, so a reader never sees half of it. */
            s_rail_uv[i] = n[i] ? (uint32_t)(1000LL * sum_mv[i] / n[i]) + 1 : 0;
        }
    }
}

static void start_rails(void)
{
    const adc_oneshot_unit_init_cfg_t unit = {.unit_id = ADC_UNIT_1};
    esp_err_t err = adc_oneshot_new_unit(&unit, &s_adc);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "ADC: %s", esp_err_to_name(err));
        return;
    }
    for (size_t i = 0; i < N_RAILS; i++) {
        err = start_rail(i);
        if (err != ESP_OK) {
            ESP_LOGE(TAG, "%s rail: %s", RAILS[i].name, esp_err_to_name(err));
            s_cali[i] = NULL;
        }
    }
    if (xTaskCreate(rails_task, "rails", 3072, NULL, 2, NULL) != pdPASS) {
        ESP_LOGE(TAG, "no memory for the rails task");
    }
}

bool board_rail(board_rail_t rail, float *volts)
{
    const uint32_t uv = s_rail_uv[rail];
    if (!uv) {
        return false;
    }
    *volts = (float)(uv - 1) * 1e-6f * RAILS[rail].divider;
    return true;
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
    start_rails();
}

void board_led(bool on)
{
    gpio_set_level(PIN_LED, on ? LED_ON_LEVEL : !LED_ON_LEVEL);
}
