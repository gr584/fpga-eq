/* Undoes an update that stays without Wi-Fi, and keeps a note of why there was none; see online.h.
 *
 * All of it runs in the main task, which never calls the Wi-Fi driver. The note is written after a minute,
 * when the driver hangs, before the restart that undoes an update, and when there is an address again: a
 * night without the router costs three writes at most. */
#include "online.h"

#include <assert.h>
#include <string.h>

#include "esp_app_desc.h"
#include "esp_log.h"
#include "esp_system.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "nvs.h"

#include "settings.h"

#define SPACE   "online"
#define KEY     "note"
#define LAYOUT  1

static const char *TAG = "online";

/* In the flash. */
typedef struct {
    uint8_t layout, cause, reason, ended, xiao_restarted, test;
    uint16_t wifi_restarts;
    int32_t err;
    char firmware[32];
} stored_t;
_Static_assert(sizeof(stored_t) == 44, "no gaps: it is compared as a whole");

static SemaphoreHandle_t s_lock;    /* for s_note: the web server reads it */
static stored_t s_note;             /* layout 0: none */
static uint8_t s_noted;             /* this time without an address: 1 it has its note, 2 and that says that the driver hangs */
static uint32_t s_restarts;         /* of the driver, this time */

void online_init(void)
{
    s_lock = xSemaphoreCreateMutex();
    assert(s_lock);
    nvs_handle_t h;
    stored_t n;
    size_t len = sizeof n;
    if (nvs_open(SPACE, NVS_READONLY, &h) != ESP_OK) {
        return;                     /* nothing has been written yet */
    }
    if (nvs_get_blob(h, KEY, &n, &len) == ESP_OK && len == sizeof n && n.layout == LAYOUT) {
        n.firmware[sizeof n.firmware - 1] = '\0';
        s_note = n;
        ESP_LOGW(TAG, "last time without Wi-Fi: %s, reason %u, %s%s; firmware %s", wifi_cause_name(n.cause), n.reason,
                 esp_err_to_name(n.err), n.xiao_restarted ? ", the XIAO restarted itself" : "", n.firmware);
    }
    nvs_close(h);
}

static void store(const stored_t *n)
{
    if (!memcmp(n, &s_note, sizeof *n)) {
        return;
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_note = *n;
    xSemaphoreGive(s_lock);
    nvs_handle_t h;
    esp_err_t err = nvs_open(SPACE, NVS_READWRITE, &h);
    if (err == ESP_OK) {
        err = nvs_set_blob(h, KEY, n, sizeof *n);
        if (err == ESP_OK) {
            err = nvs_commit(h);
        }
        nvs_close(h);
    }
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "the note is not stored: %s", esp_err_to_name(err));
    }
}

static void note(const wifi_state_t *w, bool restarting)
{
    /* One that has not ended went on through a restart. */
    const char *version = esp_app_get_description()->version;
    const bool goes_on = s_note.layout && !s_note.ended && !strncmp(s_note.firmware, version, sizeof s_note.firmware - 1);
    if (goes_on && !restarting && w->cause != WIFI_STUCK) {
        return;
    }
    stored_t n;
    memset(&n, 0, sizeof n);
    n.layout = LAYOUT;
    n.cause = (uint8_t)w->cause;
    n.reason = w->reason;
    n.err = w->err;
    n.test = w->test;
    strlcpy(n.firmware, version, sizeof n.firmware);
    n.xiao_restarted = restarting || (goes_on && s_note.xiao_restarted);
    store(&n);
}

void online_tick(bool trial)
{
    wifi_state_t w;
    wifi_state(&w);
    if (w.connected) {
        if (s_note.layout && !s_note.ended) {
            stored_t n = s_note;
            n.ended = true;
            n.wifi_restarts = (uint16_t)(s_restarts < UINT16_MAX ? s_restarts : UINT16_MAX);
            store(&n);
        }
        s_noted = 0;
        s_restarts = 0;
        return;
    }
    s_restarts = w.restarts;
    if (!w.configured && !trial) {
        return;                     /* without a network's name only an update is undone */
    }
    /* A driver that hangs may never come back, whatever it began with, so that is noted as well. */
    const uint8_t noted = w.cause == WIFI_STUCK ? 2 : 1;
    if (w.down_ms >= WIFI_RESTART_MS && s_noted < noted) {
        s_noted = noted;
        note(&w, false);
    }
    if (!trial || w.down_ms < ONLINE_RESTART_MS) {
        return;
    }
    /* Not while the FPGA waits for its settings, in silence: that takes a second. But if it can't be done,
     * a restart is no worse. */
    const bool still = settings_hold(100);
    if (!still && w.down_ms < ONLINE_RESTART_MS + ONLINE_WAIT_MS) {
        return;
    }
    note(&w, true);
    ESP_LOGE(TAG, "no Wi-Fi for %lu s: restarting the XIAO, which undoes the update", (unsigned long)(w.down_ms / 1000));
    wifi_leave_it();
    esp_restart();
}

void online_note(online_note_t *out)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    const stored_t n = s_note;
    xSemaphoreGive(s_lock);
    *out = (online_note_t){
        .known = n.layout != 0,
        .cause = (wifi_cause_t)n.cause,
        .reason = n.reason,
        .err = n.err,
        .ended = n.ended,
        .xiao_restarted = n.xiao_restarted,
        .wifi_restarts = n.wifi_restarts,
        .test = n.test,
    };
    memcpy(out->firmware, n.firmware, sizeof out->firmware);
}
