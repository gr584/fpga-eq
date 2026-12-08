/* HTTP server: JSON API (docs/control-design.md section 6) and the web page, which is
 * embedded in the firmware (esp32/web/), so the page and the firmware always match and
 * an OTA update carries both. mDNS announces <hostname>.local.
 *
 *   GET  /api/status           firmware, Wi-Fi, link, and the FPGA's latest record
 *   PUT  /api/input            {"input": 1|2|3}
 *   PUT  /api/bypass           {"bypass": true|false}
 *   GET  /api/debug/record     the latest record as received (hex) and decoded, and the
 *                              last command frames sent (EQ_DEBUG_API)
 *   POST /api/debug/commands   {"commands": [["A", 0], ["D", 123], ...]}: raw commands,
 *                              then 'T' (EQ_DEBUG_API)
 *   GET  /, /app.js, /style.css
 *
 * A changing request answers with the status once a record newer than the command
 * shows the change: 200; 409 if the FPGA did not apply it; 504 if no record came.
 */
#include "web.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "cJSON.h"
#include "esp_app_desc.h"
#include "esp_http_server.h"
#include "esp_log.h"
#include "fpga_link.h"
#include "mdns.h"
#include "sdkconfig.h"
#include "wifi.h"

#define CMD_TIMEOUT_MS 300   /* a 'T' answer takes about 1 ms; periodic records 85 ms */
#define BODY_MAX       512
#define DEBUG_BODY_MAX 40000 /* a whole Cmod A7 bank: 1026 commands */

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
    cJSON_AddStringToObject(eq, "kind", st->eq_kind == FPGA_EQ_KIND_A7 ? "Cmod A7" : "MAX1000");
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

static cJSON *status_json(void)
{
    cJSON *o = cJSON_CreateObject();
    cJSON_AddStringToObject(o, "firmware", esp_app_get_description()->version);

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
    if (have) {
        cJSON_AddNumberToObject(l, "age_ms", age_ms);
        cJSON_AddItemToObject(o, "fpga", fpga_json(&st));
    } else {
        cJSON_AddNullToObject(l, "age_ms");
        cJSON_AddNullToObject(o, "fpga");
    }
    return o;
}

static esp_err_t get_status(httpd_req_t *req)
{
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
                          "\"input\" must be 1 (row 1), 2 (row 2) or 3 (test generator)");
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
