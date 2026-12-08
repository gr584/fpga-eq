/* Seeed XIAO ESP32C6: the board-specific pins (RF switch, antenna select, user LED). */
#pragma once

#include <stdbool.h>

/* Power the RF switch and select the antenna. Call before the Wi-Fi starts. */
void board_init(void);

void board_led(bool on);
