/* The link to the FPGA; see fpga_link.h. */
#include "fpga_link.h"

#include <string.h>

#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "fpga_transport.h"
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
static SemaphoreHandle_t s_new_sensors; /* given for every sensor packet */

static fpga_parser_t s_parser;
static fpga_status_t s_latest;
static uint8_t s_packet[FPGA_PACKET_MAX];
static size_t s_packet_len;
static int64_t s_latest_us;
static uint32_t s_count;
static uint32_t s_wrong_version;
static fpga_sensors_t s_sens;
static uint8_t s_sens_packet[FPGA_SENSORS_PACKET];
static size_t s_sens_packet_len;
static int64_t s_sens_us;
static uint32_t s_sens_count;
static int64_t s_sens_asked_us;         /* when the last 'V' went out (0: never) */
static uint8_t s_hist[HISTORY][FPGA_CMD_LEN];
static size_t s_hist_n;                 /* frames sent so far (ring index = n % HISTORY) */

/* parser callback; runs with s_lock held */
static void on_record(const fpga_status_t *st, const uint8_t *packet, size_t len, void *ctx)
{
    if (st->version != FPGA_STATUS_VERSION && s_wrong_version++ == 0) {
        ESP_LOGW(TAG, "status format %u, expected %u: update the FPGA or this firmware",
                 st->version, FPGA_STATUS_VERSION);
    }
    s_latest = *st;
    memcpy(s_packet, packet, len);
    s_packet_len = len;
    s_latest_us = esp_timer_get_time();
    if (s_count++ == 0) {
        ESP_LOGI(TAG, "first status record (format %u)", st->version);
    }
}

/* parser callback; runs with s_lock held */
static void on_sensors(const fpga_sensors_t *s, const uint8_t *packet, size_t len, void *ctx)
{
    s_sens = *s;
    memcpy(s_sens_packet, packet, len);
    s_sens_packet_len = len;
    s_sens_us = esp_timer_get_time();
    if (s_sens_count++ == 0) {
        char build[FPGA_BUILD_NAME_MAX];
        ESP_LOGI(TAG, "first sensor packet (format %u), FPGA build %s", s->version,
                 fpga_build_name(build, s->build_id) ? build : "unknown");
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
        const uint32_t before = s_count, sens_before = s_sens_count;
        fpga_parser_feed(&s_parser, buf, n, on_record, on_sensors, NULL);
        const bool fresh = s_count != before;
        const bool fresh_sens = s_sens_count != sens_before;
        xSemaphoreGive(s_lock);
        if (fresh) {
            xSemaphoreGive(s_new_record);
        }
        if (fresh_sens) {
            xSemaphoreGive(s_new_sensors);
        }
    }
}

void fpga_link_start(void)
{
    s_lock = xSemaphoreCreateMutex();
    s_cmd_lock = xSemaphoreCreateMutex();
    s_new_record = xSemaphoreCreateBinary();
    s_new_sensors = xSemaphoreCreateBinary();
    assert(s_lock && s_cmd_lock && s_new_record && s_new_sensors);
    fpga_parser_init(&s_parser);
    ESP_ERROR_CHECK(s_tr->init());
    xTaskCreate(link_task, "fpga_link", 4096, NULL, 6, NULL);
    ESP_LOGI(TAG, "link: %s", s_tr->name);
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
    stats->wrong_version = s_wrong_version;
    stats->sensor_packets = s_sens_count;
    xSemaphoreGive(s_lock);
}

bool fpga_link_sensors(fpga_sensors_t *s, uint32_t *age_ms)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    const bool have = s_sens_count > 0;
    *s = s_sens;
    if (age_ms) {
        *age_ms = have ? (uint32_t)((esp_timer_get_time() - s_sens_us) / 1000) : 0;
    }
    xSemaphoreGive(s_lock);
    return have;
}

size_t fpga_link_last_sensor_packet(uint8_t buf[FPGA_SENSORS_PACKET], fpga_sensors_t *s)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    const size_t len = s_sens_packet_len;
    memcpy(buf, s_sens_packet, len);
    *s = s_sens;
    xSemaphoreGive(s_lock);
    return len;
}

size_t fpga_link_last_packet(uint8_t buf[FPGA_PACKET_MAX], fpga_status_t *st)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    const size_t len = s_packet_len;
    memcpy(buf, s_packet, len);
    *st = s_latest;
    xSemaphoreGive(s_lock);
    return len;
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

void fpga_link_refresh_sensors(uint32_t max_age_ms, uint32_t timeout_ms)
{
    const int64_t now = esp_timer_get_time(), max_age_us = (int64_t)max_age_ms * 1000;
    xSemaphoreTake(s_lock, portMAX_DELAY);
    const bool want = s_count > 0 && s_latest.eq_kind == FPGA_EQ_KIND_A7 &&
                      (s_sens_count == 0 || now - s_sens_us > max_age_us) &&
                      (s_sens_asked_us == 0 || now - s_sens_asked_us > max_age_us);
    xSemaphoreGive(s_lock);
    if (!want || xSemaphoreTake(s_cmd_lock, 0) != pdTRUE) {
        return;
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    const uint32_t start = s_sens_count;
    s_sens_asked_us = esp_timer_get_time();
    xSemaphoreGive(s_lock);
    xSemaphoreTake(s_new_sensors, 0); /* forget packets from before */
    send('V', 0);

    const int64_t deadline = esp_timer_get_time() + (int64_t)timeout_ms * 1000;
    for (;;) {
        xSemaphoreTake(s_lock, portMAX_DELAY);
        const bool fresh = s_sens_count != start;
        xSemaphoreGive(s_lock);
        const int64_t left_us = deadline - esp_timer_get_time();
        if (fresh || left_us <= 0) {
            break;
        }
        xSemaphoreTake(s_new_sensors, pdMS_TO_TICKS(left_us / 1000) + 1);
    }
    xSemaphoreGive(s_cmd_lock);
}

esp_err_t fpga_link_exec(const char *cmds, const uint32_t *values, size_t n,
                         fpga_check_fn check, void *arg, uint32_t timeout_ms,
                         fpga_status_t *out)
{
    xSemaphoreTake(s_cmd_lock, portMAX_DELAY);
    for (size_t i = 0; i < n; i++) {
        send(cmds[i], values[i]);
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    const uint32_t start = s_count;
    xSemaphoreGive(s_lock);
    xSemaphoreTake(s_new_record, 0); /* forget records from before */
    send('T', 0);

    const int64_t deadline = esp_timer_get_time() + (int64_t)timeout_ms * 1000;
    esp_err_t res = ESP_ERR_TIMEOUT;
    fpga_status_t st;
    for (;;) {
        xSemaphoreTake(s_lock, portMAX_DELAY);
        const bool fresh = s_count != start;
        st = s_latest;
        xSemaphoreGive(s_lock);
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
    if (out && res != ESP_ERR_TIMEOUT) {
        *out = st;
    }
    xSemaphoreGive(s_cmd_lock);
    return res;
}
