/* The FPGA's health; see monitor.h. */
#include "monitor.h"

#include <assert.h>

#include "board.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "fpga_link.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"

#define TICK_MS       100
#define RAIL_DOWN_V   1.0f  /* the 3.3 V rail below this: the FPGA has no power */

static const char *TAG = "monitor";

static SemaphoreHandle_t s_lock;
static monitor_t s_mon;             /* what monitor_get() returns, except wire */
static event_t s_ring[MONITOR_EVENTS];
static fpga_window_t s_window;      /* the running second */
static fpga_status_t s_last;        /* the latest record */
static int64_t s_last_us;           /* 0: none yet */
static int64_t s_wrong_us;          /* the latest record of another format; 0: none yet */
static bool s_silent;               /* EV_SILENT was logged for this pause */
static uint32_t s_wire_dips;        /* lock_wire's count at the last event */

const char *fpga_state_name(fpga_state_t s)
{
    static const char *const NAMES[] = {
        [FPGA_NOT_SEEN] = "not_seen", [FPGA_RUNNING] = "running",
        [FPGA_NO_RECORDS] = "no_records", [FPGA_UNLOCKED] = "unlocked",
        [FPGA_NO_POWER] = "no_power", [FPGA_SILENT] = "silent",
        [FPGA_WRONG_FORMAT] = "wrong_format",
    };
    return NAMES[s];
}

/* with s_lock held */
static void add_event(event_t *e)
{
    float v;
    e->at_us = esp_timer_get_time();
    e->vu_min = board_rail_recent_min(BOARD_RAIL_5V, &v) ? v : 0;
    e->v33_min = board_rail_recent_min(BOARD_RAIL_3V3, &v) ? v : 0;
    s_ring[s_mon.events_total++ % MONITOR_EVENTS] = *e;
    static const char *const NAMES[] = {"lock lost", "FPGA configured", "records stopped",
                                        "records back"};
    ESP_LOGW(TAG, "%s: state %s, %lu losses, %lu watchdog, %lu tests, unlocked %.1f us (wire "
                  "%.1f us), gap %lu ms; lowest VU %.3f V, 3.3 V %.3f V (FPGA %.3f V)",
             NAMES[e->kind], fpga_state_name(e->state), (unsigned long)e->losses,
             (unsigned long)e->wd, (unsigned long)e->tests, e->out_us, e->wire_us,
             (unsigned long)e->gap_ms, e->vu_min, e->v33_min, e->dip15_min);
}

void monitor_record(const fpga_status_t *st)
{
    const int64_t now = esp_timer_get_time();
    const fpga_sensors_t *n = &st->sensors, *p = &s_last.sensors;
    lock_wire_t wire;
    lock_wire_get(&wire);
    xSemaphoreTake(s_lock, portMAX_DELAY);
    const double hz = fpga_sens_mon_hz(n, st->clk_hz);
    if (hz > 0) {
        s_mon.wd_clock_hz = hz;
    }
    /* the count needs 0.74 s after a reset: until then the frequency from before it */
    const double tick_us = s_mon.wd_clock_hz > 0 ? 1e6 / s_mon.wd_clock_hz : 0;
    s_mon.last_out_us = n->last_out * tick_us;
    s_mon.max_out_us = n->max_out * tick_us;
    fpga_window_add(&s_window, n);

    if (s_last_us && n->present && p->present) {
        event_t e = {.gap_ms = (uint32_t)((now - s_last_us) / 1000), .state = FPGA_RUNNING};
        const bool conf = n->uptime_s < p->uptime_s || n->build_id != p->build_id;
        const bool lost = n->pll_losses != p->pll_losses;
        fpga_window_t w;
        fpga_reading_t r;
        fpga_window_clear(&w);
        fpga_window_add(&w, n);
        e.dip15_min = fpga_window_rail(&w, FPGA_RAIL_DIP15, &r) ? (float)r.lo : 0;
        if (wire.dips != s_wire_dips) {
            e.wire_us = wire.last_us;
        }
        if (conf) {
            e.kind = EV_CONFIGURED;
            add_event(&e);
        } else if (lost) {
            e.kind = EV_LOCK_LOST;
            e.losses = n->pll_losses - p->pll_losses;
            e.wd = n->wd_resets - p->wd_resets;
            e.tests = (uint16_t)(n->lock_tests - p->lock_tests);
            e.out_us = s_mon.last_out_us;
            add_event(&e);
        } else {
            if (s_silent) {
                e.kind = EV_BACK;
                add_event(&e);
            }
            s_mon.lost += (uint8_t)(st->seq - s_last.seq - 1);
        }
    }
    s_wire_dips = wire.dips;
    s_silent = false;
    s_last = *st;
    s_last_us = now;
    xSemaphoreGive(s_lock);
}

void monitor_wrong_format(void)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_wrong_us = esp_timer_get_time();
    xSemaphoreGive(s_lock);
}

void monitor_second(void)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    if (s_window.n) {       /* none: the last one stays, as the last known */
        s_mon.window = s_window;
    }
    fpga_window_clear(&s_window);
    xSemaphoreGive(s_lock);
}

static fpga_state_t judge(const lock_wire_t *wire, bool fresh, bool wrong, bool rail_down)
{
    if (fresh) {
        return FPGA_RUNNING;
    }
    if (wrong) {
        return FPGA_WRONG_FORMAT;
    }
    if (wire->high) {
        return FPGA_NO_RECORDS;
    }
    if (rail_down) {
        return FPGA_NO_POWER;
    }
    if (wire->driven) {
        return FPGA_UNLOCKED;
    }
    return s_last_us ? FPGA_SILENT : FPGA_NOT_SEEN;
}

static bool recent(int64_t us)
{
    return us && esp_timer_get_time() - us <= MONITOR_STALE_MS * 1000LL;
}

static void monitor_task(void *arg)
{
    for (;;) {
        vTaskDelay(pdMS_TO_TICKS(TICK_MS));
        lock_wire_service();
        lock_wire_t wire;
        lock_wire_get(&wire);
        float v33;
        const bool rail_down = board_rail_now(BOARD_RAIL_3V3, &v33) && v33 < RAIL_DOWN_V;

        xSemaphoreTake(s_lock, portMAX_DELAY);
        const bool fresh = recent(s_last_us), wrong = recent(s_wrong_us);
        s_mon.state = judge(&wire, fresh, wrong, rail_down);
        if (s_last_us && !fresh && !s_silent) {
            event_t e = {.kind = EV_SILENT, .state = s_mon.state};
            add_event(&e);
            s_silent = true;
        }
        /* An FPGA without power must not be fed through its UART input. One that sends has
         * power, whatever the rail's divider says. */
        const bool tx_on = !rail_down || wire.high || fresh || wrong;
        const bool change = tx_on != s_mon.tx_on;
        s_mon.tx_on = tx_on;
        xSemaphoreGive(s_lock);
        if (change) {
            fpga_link_tx_enable(tx_on);
            ESP_LOGW(TAG, "UART output to the FPGA %s", tx_on ? "on" : "off: it has no power");
        }
    }
}

void monitor_init(void)
{
    s_lock = xSemaphoreCreateMutex();
    assert(s_lock);
    s_mon.tx_on = true;
    fpga_window_clear(&s_window);
    fpga_window_clear(&s_mon.window);
    lock_wire_start();
}

void monitor_start(void)
{
    if (xTaskCreate(monitor_task, "monitor", 4096, NULL, 4, NULL) != pdPASS) {
        ESP_LOGE(TAG, "no memory for the monitor task");
    }
}

void monitor_get(monitor_t *m)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    *m = s_mon;
    m->n_events = s_mon.events_total < MONITOR_EVENTS ? (int)s_mon.events_total : MONITOR_EVENTS;
    for (int i = 0; i < m->n_events; i++) {
        m->events[i] = s_ring[(s_mon.events_total - 1 - (uint32_t)i) % MONITOR_EVENTS];
    }
    xSemaphoreGive(s_lock);
    lock_wire_get(&m->wire);
}
