/* HTTP server: JSON API (docs/control-design.md section 6) and the web page, which is
 * embedded in the firmware (esp32/web/), so the page and the firmware always match and
 * an OTA update carries both. mDNS announces <hostname>.local.
 *
 *   GET  /api/status           firmware, the XIAO's uptime and temperature, Wi-Fi, link,
 *                              the FPGA's latest record and sensor packet (asks the
 *                              Cmod A7 for a fresh one with 'V' if it is older than 0.5 s)
 *   PUT  /api/input            {"input": 1|2|3}: optical (JA-1), coax (DIP 21), generator
 *   PUT  /api/bypass           {"bypass": true|false}
 *   GET  /api/debug/record     the latest record and sensor packet as received (hex) and
 *                              decoded, and the last command frames sent (EQ_DEBUG_API)
 *   POST /api/debug/commands   {"commands": [["A", 0], ["D", 123], ...]}: raw commands,
 *                              then 'T' (EQ_DEBUG_API)
 *   POST /api/ota              body: the app image (build/eq_ctl.bin); needs the password
 *   GET  /, /app.js, /style.css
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
#include "esp_timer.h"
#include "board.h"
#include "fpga_link.h"
#include "mdns.h"
#include "ota.h"
#include "sdkconfig.h"
#include "wifi.h"

#ifndef EQ_NO_WIFI_SECRETS
#include "wifi_secrets.h"
#endif
#ifdef EQ_PASSWORD
_Static_assert(sizeof(EQ_PASSWORD) - 1 >= 8 && sizeof(EQ_PASSWORD) - 1 <= 64,
               "EQ_PASSWORD in wifi_secrets.h must be 8 to 64 characters");
#endif

#define CMD_TIMEOUT_MS 300   /* a 'T' answer takes about 1 ms; periodic records 85 ms */
#define SENS_MAX_AGE_MS 500  /* GET /api/status asks for sensors older than this (the
                                page polls every second) */
#define SENS_TIMEOUT_MS 50   /* a 'V' answer takes about 1 ms */
#define BODY_MAX       512
#define DEBUG_BODY_MAX 40000 /* a whole Cmod A7 bank: 1026 commands */
#define OTA_CHUNK      4096
#define OTA_IDLE_MAX   6     /* receive timeouts (5 s each) in a row before giving up */
#define OTA_DRAIN_MAX  (2u << 20) /* a refused body up to this size is read and dropped */
#define OTA_RESTART_MS 1000

static const char *TAG = "web";

/* ---- helpers ------------------------------------------------------------------- */

static esp_err_t send_json(httpd_req_t *req, const char *status, cJSON *json)
{
    char *text = cJSON_PrintUnformatted(json);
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
    while (got < req->content_len) {
        const int n = httpd_req_recv(req, buf + got, req->content_len - got);
        if (n == HTTPD_SOCK_ERR_TIMEOUT) {
            continue;
        }
        if (n <= 0) {
            free(buf);
            return NULL; /* connection gone */
        }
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
    cJSON_AddNumberToObject(o, "format", st->version);
    cJSON_AddNumberToObject(o, "clock_hz", st->clk_hz);
    cJSON_AddNumberToObject(o, "input", st->input_sel);
    cJSON *act = cJSON_AddArrayToObject(o, "activity");
    cJSON_AddItemToArray(act, cJSON_CreateBool(st->act1));
    cJSON_AddItemToArray(act, cJSON_CreateBool(st->act2));

    cJSON *rx = cJSON_AddObjectToObject(o, "rx");
    cJSON_AddBoolToObject(rx, "locked", st->rx_locked);
    cJSON_AddNumberToObject(rx, "rate_hz", fpga_rate_hz(st->rx_rate));
    cJSON_AddBoolToObject(o, "tracker_locked", st->track_locked);
    cJSON_AddBoolToObject(o, "muted", st->muted);

    cJSON *src = cJSON_AddObjectToObject(o, "generator");
    cJSON_AddBoolToObject(src, "on", st->src_on);
    cJSON_AddNumberToObject(src, "rate_hz", fpga_rate_hz(st->src_rate));

    cJSON *err = cJSON_AddObjectToObject(o, "errors");
    cJSON_AddNumberToObject(err, "parity", st->parity_err);
    cJSON_AddNumberToObject(err, "coding", st->frame_err);
    cJSON_AddNumberToObject(err, "rx_unlocks", st->rx_unlocks);
    cJSON_AddNumberToObject(err, "tracker_unlocks", st->track_unlocks);
    cJSON_AddNumberToObject(err, "records_dropped", st->status_drops);
    cJSON_AddNumberToObject(err, "fifo_overflows", st->fifo_ovf);

    cJSON *cmd = cJSON_AddObjectToObject(o, "commands");
    cJSON_AddNumberToObject(cmd, "accepted", st->cmd_ok);
    cJSON_AddNumberToObject(cmd, "rejected", st->cmd_bad);
    cJSON_AddNumberToObject(cmd, "frames_usb", st->frames_p1);
    cJSON_AddNumberToObject(cmd, "frames_xiao", st->frames_p2);

    cJSON *eq = cJSON_AddObjectToObject(o, "eq");
    cJSON_AddStringToObject(eq, "kind", st->eq_kind == FPGA_EQ_KIND_A7 ? "Cmod A7" : "unknown");
    cJSON_AddNumberToObject(eq, "biquads", 1u << st->eq_stage_log2);
    cJSON_AddNumberToObject(eq, "bank_words",
                            (double)fpga_eq_bank_words(st->eq_kind, st->eq_stage_log2));
    cJSON_AddBoolToObject(eq, "bypass", st->eq_bypass);
    cJSON_AddNumberToObject(eq, "bank", st->eq_bank);
    snprintf(crc, sizeof crc, "%08lx", (unsigned long)st->eq_crc);
    cJSON_AddStringToObject(eq, "crc", crc);
    cJSON_AddNumberToObject(eq, "commits", st->eq_commits);
    cJSON_AddBoolToObject(eq, "upload_open", st->eq_open);
    cJSON_AddBoolToObject(eq, "change_running", st->eq_change);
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

/* The sensor packet in units; clk_hz: the system clock from the latest status record
 * (0 if none), needed for the oscillator's frequency. */
static cJSON *sensors_json(const fpga_sensors_t *s, uint32_t clk_hz)
{
    cJSON *o = cJSON_CreateObject();
    const bool x = s->xadc_ok;
    cJSON_AddNumberToObject(o, "seq", s->seq);
    cJSON_AddNumberToObject(o, "format", s->version);
    char build[FPGA_BUILD_NAME_MAX];
    if (fpga_build_name(build, s->build_id)) {
        cJSON_AddStringToObject(o, "build", build);
    } else {
        cJSON_AddNullToObject(o, "build");
    }
    cJSON_AddBoolToObject(o, "xadc_valid", x);
    add_number_or_null(o, "temperature_c", x, fpga_sens_temp_c(s));
    add_number_or_null(o, "vccint_v", x, fpga_sens_supply_v(s, FPGA_SENS_VCCINT));
    add_number_or_null(o, "vccaux_v", x, fpga_sens_supply_v(s, FPGA_SENS_VCCAUX));
    add_number_or_null(o, "vccbram_v", x, fpga_sens_supply_v(s, FPGA_SENS_VCCBRAM));
    add_number_or_null(o, "dip15_v", x, fpga_sens_dip_v(s, 15));
    cJSON_AddBoolToObject(o, "dip15_full_scale", x && fpga_sens_full_scale(s, 15));
    add_number_or_null(o, "dip16_v", x, fpga_sens_dip_v(s, 16));
    cJSON_AddBoolToObject(o, "dip16_full_scale", x && fpga_sens_full_scale(s, 16));

    const double osc = s->count_ok ? fpga_sens_osc_hz(s, clk_hz) : 0;
    const double ref = s->count_ok ? fpga_sens_ref_hz(s, clk_hz) : 0;
    cJSON_AddBoolToObject(o, "count_valid", s->count_ok);
    add_number_or_null(o, "oscillator_hz", osc > 0, osc);
    add_number_or_null(o, "oscillator_ppm", osc > 0, (osc / FPGA_OSC_NOMINAL_HZ - 1) * 1e6);
    add_number_or_null(o, "ref_12mhz_hz", ref > 0, ref);
    cJSON_AddBoolToObject(o, "pll_locked", s->pll_locked);
    cJSON_AddNumberToObject(o, "pll_lock_losses", s->pll_losses);
    cJSON_AddNumberToObject(o, "watchdog_resets", s->wd_resets);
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
    add_number_or_null(x, "temperature_c", board_temperature(&temp), temp);

    char ip[16];
    int rssi;
    cJSON *w = cJSON_AddObjectToObject(o, "wifi");
    cJSON_AddBoolToObject(w, "connected", wifi_info(ip, sizeof ip, &rssi));
    cJSON_AddStringToObject(w, "ip", ip);
    cJSON_AddNumberToObject(w, "rssi_dbm", rssi);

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
    cJSON_AddNumberToObject(l, "wrong_format", ls.wrong_version);
    cJSON_AddNumberToObject(l, "sensor_packets", ls.sensor_packets);
    if (have) {
        cJSON_AddNumberToObject(l, "age_ms", age_ms);
        cJSON_AddItemToObject(o, "fpga", fpga_json(&st));
    } else {
        cJSON_AddNullToObject(l, "age_ms");
        cJSON_AddNullToObject(o, "fpga");
    }

    fpga_sensors_t sens;
    uint32_t sens_age_ms;
    if (fpga_link_sensors(&sens, &sens_age_ms)) {
        cJSON *so = sensors_json(&sens, have ? st.clk_hz : 0);
        cJSON_AddNumberToObject(so, "age_ms", sens_age_ms);
        cJSON_AddItemToObject(o, "fpga_sensors", so);
    } else {
        cJSON_AddNullToObject(o, "fpga_sensors");
    }
    return o;
}

static esp_err_t get_status(httpd_req_t *req)
{
    fpga_link_refresh_sensors(SENS_MAX_AGE_MS, SENS_TIMEOUT_MS);
    return send_json(req, "200 OK", status_json());
}

/* Answer a changing request from the result of fpga_link_exec(). */
static esp_err_t answer_exec(httpd_req_t *req, esp_err_t res, const char *what)
{
    if (res == ESP_ERR_TIMEOUT) {
        return send_error(req, "504 Gateway Timeout", "no status record from the FPGA");
    }
    if (res != ESP_OK) {
        char msg[96];
        snprintf(msg, sizeof msg, "the FPGA did not apply %s", what);
        return send_error(req, "409 Conflict", msg);
    }
    return send_json(req, "200 OK", status_json());
}

/* ---- input, bypass ---------------------------------------------------------------- */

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
    const esp_err_t res = fpga_link_exec("I", &value, 1, input_is, (void *)(uintptr_t)input,
                                         CMD_TIMEOUT_MS, NULL);
    return answer_exec(req, res, "the input");
}

static bool bypass_is(const fpga_status_t *st, void *arg)
{
    return st->eq_bypass == (bool)(uintptr_t)arg;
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
    /* Cmod A7: d bits 7..4 = fade code, 0 here for now (the firmware's choice of fade
     * is still open, docs/control-design.md section 13) */
    const uint32_t value = on ? 1 : 0;
    const esp_err_t res = fpga_link_exec("Y", &value, 1, bypass_is, (void *)(uintptr_t)on,
                                         CMD_TIMEOUT_MS, NULL);
    return answer_exec(req, res, "the bypass (a change may be running)");
}

/* ---- debug -------------------------------------------------------------------------- */

#if CONFIG_EQ_DEBUG_API
static esp_err_t get_debug_record(httpd_req_t *req)
{
    uint8_t pkt[FPGA_PACKET_MAX];
    fpga_status_t st;
    const size_t len = fpga_link_last_packet(pkt, &st);
    cJSON *o = cJSON_CreateObject();
    if (len) {
        char text[2 * FPGA_PACKET_MAX + 1];
        hex(text, pkt, len);
        cJSON_AddStringToObject(o, "packet", text);
        cJSON_AddItemToObject(o, "decoded", fpga_json(&st));
    } else {
        cJSON_AddNullToObject(o, "packet");
        cJSON_AddNullToObject(o, "decoded");
    }
    uint8_t spkt[FPGA_SENSORS_PACKET];
    fpga_sensors_t sens;
    const size_t slen = fpga_link_last_sensor_packet(spkt, &sens);
    if (slen) {
        char text[2 * FPGA_SENSORS_PACKET + 1];
        hex(text, spkt, slen);
        cJSON *so = cJSON_AddObjectToObject(o, "sensors");
        cJSON_AddStringToObject(so, "packet", text);
        cJSON_AddItemToObject(so, "decoded", sensors_json(&sens, len ? st.clk_hz : 0));
    } else {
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
        if (r == ESP_ERR_TIMEOUT) {
            res = send_error(req, "504 Gateway Timeout", "no status record from the FPGA");
        } else {
            cJSON *o = cJSON_CreateObject();
            cJSON_AddItemToObject(o, "record", fpga_json(&st));
            res = send_json(req, "200 OK", o);
        }
    }
    free(cmds);
    free(values);
    return res;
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
        if (left > OTA_DRAIN_MAX) {
            httpd_resp_set_hdr(req, "Connection", "close");
            send_error(req, status, why);
            return ESP_FAIL; /* closes the connection: too much to read */
        }
        if (!drain(req, left)) {
            return ESP_FAIL;
        }
        return send_error(req, status, why);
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
extern const uint8_t style_css_start[] asm("_binary_style_css_start");
extern const uint8_t style_css_end[] asm("_binary_style_css_end");

static const struct {
    const char *uri, *type;
    const uint8_t *start, *end;
} FILES[] = {
    {"/", "text/html; charset=utf-8", index_html_start, index_html_end},
    {"/index.html", "text/html; charset=utf-8", index_html_start, index_html_end},
    {"/app.js", "text/javascript; charset=utf-8", app_js_start, app_js_end},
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
    cfg.max_uri_handlers = 16;
    cfg.stack_size = 8192;
    cfg.lru_purge_enable = true;

    httpd_handle_t server;
    ESP_ERROR_CHECK(httpd_start(&server, &cfg));
    const httpd_uri_t uris[] = {
        {.uri = "/api/status", .method = HTTP_GET, .handler = get_status},
        {.uri = "/api/input", .method = HTTP_PUT, .handler = put_input},
        {.uri = "/api/bypass", .method = HTTP_PUT, .handler = put_bypass},
        {.uri = "/api/ota", .method = HTTP_POST, .handler = post_ota},
#if CONFIG_EQ_DEBUG_API
        {.uri = "/api/debug/record", .method = HTTP_GET, .handler = get_debug_record},
        {.uri = "/api/debug/commands", .method = HTTP_POST, .handler = post_debug_commands},
#endif
        {.uri = "/*", .method = HTTP_GET, .handler = get_file}, /* last: matches all */
    };
    for (size_t i = 0; i < sizeof uris / sizeof uris[0]; i++) {
        ESP_ERROR_CHECK(httpd_register_uri_handler(server, &uris[i]));
    }
    ESP_LOGI(TAG, "HTTP server on port 80");
    start_mdns();
}
