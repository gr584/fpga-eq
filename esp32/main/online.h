/* Keeps the XIAO reachable: Wi-Fi is the only way to it. wifi.c tries to join and restarts the driver by
 * itself, for ever. Only an app on trial, which an update has just installed (main.c), does not go on like that:
 * if it still has no address after ONLINE_RESTART_MS, this restarts the XIAO, and the bootloader goes back to the app
 * before. An app that has been on the network once never restarts the XIAO for want of Wi-Fi. The FPGA plays on.
 *
 * It also reports every time without an address to the monitor, for its list of events, once it is over: in RAM only. */
#pragma once

#include <stdbool.h>

#include "wifi.h"

#define ONLINE_RESTART_MS (300000 / WIFI_TIME_DIV)  /* without an address: an update is undone */
#define ONLINE_WAIT_MS    (60000 / WIFI_TIME_DIV)   /* it waits no longer than this for the FPGA's settings */

/* Every now and then, from the main task, after wifi_start(). trial: the app has not yet marked itself valid. */
void online_tick(bool trial);
