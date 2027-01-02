/* Wi-Fi station: joins the network from wifi_secrets.h and stays on it.
 *
 * Without an address it tries to join every WIFI_RETRY_MS, for ever, and after every WIFI_RESTART_MS it
 * restarts the whole driver (stop, unload, load, start), whatever the reason: a try that the driver refused,
 * one that it never answered, or a network that it joined and that gave it no address. If that does not
 * help an app on trial either, online.c undoes the update.
 *
 * Only this module's own task calls the driver, so a driver that never returns holds up nothing else. With an
 * address it asks for the signal every WIFI_LOOK_MS: if that hangs, the XIAO counts as without an address. Nothing here
 * can end such a call: for an app that is no longer on trial it takes a reset. */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "esp_err.h"

#ifndef WIFI_TIME_DIV
#define WIFI_TIME_DIV   1                           /* the tests on the PC run faster */
#endif
#define WIFI_RETRY_MS   (10000 / WIFI_TIME_DIV)     /* from a failed try to the next */
#define WIFI_ANSWER_MS  (20000 / WIFI_TIME_DIV)     /* a try without any answer is given up */
#define WIFI_RESTART_MS (60000 / WIFI_TIME_DIV)     /* without an address: restart the driver */
#define WIFI_TEST_MAX   10                          /* wifi_test_off(): at most so many restarts, about as many minutes */
#define WIFI_LOOK_MS    (2000 / WIFI_TIME_DIV)
#define WIFI_STUCK_MS   (15000 / WIFI_TIME_DIV)     /* a call of the driver takes longer: it will not return */

/* Why there is no address: what happened last. */
typedef enum {
    WIFI_STARTING,      /* nothing has happened yet */
    WIFI_NO_START,      /* the driver does not start (err) */
    WIFI_REFUSED,       /* the driver refuses to try (err) */
    WIFI_NO_ANSWER,     /* a try never came to an end */
    WIFI_NOT_JOINED,    /* a try failed, or the connection was lost (reason) */
    WIFI_NO_ADDRESS,    /* joined, but no address */
    WIFI_STUCK,         /* a call of the driver does not return */
    WIFI_CAUSES
} wifi_cause_t;

typedef struct {
    bool connected;
    bool configured;            /* built with the name of a network */
    uint32_t down_ms;           /* without an address for so long; 0: connected */
    wifi_cause_t cause;
    uint8_t reason;             /* the driver's (WIFI_REASON_*); 0: none */
    esp_err_t err;
    uint32_t restarts;          /* of the driver, since there was an address */
    uint32_t restarts_total;    /* since the XIAO's start */
    bool test;                  /* wifi_test_off() made it so */
} wifi_state_t;

/* Needs NVS, esp_netif and the default event loop to be initialized. Returns at once;
 * the connection is made in the background. */
void wifi_start(void);

/* True while the station has an IPv4 address. */
bool wifi_connected(void);

void wifi_state(wifi_state_t *out);

/* In the API; and in words, "" if there is nothing to add to the number. */
const char *wifi_cause_name(wifi_cause_t cause);
const char *wifi_reason_text(uint8_t reason);

/* Log the connection state (address, access point, signal) once. */
void wifi_log_status(void);

/* The address (dotted, "" while unconnected) and the signal in dBm (0 while
 * unconnected). Returns wifi_connected(). */
bool wifi_info(char *ip, size_t ip_len, int *rssi);

/* For tests: leave the network, and don't try to join it again before the driver's n-th restart from now
 * (n 0: restart it at once; at most WIFI_TEST_MAX). Half a second later, so that an answer still goes out. */
void wifi_test_off(unsigned n);

/* Before esp_restart(), without Wi-Fi or into a new app: ESP-IDF would stop the driver first, which may never return. */
void wifi_leave_it(void);
