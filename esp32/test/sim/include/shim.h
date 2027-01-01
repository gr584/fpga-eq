/* What the firmware's sources need of ESP-IDF, on Linux (esp32/test/sim/shim.c). Only for tests: the web server,
 * the sets, the settings, the monitor and the FPGA link run as they are, against the mock FPGA. */
#pragma once

#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>

/* esp_err, esp_log, esp_system, esp_timer */
typedef int esp_err_t;
enum { ESP_OK = 0, ESP_FAIL = -1, ESP_ERR_NO_MEM = 0x101, ESP_ERR_INVALID_ARG, ESP_ERR_INVALID_STATE, ESP_ERR_INVALID_SIZE,
       ESP_ERR_NOT_FOUND, ESP_ERR_NOT_SUPPORTED, ESP_ERR_TIMEOUT, ESP_ERR_NOT_FINISHED = 0x10C, ESP_ERR_OTA_VALIDATE_FAILED = 0x1503 };
const char *esp_err_to_name(esp_err_t e);
#define ESP_ERROR_CHECK(x) assert((x) == ESP_OK)
void shim_log(char level, const char *tag, const char *format, ...) __attribute__((format(printf, 3, 4)));
#define ESP_LOGE(tag, ...) shim_log('E', tag, __VA_ARGS__)
#define ESP_LOGW(tag, ...) shim_log('W', tag, __VA_ARGS__)
#define ESP_LOGI(tag, ...) shim_log('I', tag, __VA_ARGS__)
uint32_t esp_get_free_heap_size(void);
uint32_t esp_get_minimum_free_heap_size(void);
int64_t esp_timer_get_time(void);
typedef void (*shutdown_handler_t)(void);
esp_err_t esp_unregister_shutdown_handler(shutdown_handler_t h);
void esp_restart(void) __attribute__((noreturn));
typedef struct { void (*callback)(void *); const char *name; void *arg; } esp_timer_create_args_t;
typedef struct shim_timer *esp_timer_handle_t;
esp_err_t esp_timer_create(const esp_timer_create_args_t *args, esp_timer_handle_t *out);
esp_err_t esp_timer_start_periodic(esp_timer_handle_t t, uint64_t period_us);

/* esp_app_desc, esp_partition, esp_littlefs: the storage is the directory SETS_MOUNT */
typedef struct { char version[32]; } esp_app_desc_t;
const esp_app_desc_t *esp_app_get_description(void);
typedef struct { uint32_t erase_size; } esp_partition_t;
enum { ESP_PARTITION_TYPE_DATA = 1, ESP_PARTITION_SUBTYPE_ANY = 0xFF };
const esp_partition_t *esp_partition_find_first(int type, int subtype, const char *label);
esp_err_t esp_partition_read(const esp_partition_t *p, size_t at, void *out, size_t n);
typedef struct { const char *base_path, *partition_label; bool format_if_mount_failed; } esp_vfs_littlefs_conf_t;
esp_err_t esp_vfs_littlefs_register(const esp_vfs_littlefs_conf_t *conf);
esp_err_t esp_vfs_littlefs_unregister(const char *label);
esp_err_t esp_littlefs_format(const char *label);

/* FreeRTOS: 1 ms ticks */
typedef uint32_t TickType_t;
typedef int BaseType_t;
typedef struct shim_sem *SemaphoreHandle_t;
typedef struct shim_stream *StreamBufferHandle_t;
typedef struct shim_task *TaskHandle_t;
#define portMAX_DELAY 0xFFFFFFFFu
#define pdMS_TO_TICKS(ms) ((TickType_t)(ms))
enum { pdFALSE, pdTRUE, pdPASS = 1 };
SemaphoreHandle_t xSemaphoreCreateMutex(void);
SemaphoreHandle_t xSemaphoreCreateBinary(void);
BaseType_t xSemaphoreTake(SemaphoreHandle_t s, TickType_t wait);
BaseType_t xSemaphoreGive(SemaphoreHandle_t s);
StreamBufferHandle_t xStreamBufferCreate(size_t size, size_t trigger);
size_t xStreamBufferSend(StreamBufferHandle_t b, const void *data, size_t n, TickType_t wait);
size_t xStreamBufferReceive(StreamBufferHandle_t b, void *out, size_t cap, TickType_t wait);
size_t xStreamBufferSpacesAvailable(StreamBufferHandle_t b);
BaseType_t xTaskCreate(void (*fn)(void *), const char *name, uint32_t stack, void *arg, int priority, TaskHandle_t *out);
TaskHandle_t xTaskGetCurrentTaskHandle(void);
void vTaskDelay(TickType_t ticks);
uint32_t ulTaskNotifyTake(BaseType_t clear, TickType_t wait);
BaseType_t xTaskNotifyGive(TaskHandle_t t);

/* esp_http_server: one connection after the other, as the firmware's single task */
typedef void *httpd_handle_t;
typedef struct { const char *uri; size_t content_len; void *aux; } httpd_req_t;
enum { HTTP_DELETE, HTTP_GET, HTTP_POST, HTTP_PUT };
#define HTTPD_SOCK_ERR_TIMEOUT -3
typedef struct { void *uri_match_fn; int max_uri_handlers; size_t stack_size; bool lru_purge_enable; } httpd_config_t;
#define HTTPD_DEFAULT_CONFIG() {0}
#define httpd_uri_match_wildcard NULL
typedef struct { const char *uri; int method; esp_err_t (*handler)(httpd_req_t *req); void *user_ctx; } httpd_uri_t;
esp_err_t httpd_start(httpd_handle_t *out, const httpd_config_t *cfg);
esp_err_t httpd_register_uri_handler(httpd_handle_t h, const httpd_uri_t *uri);
int httpd_req_recv(httpd_req_t *req, char *buf, size_t n);
esp_err_t httpd_req_get_hdr_value_str(httpd_req_t *req, const char *name, char *out, size_t cap);
esp_err_t httpd_resp_set_status(httpd_req_t *req, const char *status);
esp_err_t httpd_resp_set_type(httpd_req_t *req, const char *type);
esp_err_t httpd_resp_set_hdr(httpd_req_t *req, const char *name, const char *value);
esp_err_t httpd_resp_send(httpd_req_t *req, const char *buf, ssize_t n);
esp_err_t httpd_resp_sendstr(httpd_req_t *req, const char *text);
esp_err_t httpd_resp_send_chunk(httpd_req_t *req, const char *buf, ssize_t n);
esp_err_t httpd_resp_sendstr_chunk(httpd_req_t *req, const char *text);
esp_err_t httpd_resp_send_500(httpd_req_t *req);

/* mdns: there is none */
static inline esp_err_t mdns_init(void) { return ESP_OK; }
static inline esp_err_t mdns_hostname_set(const char *n) { (void)n; return ESP_OK; }
static inline esp_err_t mdns_instance_name_set(const char *n) { (void)n; return ESP_OK; }
#define mdns_service_add(...) ESP_OK

/* sdkconfig */
#ifndef SIM_WIRE                /* monitor.c follows the lock wire, as with the real FPGA */
#define CONFIG_EQ_FPGA_LINK_MOCK 1
#endif
#define CONFIG_EQ_DEBUG_API 1
#define CONFIG_EQ_HOSTNAME "eq-sim"
