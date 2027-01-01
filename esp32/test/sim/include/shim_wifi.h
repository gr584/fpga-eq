/* What wifi.c and online.c need of ESP-IDF, on Linux: see ../wifi_shim.c. */
#pragma once

#include "shim.h"

/* esp_event */
typedef const char *esp_event_base_t;
typedef void (*esp_event_handler_t)(void *arg, esp_event_base_t base, int32_t id, void *data);
#define ESP_EVENT_ANY_ID -1
esp_err_t esp_event_handler_instance_register(esp_event_base_t base, int32_t id, esp_event_handler_t fn, void *arg, void *instance);

/* esp_netif, esp_mac */
typedef struct { int unused; } esp_netif_t;
typedef struct { uint32_t addr; } esp_ip4_addr_t;
typedef struct { esp_ip4_addr_t ip, netmask, gw; } esp_netif_ip_info_t;
typedef struct { esp_netif_ip_info_t ip_info; } ip_event_got_ip_t;
extern const char IP_EVENT[], WIFI_EVENT[];
enum { IP_EVENT_STA_GOT_IP, IP_EVENT_STA_LOST_IP };
esp_netif_t *esp_netif_create_default_wifi_sta(void);
esp_err_t esp_netif_set_hostname(esp_netif_t *n, const char *name);
char *esp_ip4addr_ntoa(const esp_ip4_addr_t *a, char *out, int cap);
#define IPSTR "%u"
#define IP2STR(a) (unsigned)(a)->addr
#define MACSTR "%02x"
#define MAC2STR(m) (m)[0]

/* esp_wifi */
enum { WIFI_EVENT_STA_START = 2, WIFI_EVENT_STA_STOP, WIFI_EVENT_STA_CONNECTED, WIFI_EVENT_STA_DISCONNECTED };
enum { WIFI_REASON_AUTH_EXPIRE = 2, WIFI_REASON_ASSOC_LEAVE = 8, WIFI_REASON_4WAY_HANDSHAKE_TIMEOUT = 15, WIFI_REASON_BEACON_TIMEOUT = 200,
       WIFI_REASON_NO_AP_FOUND, WIFI_REASON_AUTH_FAIL, WIFI_REASON_ASSOC_FAIL, WIFI_REASON_HANDSHAKE_TIMEOUT,
       WIFI_REASON_NO_AP_FOUND_W_COMPATIBLE_SECURITY = 210, WIFI_REASON_NO_AP_FOUND_IN_AUTHMODE_THRESHOLD };
enum { ESP_ERR_WIFI_NOT_INIT = 0x3001, ESP_ERR_WIFI_NOT_STARTED, ESP_ERR_WIFI_NOT_STOPPED, ESP_ERR_WIFI_CONN = 0x3007 };
enum { WIFI_STORAGE_RAM = 1, WIFI_MODE_STA = 1, WIFI_IF_STA = 0, WIFI_PS_NONE = 0, WIFI_AUTH_OPEN = 0, WIFI_AUTH_WPA2_PSK = 3, WPA3_SAE_PWE_BOTH = 3 };
typedef struct { uint8_t ssid[32], ssid_len, bssid[6], channel; } wifi_event_sta_connected_t;
typedef struct { uint8_t reason; } wifi_event_sta_disconnected_t;
typedef struct { uint8_t ssid[33], primary; int8_t rssi; } wifi_ap_record_t;
typedef struct { int unused; } wifi_init_config_t;
#define WIFI_INIT_CONFIG_DEFAULT() {0}
typedef struct { struct { uint8_t ssid[32], password[64]; struct { int authmode; } threshold; int sae_pwe_h2e; } sta; } wifi_config_t;
esp_err_t esp_wifi_init(const wifi_init_config_t *c);
esp_err_t esp_wifi_deinit(void);
esp_err_t esp_wifi_set_storage(int s);
esp_err_t esp_wifi_set_mode(int m);
esp_err_t esp_wifi_set_config(int i, wifi_config_t *c);
esp_err_t esp_wifi_set_ps(int p);
esp_err_t esp_wifi_start(void);
esp_err_t esp_wifi_stop(void);
esp_err_t esp_wifi_connect(void);
esp_err_t esp_wifi_disconnect(void);
esp_err_t esp_wifi_sta_get_ap_info(wifi_ap_record_t *r);

/* nvs: a file per key */
typedef int nvs_handle_t;
enum { NVS_READONLY, NVS_READWRITE };
esp_err_t nvs_open(const char *space, int mode, nvs_handle_t *h);
esp_err_t nvs_get_blob(nvs_handle_t h, const char *key, void *out, size_t *len);
esp_err_t nvs_set_blob(nvs_handle_t h, const char *key, const void *data, size_t len);
esp_err_t nvs_commit(nvs_handle_t h);
void nvs_close(nvs_handle_t h);
