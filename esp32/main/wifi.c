/* Wi-Fi station (docs/control-design.md section 5); see wifi.h.
 *
 * The credentials stay in RAM (esp_wifi_set_storage): the Wi-Fi driver does not copy
 * them into NVS. Later they will come from provisioning instead of the build.
 */
#include "wifi.h"

#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "esp_event.h"
#include "esp_log.h"
#include "esp_mac.h"
#include "esp_netif.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "sdkconfig.h"

#ifndef EQ_NO_WIFI_SECRETS
#ifndef WIFI_SECRETS_H
#define WIFI_SECRETS_H "wifi_secrets.h"     /* (the tests on the PC have their own) */
#endif
#include WIFI_SECRETS_H
_Static_assert(sizeof(WIFI_SSID) > 1, "WIFI_SSID in wifi_secrets.h is empty");
_Static_assert(sizeof(WIFI_SSID) - 1 <= 32, "WIFI_SSID is longer than 32 bytes");
_Static_assert(sizeof(WIFI_PASSWORD) == 1 ||
                   (sizeof(WIFI_PASSWORD) - 1 >= 8 && sizeof(WIFI_PASSWORD) - 1 <= 64),
               "WIFI_PASSWORD must be empty (open network) or 8 to 64 characters");
#endif

#define POLL_MS     (250 / WIFI_TIME_DIV + 1)
#define TEST_MS     500

static const char *TAG = "wifi";

static SemaphoreHandle_t s_lock;    /* for all below; never held during a call of the driver */
static bool s_has_ip;
static bool s_joined;
static int64_t s_down_us;           /* without an address since */
static wifi_cause_t s_cause;
static uint8_t s_reason;
static esp_err_t s_err;
static uint32_t s_restarts, s_restarts_total;
static bool s_test;
static char s_ip[16];
static wifi_ap_record_t s_ap;      /* the access point and its signal, as last seen */
#ifndef EQ_NO_WIFI_SECRETS
static TaskHandle_t s_task;
static int64_t s_round_us;          /* the driver is restarted WIFI_RESTART_MS after this */
static int64_t s_next_us;           /* the next try */
static bool s_trying;               /* the driver owes an answer to the last one */
static bool s_ready;                /* the driver runs */
static bool s_restarting;           /* until it has started again, what it reports comes from stopping it */
static int64_t s_look_us;           /* when to ask for the signal */
static int64_t s_call_us;           /* when the call of the driver under way began; 0: none is */
static unsigned s_off;              /* tests: no try before so many restarts */
static int64_t s_test_us;           /* tests: when to leave the network; 0: no */
#endif

static void lock(void)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
}

static void unlock(void)
{
    xSemaphoreGive(s_lock);
}

const char *wifi_cause_name(wifi_cause_t cause)
{
    static const char *const NAME[WIFI_CAUSES] = {
        [WIFI_STARTING] = "starting", [WIFI_NO_START] = "no_start", [WIFI_REFUSED] = "refused",
        [WIFI_NO_ANSWER] = "no_answer", [WIFI_NOT_JOINED] = "not_joined", [WIFI_NO_ADDRESS] = "no_address",
        [WIFI_STUCK] = "stuck"};
    return cause < WIFI_CAUSES ? NAME[cause] : "unknown";
}

const char *wifi_reason_text(uint8_t reason)
{
    switch (reason) {
    case WIFI_REASON_NO_AP_FOUND:
        return "network not found: name wrong, out of range, or 5 GHz only?";
    case WIFI_REASON_NO_AP_FOUND_W_COMPATIBLE_SECURITY:
        return "network found, but its security mode is not supported";
    case WIFI_REASON_NO_AP_FOUND_IN_AUTHMODE_THRESHOLD:
        return "network found, but weaker than WPA2, or open while a password is set";
    case WIFI_REASON_AUTH_EXPIRE:
        return "the access point did not answer the authentication, or ended it";
    case WIFI_REASON_AUTH_FAIL:
        return "authentication failed: password wrong?";
    case WIFI_REASON_4WAY_HANDSHAKE_TIMEOUT:
    case WIFI_REASON_HANDSHAKE_TIMEOUT:
        return "handshake timeout: password wrong?";
    case WIFI_REASON_ASSOC_FAIL:
        return "association failed";
    case WIFI_REASON_BEACON_TIMEOUT:
        return "lost the access point: signal too weak?";
    default:
        return "";
    }
}

/* With the lock held. */
static void lost_address(int64_t now)
{
    if (s_has_ip) {
        s_has_ip = false;
        s_down_us = now;
        s_restarts = 0;
#ifndef EQ_NO_WIFI_SECRETS
        s_round_us = now;
#endif
    }
}

#ifndef EQ_NO_WIFI_SECRETS
static void on_wifi_event(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    const int64_t now = esp_timer_get_time();
    switch (id) {
    case WIFI_EVENT_STA_START:
        lock();
        s_restarting = false;
        s_next_us = now;
        unlock();
        xTaskNotifyGive(s_task);
        break;
    case WIFI_EVENT_STA_CONNECTED: {
        const wifi_event_sta_connected_t *e = data;
        lock();
        s_joined = true;
        s_trying = false;
        s_cause = WIFI_NO_ADDRESS;
        s_reason = 0;
        s_err = ESP_OK;
        unlock();
        ESP_LOGI(TAG, "joined \"%.*s\" (access point " MACSTR ", channel %u), waiting for DHCP",
                 e->ssid_len, (const char *)e->ssid, MAC2STR(e->bssid), e->channel);
        break;
    }
    case WIFI_EVENT_STA_DISCONNECTED: {
        const wifi_event_sta_disconnected_t *e = data;
        lock();
        lost_address(now);
        s_joined = s_trying = false;
        s_next_us = now + WIFI_RETRY_MS * 1000LL;
        if (!s_restarting) {
            s_cause = WIFI_NOT_JOINED;
            s_reason = e->reason;
            s_err = ESP_OK;
        }
        unlock();
        const char *text = wifi_reason_text(e->reason);
        ESP_LOGW(TAG, "not connected: reason %u%s%s", e->reason, text[0] ? ", " : "", text);
        break;
    }
    default:
        break;
    }
}

static void on_ip_event(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    if (id == IP_EVENT_STA_GOT_IP) {
        const ip_event_got_ip_t *e = data;
        ESP_LOGI(TAG, "address " IPSTR ", netmask " IPSTR ", gateway " IPSTR,
                 IP2STR(&e->ip_info.ip), IP2STR(&e->ip_info.netmask), IP2STR(&e->ip_info.gw));
        lock();
        esp_ip4addr_ntoa(&e->ip_info.ip, s_ip, sizeof s_ip);
        s_look_us = 0;
        s_has_ip = s_joined;        /* (not if it has been lost meanwhile) */
        s_test = s_test && !s_has_ip;
        unlock();
    } else if (id == IP_EVENT_STA_LOST_IP) {
        ESP_LOGW(TAG, "address lost");
        lock();
        lost_address(esp_timer_get_time());
        unlock();
    }
}

/* Around every call of the driver. */
static void calling(bool on)
{
    lock();
    s_call_us = on ? esp_timer_get_time() : 0;
    unlock();
}

#define DRIVER(call) (calling(true), err = (call), calling(false), err)

static esp_err_t load_driver(void)
{
    const wifi_init_config_t init = WIFI_INIT_CONFIG_DEFAULT();
    wifi_config_t cfg = {0};
    memcpy(cfg.sta.ssid, WIFI_SSID, sizeof(WIFI_SSID) - 1);
    memcpy(cfg.sta.password, WIFI_PASSWORD, sizeof(WIFI_PASSWORD) - 1);
    cfg.sta.threshold.authmode = sizeof(WIFI_PASSWORD) > 1 ? WIFI_AUTH_WPA2_PSK : WIFI_AUTH_OPEN;
    cfg.sta.sae_pwe_h2e = WPA3_SAE_PWE_BOTH; /* WPA3-personal access points too */

    esp_err_t err;
    if (DRIVER(esp_wifi_init(&init)) != ESP_OK || DRIVER(esp_wifi_set_storage(WIFI_STORAGE_RAM)) != ESP_OK ||
        DRIVER(esp_wifi_set_mode(WIFI_MODE_STA)) != ESP_OK ||
        DRIVER(esp_wifi_set_config(WIFI_IF_STA, &cfg)) != ESP_OK || DRIVER(esp_wifi_start()) != ESP_OK) {
        return err;
    }
    /* No modem sleep: USB-powered, and the web page should answer without delay. */
    return DRIVER(esp_wifi_set_ps(WIFI_PS_NONE));
}

static void start_driver(void)
{
    lock();
    s_next_us = esp_timer_get_time() + WIFI_RETRY_MS * 1000LL;     /* at once, when it says that it has started */
    unlock();
    const esp_err_t err = load_driver();
    const int64_t now = esp_timer_get_time();
    lock();
    s_ready = err == ESP_OK;
    s_round_us = now;
    if (err != ESP_OK) {
        s_cause = WIFI_NO_START;
        s_reason = 0;
        s_err = err;
    }
    unlock();
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "the driver does not start: %s", esp_err_to_name(err));
    } else {
        ESP_LOGI(TAG, "connecting to \"%s\" as host \"%s\"", WIFI_SSID, CONFIG_EQ_HOSTNAME);
    }
}

static void restart_driver(void)
{
    lock();
    if (s_has_ip) {             /* only a test does that; the cause is still the last join's */
        s_cause = WIFI_NOT_JOINED;
        s_reason = WIFI_REASON_ASSOC_LEAVE;
        s_err = ESP_OK;
    }
    lost_address(esp_timer_get_time());
    s_restarting = true;
    s_ready = s_joined = s_trying = false;
    s_restarts++;
    s_restarts_total++;
    s_off -= s_off > 0;
    unlock();
    ESP_LOGW(TAG, "restarting the driver");
    esp_err_t err;
    if (DRIVER(esp_wifi_stop()) != ESP_OK) {
        ESP_LOGW(TAG, "esp_wifi_stop: %s", esp_err_to_name(err));
    }
    if (DRIVER(esp_wifi_deinit()) != ESP_OK) {
        ESP_LOGW(TAG, "esp_wifi_deinit: %s", esp_err_to_name(err));
    }
    start_driver();
}

static void try_to_join(void)
{
    esp_err_t err;
    lock();
    if (s_trying) {
        ESP_LOGW(TAG, "no answer to the last try");
        s_cause = WIFI_NO_ANSWER;
        s_reason = 0;
        s_err = ESP_OK;
    }
    s_restarting = false;
    s_trying = true;            /* the answer may come before the call returns */
    s_next_us = esp_timer_get_time() + WIFI_ANSWER_MS * 1000LL;
    unlock();
    if (DRIVER(esp_wifi_connect()) != ESP_OK) {
        ESP_LOGW(TAG, "esp_wifi_connect: %s", esp_err_to_name(err));
        lock();
        if (s_trying && s_cause != WIFI_NO_ANSWER) {    /* (still busy with a try that it never answers: that is the cause) */
            s_cause = WIFI_REFUSED;
            s_reason = 0;
            s_err = err;
        }
        s_trying = s_cause == WIFI_NO_ANSWER;
        s_next_us = esp_timer_get_time() + WIFI_RETRY_MS * 1000LL;
        unlock();
    }
}

static void look(void)
{
    wifi_ap_record_t ap;
    esp_err_t err;
    if (DRIVER(esp_wifi_sta_get_ap_info(&ap)) == ESP_OK) {
        lock();
        s_ap = ap;
        unlock();
    }
}

static void wifi_task(void *arg)
{
    start_driver();
    for (;;) {
        ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(POLL_MS));
        const int64_t now = esp_timer_get_time();
        lock();
        const bool test = s_test_us && now >= s_test_us;
        if (test) {
            s_test_us = 0;
            s_test = true;
        }
        const bool restart = test ? !s_off : !s_has_ip && now - s_round_us >= WIFI_RESTART_MS * 1000LL;
        const bool leave = test && s_off;
        const bool try = !test && !restart && s_ready && !s_joined && !s_off && now >= s_next_us;
        const bool see = !test && !restart && s_has_ip && now >= s_look_us;
        if (see) {
            s_look_us = now + WIFI_LOOK_MS * 1000LL;
        }
        unlock();
        esp_err_t err;
        if (restart) {
            restart_driver();
        } else if (leave) {
            (void)DRIVER(esp_wifi_disconnect());
            ESP_LOGW(TAG, "off for a test: %s", esp_err_to_name(err));
        } else if (try) {
            try_to_join();
        } else if (see) {
            look();
        }
    }
}
#endif /* EQ_NO_WIFI_SECRETS */

void wifi_start(void)
{
    s_lock = xSemaphoreCreateMutex();
    assert(s_lock);
    s_down_us = esp_timer_get_time();
#ifdef EQ_NO_WIFI_SECRETS
    ESP_LOGE(TAG, "built without Wi-Fi credentials: copy esp32/main/wifi_secrets.h.example "
                  "to wifi_secrets.h, fill it in, rebuild and flash");
#else
    s_round_us = s_down_us;
    esp_netif_t *netif = esp_netif_create_default_wifi_sta();
    ESP_ERROR_CHECK(esp_netif_set_hostname(netif, CONFIG_EQ_HOSTNAME));
    /* The handlers stay through the driver's restarts. */
    ESP_ERROR_CHECK(esp_event_handler_instance_register(WIFI_EVENT, ESP_EVENT_ANY_ID,
                                                        on_wifi_event, NULL, NULL));
    ESP_ERROR_CHECK(esp_event_handler_instance_register(IP_EVENT, ESP_EVENT_ANY_ID,
                                                        on_ip_event, NULL, NULL));
    ESP_ERROR_CHECK(xTaskCreate(wifi_task, "wifi_join", 4096, NULL, 4, &s_task) == pdPASS ? ESP_OK : ESP_ERR_NO_MEM);
#endif
}

/* With the lock held: whether there is an address, and the driver is alive. */
static bool connected(int64_t now)
{
#ifndef EQ_NO_WIFI_SECRETS
    if (s_call_us && now - s_call_us > WIFI_STUCK_MS * 1000LL) {
        lost_address(s_call_us);
        s_cause = WIFI_STUCK;
        s_reason = 0;
        s_err = ESP_OK;
    }
#endif
    return s_has_ip;
}

bool wifi_connected(void)
{
    lock();
    const bool on = connected(esp_timer_get_time());
    unlock();
    return on;
}

void wifi_state(wifi_state_t *out)
{
    lock();
    const int64_t now = esp_timer_get_time();
    const bool on = connected(now);
    *out = (wifi_state_t){
        .connected = on,
        .down_ms = on ? 0 : (uint32_t)((now - s_down_us) / 1000),
        .cause = s_cause,
        .reason = s_reason,
        .err = s_err,
        .restarts = s_restarts,
        .restarts_total = s_restarts_total,
        .test = s_test,
    };
#ifndef EQ_NO_WIFI_SECRETS
    out->configured = true;
#endif
    unlock();
}

bool wifi_info(char *ip, size_t ip_len, int *rssi)
{
    lock();
    const bool on = connected(esp_timer_get_time());
    snprintf(ip, ip_len, "%s", on ? s_ip : "");
    *rssi = on ? s_ap.rssi : 0;
    unlock();
    return on;
}

void wifi_log_status(void)
{
    char ip[sizeof s_ip];
    int rssi;
    if (!wifi_info(ip, sizeof ip, &rssi)) {
        ESP_LOGI(TAG, "status: not connected");
        return;
    }
    lock();
    const wifi_ap_record_t ap = s_ap;
    unlock();
    ESP_LOGI(TAG, "status: %s on \"%s\", channel %u, signal %d dBm", ip, (const char *)ap.ssid, ap.primary, rssi);
}

void wifi_test_off(unsigned n)
{
#ifndef EQ_NO_WIFI_SECRETS
    lock();
    s_off = n;
    s_test_us = esp_timer_get_time() + TEST_MS * 1000LL;
    unlock();
#endif
}

void wifi_leave_it(void)
{
    esp_unregister_shutdown_handler((shutdown_handler_t)esp_wifi_stop);
}
