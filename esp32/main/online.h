/* Keeps the XIAO reachable: Wi-Fi is the only way to it. wifi.c tries to join and restarts the driver by
 * itself, for ever. Only an app on trial, which an update has just installed (main.c), does not go on like that:
 * if it still has no address after ONLINE_RESTART_MS, this restarts the XIAO, and the bootloader goes back to the app
 * before. An app that has been on the network once never restarts the XIAO for want of Wi-Fi. The FPGA plays on.
 *
 * It also keeps a note of the last time without an address for over a minute, in the flash (NVS), so that
 * it is still there after a restart or a power cut: why, and what ended it. */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "esp_err.h"
#include "wifi.h"

#define ONLINE_RESTART_MS (300000 / WIFI_TIME_DIV)  /* without an address: an update is undone */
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

/* Every now and then, from the main task, after wifi_start(). trial: the app has not yet marked itself valid. */
void online_tick(bool trial);

void online_note(online_note_t *out);
