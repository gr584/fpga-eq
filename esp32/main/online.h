/* Keeps the XIAO reachable: Wi-Fi is the only way to it. wifi.c tries to join and restarts the driver by
 * itself; if there is still no address after ONLINE_RESTART_MS, this restarts the XIAO, again and again. An
 * app that an update has just installed is then undone by the bootloader (main.c). The FPGA plays on.
 *
 * It also keeps a note of the last time without an address for over a minute, in the flash (NVS), so that
 * it is still there after a restart or a power cut: why, and what ended it. */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "esp_err.h"
#include "wifi.h"

#define ONLINE_RESTART_MS (300000 / WIFI_TIME_DIV)
#define ONLINE_WAIT_MS    (60000 / WIFI_TIME_DIV)   /* it waits no longer than this for the FPGA's settings */

typedef struct {
    bool known;             /* false: there is no note */
    wifi_cause_t cause;
    uint8_t reason;         /* the driver's; 0: none */
    esp_err_t err;
    char firmware[32];      /* that it happened to */
    bool ended;             /* false: it goes on, or the power went */
    bool xiao_restarted;    /* this restarted the XIAO at least once */
    uint16_t wifi_restarts; /* since the XIAO's last start before it ended */
    bool test;              /* somebody wanted it so (wifi_test_off) */
} online_note_t;

/* After nvs_flash_init(), before the web server. */
void online_init(void);

/* Every now and then, from the main task, after wifi_start(). */
void online_tick(void);

void online_note(online_note_t *out);
