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
 * 12 dB (0..3.3 V). The driver's continuous mode wants one attenuation for all pins, so
 * the 3.3 V rail uses 12 dB too (6 dB, up to 1.9 V, would do for it: +/-23 mV).
 */
#include "board.h"

#include "driver/gpio.h"
#include "driver/temperature_sensor.h"
#include "esp_adc/adc_cali_scheme.h"
#include "esp_adc/adc_continuous.h"
#include "esp_log.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "monitor.h"
#include "sdkconfig.h"

#define PIN_RF_SWITCH_POWER GPIO_NUM_3
#define PIN_ANTENNA_SELECT  GPIO_NUM_14
#define PIN_LED             GPIO_NUM_15
#define LED_ON_LEVEL        0

static const char *TAG = "board";

static temperature_sensor_handle_t s_tsens;

/* Both pins carry a wave of about 1 % of the reading that is not on the rails: its strongest
 * line wanders between 130 and 270 Hz (measured 2026-12-24, docs/control-board.md). So one
 * reading is the average of 20 ms, several periods of it, which takes most of it out. That is
 * also about the time one of the FPGA's records covers (21.3 ms). */
#define RAIL_HZ     10000   /* samples a second of each rail */
#define RAIL_BLOCK  200     /* averaged into one reading: 20 ms */
#define RAIL_ATTEN  ADC_ATTEN_DB_12
#define FRAME       (N_RAILS * RAIL_HZ / 100)       /* samples per DMA frame: 10 ms */
#define SILENT_MAX  5       /* reads of 100 ms without a sample: start the ADC again */

static const struct {
    const char *name;
    adc_channel_t chan;
    float divider; /* rail / pin: 2 for 10 k / 10 k, times the correction for this XIAO's
                      ADC, from a multimeter at the pins (2026-12-24, docs/control-board.md) */
} RAILS[] = {
    [BOARD_RAIL_5V] = {"5 V", ADC_CHANNEL_1, 2.028f},
    [BOARD_RAIL_3V3] = {"3.3 V", ADC_CHANNEL_2, 2.028f},
};
#define N_RAILS (sizeof RAILS / sizeof RAILS[0])

static adc_continuous_handle_t s_adc;     /* used by the rails task only */
static volatile uint32_t s_adc_restarts;
static adc_cali_handle_t s_cali[N_RAILS]; /* NULL: the rail is not available */

/* Published by the rails task, under s_mux. Volts; ok: there is a full second, delivered
 * by an ADC that still runs. */
static portMUX_TYPE s_mux = portMUX_INITIALIZER_UNLOCKED;
static struct {
    bool ok, have_now;
    board_rail_values_t second;
    float now, running_min; /* the latest reading; the lowest of the second under way */
} s_rail[N_RAILS];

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

/* The rail's volts for the average of raw samples (between two codes: interpolated). */
static float rail_volts(size_t i, uint32_t sum, uint32_t n)
{
    const int raw = (int)(sum / n);
    int lo = 0, hi = 0;
    adc_cali_raw_to_voltage(s_cali[i], raw, &lo);
    adc_cali_raw_to_voltage(s_cali[i], raw + 1, &hi);
    const float frac = (float)sum / (float)n - (float)raw;
    return ((float)lo + frac * (float)(hi - lo)) * 1e-3f * RAILS[i].divider;
}

typedef struct {
    uint32_t sum, n;                    /* of the block under way: raw samples */
    float min, max;                     /* of the second under way */
    double total;
    uint32_t blocks;
} acc_t;

static void take_sample(acc_t *a, size_t i, uint32_t raw)
{
    a->sum += raw;
    if (++a->n < RAIL_BLOCK) {
        return;
    }
    const float v = rail_volts(i, a->sum, a->n);
    a->sum = a->n = 0;
    if (a->blocks == 0 || v < a->min) a->min = v;
    if (a->blocks == 0 || v > a->max) a->max = v;
    a->total += v;
    a->blocks++;
    portENTER_CRITICAL(&s_mux);
    s_rail[i].now = v;
    s_rail[i].running_min = a->min;
    s_rail[i].have_now = true;
    portEXIT_CRITICAL(&s_mux);
}

static void publish(acc_t *a, size_t i)
{
    portENTER_CRITICAL(&s_mux);
    if (a->blocks) {
        board_rail_values_t *v = &s_rail[i].second;
        v->min = a->min;
        v->max = a->max;
        v->avg = (float)(a->total / a->blocks);
        if (!v->lowest || a->min < v->lowest) {
            v->lowest = a->min;
        }
    }
    s_rail[i].ok = s_rail[i].have_now = a->blocks > 0;
    portEXIT_CRITICAL(&s_mux);
    a->blocks = 0;
    a->total = 0;
}

static esp_err_t start_adc(void)
{
    static adc_digi_pattern_config_t pattern[N_RAILS];
    for (size_t i = 0; i < N_RAILS; i++) {
        pattern[i].atten = RAIL_ATTEN;
        pattern[i].channel = RAILS[i].chan;
        pattern[i].unit = ADC_UNIT_1;
        pattern[i].bit_width = SOC_ADC_DIGI_MAX_BITWIDTH;
    }
    const adc_continuous_config_t dig = {
        .pattern_num = N_RAILS,
        .adc_pattern = pattern,
        .sample_freq_hz = N_RAILS * RAIL_HZ,
        .conv_mode = ADC_CONV_SINGLE_UNIT_1,
    };
    esp_err_t err = adc_continuous_config(s_adc, &dig);
    if (err == ESP_OK) {
        err = adc_continuous_start(s_adc);
    }
    return err;
}

static esp_err_t create_adc(void)
{
    const adc_continuous_handle_cfg_t cfg = {
        .max_store_buf_size = 8 * FRAME * SOC_ADC_DIGI_RESULT_BYTES,
        .conv_frame_size = FRAME * SOC_ADC_DIGI_RESULT_BYTES,
        .flags = {.flush_pool = true},  /* the task was held up: the newest samples count */
    };
    const esp_err_t err = adc_continuous_new_handle(&cfg, &s_adc);
    if (err != ESP_OK) {
        s_adc = NULL;
        return err;
    }
    for (size_t i = 0; i < N_RAILS; i++) {
        const adc_cali_curve_fitting_config_t cali = {
            .unit_id = ADC_UNIT_1,
            .chan = RAILS[i].chan,
            .atten = RAIL_ATTEN,
            .bitwidth = ADC_BITWIDTH_DEFAULT,
        };
        const esp_err_t e = adc_cali_create_scheme_curve_fitting(&cali, &s_cali[i]);
        if (e != ESP_OK) {
            ESP_LOGE(TAG, "%s rail: %s", RAILS[i].name, esp_err_to_name(e));
            s_cali[i] = NULL;
        }
    }
    return start_adc();
}

/* The ADC converts the two pins in turn, by DMA; this task averages the samples and
 * publishes each second. It alone uses the ADC: the driver's locks belong to the task that
 * started it. When no samples come (seen after a start, 2026-12-24) it starts the ADC again.
 * It also ends the FPGA's window, so both boards' values are of the same second. */
static void rails_task(void *arg)
{
    static adc_continuous_data_t data[FRAME];
    static acc_t acc[N_RAILS];
    int64_t next = esp_timer_get_time() + 1000000;
    int silent = 0;
    const esp_err_t created = create_adc();
    if (created != ESP_OK) {
        ESP_LOGE(TAG, "ADC: %s", esp_err_to_name(created));
    }
    for (;;) {
        uint32_t n = 0;
        const esp_err_t err = s_adc ? adc_continuous_read_parse(s_adc, data, FRAME, &n, 100)
                                    : ESP_ERR_INVALID_STATE;
        if (err == ESP_OK) {
            silent = 0;
        } else {
            n = 0;
            if (err != ESP_ERR_TIMEOUT) {
                vTaskDelay(pdMS_TO_TICKS(100));
            }
            if (s_adc && ++silent >= SILENT_MAX) {
                silent = 0;
                s_adc_restarts++;
                adc_continuous_stop(s_adc);     /* fails if it did not start: no matter */
                adc_continuous_flush_pool(s_adc);
                const esp_err_t again = start_adc();
                ESP_LOGW(TAG, "ADC silent (%s), started again: %s", esp_err_to_name(err),
                         esp_err_to_name(again));
            }
        }
        for (uint32_t k = 0; k < n; k++) {
            for (size_t i = 0; i < N_RAILS; i++) {
                if (data[k].valid && data[k].channel == RAILS[i].chan && s_cali[i]) {
                    take_sample(&acc[i], i, data[k].raw_data);
                }
            }
        }
        if (esp_timer_get_time() >= next) {
            next += 1000000;
            for (size_t i = 0; i < N_RAILS; i++) {
                publish(&acc[i], i);
            }
            monitor_second();
        }
    }
}

static void start_rails(void)
{
    if (xTaskCreate(rails_task, "rails", 4096, NULL, 3, NULL) != pdPASS) {
        ESP_LOGE(TAG, "no memory for the rails task");
    }
}

bool board_rail(board_rail_t rail, board_rail_values_t *v)
{
    portENTER_CRITICAL(&s_mux);
    const bool ok = s_rail[rail].ok;
    *v = s_rail[rail].second;
    portEXIT_CRITICAL(&s_mux);
    return ok;
}

bool board_rail_now(board_rail_t rail, float *volts)
{
    portENTER_CRITICAL(&s_mux);
    const bool ok = s_rail[rail].have_now;
    *volts = s_rail[rail].now;
    portEXIT_CRITICAL(&s_mux);
    return ok;
}

bool board_rail_recent_min(board_rail_t rail, float *volts)
{
    portENTER_CRITICAL(&s_mux);
    const bool ok = s_rail[rail].have_now;
    *volts = s_rail[rail].running_min;
    if (s_rail[rail].ok && s_rail[rail].second.min < *volts) {
        *volts = s_rail[rail].second.min;
    }
    portEXIT_CRITICAL(&s_mux);
    return ok;
}

uint32_t board_adc_restarts(void)
{
    return s_adc_restarts;
}

const char *board_reset_reason(void)
{
    switch (esp_reset_reason()) {
    case ESP_RST_POWERON:    return "power-on";
    case ESP_RST_SW:         return "software";
    case ESP_RST_PANIC:      return "crash";
    case ESP_RST_INT_WDT:
    case ESP_RST_TASK_WDT:
    case ESP_RST_WDT:        return "watchdog";
    case ESP_RST_BROWNOUT:   return "brownout";
    case ESP_RST_USB:
    case ESP_RST_JTAG:       return "USB";
    case ESP_RST_PWR_GLITCH: return "power glitch";
    case ESP_RST_CPU_LOCKUP: return "CPU lock-up";
    default:                 return "unknown";
    }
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
