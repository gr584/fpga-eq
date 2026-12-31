/* The link to the FPGA; see fpga_link.h. */
#include "fpga_link.h"

#include <string.h>

#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "fpga_transport.h"
#include "monitor.h"
#include "sdkconfig.h"

#define HISTORY 8

static const char *TAG = "fpga_link";

#if CONFIG_EQ_FPGA_LINK_MOCK
static const fpga_transport_t *const s_tr = &fpga_transport_mock;
#else
static const fpga_transport_t *const s_tr = &fpga_transport_uart;
#endif

static SemaphoreHandle_t s_lock;        /* the fields below */
static SemaphoreHandle_t s_cmd_lock;    /* one command sequence at a time */
static SemaphoreHandle_t s_new_record;  /* given for every record */

static fpga_parser_t s_parser;
static fpga_status_t s_latest;
static uint8_t s_packet[FPGA_PACKET_LEN];
static int64_t s_latest_us;
static uint32_t s_count;
static uint8_t s_hist[HISTORY][FPGA_CMD_LEN];
static size_t s_hist_n;                 /* frames sent so far (ring index = n % HISTORY) */
static bool s_tx_on;
static uint32_t s_tx_offs;              /* times the output went off */

/* parser callback; runs with s_lock held */
static void on_record(const fpga_status_t *st, const uint8_t packet[FPGA_PACKET_LEN], void *ctx)
{
    s_latest = *st;
    memcpy(s_packet, packet, sizeof s_packet);
    s_latest_us = esp_timer_get_time();
    monitor_record(st);
    if (s_count++ == 0) {
        char build[FPGA_BUILD_NAME_MAX];
        ESP_LOGI(TAG, "first status record, FPGA build %s",
                 fpga_build_name(build, st->sensors.build_id) ? build : "unknown");
    }
}

static void link_task(void *arg)
{
    uint8_t buf[128];
    for (;;) {
        const size_t n = s_tr->read(buf, sizeof buf, pdMS_TO_TICKS(1000));
        if (n == 0) {
            continue;
        }
        xSemaphoreTake(s_lock, portMAX_DELAY);
        const uint32_t before = s_count, wrong_before = s_parser.wrong_format;
        fpga_parser_feed(&s_parser, buf, n, on_record, NULL);
        const bool fresh = s_count != before;
        const bool wrong = s_parser.wrong_format != wrong_before;
        const bool first_wrong = wrong && wrong_before == 0;
        xSemaphoreGive(s_lock);
        if (wrong) {
            monitor_wrong_format();
        }
        if (fresh) {
            xSemaphoreGive(s_new_record);
        }
        if (first_wrong) {
            ESP_LOGW(TAG, "status record of another format than %u: update the FPGA or this "
                          "firmware", FPGA_STATUS_VERSION);
        }
    }
}

void fpga_link_start(void)
{
    s_lock = xSemaphoreCreateMutex();
    s_cmd_lock = xSemaphoreCreateMutex();
    s_new_record = xSemaphoreCreateBinary();
    assert(s_lock && s_cmd_lock && s_new_record);
    fpga_parser_init(&s_parser);
    ESP_ERROR_CHECK(s_tr->init());
    xTaskCreate(link_task, "fpga_link", 4096, NULL, 6, NULL);
    ESP_LOGI(TAG, "link: %s", s_tr->name);
}

void fpga_link_tx_enable(bool on)
{
    if (on) {                           /* the pin first, then the commands; off: the reverse */
        s_tr->tx_enable(true);
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_tx_on = on;
    s_tx_offs += !on;
    xSemaphoreGive(s_lock);
    if (!on) {
        s_tr->tx_enable(false);
        xSemaphoreGive(s_new_record);   /* a command waiting for its record ends */
    }
}

/* The output is on, and has been since `offs` was read. */
static bool tx_still_on(uint32_t offs)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    const bool ok = s_tx_on && s_tx_offs == offs;
    xSemaphoreGive(s_lock);
    return ok;
}

bool fpga_link_status(fpga_status_t *st, uint32_t *age_ms)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    const bool have = s_count > 0;
    *st = s_latest;
    if (age_ms) {
        *age_ms = have ? (uint32_t)((esp_timer_get_time() - s_latest_us) / 1000) : 0;
    }
    xSemaphoreGive(s_lock);
    return have;
}

void fpga_link_stats(fpga_link_stats_t *stats)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    stats->transport = s_tr->name;
    stats->records = s_count;
    stats->crc_errors = s_parser.crc_errors;
    stats->skipped = s_parser.skipped;
    stats->bytes = s_parser.bytes;
    stats->wrong_format = s_parser.wrong_format;
    xSemaphoreGive(s_lock);
}

bool fpga_link_last_packet(uint8_t buf[FPGA_PACKET_LEN], fpga_status_t *st)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    const bool have = s_count > 0;
    memcpy(buf, s_packet, sizeof s_packet);
    *st = s_latest;
    xSemaphoreGive(s_lock);
    return have;
}

size_t fpga_link_last_commands(uint8_t frames[][FPGA_CMD_LEN], size_t max)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    size_t n = s_hist_n < HISTORY ? s_hist_n : HISTORY;
    if (n > max) n = max;
    for (size_t i = 0; i < n; i++) {
        memcpy(frames[i], s_hist[(s_hist_n - n + i) % HISTORY], FPGA_CMD_LEN);
    }
    xSemaphoreGive(s_lock);
    return n;
}

static void send(char cmd, uint32_t value)
{
    uint8_t frame[FPGA_CMD_LEN];
    fpga_cmd_frame(frame, cmd, value);
    s_tr->write(frame, sizeof frame);
    xSemaphoreTake(s_lock, portMAX_DELAY);
    memcpy(s_hist[s_hist_n++ % HISTORY], frame, sizeof frame);
    xSemaphoreGive(s_lock);
}

typedef struct {
    const char *cmds;
    const uint32_t *values;
    size_t left;
} list_t;

static bool next_of_list(char *cmd, uint32_t *value, void *ctx)
{
    list_t *l = ctx;
    if (!l->left) {
        return false;
    }
    l->left--;
    *cmd = *l->cmds++;
    *value = *l->values++;
    return true;
}

esp_err_t fpga_link_exec(const char *cmds, const uint32_t *values, size_t n,
                         fpga_check_fn check, void *arg, uint32_t timeout_ms,
                         fpga_status_t *out)
{
    list_t l = {cmds, values, n};
    return fpga_link_exec_from(next_of_list, &l, check, arg, timeout_ms, out);
}

esp_err_t fpga_link_exec_from(fpga_next_fn next, void *ctx,
                              fpga_check_fn check, void *arg, uint32_t timeout_ms,
                              fpga_status_t *out)
{
    xSemaphoreTake(s_cmd_lock, portMAX_DELAY);
    xSemaphoreTake(s_lock, portMAX_DELAY);
    const bool ready = s_tx_on;
    const uint32_t offs = s_tx_offs;
    xSemaphoreGive(s_lock);
    if (!ready) {
        xSemaphoreGive(s_cmd_lock);
        return FPGA_ERR_NOT_READY;
    }
    char cmd;
    uint32_t value;
    while (tx_still_on(offs) && next(&cmd, &value, ctx)) {
        send(cmd, value);
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    const uint32_t start = s_count;
    xSemaphoreGive(s_lock);
    xSemaphoreTake(s_new_record, 0); /* forget records from before */
    if (tx_still_on(offs)) {
        send('T', 0);
    }

    const int64_t deadline = esp_timer_get_time() + (int64_t)timeout_ms * 1000;
    esp_err_t res = ESP_ERR_TIMEOUT;
    fpga_status_t st;
    for (;;) {
        xSemaphoreTake(s_lock, portMAX_DELAY);
        const bool fresh = s_count != start;
        st = s_latest;
        const bool cut_off = s_tx_offs != offs;
        xSemaphoreGive(s_lock);
        if (cut_off) {      /* also when a record came: it may be from after the reset */
            res = FPGA_ERR_CUT_OFF;
            break;
        }
        if (fresh) {
            /* A record may be older than the commands (sent while they travelled):
             * then it fails the check, and the answer to the 'T' follows. */
            res = ESP_FAIL;
            if (check ? check(&st, arg) : st.requested) {
                res = ESP_OK;
                break;
            }
        }
        const int64_t left_us = deadline - esp_timer_get_time();
        if (left_us <= 0) {
            break;
        }
        xSemaphoreTake(s_new_record, pdMS_TO_TICKS(left_us / 1000) + 1);
    }
    if (out && (res == ESP_OK || res == ESP_FAIL)) {
        *out = st;
    }
    xSemaphoreGive(s_cmd_lock);
    return res;
}
