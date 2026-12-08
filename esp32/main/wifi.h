/* Wi-Fi station: joins the network from wifi_secrets.h and keeps reconnecting. */
#pragma once

#include <stdbool.h>
#include <stddef.h>

/* Needs NVS, esp_netif and the default event loop to be initialized. Returns at once;
 * the connection is made in the background. */
void wifi_start(void);

/* True while the station has an IPv4 address. */
bool wifi_connected(void);

/* Log the connection state (address, access point, signal) once. */
void wifi_log_status(void);

/* The address (dotted, "" while unconnected) and the signal in dBm (0 while
 * unconnected). Returns wifi_connected(). */
bool wifi_info(char *ip, size_t ip_len, int *rssi);
