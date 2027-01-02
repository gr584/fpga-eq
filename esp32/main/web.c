/* HTTP server: JSON API (docs/control-design.md section 6) and the web page, which is
 * embedded in the firmware (esp32/web/), so the page and the firmware always match and
 * an OTA update carries both. mDNS announces <hostname>.local.
 *
 *   GET  /api/status           firmware, the XIAO's uptime, temperature and rails, Wi-Fi, link,
 *                              whether the FPGA runs and what happened to it (monitor.h), its
 *                              latest record (every 21 ms) with its sensors. link.stale: the
 *                              record is old, `fpga` and `fpga_sensors` are the last known
 *   GET  /api/events           what happened: the FPGA's last 32 lock losses and the XIAO's
 *                              last 64 events, each newest first; the status has their numbers.
 *                              Times as seconds ago: the box has no date, the reader does
 *   PUT  /api/input            {"input": 1|2|3}: optical, coax, generator
 *   PUT  /api/bypass           {"bypass": true|false}; off needs an EQ uploaded since the
 *                              FPGA's last reset
 *   PUT  /api/mute             {"mute": true|false}: silences the output, with a short fade
 *   PUT  /api/auto_idle        {"auto_idle": true|false}: the optical output goes dark after a
 *                              minute without lock on the selected input, and back with it
 *   GET  /api/sets             the filter sets (sets.h), "Default" first, then by name
 *   POST /api/sets             stores one; body: a set's file, as host/sets.py makes it. It takes the place of
 *                              the one with its name; 409 if that is chosen or saved, and another one
 *   GET  /api/sets/<id>        one of them, with its bands and the EQ's words
 *   GET  /api/sets/<id>/fir    the FIR's 9,216 words, little-endian
 *   DELETE /api/sets/<id>      409 if it is chosen or saved
 *   POST /api/sets/<id>/play   plays it, with the bypass off
 *   POST /api/sets/<id>/rename {"name": "..."}
 *   GET  /api/backup           all sets and what is saved, in one file
 *   PUT  /api/backup           such a file: checked whole, then it replaces everything
 *   POST /api/settings/save    keeps input, set, bypass and auto idle through a power-down
 *   POST /api/settings/restore applies the saved ones
 *   PUT  /api/settings/pause   {"seconds": n}: for tests, no restoring after an FPGA reset
 *   GET  /api/debug/record     the latest record as received (hex) and decoded, and
 *                              the last command frames sent (EQ_DEBUG_API)
 *   POST /api/debug/commands   {"commands": [["A", 0], ["D", 123], ...]}: raw commands,
 *                              then 'T' (EQ_DEBUG_API)
 *   PUT  /api/debug/wifi       {"off": n}: off the network until the n-th restart of the
 *                              Wi-Fi, one a minute, at most 10; 0: restart it now (EQ_DEBUG_API)
 *   POST /api/ota              body: the app image (build/eq_ctl.bin); needs the password
 *   GET  /, /events, /set       the page; its script shows the part for the address
 *   GET  /app.js, /sets.js, /style.css
 *
 * A changing request answers with the status once a record newer than the command
 * shows the change: 200; 409 if the FPGA did not apply it; 504 if no record came.
 *
 * The password (EQ_PASSWORD in wifi_secrets.h) goes by HTTP basic authentication, any
 * user name. For now only /api/ota asks for it; a firmware built without one refuses
 * updates over Wi-Fi (403), so the next update has to go over USB.
 */
#include "web.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "cJSON.h"
#include "esp_app_desc.h"
#include "esp_http_server.h"
#include "esp_log.h"
#include "esp_ota_ops.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "board.h"
#include "fpga_link.h"
#include "mdns.h"
#include "monitor.h"
#include "ota.h"
#include "sets.h"
#include "sdkconfig.h"
#include "settings.h"
#include "wifi.h"

#ifndef EQ_NO_WIFI_SECRETS
#include "wifi_secrets.h"
#endif
#ifdef EQ_PASSWORD
_Static_assert(sizeof(EQ_PASSWORD) - 1 >= 8 && sizeof(EQ_PASSWORD) - 1 <= 64,
               "EQ_PASSWORD in wifi_secrets.h must be 8 to 64 characters");
#endif

#define CMD_TIMEOUT_MS 300   /* a 'T' answer takes 2.4 to 4.7 ms; periodic records 21 ms */
#define MUTE_FADE      10    /* over 2^n samples: 1024, 21.3 ms (as selftest_proto.MUTE_FADE) */
#define BODY_MAX       512
#define DEBUG_BODY_MAX 40000 /* a whole Cmod A7 bank: 1026 commands */
#define PART           1024  /* bytes of a set read or sent at a time */
#define OTA_CHUNK      4096
#define JSON_IDLE_MAX  2     /* the same for a small JSON body, which comes at once */
#define OTA_IDLE_MAX   6     /* receive timeouts (5 s each) in a row before giving up */
#define OTA_DRAIN_MAX  (2u << 20) /* a refused body up to this size is read and dropped */
#define OTA_RESTART_MS 1000

static const char *TAG = "web";

/* ---- helpers ------------------------------------------------------------------- */

static esp_err_t send_json(httpd_req_t *req, const char *status, cJSON *json)
{
    char *text = json ? cJSON_PrintUnformatted(json) : NULL;
    cJSON_Delete(json);
    if (!text) {
        return httpd_resp_send_500(req);
    }
    httpd_resp_set_status(req, status);
    httpd_resp_set_type(req, "application/json");
    httpd_resp_set_hdr(req, "Cache-Control", "no-store");
    const esp_err_t err = httpd_resp_sendstr(req, text);
    cJSON_free(text);
    return err;
}

static esp_err_t send_error(httpd_req_t *req, const char *status, const char *msg)
{
    cJSON *json = cJSON_CreateObject();
    cJSON_AddStringToObject(json, "error", msg);
    return send_json(req, status, json);
}

/* Read and parse a JSON body; on failure sends the error and returns NULL. */
static cJSON *read_json(httpd_req_t *req, size_t max)
{
    if (req->content_len == 0 || req->content_len > max) {
        send_error(req, "400 Bad Request", req->content_len ? "body too long" : "no body");
        return NULL;
    }
    char *buf = malloc(req->content_len + 1);
    if (!buf) {
        httpd_resp_send_500(req);
        return NULL;
    }
    size_t got = 0;
    int idle = 0;
    while (got < req->content_len) {
        const int n = httpd_req_recv(req, buf + got, req->content_len - got);
        if (n == HTTPD_SOCK_ERR_TIMEOUT && ++idle < JSON_IDLE_MAX) {
            continue;
        }
        if (n <= 0) {
            free(buf);
            return NULL; /* connection gone, or the client: meanwhile nobody else is served */
        }
        idle = 0;
        got += (size_t)n;
    }
    buf[got] = '\0';
    cJSON *json = cJSON_Parse(buf);
    free(buf);
    if (!cJSON_IsObject(json)) {
        cJSON_Delete(json);
        send_error(req, "400 Bad Request", "body is not a JSON object");
        return NULL;
    }
    return json;
}

static void hex(char *out, const uint8_t *data, size_t len)
{
    for (size_t i = 0; i < len; i++) {
        sprintf(&out[2 * i], "%02x", data[i]);
    }
    out[2 * len] = '\0';
}

/* ---- status --------------------------------------------------------------------- */

static cJSON *fpga_json(const fpga_status_t *st)
{
    char crc[9];
    cJSON *o = cJSON_CreateObject();
    cJSON_AddNumberToObject(o, "seq", st->seq);
    cJSON_AddNumberToObject(o, "clock_hz", st->clk_hz);
    cJSON_AddNumberToObject(o, "input", st->input_sel);
    cJSON *act = cJSON_AddArrayToObject(o, "activity");
    cJSON_AddItemToArray(act, cJSON_CreateBool(st->act1));
    cJSON_AddItemToArray(act, cJSON_CreateBool(st->act2));

    cJSON *rx = cJSON_AddObjectToObject(o, "rx");
    cJSON_AddBoolToObject(rx, "locked", st->rx_locked);
    cJSON_AddNumberToObject(rx, "rate_hz", fpga_rate_hz(st->rx_rate));
    cJSON_AddBoolToObject(o, "tracker_locked", st->track_locked);
    cJSON_AddBoolToObject(o, "muted", st->muted);     /* by itself: no valid input */
    cJSON *mute = cJSON_AddObjectToObject(o, "mute"); /* the user's */
    cJSON_AddBoolToObject(mute, "on", st->mute);
    cJSON_AddBoolToObject(mute, "fading", st->mute_fade);
    cJSON_AddBoolToObject(mute, "by_reset", st->mute_reset);

    cJSON *tos = cJSON_AddObjectToObject(o, "toslink");    /* the optical output */
    cJSON_AddBoolToObject(tos, "auto_idle", st->auto_idle);
    cJSON_AddBoolToObject(tos, "idle", st->opt_off);

    cJSON *src = cJSON_AddObjectToObject(o, "generator");
    cJSON_AddBoolToObject(src, "on", st->src_on);
    cJSON_AddNumberToObject(src, "rate_hz", fpga_rate_hz(st->src_rate));

    cJSON *err = cJSON_AddObjectToObject(o, "errors");
    cJSON_AddNumberToObject(err, "parity", st->parity_err);
    cJSON_AddNumberToObject(err, "coding", st->frame_err);
    cJSON_AddNumberToObject(err, "rx_unlocks", st->rx_unlocks);
    cJSON_AddNumberToObject(err, "tracker_unlocks", st->track_unlocks);

    cJSON *cmd = cJSON_AddObjectToObject(o, "commands");
    cJSON_AddNumberToObject(cmd, "accepted", st->cmd_ok);
    cJSON_AddNumberToObject(cmd, "rejected", st->cmd_bad);
    cJSON_AddNumberToObject(cmd, "frames_usb", st->frames_p1);
    cJSON_AddNumberToObject(cmd, "frames_xiao", st->frames_p2);

    static const char *const TAP[] = {"chain", "dry", "fir", "unknown"};
    static const char *const SOURCE[] = {"unknown", "f0", "f1", "delay"};
    cJSON *path = cJSON_AddObjectToObject(o, "path");
    cJSON_AddStringToObject(path, "tap", TAP[st->tap & 3]);
    cJSON_AddStringToObject(path, "source", SOURCE[st->src & 3]);
    cJSON *delay = cJSON_AddArrayToObject(path, "delay");
    cJSON_AddItemToArray(delay, cJSON_CreateNumber(st->d_a));
    cJSON_AddItemToArray(delay, cJSON_CreateNumber(st->d_b));

    cJSON *fir = cJSON_AddObjectToObject(o, "fir");
    cJSON_AddNumberToObject(fir, "taps", st->fir_taps);
    cJSON *banks = cJSON_AddArrayToObject(fir, "banks");    /* the checksums; null: no filter */
    for (int i = 0; i < 2; i++) {
        snprintf(crc, sizeof crc, "%08lx", (unsigned long)st->fir_crc[i]);
        cJSON_AddItemToArray(banks, st->fir_valid[i] ? cJSON_CreateString(crc) : cJSON_CreateNull());
    }
    cJSON_AddBoolToObject(fir, "upload_open", st->fir_open);

    cJSON *eq = cJSON_AddObjectToObject(o, "eq");
    cJSON_AddStringToObject(eq, "kind", st->eq_kind == FPGA_EQ_KIND_A7 ? "Cmod A7" : "unknown");
    cJSON_AddNumberToObject(eq, "biquads", 1u << st->eq_stage_log2);
    cJSON_AddNumberToObject(eq, "bank_words",
                            (double)fpga_eq_bank_words(st->eq_kind, st->eq_stage_log2));
    cJSON_AddBoolToObject(eq, "bypass", st->tap == FPGA_TAP_DRY);
    cJSON_AddNumberToObject(eq, "commits", st->eq_commits);
    cJSON_AddBoolToObject(eq, "upload_open", st->eq_open);
    cJSON_AddBoolToObject(eq, "change_running", st->eq_change);

    cJSON_AddNumberToObject(o, "slot", st->eq_bank);        /* the active one */
    cJSON *slots = cJSON_AddArrayToObject(o, "slots");
    for (int i = 0; i < 2; i++) {
        cJSON *s = cJSON_CreateObject();
        const int id = settings_set_in(st, i);
        snprintf(crc, sizeof crc, "%08lx", (unsigned long)st->slot_crc[i]);
        cJSON_AddItemToObject(s, "set", id < 0 ? cJSON_CreateNull() : cJSON_CreateNumber(id));
        cJSON_AddItemToObject(s, "crc", st->slot_crc[i] ? cJSON_CreateString(crc) : cJSON_CreateNull());
        cJSON_AddItemToArray(slots, s);
    }
    return o;
}

/* A number, or null if `valid` is false. */
static void add_number_or_null(cJSON *o, const char *name, bool valid, double v)
{
    if (valid) {
        cJSON_AddNumberToObject(o, name, v);
    } else {
        cJSON_AddNullToObject(o, name);
    }
}

/* A rail over a window: {"min", "avg", "max"} in volts; null if there is none. */
static void add_window(cJSON *o, const char *name, bool valid, double lo, double avg, double hi)
{
    if (!valid) {
        cJSON_AddNullToObject(o, name);
        return;
    }
    cJSON *w = cJSON_AddObjectToObject(o, name);
    cJSON_AddNumberToObject(w, "min", lo);
    cJSON_AddNumberToObject(w, "avg", avg);
    cJSON_AddNumberToObject(w, "max", hi);
}

/* A record's board sensors in units, the rails over window w, and with their lowest values unless that is NULL;
 * null if the board has none. */
static cJSON *sensors_json(const fpga_status_t *st, const fpga_window_t *w, const double *lowest)
{
    const fpga_sensors_t *s = &st->sensors;
    if (!s->present) {
        return cJSON_CreateNull();
    }
    cJSON *o = cJSON_CreateObject();
    char build[FPGA_BUILD_NAME_MAX];
    if (fpga_build_name(build, s->build_id)) {
        cJSON_AddStringToObject(o, "build", build);
    } else {
        cJSON_AddNullToObject(o, "build");
    }
    cJSON_AddNumberToObject(o, "uptime_s", s->uptime_s);
    cJSON_AddNumberToObject(o, "since_reset_s", s->since_reset_s);
    add_number_or_null(o, "temperature_c", s->xadc_ok, fpga_sens_temp_c(s));
    add_number_or_null(o, "dip16_v", s->xadc_ok, fpga_sens_dip16_v(s));

    static const char *const RAIL[FPGA_RAILS] = {
        [FPGA_RAIL_DIP15] = "dip15_v", [FPGA_RAIL_VCCINT] = "vccint_v",
        [FPGA_RAIL_VCCAUX] = "vccaux_v", [FPGA_RAIL_VCCBRAM] = "vccbram_v"};
    static const char *const LOWEST[FPGA_RAILS] = {
        [FPGA_RAIL_DIP15] = "dip15_lowest_v", [FPGA_RAIL_VCCINT] = "vccint_lowest_v",
        [FPGA_RAIL_VCCAUX] = "vccaux_lowest_v", [FPGA_RAIL_VCCBRAM] = "vccbram_lowest_v"};
    fpga_reading_t r;
    for (int i = 0; i < FPGA_RAILS; i++) {
        const bool ok = fpga_window_rail(w, i, &r);
        add_window(o, RAIL[i], ok, r.lo, r.avg, r.hi);
        if (lowest) {
            add_number_or_null(o, LOWEST[i], lowest[i] > 0, lowest[i]);
        }
    }
    fpga_window_rail(w, FPGA_RAIL_DIP15, &r);
    cJSON_AddBoolToObject(o, "dip15_full_scale", r.full_scale);

    /* X501 clocks the FPGA and is the reference; 0 Hz: that clock does not run */
    const double ref = fpga_sens_ref_hz(s, st->clk_hz);
    add_number_or_null(o, "ref_12mhz_hz", s->count_ok, ref);
    add_number_or_null(o, "ref_12mhz_ppm", ref > 0, (ref / FPGA_REF_NOMINAL_HZ - 1) * 1e6);
    add_number_or_null(o, "watchdog_clock_hz", s->count_ok, fpga_sens_mon_hz(s, st->clk_hz));
    cJSON_AddNumberToObject(o, "pll_lock_losses", s->pll_losses);
    cJSON_AddNumberToObject(o, "watchdog_resets", s->wd_resets);
    cJSON_AddNumberToObject(o, "lock_tests", s->lock_tests);
    cJSON_AddNumberToObject(o, "longest_outage_cycles", s->max_out);
    return o;
}

/* Whether the FPGA runs, and its lock wire. */
static cJSON *monitor_json(const monitor_t *m)
{
    cJSON *o = cJSON_CreateObject();
    cJSON_AddStringToObject(o, "state", fpga_state_name(m->state));
    cJSON_AddBoolToObject(o, "uart_output_on", m->tx_on);
    cJSON *w = cJSON_AddObjectToObject(o, "lock_wire");
    cJSON_AddBoolToObject(w, "high", m->wire.high);
    cJSON_AddBoolToObject(w, "driven", m->wire.driven);
    add_number_or_null(w, "steady_ms", m->wire.high, (double)(m->wire.steady_us / 1000));
    cJSON_AddNumberToObject(w, "dips", m->wire.dips);
    add_number_or_null(w, "last_us", m->wire.dips > 0, m->wire.last_us);
    add_number_or_null(w, "longest_us", m->wire.dips > 0, m->wire.longest_us);
    cJSON_AddNumberToObject(w, "cut_offs", m->wire.cut_offs);
    add_number_or_null(o, "last_outage_us", m->last_out_us > 0, m->last_out_us);
    add_number_or_null(o, "longest_outage_us", m->max_out_us > 0, m->max_out_us);

    cJSON_AddNumberToObject(o, "events_total", m->events_total);
    return o;
}

static cJSON *settings_status_json(void)
{
    static const char *const STATE[] = {
        [SETTINGS_IDLE] = "idle", [SETTINGS_WAITING] = "waiting",
        [SETTINGS_RESTORING] = "restoring", [SETTINGS_PAUSED] = "paused"};
    settings_info_t s;
    settings_info(&s);
    cJSON *o = cJSON_CreateObject();
    cJSON_AddStringToObject(o, "state", STATE[s.state]);
    if (s.error[0]) {
        cJSON_AddStringToObject(o, "error", s.error);
    } else {
        cJSON_AddNullToObject(o, "error");
    }
    if (s.load_error[0]) {
        cJSON_AddStringToObject(o, "load_error", s.load_error);
    } else {
        cJSON_AddNullToObject(o, "load_error");
    }
    cJSON_AddBoolToObject(o, "storage_ok", s.storage_ok);
    cJSON_AddBoolToObject(o, "saved", s.saved);
    cJSON_AddBoolToObject(o, "unsaved_changes", s.unsaved);
    cJSON_AddNumberToObject(o, "input", s.chosen.input);
    cJSON_AddNumberToObject(o, "set", s.chosen.set);
    cJSON_AddBoolToObject(o, "bypass", s.chosen.bypass);
    cJSON_AddBoolToObject(o, "auto_idle", s.chosen.auto_idle);
    cJSON *d = cJSON_AddArrayToObject(o, "fpga_differs");
    if (s.diff_input) cJSON_AddItemToArray(d, cJSON_CreateString("input"));
    if (s.diff_bypass) cJSON_AddItemToArray(d, cJSON_CreateString("bypass"));
    if (s.diff_auto_idle) cJSON_AddItemToArray(d, cJSON_CreateString("auto_idle"));
    if (s.diff_set) cJSON_AddItemToArray(d, cJSON_CreateString("set"));
    cJSON_AddNumberToObject(o, "restores", s.restores);
    add_number_or_null(o, "last_restore_ms", s.restores > 0, s.restore_ms);
    cJSON_AddNumberToObject(o, "pause_s", s.pause_s);
    return o;
}

static cJSON *app_json(const ota_info_t *info)
{
    cJSON *o = cJSON_CreateObject();
    cJSON_AddStringToObject(o, "slot", info->slot);
    cJSON_AddStringToObject(o, "version", info->version);
    cJSON_AddStringToObject(o, "built", info->built);
    cJSON_AddStringToObject(o, "elf_sha256", info->elf_sha256);
    return o;
}

static cJSON *status_json(void)
{
    cJSON *o = cJSON_CreateObject();
    cJSON_AddStringToObject(o, "firmware", esp_app_get_description()->version);

    ota_info_t app;
    ota_running(&app);
    cJSON *a = app_json(&app);
    cJSON_AddBoolToObject(a, "on_trial", ota_on_trial());
    cJSON_AddItemToObject(o, "app", a);

    float temp = 0;
    cJSON *x = cJSON_AddObjectToObject(o, "xiao");
    cJSON_AddNumberToObject(x, "uptime_s", (double)(esp_timer_get_time() / 1000000));
    /* read first: C does not order the evaluation of a call's arguments */
    const bool temp_ok = board_temperature(&temp);
    add_number_or_null(x, "temperature_c", temp_ok, temp);
    cJSON_AddStringToObject(x, "last_reset", board_reset_reason());
    cJSON_AddNumberToObject(x, "adc_restarts", board_adc_restarts());
    cJSON *heap = cJSON_AddObjectToObject(x, "heap");       /* bytes */
    cJSON_AddNumberToObject(heap, "free", esp_get_free_heap_size());
    cJSON_AddNumberToObject(heap, "lowest", esp_get_minimum_free_heap_size());
    static const struct { board_rail_t rail; const char *name, *lowest; } RAIL[] = {
        {BOARD_RAIL_5V, "rail_5v_v", "rail_5v_lowest_v"},
        {BOARD_RAIL_3V3, "rail_3v3_v", "rail_3v3_lowest_v"}};
    for (int i = 0; i < 2; i++) {
        board_rail_values_t v;
        const bool ok = board_rail(RAIL[i].rail, &v);
        add_window(x, RAIL[i].name, ok, v.min, v.avg, v.max);
        add_number_or_null(x, RAIL[i].lowest, ok, v.lowest);
    }

    char ip[16];
    int rssi;
    cJSON *w = cJSON_AddObjectToObject(o, "wifi");
    cJSON_AddBoolToObject(w, "connected", wifi_info(ip, sizeof ip, &rssi));
    cJSON_AddStringToObject(w, "ip", ip);
    cJSON_AddNumberToObject(w, "rssi_dbm", rssi);
    wifi_state_t ws;
    wifi_state(&ws);
    cJSON_AddNumberToObject(w, "restarts", ws.restarts_total);

    monitor_t *m = malloc(sizeof *m);    /* too big for this task's stack */
    if (!m) {
        cJSON_Delete(o);
        return NULL;
    }
    monitor_get(m);
    cJSON_AddItemToObject(o, "monitor", monitor_json(m));
    cJSON_AddItemToObject(o, "settings", settings_status_json());

    fpga_link_stats_t ls;
    fpga_link_stats(&ls);
    fpga_status_t st;
    uint32_t age_ms;
    const bool have = fpga_link_status(&st, &age_ms);
    cJSON *l = cJSON_AddObjectToObject(o, "link");
    cJSON_AddStringToObject(l, "transport", ls.transport);
    cJSON_AddNumberToObject(l, "records", ls.records);
    cJSON_AddNumberToObject(l, "crc_errors", ls.crc_errors);
    cJSON_AddNumberToObject(l, "bytes_skipped", ls.skipped);
    cJSON_AddNumberToObject(l, "wrong_format", ls.wrong_format);
    cJSON_AddNumberToObject(l, "records_lost", m->lost);
    cJSON_AddBoolToObject(l, "stale", !have || age_ms > MONITOR_STALE_MS);
    if (have) {
        cJSON_AddNumberToObject(l, "age_ms", age_ms);
        cJSON_AddItemToObject(o, "fpga", fpga_json(&st));
        cJSON_AddItemToObject(o, "fpga_sensors", sensors_json(&st, &m->window, m->lowest));
    } else {
        cJSON_AddNullToObject(l, "age_ms");
        cJSON_AddNullToObject(o, "fpga");
        cJSON_AddNullToObject(o, "fpga_sensors");
    }
    free(m);
    return o;
}

static esp_err_t get_status(httpd_req_t *req)
{
    return send_json(req, "200 OK", status_json());
}

/* ---- events ------------------------------------------------------------------------- */

static void add_rail_mins(cJSON *j, const rail_mins_t *r)
{
    add_number_or_null(j, "rail_5v_min_v", r->vu > 0, r->vu);
    add_number_or_null(j, "rail_3v3_min_v", r->v33 > 0, r->v33);
    add_number_or_null(j, "dip15_min_v", r->dip15 > 0, r->dip15);
}

/* Seconds, to the millisecond, so that a reader gets the same date for an event every time. */
static double ago_s(int64_t at_us, int64_t now)
{
    return (double)((now - at_us) / 1000) / 1000;
}

/* A loss of the PLL's lock. The fields from gap_ms on are the XIAO's: null if it did not see
 * the loss happen, the first two also if another followed before the next record. */
static cJSON *loss_json(const loss_t *x, int64_t now)
{
    cJSON *j = cJSON_CreateObject();
    cJSON_AddNumberToObject(j, "id", x->fpga.id);
    cJSON_AddNumberToObject(j, "ago_s", ago_s(x->at_us, now));
    cJSON_AddNumberToObject(j, "uptime_s", x->fpga.uptime_s);
    cJSON_AddNumberToObject(j, "tick", x->fpga.tick);
    add_number_or_null(j, "after_previous_us", x->after_us > 0, x->after_us);
    cJSON_AddNumberToObject(j, "outage_cycles", x->fpga.cycles);
    add_number_or_null(j, "outage_us", x->out_us > 0, x->out_us);
    cJSON_AddNumberToObject(j, "watchdog_resets", x->fpga.wd_resets);
    cJSON_AddBoolToObject(j, "lock_test", x->fpga.test);
    add_number_or_null(j, "gap_ms", x->last, x->gap_ms);
    add_number_or_null(j, "wire_us", x->wire_us > 0, x->wire_us);
    add_rail_mins(j, &x->low);
    return j;
}

static cJSON *wifi_outage_json(const event_t *e, int64_t now)
{
    const wifi_outage_t *o = &e->wifi;
    cJSON *j = cJSON_CreateObject();
    cJSON_AddStringToObject(j, "kind", "wifi_outage");
    cJSON_AddNumberToObject(j, "ago_s", ago_s(e->at_us, now));
    cJSON_AddNumberToObject(j, "lasted_s", (double)(o->lasted_us / 1000) / 1000);
    cJSON_AddStringToObject(j, "cause", wifi_cause_name(o->cause));
    add_number_or_null(j, "reason", o->reason != 0, o->reason);
    cJSON_AddStringToObject(j, "reason_text", wifi_reason_text(o->reason));
    if (o->err != ESP_OK) {
        cJSON_AddStringToObject(j, "error", esp_err_to_name(o->err));
    } else {
        cJSON_AddNullToObject(j, "error");
    }
    cJSON_AddNumberToObject(j, "driver_restarts", o->driver_restarts);
    cJSON_AddBoolToObject(j, "test", o->test);
    return j;
}

static cJSON *event_json(const event_t *e, int64_t now)
{
    if (e->kind == EV_WIFI) {
        return wifi_outage_json(e, now);
    }
    static const char *const KIND[] = {
        [EV_CONFIGURED] = "configured", [EV_SILENT] = "records_stopped", [EV_BACK] = "records_back"};
    cJSON *j = cJSON_CreateObject();
    cJSON_AddStringToObject(j, "kind", KIND[e->kind]);
    cJSON_AddNumberToObject(j, "ago_s", ago_s(e->at_us, now));
    if (e->kind == EV_SILENT) {
        cJSON_AddStringToObject(j, "state", fpga_state_name(e->state));
    } else {
        cJSON_AddNumberToObject(j, "gap_ms", e->gap_ms);
    }
    add_number_or_null(j, "wire_us", e->wire_us > 0, e->wire_us);
    add_rail_mins(j, &e->low);
    if (e->kind == EV_CONFIGURED) {
        cJSON *b = cJSON_AddObjectToObject(j, "before");
        char build[FPGA_BUILD_NAME_MAX];
        if (fpga_build_name(build, e->before.build_id)) {
            cJSON_AddStringToObject(b, "build", build);
        } else {
            cJSON_AddNullToObject(b, "build");
        }
        cJSON_AddNumberToObject(b, "uptime_s", e->before.uptime_s);
        cJSON_AddNumberToObject(b, "pll_lock_losses", e->before.losses);
        cJSON_AddNumberToObject(b, "watchdog_resets", e->before.wd);
        cJSON_AddNumberToObject(b, "lock_tests", e->before.tests);
        add_number_or_null(b, "longest_outage_us", e->before.max_out_us > 0, e->before.max_out_us);
    }
    return j;
}

/* Send a piece of text, then an item (which it frees). */
static esp_err_t send_item(httpd_req_t *req, const char *before, cJSON *item)
{
    char *text = cJSON_PrintUnformatted(item);
    cJSON_Delete(item);
    if (!text) {
        return ESP_ERR_NO_MEM;
    }
    esp_err_t err = before[0] ? httpd_resp_sendstr_chunk(req, before) : ESP_OK;
    if (err == ESP_OK) {
        err = httpd_resp_sendstr_chunk(req, text);
    }
    cJSON_free(text);
    return err;
}

/* Up to 96 entries, about 24 KB: sent one by one, so that only one is in memory as JSON. */
static esp_err_t get_events(httpd_req_t *req)
{
    monitor_events_t *m = malloc(sizeof *m);
    if (!m) {
        return httpd_resp_send_500(req);
    }
    monitor_get_events(m);
    const int64_t now = esp_timer_get_time();
    httpd_resp_set_type(req, "application/json");
    httpd_resp_set_hdr(req, "Cache-Control", "no-store");
    char text[80], total[12] = "null";
    if (m->have_losses) {
        snprintf(total, sizeof total, "%lu", (unsigned long)m->losses_total);
    }
    snprintf(text, sizeof text, "{\"uptime_s\":%.3f,\"losses_total\":%s,\"losses\":[", (double)now / 1e6, total);
    esp_err_t err = httpd_resp_sendstr_chunk(req, text);
    for (int i = 0; err == ESP_OK && i < m->n_losses; i++) {
        err = send_item(req, i ? "," : "", loss_json(&m->losses[i], now));
    }
    if (err == ESP_OK) {
        snprintf(text, sizeof text, "],\"events_total\":%lu,\"events\":[",
                 (unsigned long)m->events_total);
        err = httpd_resp_sendstr_chunk(req, text);
    }
    for (int i = 0; err == ESP_OK && i < m->n_events; i++) {
        err = send_item(req, i ? "," : "", event_json(&m->events[i], now));
    }
    free(m);
    if (err == ESP_OK) {
        err = httpd_resp_sendstr_chunk(req, "]}");
    }
    if (err == ESP_OK) {
        err = httpd_resp_sendstr_chunk(req, NULL);
    }
    return err;     /* an error closes the connection, so half an answer is seen as such */
}

/* The error answer if fpga_link_exec() got no record; false: it got one. */
static bool answer_no_record(httpd_req_t *req, esp_err_t res, esp_err_t *sent)
{
    if (res == FPGA_ERR_NOT_READY) {
        *sent = send_error(req, "503 Service Unavailable",
                           "the FPGA is not ready (its PLL's lock is not steady); nothing was sent");
    } else if (res == FPGA_ERR_CUT_OFF) {
        *sent = send_error(req, "502 Bad Gateway",
                           "the FPGA's PLL lost its lock meanwhile: it is muted until its settings are back");
    } else if (res == ESP_ERR_TIMEOUT) {
        *sent = send_error(req, "504 Gateway Timeout", "no status record from the FPGA");
    } else {
        return false;
    }
    return true;
}

/* Answer a changing request from the result of fpga_link_exec(). */
static esp_err_t answer_exec(httpd_req_t *req, esp_err_t res, const char *what)
{
    esp_err_t sent;
    if (answer_no_record(req, res, &sent)) {
        return sent;
    }
    if (res != ESP_OK) {
        char msg[96];
        snprintf(msg, sizeof msg, "the FPGA did not apply %s", what);
        return send_error(req, "409 Conflict", msg);
    }
    return send_json(req, "200 OK", status_json());
}

/* ---- input, bypass, mute, auto idle ---------------------------------------------------------- */

static bool input_is(const fpga_status_t *st, void *arg)
{
    return st->input_sel == (uintptr_t)arg;
}

static esp_err_t put_input(httpd_req_t *req)
{
    cJSON *body = read_json(req, BODY_MAX);
    if (!body) {
        return ESP_OK;
    }
    const cJSON *v = cJSON_GetObjectItemCaseSensitive(body, "input");
    const int input = cJSON_IsNumber(v) ? v->valueint : 0;
    const bool ok = cJSON_IsNumber(v) && v->valuedouble == input && input >= 1 && input <= 3;
    cJSON_Delete(body);
    if (!ok) {
        return send_error(req, "400 Bad Request",
                          "\"input\" must be 1 (optical), 2 (coax) or 3 (test generator)");
    }
    const uint32_t value = (uint32_t)input;
    settings_begin();
    const esp_err_t res = fpga_link_exec("I", &value, 1, input_is, (void *)(uintptr_t)input,
                                         CMD_TIMEOUT_MS, NULL);
    if (res == ESP_OK) {
        settings_note_input((uint8_t)input);
    }
    settings_end();
    return answer_exec(req, res, "the input");
}

static bool tap_is(const fpga_status_t *st, void *arg)
{
    return st->tap == (uintptr_t)arg;
}

static esp_err_t put_bypass(httpd_req_t *req)
{
    cJSON *body = read_json(req, BODY_MAX);
    if (!body) {
        return ESP_OK;
    }
    const cJSON *v = cJSON_GetObjectItemCaseSensitive(body, "bypass");
    const bool ok = cJSON_IsBool(v);
    const bool on = cJSON_IsTrue(v);
    cJSON_Delete(body);
    if (!ok) {
        return send_error(req, "400 Bad Request", "\"bypass\" must be true or false");
    }
    const uint32_t tap = on ? FPGA_TAP_DRY : FPGA_TAP_CHAIN, value = tap | MUTE_FADE << 4;
    fpga_status_t st;
    settings_begin();
    const esp_err_t res = fpga_link_exec("Y", &value, 1, tap_is, (void *)(uintptr_t)tap,
                                         CMD_TIMEOUT_MS, &st);
    if (res == ESP_OK) {
        settings_note_bypass(on);
    }
    settings_end();
    if (res == ESP_FAIL && !on && !st.eq_commits) {
        return send_error(req, "409 Conflict", "the bypass stays on: no filter set has been loaded "
                                               "since the FPGA's last reset");
    }
    return answer_exec(req, res, "the bypass (a change may be running)");
}

static bool mute_is(const fpga_status_t *st, void *arg)
{
    return st->mute == (bool)(uintptr_t)arg && !st->mute_reset;
}

static esp_err_t put_mute(httpd_req_t *req)
{
    cJSON *body = read_json(req, BODY_MAX);
    if (!body) {
        return ESP_OK;
    }
    const cJSON *v = cJSON_GetObjectItemCaseSensitive(body, "mute");
    const bool ok = cJSON_IsBool(v);
    const bool on = cJSON_IsTrue(v);
    cJSON_Delete(body);
    if (!ok) {
        return send_error(req, "400 Bad Request", "\"mute\" must be true or false");
    }
    const uint32_t value = (on ? 1 : 0) | MUTE_FADE << 4;
    settings_begin();
    const esp_err_t res = fpga_link_exec("M", &value, 1, mute_is, (void *)(uintptr_t)on,
                                         CMD_TIMEOUT_MS, NULL);
    if (res == ESP_OK) {
        settings_note_mute(on);
    }
    settings_end();
    return answer_exec(req, res, "the mute (an old FPGA build has none)");
}

static bool auto_idle_is(const fpga_status_t *st, void *arg)
{
    return st->auto_idle == (bool)(uintptr_t)arg;
}

static esp_err_t put_auto_idle(httpd_req_t *req)
{
    cJSON *body = read_json(req, BODY_MAX);
    if (!body) {
        return ESP_OK;
    }
    const cJSON *v = cJSON_GetObjectItemCaseSensitive(body, "auto_idle");
    const bool ok = cJSON_IsBool(v);
    const bool on = cJSON_IsTrue(v);
    cJSON_Delete(body);
    if (!ok) {
        return send_error(req, "400 Bad Request", "\"auto_idle\" must be true or false");
    }
    const uint32_t value = on;
    settings_begin();
    const esp_err_t res = fpga_link_exec("i", &value, 1, auto_idle_is, (void *)(uintptr_t)on,
                                         CMD_TIMEOUT_MS, NULL);
    if (res == ESP_OK) {
        settings_note_auto_idle(on);
    }
    settings_end();
    return answer_exec(req, res, "auto idle (an old FPGA build has none)");
}

/* ---- settings ------------------------------------------------------------------------ */

/* Answer from the result of a settings_* call and its reason. */
static esp_err_t answer_settings(httpd_req_t *req, esp_err_t res, const char *why)
{
    esp_err_t sent;
    if (answer_no_record(req, res, &sent)) {
        return sent;
    }
    return res == ESP_OK ? send_json(req, "200 OK", status_json()) : send_error(req, "409 Conflict", why);
}

static esp_err_t post_save(httpd_req_t *req)
{
    char why[SETTINGS_WHY] = "";
    const esp_err_t err = settings_save(why);
    return answer_settings(req, err, why);
}

static esp_err_t post_restore(httpd_req_t *req)
{
    char why[SETTINGS_WHY] = "";
    const esp_err_t err = settings_restore(why);
    return answer_settings(req, err, why);
}

static esp_err_t put_pause(httpd_req_t *req)
{
    cJSON *body = read_json(req, BODY_MAX);
    if (!body) {
        return ESP_OK;
    }
    const cJSON *v = cJSON_GetObjectItemCaseSensitive(body, "seconds");
    const bool ok = cJSON_IsNumber(v) && v->valuedouble >= 0 && v->valuedouble <= SETTINGS_PAUSE_MAX;
    const uint32_t seconds = ok ? (uint32_t)v->valuedouble : 0;
    cJSON_Delete(body);
    if (!ok) {
        return send_error(req, "400 Bad Request", "\"seconds\" must be 0 to 86400");
    }
    settings_pause(seconds);
    return send_json(req, "200 OK", status_json());
}

/* ---- debug -------------------------------------------------------------------------- */

#if CONFIG_EQ_DEBUG_API
static esp_err_t get_debug_record(httpd_req_t *req)
{
    uint8_t pkt[FPGA_PACKET_LEN];
    fpga_status_t st;
    cJSON *o = cJSON_CreateObject();
    if (fpga_link_last_packet(pkt, &st)) {
        char text[2 * FPGA_PACKET_LEN + 1];
        hex(text, pkt, sizeof pkt);
        cJSON_AddStringToObject(o, "packet", text);
        cJSON_AddItemToObject(o, "decoded", fpga_json(&st));
        fpga_window_t w;
        fpga_window_clear(&w);
        fpga_window_add(&w, &st.sensors);
        cJSON_AddItemToObject(o, "sensors", sensors_json(&st, &w, NULL));
        const fpga_loss_t *x = &st.sensors.loss;
        if (x->id) {                    /* the stored lock loss that this record carries */
            cJSON *j = cJSON_AddObjectToObject(o, "lock_loss");
            cJSON_AddNumberToObject(j, "id", x->id);
            cJSON_AddNumberToObject(j, "uptime_s", x->uptime_s);
            cJSON_AddNumberToObject(j, "tick", x->tick);
            cJSON_AddNumberToObject(j, "cycles", x->cycles);
            cJSON_AddNumberToObject(j, "wd_resets", x->wd_resets);
            cJSON_AddBoolToObject(j, "test", x->test);
        } else {
            cJSON_AddNullToObject(o, "lock_loss");
        }
    } else {
        cJSON_AddNullToObject(o, "packet");
        cJSON_AddNullToObject(o, "decoded");
        cJSON_AddNullToObject(o, "sensors");
    }
    uint8_t frames[8][FPGA_CMD_LEN];
    const size_t n = fpga_link_last_commands(frames, 8);
    cJSON *cmds = cJSON_AddArrayToObject(o, "commands");
    for (size_t i = 0; i < n; i++) {
        char text[2 * FPGA_CMD_LEN + 1];
        hex(text, frames[i], FPGA_CMD_LEN);
        cJSON_AddItemToArray(cmds, cJSON_CreateString(text));
    }
    return send_json(req, "200 OK", o);
}

static esp_err_t post_debug_commands(httpd_req_t *req)
{
    cJSON *body = read_json(req, DEBUG_BODY_MAX);
    if (!body) {
        return ESP_OK;
    }
    const cJSON *list = cJSON_GetObjectItemCaseSensitive(body, "commands");
    const int n = cJSON_GetArraySize(list);
    char *cmds = NULL;
    uint32_t *values = NULL;
    const char *err = NULL;
    if (!cJSON_IsArray(list) || n < 1 || n > 1100) {
        err = "\"commands\" must be a list of 1 to 1100 [letter, value] pairs";
    } else if (!(cmds = malloc((size_t)n)) || !(values = malloc((size_t)n * sizeof *values))) {
        err = "out of memory";
    } else {
        int i = 0;
        const cJSON *item;
        cJSON_ArrayForEach(item, list) {
            const cJSON *c = cJSON_GetArrayItem(item, 0), *v = cJSON_GetArrayItem(item, 1);
            if (cJSON_GetArraySize(item) != 2 || !cJSON_IsString(c) || strlen(c->valuestring) != 1 ||
                !cJSON_IsNumber(v) || v->valuedouble < 0 || v->valuedouble > 4294967295.0 ||
                v->valuedouble != (double)(uint32_t)v->valuedouble) {
                err = "each command is [\"letter\", value] with 0 <= value < 2^32";
                break;
            }
            cmds[i] = c->valuestring[0];
            values[i] = (uint32_t)v->valuedouble;
            i++;
        }
    }
    cJSON_Delete(body);
    esp_err_t res = ESP_OK;
    if (err) {
        res = send_error(req, "400 Bad Request", err);
    } else {
        fpga_status_t st;
        const esp_err_t r = fpga_link_exec(cmds, values, (size_t)n, NULL, NULL, CMD_TIMEOUT_MS, &st);
        if (!answer_no_record(req, r, &res)) {
            cJSON *o = cJSON_CreateObject();
            cJSON_AddItemToObject(o, "record", fpga_json(&st));
            res = send_json(req, "200 OK", o);
        }
    }
    free(cmds);
    free(values);
    return res;
}

static esp_err_t put_debug_wifi(httpd_req_t *req)
{
    cJSON *body = read_json(req, BODY_MAX);
    if (!body) {
        return ESP_OK;
    }
    const cJSON *v = cJSON_GetObjectItemCaseSensitive(body, "off");
    const bool ok = cJSON_IsNumber(v) && v->valuedouble >= 0 && v->valuedouble <= WIFI_TEST_MAX &&
                    v->valuedouble == (double)(unsigned)v->valuedouble;
    const unsigned n = ok ? (unsigned)v->valuedouble : 0;
    cJSON_Delete(body);
    if (!ok) {
        return send_error(req, "400 Bad Request", "\"off\" must be a whole number, 0 to 10");
    }
    wifi_test_off(n);
    return send_json(req, "200 OK", status_json());
}
#endif

/* ---- password ------------------------------------------------------------------------- */

#ifdef EQ_PASSWORD
static int b64_value(char c)
{
    if (c >= 'A' && c <= 'Z') return c - 'A';
    if (c >= 'a' && c <= 'z') return c - 'a' + 26;
    if (c >= '0' && c <= '9') return c - '0' + 52;
    if (c == '+') return 62;
    if (c == '/') return 63;
    return -1;
}

/* Decode base64 (padding optional); returns the length, or -1 if invalid or too long. */
static int b64_decode(const char *in, uint8_t *out, size_t max)
{
    size_t n = 0;
    uint32_t acc = 0;
    int bits = 0;
    for (; *in && *in != '='; in++) {
        const int v = b64_value(*in);
        if (v < 0) {
            return -1;
        }
        acc = (acc << 6) | (uint32_t)v;
        bits += 6;
        if (bits >= 8) {
            bits -= 8;
            if (n == max) {
                return -1;
            }
            out[n++] = (uint8_t)(acc >> bits);
        }
    }
    return (int)n;
}
#endif

typedef enum { AUTH_OK, AUTH_WRONG, AUTH_NONE_SET } auth_t;

/* HTTP basic authentication: any user name, the password EQ_PASSWORD. */
static auth_t check_password(httpd_req_t *req)
{
#ifndef EQ_PASSWORD
    (void)req;
    return AUTH_NONE_SET;
#else
    static const char want[] = EQ_PASSWORD;
    char hdr[160];
    uint8_t cred[120];
    if (httpd_req_get_hdr_value_str(req, "Authorization", hdr, sizeof hdr) != ESP_OK ||
        strncmp(hdr, "Basic ", 6) != 0) {
        return AUTH_WRONG;
    }
    const int n = b64_decode(hdr + 6, cred, sizeof cred);
    const uint8_t *colon = n > 0 ? memchr(cred, ':', (size_t)n) : NULL;
    if (!colon) {
        return AUTH_WRONG;
    }
    const uint8_t *got = colon + 1;
    const size_t len = (size_t)n - (size_t)(got - cred);
    uint8_t diff = len != sizeof want - 1;
    for (size_t i = 0; i < sizeof want - 1; i++) { /* time independent of where it differs */
        diff |= (uint8_t)((i < len ? got[i] : 0) ^ (uint8_t)want[i]);
    }
    memset(cred, 0, sizeof cred);
    return diff ? AUTH_WRONG : AUTH_OK;
#endif
}

/* ---- firmware update -------------------------------------------------------------------- */

/* Read and drop the rest of a refused body, so the answer reaches a client that sends
 * the whole body before it reads (closing with unread data would reset the connection). */
static bool drain(httpd_req_t *req, size_t left)
{
    char buf[512];
    int idle = 0;
    while (left > 0) {
        const int n = httpd_req_recv(req, buf, left < sizeof buf ? left : sizeof buf);
        if (n == HTTPD_SOCK_ERR_TIMEOUT && ++idle < OTA_IDLE_MAX) {
            continue;
        }
        if (n <= 0) {
            return false;
        }
        idle = 0;
        left -= (size_t)n;
    }
    return true;
}

/* An error answer before the rest of the body has been read. */
static esp_err_t refuse(httpd_req_t *req, size_t left, const char *status, const char *why)
{
    if (left > OTA_DRAIN_MAX) {
        httpd_resp_set_hdr(req, "Connection", "close");
        send_error(req, status, why);
        return ESP_FAIL; /* closes the connection: too much to read */
    }
    return drain(req, left) ? send_error(req, status, why) : ESP_FAIL;
}

/* ---- filter sets ------------------------------------------------------------------------- */

/* The body piece by piece, each through take(), which returns false to refuse the rest. *left: what has not
 * been read. ESP_FAIL: the connection is gone. */
typedef bool (*take_fn)(void *ctx, const uint8_t *data, size_t n, char *why);
static esp_err_t read_body(httpd_req_t *req, size_t *left, take_fn take, void *ctx, char *why)
{
    uint8_t *buf = malloc(PART);
    bool ok = buf != NULL;
    if (!ok) {
        snprintf(why, SETS_WHY, "out of memory");
    }
    int idle = 0;
    while (ok && *left > 0) {
        const int n = httpd_req_recv(req, (char *)buf, *left < PART ? *left : PART);
        if (n == HTTPD_SOCK_ERR_TIMEOUT && ++idle < OTA_IDLE_MAX) {
            continue;
        }
        if (n <= 0) {
            free(buf);
            return ESP_FAIL;
        }
        idle = 0;
        *left -= (size_t)n;
        ok = take(ctx, buf, (size_t)n, why);
    }
    free(buf);
    return ok ? ESP_OK : ESP_ERR_INVALID_ARG;
}

/* A float with the digits that it has */
static void add_float(cJSON *o, const char *name, float v)
{
    char text[24];
    snprintf(text, sizeof text, "%.6g", (double)v);
    if (name) {
        cJSON_AddNumberToObject(o, name, strtod(text, NULL));
    } else {
        cJSON_AddItemToArray(o, cJSON_CreateNumber(strtod(text, NULL)));
    }
}

static cJSON *set_json(const set_info_t *s)
{
    char crc[9];
    cJSON *o = cJSON_CreateObject();
    cJSON_AddNumberToObject(o, "id", s->id);
    cJSON_AddStringToObject(o, "name", s->name);
    cJSON_AddBoolToObject(o, "builtin", s->id == SETS_DEFAULT);
    cJSON_AddStringToObject(o, "fir", s->fir);
    cJSON *bands = cJSON_AddArrayToObject(o, "bands");
    cJSON *delay = cJSON_AddArrayToObject(o, "delay");
    for (int ch = 0; ch < 2; ch++) {
        cJSON_AddItemToArray(bands, cJSON_CreateNumber(s->bands_on[ch]));
        add_float(delay, NULL, s->peak[ch]);
    }
    add_float(o, "preamp_db", s->preamp_db);
    cJSON_AddBoolToObject(o, "in_use", settings_uses_set(s->id));
    snprintf(crc, sizeof crc, "%08lx", (unsigned long)s->crc);
    cJSON_AddStringToObject(o, "crc", crc);
    return o;
}

static esp_err_t get_sets(httpd_req_t *req)
{
    const set_info_t *all[SETS_MAX + 1];
    const int n = sets_list(all);
    cJSON *o = cJSON_CreateObject();
    cJSON *list = cJSON_AddArrayToObject(o, "sets");
    for (int i = 0; i < n; i++) {
        cJSON_AddItemToArray(list, set_json(all[i]));
    }
    cJSON_AddNumberToObject(o, "max", SETS_MAX);
    cJSON *damaged = cJSON_AddArrayToObject(o, "damaged");      /* places with a file that can't be used */
    for (int id = 1; id <= SETS_MAX; id++) {
        if (sets_damaged(id)) {
            cJSON_AddItemToArray(damaged, cJSON_CreateNumber(id));
        }
    }
    return send_json(req, "200 OK", o);
}

#define SETS_URI "/api/sets/"

/* The number in /api/sets/<id><tail>; -1: this is no such address. */
static int number_in(const httpd_req_t *req, const char *tail)
{
    const char *at = req->uri + strlen(SETS_URI);
    return at[0] >= '0' && at[0] <= '9' && !strcmp(&at[1], tail) ? at[0] - '0' : -1;
}

/* Its set; NULL also if there is none. */
static const set_info_t *set_in(const httpd_req_t *req, const char *tail)
{
    return sets_find(number_in(req, tail));
}

static const char NO_SET[] = "there is no such set";

static esp_err_t get_set_fir(httpd_req_t *req, const set_info_t *s)
{
    set_fir_t fir;
    uint32_t *buf = malloc(PART);
    if (!buf || !sets_fir_open(s->id, &fir)) {
        free(buf);
        return send_error(req, "500 Internal Server Error", buf ? "the set's file is damaged" : "out of memory");
    }
    httpd_resp_set_type(req, "application/octet-stream");
    httpd_resp_set_hdr(req, "Cache-Control", "no-store");
    esp_err_t err = ESP_OK;
    for (size_t i = 0; err == ESP_OK && i < FPGA_FIR_WORDS; i += PART / 4) {
        err = sets_fir_read(&fir, buf, PART / 4) ? httpd_resp_send_chunk(req, (const char *)buf, PART) : ESP_FAIL;
    }
    sets_fir_close(&fir);
    free(buf);
    return err == ESP_OK ? httpd_resp_send_chunk(req, NULL, 0) : err;
}

static esp_err_t get_set(httpd_req_t *req)
{
    static const char *const TYPE[SET_BAND_TYPES] = {
        [SET_BAND_PEAK] = "peak", [SET_BAND_LOW_SHELF] = "low_shelf", [SET_BAND_HIGH_SHELF] = "high_shelf",
        [SET_BAND_LOW_PASS] = "low_pass", [SET_BAND_HIGH_PASS] = "high_pass", [SET_BAND_NOTCH] = "notch",
        [SET_BAND_ALL_PASS] = "all_pass", [SET_BAND_RAW] = "biquad"};
    const set_info_t *s = set_in(req, "/fir");
    if (s) {
        return get_set_fir(req, s);
    }
    s = set_in(req, "");
    if (!s) {
        return send_error(req, "404 Not Found", NO_SET);
    }
    set_band_t *bands = malloc(2 * SETS_BANDS * sizeof *bands);
    uint32_t *eq = malloc(4 * SETS_EQ_WORDS);
    char *text = malloc(8 * SETS_EQ_WORDS + 1);
    esp_err_t res;
    if (!bands || !eq || !text) {
        res = httpd_resp_send_500(req);
    } else if (!sets_read_bands(s->id, bands) || !sets_read_eq(s->id, eq)) {
        res = send_error(req, "500 Internal Server Error", "the set's file is damaged");
    } else {
        cJSON *o = set_json(s);
        cJSON *list = cJSON_AddArrayToObject(o, "list");
        for (int ch = 0, k = 0; ch < 2; ch++) {
            cJSON *l = cJSON_CreateArray();
            for (int i = 0; i < s->bands[ch]; i++, k++) {
                const set_band_t *b = &bands[k];
                cJSON *j = cJSON_CreateObject();
                cJSON_AddStringToObject(j, "type", TYPE[b->type]);
                if (b->type != SET_BAND_RAW) {
                    add_float(j, "f", b->f);
                    add_float(j, "q", b->q);
                }
                if (b->type <= SET_BAND_HIGH_SHELF) {
                    add_float(j, "gain_db", b->gain_db);
                }
                cJSON_AddBoolToObject(j, "on", b->on);
                cJSON_AddItemToArray(l, j);
            }
            cJSON_AddItemToArray(list, l);
        }
        for (int i = 0; i < SETS_EQ_WORDS; i++) {
            const uint8_t b[4] = {(uint8_t)eq[i], (uint8_t)(eq[i] >> 8), (uint8_t)(eq[i] >> 16), (uint8_t)(eq[i] >> 24)};
            hex(&text[8 * i], b, sizeof b);
        }
        cJSON_AddStringToObject(o, "eq", text);
        res = send_json(req, "200 OK", o);
    }
    free(bands);
    free(eq);
    free(text);
    return res;
}

static bool take_set(void *ctx, const uint8_t *data, size_t n, char *why)
{
    return sets_add(ctx, data, n, why);
}

/* A new set, or other contents for the one with its name. */
static esp_err_t post_set(httpd_req_t *req)
{
    char why[SETS_WHY] = "";
    size_t left = req->content_len;
    if (left == 0 || left > SETS_FILE_MAX) {
        return refuse(req, left, "400 Bad Request", "the body must be a set's file, at most 42112 bytes");
    }
    set_writer_t *w = malloc(sizeof *w);
    if (!w) {
        return refuse(req, left, "500 Internal Server Error", "out of memory");
    }
    const char *status = NULL;
    int id = 0;
    if (!sets_begin(w, why)) {
        status = "409 Conflict";
    } else {
        const esp_err_t err = read_body(req, &left, take_set, w, why);
        if (err == ESP_FAIL) {
            sets_drop(w);
            free(w);
            return ESP_FAIL;                        /* closes the connection */
        }
        const set_info_t *s = &w->check.info;
        if (err != ESP_OK || !sets_finish(w, why)) {
            status = "400 Bad Request";
        } else {
            settings_begin();                       /* nobody starts to use it meanwhile */
            id = sets_place(s);
            const set_info_t *now = id ? sets_find(id) : NULL;
            if (!id) {
                status = "409 Conflict";
                snprintf(why, sizeof why, "8 sets are stored already: delete one first");
            } else if (now && now->crc != s->crc && settings_uses_set(id)) {
                status = "409 Conflict";
                snprintf(why, sizeof why, "\"%s\" is chosen or saved: take another name, or choose another set first", s->name);
            } else if (!sets_keep(w, id, why)) {
                status = "409 Conflict";
            }
            settings_end();
        }
        if (status) {
            sets_drop(w);
        }
    }
    free(w);
    if (status) {
        sets_explain(why);
        ESP_LOGW(TAG, "set refused: %s", why);
        return refuse(req, left, status, why);
    }
    ESP_LOGI(TAG, "set \"%s\" stored as number %d", sets_find(id)->name, id);
    return send_json(req, "200 OK", set_json(sets_find(id)));
}

static esp_err_t rename_set(httpd_req_t *req, const set_info_t *s)
{
    cJSON *body = read_json(req, BODY_MAX);
    if (!body) {
        return ESP_OK;
    }
    const cJSON *v = cJSON_GetObjectItemCaseSensitive(body, "name");
    char name[SETS_NAME_MAX + 1] = "", why[SETS_WHY] = "";
    const bool good = cJSON_IsString(v) && sets_name_ok(v->valuestring);
    if (good) {
        strcpy(name, v->valuestring);
    }
    cJSON_Delete(body);
    if (!good) {
        return send_error(req, "400 Bad Request",
                          "a name has 1 to 24 letters, digits, '-' and '_', and \"Default\" is taken");
    }
    if (s->id == SETS_DEFAULT) {
        return send_error(req, "409 Conflict", "\"Default\" is built in");
    }
    if (!sets_name_free(name, s->id)) {
        snprintf(why, sizeof why, "there is a set \"%s\" already", name);
        return send_error(req, "409 Conflict", why);
    }
    settings_begin();
    const bool ok = !strcmp(s->name, name) || sets_rename(s->id, name, why);
    settings_end();
    return ok ? send_json(req, "200 OK", status_json()) : send_error(req, "500 Internal Server Error", why);
}

static esp_err_t post_set_do(httpd_req_t *req)
{
    const set_info_t *s = set_in(req, "/rename");
    if (s) {
        return rename_set(req, s);
    }
    s = set_in(req, "/play");
    if (!s) {
        return refuse(req, req->content_len, "404 Not Found", NO_SET);
    }
    char why[SETTINGS_WHY] = "";
    const esp_err_t err = settings_play(s->id, why);
    return answer_settings(req, err, why);
}

static esp_err_t delete_set(httpd_req_t *req)
{
    const int id = number_in(req, "");
    char why[SETS_WHY] = "";
    if (!sets_find(id) && !sets_damaged(id)) {
        return send_error(req, "404 Not Found", NO_SET);
    }
    if (id == SETS_DEFAULT) {
        return send_error(req, "409 Conflict", "\"Default\" is built in");
    }
    settings_begin();
    const bool used = settings_uses_set(id);
    const bool ok = !used && sets_delete(id, why);
    if (ok) {
        settings_note_deleted(id);
    }
    settings_end();
    if (used) {
        return send_error(req, "409 Conflict", "this set is chosen or saved");
    }
    return ok ? get_sets(req) : send_error(req, "500 Internal Server Error", why);
}

/* ---- backup -------------------------------------------------------------------------------- */

static bool put_chunk(const void *data, size_t n, void *ctx)
{
    return httpd_resp_send_chunk(ctx, data, (ssize_t)n) == ESP_OK;
}

static esp_err_t get_backup(httpd_req_t *req)
{
    char why[SETS_WHY] = "";
    if (!sets_verify(why)) {                        /* before the first byte goes out */
        return send_error(req, "500 Internal Server Error", why);
    }
    httpd_resp_set_type(req, "application/octet-stream");
    httpd_resp_set_hdr(req, "Cache-Control", "no-store");
    return sets_export(put_chunk, req) ? httpd_resp_send_chunk(req, NULL, 0) : ESP_FAIL;
}

static bool take_backup(void *ctx, const uint8_t *data, size_t n, char *why)
{
    return sets_import_add(ctx, data, n, why);
}

/* 4xx: nothing has changed. 200: the backup counts; whether it plays already is in the status. */
static esp_err_t put_backup(httpd_req_t *req)
{
    char why[SETS_WHY] = "";
    size_t left = req->content_len;
    set_import_t *m = malloc(sizeof *m);
    if (!m) {
        return refuse(req, left, "409 Conflict", "out of memory");
    }
    const char *status = NULL;
    if (left == 0) {
        status = "400 Bad Request";
        strcpy(why, "no body");
    } else if (!settings_repair_storage(why) || !sets_import_begin(m, why)) {
        status = "409 Conflict";
    } else {
        const esp_err_t err = read_body(req, &left, take_backup, m, why);
        const bool ok = err == ESP_OK && sets_import_finish(m, why);
        if (!ok || !settings_use_import(why)) {
            sets_import_drop(m);
            if (err == ESP_FAIL) {
                free(m);
                return ESP_FAIL;                    /* closes the connection */
            }
            status = ok ? "409 Conflict" : "400 Bad Request";
        }
    }
    free(m);
    if (status) {
        sets_explain(why);
        ESP_LOGW(TAG, "backup refused: %s", why);
        return refuse(req, left, status, why);
    }
    ESP_LOGI(TAG, "backup taken in");
    return send_json(req, "200 OK", status_json());
}

/* ---- firmware update, continued ----------------------------------------------------------- */

static const char *ota_status(esp_err_t err)
{
    switch (err) {
    case ESP_ERR_INVALID_ARG:
    case ESP_ERR_INVALID_SIZE:
    case ESP_ERR_OTA_VALIDATE_FAILED:
        return "400 Bad Request";
    case ESP_ERR_INVALID_STATE:
        return "409 Conflict";
    default:
        return "500 Internal Server Error";
    }
}

/* POST /api/ota: the body is the app image. 200 {"installed": {...}, "restart_ms": n},
 * then the XIAO restarts into it; 400 if the image is refused (wrong file, chip or
 * project, or corrupted), 401 without the password, 403 if this firmware has none. */
static esp_err_t post_ota(httpd_req_t *req)
{
    char why[160] = "";
    const char *status = NULL;
    size_t left = req->content_len;
    ota_job_t *job = NULL;
    ota_info_t info;

    const auth_t auth = check_password(req);
    if (auth == AUTH_NONE_SET) {
        status = "403 Forbidden";
        snprintf(why, sizeof why, "this firmware has no password (EQ_PASSWORD in "
                 "wifi_secrets.h), so it takes no updates over Wi-Fi: flash over USB");
    } else if (auth == AUTH_WRONG) {
        status = "401 Unauthorized";
        snprintf(why, sizeof why, "wrong or missing password");
        httpd_resp_set_hdr(req, "WWW-Authenticate", "Basic realm=\"FPGA EQ\"");
    } else {
        esp_err_t err = ota_open(left, &job, why, sizeof why);
        uint8_t *buf = err == ESP_OK ? malloc(OTA_CHUNK) : NULL;
        if (err == ESP_OK && !buf) {
            err = ESP_ERR_NO_MEM;
            snprintf(why, sizeof why, "out of memory");
        }
        int idle = 0;
        while (err == ESP_OK && left > 0) {
            const int n = httpd_req_recv(req, (char *)buf, left < OTA_CHUNK ? left : OTA_CHUNK);
            if (n == HTTPD_SOCK_ERR_TIMEOUT && ++idle < OTA_IDLE_MAX) {
                continue;
            }
            if (n <= 0) {
                ESP_LOGW(TAG, "update broke off with %u bytes to go", (unsigned)left);
                ota_abort(job);
                free(buf);
                return ESP_FAIL; /* closes the connection */
            }
            idle = 0;
            left -= (size_t)n;
            err = ota_feed(job, buf, (size_t)n, why, sizeof why);
        }
        free(buf);
        if (err == ESP_OK) {
            err = ota_finish(job, &info, why, sizeof why); /* frees the job */
        } else {
            ota_abort(job);
        }
        if (err != ESP_OK) {
            status = ota_status(err);
        }
    }

    if (status) {
        ESP_LOGW(TAG, "update refused: %s", why);
        return refuse(req, left, status, why);
    }
    cJSON *o = cJSON_CreateObject();
    cJSON_AddItemToObject(o, "installed", app_json(&info));
    cJSON_AddNumberToObject(o, "restart_ms", OTA_RESTART_MS);
    const esp_err_t res = send_json(req, "200 OK", o);
    ota_restart_after(OTA_RESTART_MS);
    return res;
}

/* ---- the page ----------------------------------------------------------------------- */

extern const uint8_t index_html_start[] asm("_binary_index_html_start");
extern const uint8_t index_html_end[] asm("_binary_index_html_end");
extern const uint8_t app_js_start[] asm("_binary_app_js_start");
extern const uint8_t app_js_end[] asm("_binary_app_js_end");
extern const uint8_t sets_js_start[] asm("_binary_sets_js_start");
extern const uint8_t sets_js_end[] asm("_binary_sets_js_end");
extern const uint8_t style_css_start[] asm("_binary_style_css_start");
extern const uint8_t style_css_end[] asm("_binary_style_css_end");

static const struct {
    const char *uri, *type;
    const uint8_t *start, *end;
} FILES[] = {
    {"/", "text/html; charset=utf-8", index_html_start, index_html_end},
    {"/index.html", "text/html; charset=utf-8", index_html_start, index_html_end},
    {"/events", "text/html; charset=utf-8", index_html_start, index_html_end},
    {"/set", "text/html; charset=utf-8", index_html_start, index_html_end},     /* ?id=... */
    {"/app.js", "text/javascript; charset=utf-8", app_js_start, app_js_end},
    {"/sets.js", "text/javascript; charset=utf-8", sets_js_start, sets_js_end},
    {"/style.css", "text/css; charset=utf-8", style_css_start, style_css_end},
};

static esp_err_t get_file(httpd_req_t *req)
{
    char path[32];
    const char *q = strchr(req->uri, '?');
    const size_t len = q ? (size_t)(q - req->uri) : strlen(req->uri);
    if (len < sizeof path) {
        memcpy(path, req->uri, len);
        path[len] = '\0';
        for (size_t i = 0; i < sizeof FILES / sizeof FILES[0]; i++) {
            if (strcmp(path, FILES[i].uri) == 0) {
                httpd_resp_set_type(req, FILES[i].type);
                httpd_resp_set_hdr(req, "Cache-Control", "no-cache");
                return httpd_resp_send(req, (const char *)FILES[i].start,
                                       FILES[i].end - FILES[i].start);
            }
        }
    }
    return send_error(req, "404 Not Found", "no such page or API");
}

/* ---- start ----------------------------------------------------------------------------- */

static void start_mdns(void)
{
    esp_err_t err = mdns_init();
    if (err == ESP_OK) err = mdns_hostname_set(CONFIG_EQ_HOSTNAME);
    if (err == ESP_OK) err = mdns_instance_name_set("FPGA EQ");
    if (err == ESP_OK) err = mdns_service_add(NULL, "_http", "_tcp", 80, NULL, 0);
    if (err == ESP_OK) {
        ESP_LOGI(TAG, "mDNS: http://%s.local/", CONFIG_EQ_HOSTNAME);
    } else {
        ESP_LOGE(TAG, "mDNS: %s", esp_err_to_name(err));
    }
}

void web_start(void)
{
    httpd_config_t cfg = HTTPD_DEFAULT_CONFIG();
    cfg.uri_match_fn = httpd_uri_match_wildcard;
    cfg.max_uri_handlers = 32;
    cfg.stack_size = 8192;
    cfg.lru_purge_enable = true;

    httpd_handle_t server;
    ESP_ERROR_CHECK(httpd_start(&server, &cfg));
    const httpd_uri_t uris[] = {
        {.uri = "/api/status", .method = HTTP_GET, .handler = get_status},
        {.uri = "/api/events", .method = HTTP_GET, .handler = get_events},
        {.uri = "/api/input", .method = HTTP_PUT, .handler = put_input},
        {.uri = "/api/bypass", .method = HTTP_PUT, .handler = put_bypass},
        {.uri = "/api/mute", .method = HTTP_PUT, .handler = put_mute},
        {.uri = "/api/auto_idle", .method = HTTP_PUT, .handler = put_auto_idle},
        {.uri = "/api/settings/save", .method = HTTP_POST, .handler = post_save},
        {.uri = "/api/settings/restore", .method = HTTP_POST, .handler = post_restore},
        {.uri = "/api/settings/pause", .method = HTTP_PUT, .handler = put_pause},
        {.uri = "/api/sets", .method = HTTP_GET, .handler = get_sets},
        {.uri = "/api/sets", .method = HTTP_POST, .handler = post_set},
        {.uri = SETS_URI "*", .method = HTTP_GET, .handler = get_set},
        {.uri = SETS_URI "*", .method = HTTP_POST, .handler = post_set_do},
        {.uri = SETS_URI "*", .method = HTTP_DELETE, .handler = delete_set},
        {.uri = "/api/backup", .method = HTTP_GET, .handler = get_backup},
        {.uri = "/api/backup", .method = HTTP_PUT, .handler = put_backup},
        {.uri = "/api/ota", .method = HTTP_POST, .handler = post_ota},
#if CONFIG_EQ_DEBUG_API
        {.uri = "/api/debug/record", .method = HTTP_GET, .handler = get_debug_record},
        {.uri = "/api/debug/commands", .method = HTTP_POST, .handler = post_debug_commands},
        {.uri = "/api/debug/wifi", .method = HTTP_PUT, .handler = put_debug_wifi},
#endif
        {.uri = "/*", .method = HTTP_GET, .handler = get_file}, /* last: matches all */
    };
    for (size_t i = 0; i < sizeof uris / sizeof uris[0]; i++) {
        ESP_ERROR_CHECK(httpd_register_uri_handler(server, &uris[i]));
    }
    ESP_LOGI(TAG, "HTTP server on port 80");
    start_mdns();
}
