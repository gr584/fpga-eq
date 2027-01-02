/* ESP-IDF's functions for the firmware's sources on Linux, and what the board would do; see include/shim.h.
 *
 *   eq_sim PORT DIR    serves http://localhost:PORT with the storage in DIR/store
 *
 * SIM_NO_STORAGE=1: the storage can't be opened until it has been formatted.
 * The Wi-Fi: see wifi_shim.c. Whatever its state, the web server answers.
 * SIM_TRIAL=1: the app is "new" instead of "sim", and on trial until it has an address.
 * SIM_LOSSES=n: for n seconds the PLL loses its lock every now and then, at any moment.
 * A file DIR/no-writes: the flash can't be written.
 * A file DIR/lose-X: it loses it once, just before the next command X arrives, which is then the first one after
 * the reset. */
#define _GNU_SOURCE
#include "shim.h"

#include <arpa/inet.h>
#include <errno.h>
#include <pthread.h>
#include <signal.h>
#include <stdarg.h>
#include <strings.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#include "open_files.h"
#include "board.h"
#include "fpga_link.h"
#include "lock_wire.h"
#include "fpga_transport.h"
#include "monitor.h"
#include "online.h"
#include "ota.h"
#include "settings.h"
#include "web.h"
#include "wifi.h"

static int s_port;

const char *esp_err_to_name(esp_err_t e)
{
    static __thread char text[24];
    snprintf(text, sizeof text, "error 0x%x", (unsigned)e);
    return text;
}

int64_t esp_timer_get_time(void)
{
    static int64_t t0;
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    const int64_t us = t.tv_sec * 1000000LL + t.tv_nsec / 1000;
    if (!t0) {
        t0 = us - 1000;
    }
    return us - t0;
}

void shim_log(char level, const char *tag, const char *format, ...)
{
    char text[512];
    va_list ap;
    va_start(ap, format);
    vsnprintf(text, sizeof text, format, ap);
    va_end(ap);
    fprintf(stderr, "%c %8.3f %s: %s\n", level, esp_timer_get_time() / 1e6, tag, text);
}

uint32_t esp_get_free_heap_size(void) { return 200000; }
uint32_t esp_get_minimum_free_heap_size(void) { return 200000; }

static void must(bool ok, const char *what)
{
    if (!ok) {
        fprintf(stderr, "shim: %s\n", what);
        abort();
    }
}

static void deadline(struct timespec *t, TickType_t wait)
{
    clock_gettime(CLOCK_REALTIME, t);
    t->tv_sec += wait / 1000;
    t->tv_nsec += (long)(wait % 1000) * 1000000;
    if (t->tv_nsec >= 1000000000) {
        t->tv_nsec -= 1000000000;
        t->tv_sec++;
    }
}

/* ---- FreeRTOS ---------------------------------------------------------------------------- */

struct shim_sem { pthread_mutex_t m; pthread_cond_t c; int count; bool mutex; pthread_t owner; };

static SemaphoreHandle_t sem_new(int count, bool mutex)
{
    SemaphoreHandle_t s = calloc(1, sizeof *s);
    pthread_mutex_init(&s->m, NULL);
    pthread_cond_init(&s->c, NULL);
    s->count = count;
    s->mutex = mutex;
    return s;
}
SemaphoreHandle_t xSemaphoreCreateMutex(void) { return sem_new(1, true); }
SemaphoreHandle_t xSemaphoreCreateBinary(void) { return sem_new(0, false); }

BaseType_t xSemaphoreTake(SemaphoreHandle_t s, TickType_t wait)
{
    struct timespec t;
    /* (a minute without the mutex is a deadlock) */
    deadline(&t, wait == portMAX_DELAY ? 60000 : wait);
    pthread_mutex_lock(&s->m);
    must(!s->mutex || s->count || !pthread_equal(s->owner, pthread_self()), "a task takes a mutex that it has");
    int err = 0;
    while (!s->count && !err) {
        err = wait ? pthread_cond_timedwait(&s->c, &s->m, &t) : ETIMEDOUT;
    }
    const bool ok = s->count > 0;
    if (ok) {
        s->count--;
        s->owner = pthread_self();
    }
    pthread_mutex_unlock(&s->m);
    must(ok || wait != portMAX_DELAY || !s->mutex, "deadlock");
    return ok;
}

BaseType_t xSemaphoreGive(SemaphoreHandle_t s)
{
    pthread_mutex_lock(&s->m);
    must(!s->mutex || (!s->count && pthread_equal(s->owner, pthread_self())), "a mutex given by a task that does not have it");
    s->count = 1;
    pthread_cond_signal(&s->c);
    pthread_mutex_unlock(&s->m);
    return pdTRUE;
}

struct shim_stream { pthread_mutex_t m; pthread_cond_t c; size_t size, n; uint8_t data[]; };

StreamBufferHandle_t xStreamBufferCreate(size_t size, size_t trigger)
{
    (void)trigger;
    StreamBufferHandle_t b = calloc(1, sizeof *b + size);
    pthread_mutex_init(&b->m, NULL);
    pthread_cond_init(&b->c, NULL);
    b->size = size;
    return b;
}

size_t xStreamBufferSpacesAvailable(StreamBufferHandle_t b)
{
    pthread_mutex_lock(&b->m);
    const size_t n = b->size - b->n;
    pthread_mutex_unlock(&b->m);
    return n;
}

size_t xStreamBufferSend(StreamBufferHandle_t b, const void *data, size_t n, TickType_t wait)
{
    (void)wait;
    pthread_mutex_lock(&b->m);
    n = n < b->size - b->n ? n : b->size - b->n;
    memcpy(&b->data[b->n], data, n);
    b->n += n;
    pthread_cond_signal(&b->c);
    pthread_mutex_unlock(&b->m);
    return n;
}

size_t xStreamBufferReceive(StreamBufferHandle_t b, void *out, size_t cap, TickType_t wait)
{
    struct timespec t;
    deadline(&t, wait);
    pthread_mutex_lock(&b->m);
    while (!b->n && !pthread_cond_timedwait(&b->c, &b->m, &t)) {
    }
    const size_t n = b->n < cap ? b->n : cap;
    memcpy(out, b->data, n);
    memmove(b->data, &b->data[n], b->n - n);
    b->n -= n;
    pthread_mutex_unlock(&b->m);
    return n;
}

struct shim_task { void (*fn)(void *); void *arg; SemaphoreHandle_t note; };
static __thread struct shim_task *s_self;

TaskHandle_t xTaskGetCurrentTaskHandle(void)
{
    if (!s_self) {
        s_self = calloc(1, sizeof *s_self);
        s_self->note = xSemaphoreCreateBinary();
    }
    return s_self;
}

static void *run_task(void *arg)
{
    s_self = arg;
    s_self->fn(s_self->arg);
    return NULL;
}

BaseType_t xTaskCreate(void (*fn)(void *), const char *name, uint32_t stack, void *arg, int priority, TaskHandle_t *out)
{
    (void)name; (void)stack; (void)priority;
    struct shim_task *t = calloc(1, sizeof *t);
    t->fn = fn;
    t->arg = arg;
    t->note = xSemaphoreCreateBinary();
    if (out) {
        *out = t;
    }
    pthread_t id;
    must(!pthread_create(&id, NULL, run_task, t), "no thread");
    pthread_detach(id);
    return pdPASS;
}

void vTaskDelay(TickType_t ticks) { usleep(ticks * 1000); }
uint32_t ulTaskNotifyTake(BaseType_t clear, TickType_t wait) { (void)clear; return (uint32_t)xSemaphoreTake(xTaskGetCurrentTaskHandle()->note, wait); }
BaseType_t xTaskNotifyGive(TaskHandle_t t) { return xSemaphoreGive(t->note); }

struct shim_timer { esp_timer_create_args_t args; uint64_t period; };
static void *run_timer(void *arg)
{
    struct shim_timer *t = arg;
    for (int64_t next = esp_timer_get_time();;) {
        next += (int64_t)t->period;
        const int64_t left = next - esp_timer_get_time();
        if (left > 0) {
            usleep((useconds_t)left);
        }
        t->args.callback(t->args.arg);
    }
    return NULL;
}
esp_err_t esp_timer_create(const esp_timer_create_args_t *args, esp_timer_handle_t *out)
{
    *out = calloc(1, sizeof **out);
    (*out)->args = *args;
    return ESP_OK;
}
esp_err_t esp_timer_start_periodic(esp_timer_handle_t t, uint64_t period_us)
{
    pthread_t id;
    t->period = period_us;
    return pthread_create(&id, NULL, run_timer, t) ? ESP_FAIL : ESP_OK;
}

/* ---- storage ------------------------------------------------------------------------------- */

static bool s_broken;
const esp_partition_t *esp_partition_find_first(int type, int subtype, const char *label)
{
    (void)type; (void)subtype; (void)label;
    static const esp_partition_t p = {4096};
    return &p;
}
esp_err_t esp_partition_read(const esp_partition_t *p, size_t at, void *out, size_t n)
{
    (void)p; (void)at;
    memset(out, 0, n);                  /* written before */
    return ESP_OK;
}
esp_err_t esp_vfs_littlefs_register(const esp_vfs_littlefs_conf_t *conf)
{
    (void)conf;
    return s_broken ? ESP_FAIL : ESP_OK;
}
esp_err_t esp_vfs_littlefs_unregister(const char *label) { (void)label; return ESP_OK; }
esp_err_t esp_littlefs_format(const char *label)
{
    (void)label;
    must(!system("rm -rf store && mkdir store"), "format");
    s_broken = false;
    return ESP_OK;
}

/* ---- HTTP ------------------------------------------------------------------------------------- */

typedef struct {
    int sock;
    char head[4096];                    /* what came first: the request's head, and perhaps some of the body */
    size_t n, body_at, left;
    char status[64], type[64], extra[512];
    bool sent_head, chunked;
} conn_t;
static httpd_uri_t s_uris[64];
static size_t s_n_uris;

static bool put_all(conn_t *c, const void *data, size_t n)
{
    for (const char *p = data; n;) {
        const ssize_t k = send(c->sock, p, n, MSG_NOSIGNAL);
        if (k <= 0) {
            return false;
        }
        p += k;
        n -= (size_t)k;
    }
    return true;
}

int httpd_req_recv(httpd_req_t *req, char *buf, size_t n)
{
    conn_t *c = req->aux;
    if (n > c->left) {
        n = c->left;
    }
    if (!n) {
        return 0;
    }
    ssize_t k;
    if (c->body_at < c->n) {
        k = (ssize_t)(n < c->n - c->body_at ? n : c->n - c->body_at);
        memcpy(buf, &c->head[c->body_at], (size_t)k);
        c->body_at += (size_t)k;
    } else {
        k = recv(c->sock, buf, n, 0);
        if (k < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
            return HTTPD_SOCK_ERR_TIMEOUT;
        }
        if (k <= 0) {
            return -1;
        }
    }
    c->left -= (size_t)k;
    return (int)k;
}

esp_err_t httpd_req_get_hdr_value_str(httpd_req_t *req, const char *name, char *out, size_t cap)
{
    conn_t *c = req->aux;
    char key[64];
    snprintf(key, sizeof key, "\n%s:", name);
    const char *p = strcasestr(c->head, key);
    if (!p) {
        return ESP_ERR_NOT_FOUND;
    }
    p += strlen(key);
    p += strspn(p, " ");
    snprintf(out, cap, "%.*s", (int)strcspn(p, "\r"), p);
    return ESP_OK;
}

esp_err_t httpd_resp_set_status(httpd_req_t *req, const char *status) { conn_t *c = req->aux; snprintf(c->status, sizeof c->status, "%s", status); return ESP_OK; }
esp_err_t httpd_resp_set_type(httpd_req_t *req, const char *type) { conn_t *c = req->aux; snprintf(c->type, sizeof c->type, "%s", type); return ESP_OK; }
esp_err_t httpd_resp_set_hdr(httpd_req_t *req, const char *name, const char *value)
{
    conn_t *c = req->aux;
    const size_t n = strlen(c->extra);
    snprintf(&c->extra[n], sizeof c->extra - n, "%s: %s\r\n", name, value);
    return ESP_OK;
}

static bool send_head(conn_t *c, ssize_t length)
{
    char text[1024], len[64];
    must(!c->sent_head, "two answers to one request");
    c->sent_head = true;
    c->chunked = length < 0;
    snprintf(len, sizeof len, length < 0 ? "Transfer-Encoding: chunked" : "Content-Length: %zd", length);
    const int n = snprintf(text, sizeof text, "HTTP/1.1 %s\r\nContent-Type: %s\r\n%s\r\n%sConnection: close\r\n\r\n",
                           c->status, c->type, len, c->extra);
    return put_all(c, text, (size_t)n);
}

esp_err_t httpd_resp_send(httpd_req_t *req, const char *buf, ssize_t n)
{
    conn_t *c = req->aux;
    return send_head(c, n) && put_all(c, buf, (size_t)n) ? ESP_OK : ESP_FAIL;
}
esp_err_t httpd_resp_sendstr(httpd_req_t *req, const char *text) { return httpd_resp_send(req, text, (ssize_t)strlen(text)); }
esp_err_t httpd_resp_send_chunk(httpd_req_t *req, const char *buf, ssize_t n)
{
    conn_t *c = req->aux;
    char len[24];
    if (!c->sent_head && !send_head(c, -1)) {
        return ESP_FAIL;
    }
    const int k = snprintf(len, sizeof len, "%zx\r\n", n);
    return put_all(c, len, (size_t)k) && put_all(c, buf ? buf : "", (size_t)n) && put_all(c, "\r\n", 2) ? ESP_OK : ESP_FAIL;
}
esp_err_t httpd_resp_sendstr_chunk(httpd_req_t *req, const char *text) { return httpd_resp_send_chunk(req, text, text ? (ssize_t)strlen(text) : 0); }
esp_err_t httpd_resp_send_500(httpd_req_t *req)
{
    httpd_resp_set_status(req, "500 Internal Server Error");
    return httpd_resp_sendstr(req, "");
}

esp_err_t httpd_register_uri_handler(httpd_handle_t h, const httpd_uri_t *uri)
{
    (void)h;
    must(s_n_uris < 32, "more handlers than max_uri_handlers");
    s_uris[s_n_uris++] = *uri;
    return ESP_OK;
}

static bool matches(const char *pattern, const char *uri)
{
    const size_t n = strlen(pattern), q = strcspn(uri, "?");
    return pattern[n - 1] == '*' ? q >= n - 1 && !strncmp(pattern, uri, n - 1) : q == n && !strncmp(pattern, uri, n);
}

static void serve(int sock)
{
    conn_t *c = calloc(1, sizeof *c);
    c->sock = sock;
    strcpy(c->status, "200 OK");
    strcpy(c->type, "text/html");
    char *end = NULL;
    while (!end && c->n < sizeof c->head - 1) {
        const ssize_t k = recv(sock, &c->head[c->n], sizeof c->head - 1 - c->n, 0);
        if (k <= 0) {
            break;
        }
        c->n += (size_t)k;
        end = memmem(c->head, c->n, "\r\n\r\n", 4);
    }
    char method[8] = "", uri[600] = "", len[24] = "0";
    httpd_req_t req = {.uri = uri, .aux = c};
    if (end && sscanf(c->head, "%7s %599s", method, uri) == 2) {
        c->body_at = (size_t)(end + 4 - c->head);
        httpd_req_get_hdr_value_str(&req, "Content-Length", len, sizeof len);
        req.content_len = c->left = strtoul(len, NULL, 10);
        static const char *const NAMES[] = {"DELETE", "GET", "POST", "PUT"};
        size_t i = 0;
        for (; i < s_n_uris && (strcmp(NAMES[s_uris[i].method], method) || !matches(s_uris[i].uri, uri)); i++) {
        }
        if (i < s_n_uris) {
            s_uris[i].handler(&req);
        } else {
            httpd_resp_set_status(&req, "405 Method Not Allowed");
            httpd_resp_sendstr(&req, "");
        }
    }
    shutdown(sock, SHUT_WR);
    char rest[1024];
    while (recv(sock, rest, sizeof rest, 0) > 0) {
    }
    close(sock);
    free(c);
}

static int s_listener;

static void serve_all(void)
{
    for (;;) {
        const int s = accept(s_listener, NULL, NULL);
        const struct timeval t = {.tv_sec = 1};
        if (s >= 0) {
            setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &t, sizeof t);
            serve(s);
        }
    }
}

esp_err_t httpd_start(httpd_handle_t *out, const httpd_config_t *cfg)
{
    (void)cfg;
    *out = &s_listener;
    const int l = s_listener = socket(AF_INET, SOCK_STREAM, 0);
    const int one = 1;
    setsockopt(l, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    struct sockaddr_in a = {.sin_family = AF_INET, .sin_port = htons((uint16_t)s_port), .sin_addr.s_addr = htonl(INADDR_ANY)};
    must(!bind(l, (struct sockaddr *)&a, sizeof a) && !listen(l, 8), "the port is taken");
    return ESP_OK;
}

/* ---- the board ------------------------------------------------------------------------------------ */

const esp_app_desc_t *esp_app_get_description(void) { static esp_app_desc_t d; snprintf(d.version, sizeof d.version, "%s", getenv("SIM_TRIAL") ? "new" : "sim"); return &d; }
bool board_temperature(float *celsius) { *celsius = 40; return true; }
bool board_rail(board_rail_t rail, board_rail_values_t *v)
{
    const float x = rail == BOARD_RAIL_5V ? 4.76f : 3.28f;
    *v = (board_rail_values_t){x - 0.01f, x, x + 0.01f, x - 0.02f};
    return true;
}
bool board_rail_now(board_rail_t rail, float *volts) { *volts = rail == BOARD_RAIL_5V ? 4.76f : 3.28f; return true; }
bool board_rail_recent_min(board_rail_t rail, float *volts) { return board_rail_now(rail, volts); }
uint32_t board_adc_restarts(void) { return 0; }
const char *board_reset_reason(void) { return "power-on"; }
void ota_running(ota_info_t *info) { *info = (ota_info_t){"ota_0", "sim", "", ""}; }
static bool s_trial;
bool ota_on_trial(void) { return s_trial; }
esp_err_t ota_open(size_t size, ota_job_t **job, char *why, size_t n) { (void)size; (void)job; snprintf(why, n, "no updates here"); return ESP_FAIL; }
esp_err_t ota_feed(ota_job_t *job, const void *data, size_t len, char *why, size_t n) { (void)job; (void)data; (void)len; (void)why; (void)n; return ESP_FAIL; }
esp_err_t ota_finish(ota_job_t *job, ota_info_t *info, char *why, size_t n) { (void)job; (void)info; (void)why; (void)n; return ESP_FAIL; }
void ota_abort(ota_job_t *job) { (void)job; }
void ota_restart_after(unsigned ms) { (void)ms; }
void lock_wire_start(void) { }

/* ---- the UART and the lock wire: the mock FPGA behind a line of 1 Mbaud, which loses its lock */

extern const fpga_transport_t mock_fpga;
static pthread_mutex_t s_line = PTHREAD_MUTEX_INITIALIZER;
static bool s_line_on;
static int64_t s_line_us;               /* until then the line is busy */
static int64_t s_fell_us, s_low_us;     /* the last loss: when, and for how long */
static uint32_t s_dips;
static TaskHandle_t s_wire_task;

void lock_wire_notify(TaskHandle_t task) { s_wire_task = task; }
void lock_wire_service(void) { }
void lock_wire_get(lock_wire_t *w)
{
    pthread_mutex_lock(&s_line);
    const int64_t up = s_fell_us + s_low_us, now = esp_timer_get_time();
    *w = (lock_wire_t){.high = now >= up, .driven = true, .dips = s_dips, .last_us = (double)s_low_us, .longest_us = (double)s_low_us,
                       .steady_us = now >= up ? now - up : 0, .fell_us = s_fell_us};
    pthread_mutex_unlock(&s_line);
}

/* With s_line held: the reset, and the wire falls. */
static void lose_lock(const uint8_t *b_frame, uint32_t cycles)
{
    mock_fpga.write(b_frame, FPGA_CMD_LEN);
    s_fell_us = esp_timer_get_time();
    s_low_us = cycles / 66 + 61;
    s_dips++;
}

static void line_write(const uint8_t *data, size_t len)
{
    char c = 0, name[16];
    uint32_t d = 0;
    uint8_t b[FPGA_CMD_LEN];
    bool lost = false;
    pthread_mutex_lock(&s_line);
    const int64_t now = esp_timer_get_time();
    s_line_us = (s_line_us > now ? s_line_us : now) + (int64_t)len * 10;
    const int64_t ahead = s_line_us - now;
    if (s_line_on) {
        const bool one = len == FPGA_CMD_LEN && fpga_cmd_decode(data, &c, &d);
        snprintf(name, sizeof name, "lose-%c", c);
        if (one && !__real_unlink(name)) {
            fpga_cmd_frame(b, 'B', 1);
            lose_lock(b, 1);
            lost = true;
        }
        if (one && c == 'B' && d >= 1 && d < 1u << 24) {
            lose_lock(data, d);
            lost = true;
        } else {
            mock_fpga.write(data, len);
        }
    }
    pthread_mutex_unlock(&s_line);
    if (lost && s_wire_task) {
        xTaskNotifyGive(s_wire_task);
    }
    if (ahead > 2000) {
        usleep((useconds_t)ahead);
    }
}

static esp_err_t line_init(void) { return mock_fpga.init(); }
static size_t line_read(uint8_t *buf, size_t cap, TickType_t wait) { return mock_fpga.read(buf, cap, wait); }
static void line_enable(bool on)
{
    pthread_mutex_lock(&s_line);
    s_line_on = on;
    pthread_mutex_unlock(&s_line);
}
const fpga_transport_t fpga_transport_mock = {.name = "mock", .init = line_init, .write = line_write, .read = line_read, .tx_enable = line_enable};

FILE *__wrap_fopen(const char *path, const char *mode)
{
    if (mode[0] == 'w' && !access("no-writes", F_OK)) {
        errno = EIO;
        return NULL;
    }
    return files_open(path, mode);
}
int __wrap_fclose(FILE *f) { return files_close(f); }
int __wrap_rename(const char *a, const char *b) { return files_rename(a, b); }
int __wrap_unlink(const char *a) { return files_unlink(a); }

static void losses(void *arg)
{
    const int64_t end = esp_timer_get_time() + atoi(arg) * 1000000LL;
    unsigned seed = (unsigned)time(NULL);
    fprintf(stderr, "losses, seed %u\n", seed);
    while (esp_timer_get_time() < end) {
        usleep(1000 * (20 + rand_r(&seed) % 1200));
        uint8_t f[FPGA_CMD_LEN];
        fpga_cmd_frame(f, 'B', 1);
        pthread_mutex_lock(&s_line);
        lose_lock(f, 1);
        pthread_mutex_unlock(&s_line);
        xTaskNotifyGive(s_wire_task);
    }
    fprintf(stderr, "no more losses\n");
    for (;;) {
        pause();
    }
}

/* A file DIR/low-rail: one record with 3.0 V on DIP pin 15; DIR/configured: one as after the FPGA's configuration. */
static void second(void *arg)
{
    (void)arg;
    fpga_status_t st;
    const bool low = !__real_unlink("low-rail"), configured = !__real_unlink("configured");
    if ((low || configured) && fpga_link_status(&st, NULL)) {
        if (low) {
            st.sensors.win[FPGA_RAIL_DIP15].lo = (uint16_t)(3.0 / 3.32 * 65536);
        } else {
            st.sensors.uptime_s = 0;
        }
        monitor_record(&st);
    }
    monitor_second();
}

/* The loop of main.c. */
static void main_loop(void *arg)
{
    (void)arg;
    for (unsigned tick = 1;; tick++, vTaskDelay(5)) {
        if (s_trial && wifi_connected()) {
            s_trial = false;
        }
        online_tick(s_trial);
        if (tick % 100 == 0) {
            wifi_log_status();
        }
    }
}

int main(int argc, char **argv)
{
    must(argc == 3, "usage: eq_sim PORT DIR");
    signal(SIGPIPE, SIG_IGN);
    setvbuf(stderr, NULL, _IOLBF, 0);
    s_port = atoi(argv[1]);
    must(!chdir(argv[2]), "no such directory");
    mkdir("store", 0777);
    s_broken = getenv("SIM_NO_STORAGE") != NULL;
    s_trial = getenv("SIM_TRIAL") != NULL;
    monitor_init();
    online_init();
    fpga_link_start();
    monitor_start();
    esp_timer_handle_t every;
    must(!esp_timer_create(&(esp_timer_create_args_t){.callback = second}, &every) && !esp_timer_start_periodic(every, 1000000), "no timer");
    settings_start();
    wifi_start();
    web_start();
    must(xTaskCreate(main_loop, "main", 3584, NULL, 1, NULL) == pdPASS, "no thread");
    if (getenv("SIM_LOSSES")) {
        must(xTaskCreate(losses, "losses", 4096, getenv("SIM_LOSSES"), 1, NULL) == pdPASS, "no thread");
    }
    fprintf(stderr, "ready\n");
    serve_all();
    return 0;
}
