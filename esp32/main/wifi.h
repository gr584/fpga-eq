/* Wi-Fi station: joins the network from wifi_secrets.h and keeps reconnecting. */
#pragma once

#include <stdbool.h>

/* Needs NVS, esp_netif and the default event loop to be initialized. Returns at once;
 * the connection is made in the background. */
void wifi_start(void);

/* True while the station has an IPv4 address. */
bool wifi_connected(void);

/* Log the connection state (address, access point, signal) once. */
void wifi_log_status(void);
