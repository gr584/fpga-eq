/* Undoes an update that stays without Wi-Fi, and reports the outages; see online.h.
 *
 * All of it runs in the main task, which never calls the Wi-Fi driver. */
#include "online.h"

#include <string.h>

#include "esp_log.h"
#include "esp_system.h"
#include "esp_timer.h"

#include "monitor.h"
#include "settings.h"

static const char *TAG = "online";

static bool s_joined_once;          /* there has been an address since the XIAO's start */
static int64_t s_since_us;          /* without an address since; 0: there is one */
static wifi_outage_t s_outage;      /* this time */
static int s_cause_rank;            /* of the cause in it */

/* What keeps the XIAO off the network may change meanwhile, and every try that works passes through "no address". So the
 * outage gets the first thing that happened, then what it is after a minute, and a driver that hangs at any time. */
static int cause_rank(const wifi_state_t *w)
{
    return w->cause == WIFI_STUCK ? 3 : w->down_ms >= WIFI_RESTART_MS ? 2 : w->cause != WIFI_STARTING ? 1 : 0;
}

static void follow_outage(const wifi_state_t *w)
{
    const int64_t now = esp_timer_get_time();
    if (w->connected) {
        if (s_since_us) {
            s_outage.lasted_us = now - s_since_us;
            /* The first join takes a few seconds, which is no outage. */
            if (s_joined_once || s_outage.lasted_us >= WIFI_RESTART_MS * 1000LL) {
                monitor_wifi_outage(&s_outage);
            }
            s_since_us = 0;
        }
        s_joined_once = true;
        return;
    }
    if (!s_since_us) {
        memset(&s_outage, 0, sizeof s_outage);
        s_cause_rank = -1;
        s_since_us = now - w->down_ms * 1000LL;
    }
    s_outage.driver_restarts = w->restarts;
    s_outage.test |= w->test;
    if (cause_rank(w) > s_cause_rank) {
        s_cause_rank = cause_rank(w);
        s_outage.cause = w->cause;
        s_outage.reason = w->reason;
        s_outage.err = w->err;
    }
}

void online_tick(bool trial)
{
    wifi_state_t w;
    wifi_state(&w);
    follow_outage(&w);
    if (w.connected || !trial || w.down_ms < ONLINE_RESTART_MS) {
        return;
    }
    /* Not while the FPGA waits for its settings, in silence: that takes a second. But if it can't be done,
     * a restart is no worse. */
    const bool still = settings_hold(100);
    if (!still && w.down_ms < ONLINE_RESTART_MS + ONLINE_WAIT_MS) {
        return;
    }
    ESP_LOGE(TAG, "no Wi-Fi for %lu s: restarting the XIAO, which undoes the update", (unsigned long)(w.down_ms / 1000));
    wifi_leave_it();
    esp_restart();
}
