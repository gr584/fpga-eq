/* The FPGA's health; see monitor.h. */
#include "monitor.h"

#include <assert.h>
#include <string.h>

#include "board.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "fpga_link.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"

#define TICK_MS       100
#define RAIL_DOWN_V   1.0f  /* the 3.3 V rail below this: the FPGA has no power */
#define IN_FLIGHT_US  20000 /* a record this soon after the wire fell was sent before it */
#define SETTLE_US     250000 /* an event's lowest rail readings are looked up again so long:
                                * its record comes about 24 ms after the PLL locked again, a
                                * rail's reading (20 ms, taken over in 10 ms steps) later */
#define RECORD_US     23700 /* from the PLL's lock to the end of the first record (seq 0) */
#define PERIOD_US     21333 /* from one record to the next */
#define TICKS_MAX_S   30    /* the FPGA's ticks wrap after 43 s at CFGMCLK's fastest */

static const char *TAG = "monitor";

static SemaphoreHandle_t s_lock;
static monitor_t s_mon;             /* what monitor_get() returns, except wire */
static event_t s_ring[MONITOR_EVENTS];
static fpga_loss_log_t s_log;       /* the FPGA's lock losses, as it stores them */
static int64_t s_loss_us[FPGA_LOSSES];  /* when they were (esp_timer), by the same slots */
/* What the XIAO saw of a loss, noted when a record first counts it. The loss itself can arrive
 * later, even after the next losses. By the same slots. */
typedef struct {
    uint32_t id;                    /* 0: none */
    int64_t record_us, lock_us;     /* that record, and when the PLL had locked again before it */
    rail_mins_t low;
    bool last;                      /* of the losses in that record: the rest is about it */
    uint32_t gap_ms;
    double wire_us;
} seen_t;
static seen_t s_seen[FPGA_LOSSES];
static fpga_window_t s_window;      /* the running second */
static fpga_status_t s_last;        /* the latest record */
static int64_t s_last_us;           /* 0: none yet */
static int64_t s_wrong_us;          /* the latest record of another format; 0: none yet */
static bool s_silent;               /* EV_SILENT was logged for this pause */
static uint32_t s_wire_dips;        /* lock_wire's count at the last record */

const char *fpga_state_name(fpga_state_t s)
{
    static const char *const NAMES[] = {
        [FPGA_NOT_SEEN] = "not_seen", [FPGA_RUNNING] = "running",
        [FPGA_NO_RECORDS] = "no_records", [FPGA_UNLOCKED] = "unlocked",
        [FPGA_NO_POWER] = "no_power", [FPGA_SILENT] = "silent",
        [FPGA_WRONG_FORMAT] = "wrong_format", [FPGA_STARTING] = "starting",
        [FPGA_WIRE_FAULT] = "wire_fault",
    };
    return NAMES[s];
}

static void lower(float *min, float v)
{
    if (!*min || v < *min) {
        *min = v;
    }
}

/* The XIAO's lowest rail readings lately, into *low. */
static void take_rails(rail_mins_t *low)
{
    float v;
    if (board_rail_recent_min(BOARD_RAIL_5V, &v)) lower(&low->vu, v);
    if (board_rail_recent_min(BOARD_RAIL_3V3, &v)) lower(&low->v33, v);
}

/* with s_lock held: the rail readings that came in since the latest events */
static void settle_events(void)
{
    const int64_t now = esp_timer_get_time();
    for (uint32_t i = 1; i <= s_mon.events_total && i <= MONITOR_EVENTS; i++) {
        event_t *e = &s_ring[(s_mon.events_total - i) % MONITOR_EVENTS];
        if (now - e->at_us > SETTLE_US) {
            break;
        }
        if (e->kind != EV_WIFI) {
            take_rails(&e->low);
        }
    }
    for (int i = 0; i < FPGA_LOSSES; i++) {
        if (s_seen[i].id && now - s_seen[i].record_us <= SETTLE_US) {
            take_rails(&s_seen[i].low);
        }
    }
}

/* The FPGA's lowest reading of its 3.3 V rail in the running second and the one before (as
 * board_rail_recent_min()): a record covers only 21 ms. 0: none. With s_lock held. */
static float dip15_recent_min(void)
{
    fpga_reading_t now, before;
    const bool a = fpga_window_rail(&s_window, FPGA_RAIL_DIP15, &now);
    const bool b = fpga_window_rail(&s_mon.window, FPGA_RAIL_DIP15, &before);
    if (a && b) {
        return (float)(now.lo < before.lo ? now.lo : before.lo);
    }
    return a ? (float)now.lo : b ? (float)before.lo : 0;
}

/* A record's readings into the lowest since the start. With s_lock held. */
static void keep_lowest(const fpga_sensors_t *n)
{
    fpga_window_t w;
    fpga_reading_t r;
    fpga_window_clear(&w);
    fpga_window_add(&w, n);
    for (int i = 0; i < FPGA_RAILS; i++) {
        if (fpga_window_rail(&w, i, &r) && (!s_mon.lowest[i] || r.lo < s_mon.lowest[i])) {
            s_mon.lowest[i] = r.lo;
        }
    }
}

/* with s_lock held */
static void add_event(event_t *e)
{
    e->at_us = esp_timer_get_time();
    take_rails(&e->low);
    s_ring[s_mon.events_total++ % MONITOR_EVENTS] = *e;
    static const char *const NAMES[] = {"FPGA configured again", "records stopped", "records back"};
    ESP_LOGW(TAG, "%s: state %s, wire low %.1f us, gap %lu ms; lowest VU %.3f V, 3.3 V %.3f V "
                  "(FPGA %.3f V)",
             NAMES[e->kind], fpga_state_name(e->state), e->wire_us, (unsigned long)e->gap_ms,
             e->low.vu, e->low.v33, e->low.dip15);
}

/* A cycle of the FPGA's CFGMCLK, us; 0: not measured yet. With s_lock held. */
static double tick_us(void)
{
    return s_mon.wd_clock_hz > 0 ? 1e6 / s_mon.wd_clock_hz : 0;
}

/* From the start of loss a to that of the next, b, by the ticks, us; 0: unknown, or so long
 * that the ticks may have wrapped (the uptime stands still while the PLL is unlocked). With
 * s_lock held. */
static double between_us(const fpga_loss_t *a, const fpga_loss_t *b)
{
    if (!a->id || b->id != a->id + 1 ||
        b->uptime_s - a->uptime_s + a->cycles * tick_us() * 1e-6 > TICKS_MAX_S) {
        return 0;
    }
    return (uint32_t)(b->tick - a->tick) * tick_us();
}

/* The record counts more losses than the last one: note what there is to see of them now. With
 * s_lock held. */
static void see_losses(const fpga_status_t *st, int64_t now, uint32_t gap_ms, double wire_us)
{
    const uint32_t before = s_last.sensors.pll_losses, total = st->sensors.pll_losses;
    ESP_LOGW(TAG, "%lu lock losses, wire low %.1f us, gap %lu ms",
             (unsigned long)(total - before), wire_us, (unsigned long)gap_ms);
    if (st->sensors.since_reset_s > 1) {
        return;         /* they happened long ago, while no records came: nothing was seen */
    }
    seen_t e = {.record_us = now, .lock_us = now - RECORD_US - st->seq * PERIOD_US,
                .low.dip15 = dip15_recent_min(), .gap_ms = gap_ms, .wire_us = wire_us};
    take_rails(&e.low);
    for (uint32_t i = 0; i < FPGA_LOSSES && total - i > before; i++) {
        e.id = total - i;
        e.last = i == 0;
        s_seen[e.id % FPGA_LOSSES] = e;
    }
}

/* The log took a loss from this record: when was it? To about 1 s by the uptime, better for one
 * that was seen or whose next one is known. With s_lock held. */
static void date_loss(const fpga_sensors_t *n, int64_t now)
{
    const fpga_loss_t *f = &n->loss;
    const uint32_t i = f->id % FPGA_LOSSES, next = (f->id + 1) % FPGA_LOSSES;
    const double after = between_us(f, &s_log.slot[next]);
    if (after > 0) {
        s_loss_us[i] = s_loss_us[next] - (int64_t)after;
    } else if (s_seen[i].id == f->id && s_seen[i].last && f->cycles == UINT32_MAX) {
        s_loss_us[i] = s_seen[i].record_us - s_seen[i].gap_ms * 1000LL;     /* over 65 s: the
                                        count stopped, but the records before it did too */
    } else if (s_seen[i].id == f->id && s_seen[i].last) {
        s_loss_us[i] = s_seen[i].lock_us - (int64_t)(f->cycles * tick_us());
    } else {
        s_loss_us[i] = now - (int64_t)(n->uptime_s - f->uptime_s) * 1000000;
    }
    ESP_LOGW(TAG, "lock loss %lu of %lu: unlocked %lu cycles (%.1f us), %u watchdog resets%s",
             (unsigned long)f->id, (unsigned long)n->pll_losses, (unsigned long)f->cycles,
             f->cycles * tick_us(), f->wd_resets, f->test ? ", a lock test" : "");
}

void monitor_record(const fpga_status_t *st)
{
    const int64_t now = esp_timer_get_time();
    const fpga_sensors_t *n = &st->sensors, *p = &s_last.sensors;
    lock_wire_t wire;
    lock_wire_get(&wire);
    xSemaphoreTake(s_lock, portMAX_DELAY);
    /* the count needs 0.74 s after a reset: until then the frequency from before it */
    const double hz = fpga_sens_mon_hz(n, st->clk_hz);
    if (hz > 0) {
        s_mon.wd_clock_hz = hz;
    }
    fpga_window_add(&s_window, n);

    if (n->present) {
        const bool first = !s_last_us;
        const uint32_t gap_ms = first ? 0 : (uint32_t)((now - s_last_us) / 1000);
        const double wire_us = wire.dips != s_wire_dips ? wire.last_us : 0;
        bool conf = !first && (n->uptime_s < p->uptime_s || n->build_id != p->build_id ||
                               n->pll_losses < p->pll_losses || n->wd_resets < p->wd_resets);
        fpga_loss_result_t loss = FPGA_LOSS_NONE;
        if (!conf) {
            loss = fpga_loss_log_add(&s_log, n);
            conf = loss == FPGA_LOSS_CONFLICT;
        }
        if (conf) {
            event_t e = {
                .kind = EV_CONFIGURED,
                .state = FPGA_RUNNING,
                .gap_ms = gap_ms,
                .wire_us = wire_us,
                .low.dip15 = dip15_recent_min(),
                .before = {.losses = p->pll_losses, .wd = p->wd_resets, .tests = p->lock_tests,
                           .uptime_s = p->uptime_s, .build_id = p->build_id,
                           .max_out_us = p->max_out * tick_us()},
            };
            add_event(&e);
            memset(&s_log, 0, sizeof s_log);
            memset(s_seen, 0, sizeof s_seen);
            memset(s_mon.lowest, 0, sizeof s_mon.lowest);   /* its supplies came up anew */
            loss = fpga_loss_log_add(&s_log, n);
        }
        if (!first && !conf) {          /* else the losses until now happened unseen */
            if (s_silent) {
                event_t e = {.kind = EV_BACK, .state = FPGA_RUNNING, .gap_ms = gap_ms,
                             .wire_us = wire_us, .low.dip15 = dip15_recent_min()};
                add_event(&e);
            }
            if (n->pll_losses != p->pll_losses) {
                see_losses(st, now, gap_ms, wire_us);
            } else {
                s_mon.lost += (uint8_t)(st->seq - s_last.seq - 1);
            }
        }
        if (loss == FPGA_LOSS_NEW) {
            date_loss(n, now);
        }
        keep_lowest(n);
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

static bool recent(int64_t us)
{
    return us && esp_timer_get_time() - us <= MONITOR_STALE_MS * 1000LL;
}

/* with s_lock held */
static fpga_state_t judge(const lock_wire_t *wire, bool tx_on, bool rail_down)
{
    const bool wrong = recent(s_wrong_us);
    if (!wire->high) {
        /* It can't send without a lock: what still arrives says that the wire is wrong. */
        const int64_t last = s_last_us > s_wrong_us ? s_last_us : s_wrong_us;
        if (recent(last) && last > wire->fell_us + IN_FLIGHT_US) {
            /* an old build may not drive the wire at all */
            return last == s_wrong_us ? FPGA_WRONG_FORMAT : FPGA_WIRE_FAULT;
        }
        if (rail_down) {
            return FPGA_NO_POWER;
        }
        if (wire->driven) {
            return FPGA_UNLOCKED;
        }
        return s_last_us ? FPGA_SILENT : FPGA_NOT_SEEN;
    }
    /* high: it has power, whatever the rail's divider says */
    const int64_t locked_us = esp_timer_get_time() - wire->steady_us;
    if (tx_on && recent(s_last_us) && s_last_us > locked_us) {
        return FPGA_RUNNING;
    }
    if (tx_on && wrong && s_wrong_us > locked_us) {
        return FPGA_WRONG_FORMAT;
    }
    return wire->steady_us < MONITOR_STALE_MS * 1000LL ? FPGA_STARTING : FPGA_NO_RECORDS;
}

/* The lock wire, as the judging needs it. */
static void get_wire(lock_wire_t *wire)
{
    lock_wire_get(wire);
#if CONFIG_EQ_FPGA_LINK_MOCK    /* no wire: the mock FPGA is always locked */
    wire->high = wire->driven = true;
    wire->steady_us = esp_timer_get_time();
#endif
}

/* Every TICK_MS, at once when the lock wire falls, and when its 100 ms are over. */
static void monitor_task(void *arg)
{
    lock_wire_notify(xTaskGetCurrentTaskHandle());
    int64_t service_us = 0;
    int64_t wait_us = 0;
    for (;;) {
        /* one tick more: a tick may be over at once */
        ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(wait_us / 1000) + 1);
        int64_t now = esp_timer_get_time();
        if (now >= service_us) {
            lock_wire_service();
            now = esp_timer_get_time();
            service_us = now + TICK_MS * 1000;
        }
        lock_wire_t wire;
        get_wire(&wire);
        float v33;
        const bool rail_down = board_rail_now(BOARD_RAIL_3V3, &v33) && v33 < RAIL_DOWN_V;
        const bool tx_on = wire.steady_us >= MONITOR_STEADY_MS * 1000LL;

        xSemaphoreTake(s_lock, portMAX_DELAY);
        const bool change = tx_on != s_mon.tx_on;
        s_mon.tx_on = tx_on;
        s_mon.state = judge(&wire, tx_on, rail_down);
        if (s_last_us && !recent(s_last_us) && !s_silent) {
            event_t e = {.kind = EV_SILENT, .state = s_mon.state};
            add_event(&e);
            s_silent = true;
        }
        settle_events();
        xSemaphoreGive(s_lock);
        if (change) {
            fpga_link_tx_enable(tx_on);
            ESP_LOGW(TAG, "UART output to the FPGA %s", tx_on ? "on" : "off: the PLL's lock is gone");
        }
        wait_us = service_us - now;
        if (wire.high && !tx_on && MONITOR_STEADY_MS * 1000LL - wire.steady_us < wait_us) {
            wait_us = MONITOR_STEADY_MS * 1000LL - wire.steady_us;
        }
        if (wait_us < 0) {
            wait_us = 0;
        }
    }
}

void monitor_init(void)
{
    s_lock = xSemaphoreCreateMutex();
    assert(s_lock);
    fpga_window_clear(&s_window);
    fpga_window_clear(&s_mon.window);
    lock_wire_start();
}

void monitor_start(void)
{
    /* above the link and the web server: a lost lock must stop them at once */
    if (xTaskCreate(monitor_task, "monitor", 4096, NULL, 7, NULL) != pdPASS) {
        ESP_LOGE(TAG, "no memory for the monitor task");
    }
}

void monitor_wifi_outage(const wifi_outage_t *o)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_ring[s_mon.events_total++ % MONITOR_EVENTS] = (event_t){.kind = EV_WIFI, .at_us = esp_timer_get_time(), .wifi = *o};
    xSemaphoreGive(s_lock);
    ESP_LOGW(TAG, "%lu s without Wi-Fi: %s, reason %u, error 0x%x", (unsigned long)(o->lasted_us / 1000000), wifi_cause_name(o->cause),
             o->reason, (unsigned)o->err);
}

void monitor_get(monitor_t *m)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    *m = s_mon;
    const fpga_sensors_t *n = &s_last.sensors;
    const fpga_loss_t *last = &s_log.slot[n->pll_losses % FPGA_LOSSES];
    m->last_out_us = last->id && last->id == n->pll_losses ? last->cycles * tick_us() : 0;
    m->max_out_us = n->max_out * tick_us();
    xSemaphoreGive(s_lock);
    lock_wire_get(&m->wire);
}

void monitor_get_events(monitor_events_t *m)
{
    memset(m, 0, sizeof *m);
    xSemaphoreTake(s_lock, portMAX_DELAY);
    m->have_losses = s_last_us && s_last.sensors.present;
    m->losses_total = s_last.sensors.pll_losses;
    int64_t newer_us = INT64_MAX;
    for (uint32_t i = 0; i < FPGA_LOSSES && i < m->losses_total; i++) {
        const uint32_t id = m->losses_total - i;
        const fpga_loss_t *f = &s_log.slot[id % FPGA_LOSSES];
        const seen_t *e = &s_seen[id % FPGA_LOSSES];
        if (f->id != id) {
            continue;                   /* not received yet */
        }
        loss_t *x = &m->losses[m->n_losses++];
        x->fpga = *f;
        x->at_us = s_loss_us[id % FPGA_LOSSES];
        if (x->at_us > newer_us) {      /* the times are rough, the order is not */
            x->at_us = newer_us;
        }
        newer_us = x->at_us;
        x->out_us = f->cycles * tick_us();
        x->after_us = between_us(&s_log.slot[(id - 1) % FPGA_LOSSES], f);
        if (e->id == id) {
            x->seen = true;
            x->low = e->low;
            x->last = e->last;
            x->gap_ms = e->gap_ms;
            x->wire_us = e->last ? e->wire_us : 0;
        }
    }
    m->events_total = s_mon.events_total;
    m->n_events = s_mon.events_total < MONITOR_EVENTS ? (int)s_mon.events_total : MONITOR_EVENTS;
    for (int i = 0; i < m->n_events; i++) {
        m->events[i] = s_ring[(s_mon.events_total - 1 - (uint32_t)i) % MONITOR_EVENTS];
    }
    xSemaphoreGive(s_lock);
}
