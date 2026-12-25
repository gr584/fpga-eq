/* The PLL's lock signal on D8; see lock_wire.h.
 *
 * Two capture channels on the one pin, the first for falling and the second for rising edges:
 * each holds its own time stamp, so a dip that is over before the interrupt runs is still
 * measured. The capture timer wraps after 27 s; longer times come from esp_timer (1 us). */
#include "lock_wire.h"

#include "driver/gpio.h"
#include "driver/mcpwm_cap.h"
#include "esp_check.h"
#include "esp_log.h"
#include "esp_rom_sys.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"

#define PIN_LOCK        GPIO_NUM_19     /* D8 */
#define EDGES_MAX       400             /* between two services: more is no PLL, stop */
#define PULL_US         20              /* for a pull resistor to move an open pin (~45 kohm) */
#define CAP_TRUST_US    10000000        /* the capture timer's difference is used up to this */

static const char *TAG = "lock_wire";

static mcpwm_cap_channel_handle_t s_chan[2];    /* falling, rising */
static double s_tick_us;
static bool s_capture;          /* the channels work */

/* Shared with the interrupts: under s_mux */
static portMUX_TYPE s_mux = portMUX_INITIALIZER_UNLOCKED;
static struct {
    bool have[2];           /* an edge not yet paired: fall, rise */
    uint32_t cap[2];
    int64_t us[2];
    uint32_t edges;         /* since the last service */
    bool stopped;
    lock_wire_t out;        /* dips, times, cut_offs */
} s;

static void end_dip(double us)
{
    s.have[0] = false;
    s.out.dips++;
    s.out.last_us = us;
    if (us > s.out.longest_us) {
        s.out.longest_us = us;
    }
}

/* A rise that follows a fall ends a dip. The two interrupts may run in either order. */
static void pair(void)
{
    if (!s.have[0] || !s.have[1]) {
        return;
    }
    s.have[1] = false;
    double us = (double)(s.us[1] - s.us[0]);
    if (us < CAP_TRUST_US && us > -CAP_TRUST_US) {
        us = (int32_t)(s.cap[1] - s.cap[0]) * s_tick_us;
    }
    if (us < 0) {
        return;             /* the rise came first: the fall waits for the next one */
    }
    end_dip(us);
}

static bool on_edge(mcpwm_cap_channel_handle_t chan, const mcpwm_capture_event_data_t *ev,
                    void *arg)
{
    const int i = (int)(intptr_t)arg;
    portENTER_CRITICAL_ISR(&s_mux);
    s.have[i] = true;
    s.cap[i] = ev->cap_value;
    s.us[i] = esp_timer_get_time();
    pair();
    const bool stop = ++s.edges > EDGES_MAX && !s.stopped;
    if (stop) {
        s.stopped = true;
        s.out.cut_offs++;
    }
    portEXIT_CRITICAL_ISR(&s_mux);
    if (stop) {             /* both only switch registers, so they may run here */
        mcpwm_capture_channel_disable(s_chan[0]);
        mcpwm_capture_channel_disable(s_chan[1]);
    }
    return false;
}

static esp_err_t start_capture(void)
{
    const mcpwm_capture_timer_config_t tcfg = {.clk_src = MCPWM_CAPTURE_CLK_SRC_DEFAULT,
                                               .resolution_hz = 160000000};
    mcpwm_cap_timer_handle_t timer;
    uint32_t hz = 0;
    ESP_RETURN_ON_ERROR(mcpwm_new_capture_timer(&tcfg, &timer), TAG, "timer");
    ESP_RETURN_ON_ERROR(mcpwm_capture_timer_get_resolution(timer, &hz), TAG, "resolution");
    s_tick_us = 1e6 / hz;
    for (int i = 0; i < 2; i++) {
        const mcpwm_capture_channel_config_t ccfg = {
            .gpio_num = PIN_LOCK, .prescale = 1,
            .flags = {.neg_edge = i == 0, .pos_edge = i == 1},
        };
        const mcpwm_capture_event_callbacks_t cbs = {.on_cap = on_edge};
        ESP_RETURN_ON_ERROR(mcpwm_new_capture_channel(timer, &ccfg, &s_chan[i]), TAG, "channel");
        ESP_RETURN_ON_ERROR(mcpwm_capture_channel_register_event_callbacks(
                                s_chan[i], &cbs, (void *)(intptr_t)i), TAG, "callback");
    }
    ESP_RETURN_ON_ERROR(mcpwm_capture_timer_enable(timer), TAG, "enable");
    ESP_RETURN_ON_ERROR(mcpwm_capture_timer_start(timer), TAG, "start");
    ESP_RETURN_ON_ERROR(mcpwm_capture_channel_enable(s_chan[0]), TAG, "fall");
    ESP_RETURN_ON_ERROR(mcpwm_capture_channel_enable(s_chan[1]), TAG, "rise");
    ESP_LOGI(TAG, "D8 %s, edges timed to %.2f ns", gpio_get_level(PIN_LOCK) ? "high" : "low",
             s_tick_us * 1e3);
    return ESP_OK;
}

void lock_wire_start(void)
{
    /* pulled down: an open wire reads low */
    const gpio_config_t in = {.pin_bit_mask = 1ULL << PIN_LOCK, .mode = GPIO_MODE_INPUT,
                              .pull_down_en = GPIO_PULLDOWN_ENABLE};
    ESP_ERROR_CHECK(gpio_config(&in));
    s_capture = start_capture() == ESP_OK;
    if (!s_capture) {                   /* the level still works */
        ESP_LOGE(TAG, "no edge capture");
    }
}

/* The pin is low: does the FPGA hold it there? The capture is off meanwhile, because on an open
 * pin the test makes edges of its own. */
static bool test_low(void)
{
    portENTER_CRITICAL(&s_mux);
    const bool on = s_capture && !s.stopped;
    portEXIT_CRITICAL(&s_mux);
    if (on) {
        mcpwm_capture_channel_disable(s_chan[0]);
        mcpwm_capture_channel_disable(s_chan[1]);
    }
    gpio_set_pull_mode(PIN_LOCK, GPIO_PULLUP_ONLY);
    esp_rom_delay_us(PULL_US);
    const bool low = !gpio_get_level(PIN_LOCK);
    gpio_set_pull_mode(PIN_LOCK, GPIO_PULLDOWN_ONLY);
    esp_rom_delay_us(PULL_US);

    portENTER_CRITICAL(&s_mux);
    const bool resume = on && !s.stopped;   /* the last interrupt may have stopped them */
    portEXIT_CRITICAL(&s_mux);
    if (resume) {
        mcpwm_capture_channel_enable(s_chan[0]);
        mcpwm_capture_channel_enable(s_chan[1]);
    }
    if (!gpio_get_level(PIN_LOCK)) {
        return low;
    }
    /* It locked during the test, unseen by the capture. */
    portENTER_CRITICAL(&s_mux);
    if (s.have[0]) {
        end_dip((double)(esp_timer_get_time() - s.us[0]));
    }
    portEXIT_CRITICAL(&s_mux);
    return true;
}

void lock_wire_service(void)
{
    portENTER_CRITICAL(&s_mux);
    const bool again = s.stopped && s.edges == 0;   /* one whole pause without edges */
    s.edges = 0;
    if (again) {
        s.stopped = false;
        s.have[0] = s.have[1] = false;
    }
    portEXIT_CRITICAL(&s_mux);
    if (again) {
        mcpwm_capture_channel_enable(s_chan[0]);
        mcpwm_capture_channel_enable(s_chan[1]);
    }
    const bool driven = gpio_get_level(PIN_LOCK) || test_low();
    portENTER_CRITICAL(&s_mux);
    s.out.driven = driven;
    portEXIT_CRITICAL(&s_mux);
}

void lock_wire_get(lock_wire_t *w)
{
    portENTER_CRITICAL(&s_mux);
    *w = s.out;
    w->low_since_us = s.have[0] ? s.us[0] : 0;
    portEXIT_CRITICAL(&s_mux);
    w->high = gpio_get_level(PIN_LOCK);
    w->driven |= w->high;
    if (w->high) {
        w->low_since_us = 0;
    }
}
