/* A Wi-Fi driver and a network that misbehave on request, for main/wifi.c and main/online.c; time there runs 50 times
 * faster (WIFI_TIME_DIV). The file DIR/wifi says how: "MODE", or "MODE n": only until the driver's n-th start since
 * the program's, or "MODE n k": and only the first k tries:
 *   refused, hidden   every try fails, with reason 2 or 201
 *   address           joins, but never gets an address
 *   error             esp_wifi_connect() fails, and no event follows
 *   silent            a try never ends
 *   nostart           the driver can't be loaded (which counts as a try)
 *   stuck             tries fail, and esp_wifi_stop() never returns
 *   deaf              joins, and then no call of the driver returns
 * Without it all is well. A file DIR/wifi-drop: the connection is lost, once.
 *
 * esp_restart() ends the program with the exit code 42. */
#define _GNU_SOURCE
#include "shim_wifi.h"

#include <pthread.h>
#include <unistd.h>

const char IP_EVENT[] = "IP_EVENT", WIFI_EVENT[] = "WIFI_EVENT";

static pthread_mutex_t s_m = PTHREAD_MUTEX_INITIALIZER;
static bool s_loaded, s_running, s_stop_at_restart = true;
static enum { IDLE, TRYING, JOINED } s_link;
static int s_starts, s_tries;
static struct { esp_event_base_t base; esp_event_handler_t fn; } s_handler[4];
static struct event { int64_t due; esp_event_base_t base; int32_t id; uint8_t reason; bool used; } s_event[16];

static void must(bool ok, const char *what)
{
    if (!ok) {
        fprintf(stderr, "shim: %s\n", what);
        abort();
    }
}

static bool mode_is(const char *name)
{
    char mode[16] = "";
    int n = 1 << 30, k = 1 << 30;
    FILE *f = fopen("wifi", "r");
    if (f) {
        if (fscanf(f, "%15s %d %d", mode, &n, &k) < 1) {
            mode[0] = '\0';
        }
        fclose(f);
    }
    return s_starts < n && s_tries <= k && !strcmp(mode, name);
}

/* With s_m held. */
static void post(int ms, esp_event_base_t base, int32_t id, uint8_t reason)
{
    for (int i = 0; i < 16; i++) {
        if (!s_event[i].used) {
            s_event[i] = (struct event){esp_timer_get_time() + ms * 1000, base, id, reason, true};
            return;
        }
    }
    must(false, "too many events");
}

/* The tries under way and the connection end. */
static void forget(uint8_t reason)
{
    for (int i = 0; i < 16; i++) {
        s_event[i].used &= s_event[i].id == WIFI_EVENT_STA_DISCONNECTED;
    }
    if (s_link != IDLE) {
        post(0, WIFI_EVENT, WIFI_EVENT_STA_DISCONNECTED, reason);
    }
    s_link = IDLE;
}

static void *events(void *arg)
{
    (void)arg;
    for (;; usleep(500)) {
        pthread_mutex_lock(&s_m);
        if (!unlink("wifi-drop")) {
            forget(WIFI_REASON_BEACON_TIMEOUT);
        }
        int k = -1;
        for (int i = 0; i < 16; i++) {
            if (s_event[i].used && s_event[i].due <= esp_timer_get_time() && (k < 0 || s_event[i].due < s_event[k].due)) {
                k = i;
            }
        }
        struct event e = {0};
        if (k >= 0) {
            e = s_event[k];
            s_event[k].used = false;
            if (e.base == WIFI_EVENT && e.id == WIFI_EVENT_STA_CONNECTED) {
                s_link = JOINED;
            } else if (e.base == WIFI_EVENT && e.id == WIFI_EVENT_STA_DISCONNECTED) {
                s_link = IDLE;
            }
        }
        pthread_mutex_unlock(&s_m);
        if (k < 0) {
            continue;
        }
        wifi_event_sta_connected_t joined = {.ssid = "sim", .ssid_len = 3, .channel = 6};
        wifi_event_sta_disconnected_t left = {e.reason};
        ip_event_got_ip_t address = {{{1}, {2}, {3}}};
        void *data = e.base == IP_EVENT ? (void *)&address : e.id == WIFI_EVENT_STA_CONNECTED ? (void *)&joined : (void *)&left;
        for (int i = 0; i < 4; i++) {
            if (s_handler[i].base == e.base) {
                s_handler[i].fn(NULL, e.base, e.id, data);
            }
        }
    }
    return NULL;
}

esp_err_t esp_event_handler_instance_register(esp_event_base_t base, int32_t id, esp_event_handler_t fn, void *arg, void *instance)
{
    (void)arg; (void)instance;
    must(id == ESP_EVENT_ANY_ID, "one event only");
    int i = 0;
    for (; s_handler[i].fn; i++) {
    }
    s_handler[i].base = base;
    s_handler[i].fn = fn;
    if (!i) {
        pthread_t t;
        must(!pthread_create(&t, NULL, events, NULL), "no thread");
        pthread_detach(t);
    }
    return ESP_OK;
}

esp_netif_t *esp_netif_create_default_wifi_sta(void) { static esp_netif_t n; return &n; }
esp_err_t esp_netif_set_hostname(esp_netif_t *n, const char *name) { (void)n; (void)name; return ESP_OK; }
char *esp_ip4addr_ntoa(const esp_ip4_addr_t *a, char *out, int cap) { (void)a; snprintf(out, (size_t)cap, "127.0.0.1"); return out; }

esp_err_t esp_wifi_init(const wifi_init_config_t *c)
{
    (void)c;
    if (s_loaded) {
        return ESP_ERR_INVALID_STATE;
    }
    s_tries++;
    if (mode_is("nostart")) {
        return ESP_ERR_NO_MEM;
    }
    s_tries--;
    s_loaded = true;
    return ESP_OK;
}

esp_err_t esp_wifi_deinit(void)
{
    if (!s_loaded) {
        return ESP_ERR_WIFI_NOT_INIT;
    }
    if (s_running) {
        return ESP_ERR_WIFI_NOT_STOPPED;
    }
    s_loaded = false;
    return ESP_OK;
}

static esp_err_t loaded(void) { return s_loaded ? ESP_OK : ESP_ERR_WIFI_NOT_INIT; }
esp_err_t esp_wifi_set_storage(int s) { (void)s; return loaded(); }
esp_err_t esp_wifi_set_mode(int m) { (void)m; return loaded(); }
esp_err_t esp_wifi_set_ps(int p) { (void)p; return loaded(); }
esp_err_t esp_wifi_set_config(int i, wifi_config_t *c)
{
    (void)i;
    must(!strcmp((char *)c->sta.ssid, "sim") && c->sta.threshold.authmode == WIFI_AUTH_WPA2_PSK, "another network");
    return loaded();
}

esp_err_t esp_wifi_start(void)
{
    if (!s_loaded) {
        return ESP_ERR_WIFI_NOT_INIT;
    }
    pthread_mutex_lock(&s_m);
    s_running = true;
    s_starts++;
    post(0, WIFI_EVENT, WIFI_EVENT_STA_START, 0);
    pthread_mutex_unlock(&s_m);
    return ESP_OK;
}

esp_err_t esp_wifi_stop(void)
{
    while (mode_is("stuck") || mode_is("deaf")) {
        pause();
    }
    if (!s_loaded) {
        return ESP_ERR_WIFI_NOT_INIT;
    }
    pthread_mutex_lock(&s_m);
    forget(WIFI_REASON_ASSOC_LEAVE);
    s_running = false;
    pthread_mutex_unlock(&s_m);
    return ESP_OK;
}

esp_err_t esp_wifi_connect(void)
{
    if (!s_running) {
        return ESP_ERR_WIFI_NOT_STARTED;
    }
    s_tries++;
    if (mode_is("error")) {
        return ESP_FAIL;
    }
    pthread_mutex_lock(&s_m);
    must(s_link != JOINED, "a try to join while it has joined");
    const bool busy = s_link == TRYING;
    if (!busy) {
        s_link = TRYING;
        if (mode_is("refused") || mode_is("stuck")) {
            post(30, WIFI_EVENT, WIFI_EVENT_STA_DISCONNECTED, WIFI_REASON_AUTH_EXPIRE);
        } else if (mode_is("hidden")) {
            post(30, WIFI_EVENT, WIFI_EVENT_STA_DISCONNECTED, WIFI_REASON_NO_AP_FOUND);
        } else if (!mode_is("silent")) {
            post(20, WIFI_EVENT, WIFI_EVENT_STA_CONNECTED, 0);
            if (!mode_is("address")) {
                post(40, IP_EVENT, IP_EVENT_STA_GOT_IP, 0);
            }
        }
    }
    pthread_mutex_unlock(&s_m);
    return busy ? ESP_ERR_WIFI_CONN : ESP_OK;
}

esp_err_t esp_wifi_disconnect(void)
{
    pthread_mutex_lock(&s_m);
    forget(WIFI_REASON_ASSOC_LEAVE);
    pthread_mutex_unlock(&s_m);
    return ESP_OK;
}

esp_err_t esp_wifi_sta_get_ap_info(wifi_ap_record_t *r)
{
    while (mode_is("deaf")) {
        pause();
    }
    *r = (wifi_ap_record_t){.ssid = "sim", .primary = 6, .rssi = -50};
    return ESP_OK;
}

/* ---- esp_system ---- */

esp_err_t esp_unregister_shutdown_handler(shutdown_handler_t h)
{
    must(h == (shutdown_handler_t)esp_wifi_stop, "another handler");
    s_stop_at_restart = false;
    return ESP_OK;
}

void esp_restart(void)
{
    if (s_stop_at_restart) {            /* as ESP-IDF does */
        esp_wifi_stop();
    }
    fprintf(stderr, "shim: restart\n");
    _exit(42);
}

/* ---- nvs ---- */

static const char *s_space;
static void nvs_path(char out[64], const char *key) { snprintf(out, 64, "nvs-%s-%s", s_space, key); }
esp_err_t nvs_open(const char *space, int mode, nvs_handle_t *h)
{
    (void)mode;
    s_space = space;
    *h = 1;
    return ESP_OK;
}
esp_err_t nvs_get_blob(nvs_handle_t h, const char *key, void *out, size_t *len)
{
    (void)h;
    char path[64];
    nvs_path(path, key);
    FILE *f = fopen(path, "rb");
    if (!f) {
        return ESP_ERR_NOT_FOUND;
    }
    *len = fread(out, 1, *len, f);
    fclose(f);
    return ESP_OK;
}
esp_err_t nvs_set_blob(nvs_handle_t h, const char *key, const void *data, size_t len)
{
    (void)h;
    char path[64];
    nvs_path(path, key);
    FILE *f = fopen(path, "wb");
    must(f && fwrite(data, 1, len, f) == len && !fclose(f), "no file for nvs");
    fprintf(stderr, "shim: nvs write\n");
    return ESP_OK;
}
esp_err_t nvs_commit(nvs_handle_t h) { (void)h; return ESP_OK; }
void nvs_close(nvs_handle_t h) { (void)h; }
