/* Wi-Fi station (docs/control-design.md section 5). Joins the network named in
 * wifi_secrets.h, gets an address by DHCP, and reconnects for ever after any loss,
 * waiting 1 s, 2 s, 4 s ... up to 30 s between attempts.
 *
 * The credentials stay in RAM (esp_wifi_set_storage): the Wi-Fi driver does not copy
 * them into NVS. Later they will come from provisioning instead of the build.
 */
#include "wifi.h"

#include <string.h>

#include "esp_event.h"
#include "esp_log.h"
#include "esp_mac.h"
#include "esp_netif.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "sdkconfig.h"

#ifndef EQ_NO_WIFI_SECRETS
#include "wifi_secrets.h"
_Static_assert(sizeof(WIFI_SSID) > 1, "WIFI_SSID in wifi_secrets.h is empty");
_Static_assert(sizeof(WIFI_SSID) - 1 <= 32, "WIFI_SSID is longer than 32 bytes");
_Static_assert(sizeof(WIFI_PASSWORD) == 1 ||
                   (sizeof(WIFI_PASSWORD) - 1 >= 8 && sizeof(WIFI_PASSWORD) - 1 <= 64),
               "WIFI_PASSWORD must be empty (open network) or 8 to 64 characters");
#endif

#define RETRY_MIN_MS 1000
#define RETRY_MAX_MS 30000

static const char *TAG = "wifi";

static esp_netif_t *s_netif;
static volatile bool s_has_ip;

#ifndef EQ_NO_WIFI_SECRETS
static esp_timer_handle_t s_retry_timer;
static uint32_t s_retry_ms = RETRY_MIN_MS;

static const char *reason_hint(uint8_t reason)
{
    switch (reason) {
    case WIFI_REASON_NO_AP_FOUND:
        return "(network not found: name wrong, out of range, or 5 GHz only?)";
    case WIFI_REASON_NO_AP_FOUND_W_COMPATIBLE_SECURITY:
        return "(network found, but its security mode is not supported)";
    case WIFI_REASON_NO_AP_FOUND_IN_AUTHMODE_THRESHOLD:
        return "(network found, but weaker than WPA2, or open while a password is set)";
    case WIFI_REASON_AUTH_FAIL:
        return "(authentication failed: password wrong?)";
    case WIFI_REASON_4WAY_HANDSHAKE_TIMEOUT:
    case WIFI_REASON_HANDSHAKE_TIMEOUT:
        return "(handshake timeout: password wrong?)";
    case WIFI_REASON_ASSOC_FAIL:
        return "(association failed)";
    case WIFI_REASON_BEACON_TIMEOUT:
        return "(lost the access point: signal too weak?)";
    default:
        return "";
    }
}

static void retry_cb(void *arg)
{
    esp_err_t err = esp_wifi_connect();
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "esp_wifi_connect: %s", esp_err_to_name(err));
    }
}

static void on_wifi_event(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    switch (id) {
    case WIFI_EVENT_STA_START:
        esp_wifi_connect();
        break;
    case WIFI_EVENT_STA_CONNECTED: {
        const wifi_event_sta_connected_t *e = data;
        ESP_LOGI(TAG, "joined \"%.*s\" (access point " MACSTR ", channel %u), waiting for DHCP",
                 e->ssid_len, (const char *)e->ssid, MAC2STR(e->bssid), e->channel);
        break;
    }
    case WIFI_EVENT_STA_DISCONNECTED: {
        const wifi_event_sta_disconnected_t *e = data;
        s_has_ip = false;
        ESP_LOGW(TAG, "not connected: reason %u %s; next try in %lu s", e->reason,
                 reason_hint(e->reason), (unsigned long)(s_retry_ms / 1000));
        esp_timer_start_once(s_retry_timer, (uint64_t)s_retry_ms * 1000);
        s_retry_ms = s_retry_ms * 2 > RETRY_MAX_MS ? RETRY_MAX_MS : s_retry_ms * 2;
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
        s_retry_ms = RETRY_MIN_MS;
        s_has_ip = true;
    } else if (id == IP_EVENT_STA_LOST_IP) {
        ESP_LOGW(TAG, "address lost");
        s_has_ip = false;
    }
}
#endif /* EQ_NO_WIFI_SECRETS */

void wifi_start(void)
{
#ifdef EQ_NO_WIFI_SECRETS
    ESP_LOGE(TAG, "built without Wi-Fi credentials: copy esp32/main/wifi_secrets.h.example "
                  "to wifi_secrets.h, fill it in, rebuild and flash");
#else
    s_netif = esp_netif_create_default_wifi_sta();
    ESP_ERROR_CHECK(esp_netif_set_hostname(s_netif, CONFIG_EQ_HOSTNAME));

    const wifi_init_config_t init = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&init));
    ESP_ERROR_CHECK(esp_wifi_set_storage(WIFI_STORAGE_RAM));

    ESP_ERROR_CHECK(esp_event_handler_instance_register(WIFI_EVENT, ESP_EVENT_ANY_ID,
                                                        on_wifi_event, NULL, NULL));
    ESP_ERROR_CHECK(esp_event_handler_instance_register(IP_EVENT, ESP_EVENT_ANY_ID,
                                                        on_ip_event, NULL, NULL));
    const esp_timer_create_args_t timer = {.callback = retry_cb, .name = "wifi_retry"};
    ESP_ERROR_CHECK(esp_timer_create(&timer, &s_retry_timer));

    wifi_config_t cfg = {0};
    memcpy(cfg.sta.ssid, WIFI_SSID, sizeof(WIFI_SSID) - 1);
    memcpy(cfg.sta.password, WIFI_PASSWORD, sizeof(WIFI_PASSWORD) - 1);
    cfg.sta.threshold.authmode = sizeof(WIFI_PASSWORD) > 1 ? WIFI_AUTH_WPA2_PSK : WIFI_AUTH_OPEN;
    cfg.sta.sae_pwe_h2e = WPA3_SAE_PWE_BOTH; /* WPA3-personal access points too */

    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &cfg));
    ESP_ERROR_CHECK(esp_wifi_start());
    /* No modem sleep: USB-powered, and the web page should answer without delay. */
    ESP_ERROR_CHECK(esp_wifi_set_ps(WIFI_PS_NONE));
    ESP_LOGI(TAG, "connecting to \"%s\" as host \"%s\"", WIFI_SSID, CONFIG_EQ_HOSTNAME);
#endif
}

bool wifi_connected(void)
{
    return s_has_ip;
}

bool wifi_info(char *ip, size_t ip_len, int *rssi)
{
    ip[0] = '\0';
    *rssi = 0;
    if (!s_has_ip) {
        return false;
    }
    esp_netif_ip_info_t info;
    wifi_ap_record_t ap;
    if (esp_netif_get_ip_info(s_netif, &info) == ESP_OK) {
        esp_ip4addr_ntoa(&info.ip, ip, (int)ip_len);
    }
    if (esp_wifi_sta_get_ap_info(&ap) == ESP_OK) {
        *rssi = ap.rssi;
    }
    return true;
}

void wifi_log_status(void)
{
    if (!s_has_ip) {
        ESP_LOGI(TAG, "status: not connected");
        return;
    }
    esp_netif_ip_info_t ip;
    wifi_ap_record_t ap;
    if (esp_netif_get_ip_info(s_netif, &ip) == ESP_OK && esp_wifi_sta_get_ap_info(&ap) == ESP_OK) {
        ESP_LOGI(TAG, "status: " IPSTR " on \"%s\", channel %u, signal %d dBm", IP2STR(&ip.ip),
                 (const char *)ap.ssid, ap.primary, ap.rssi);
    }
}
