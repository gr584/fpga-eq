/* Seeed XIAO ESP32C6: the board-specific pins (RF switch, antenna select, user LED) and
 * the chip's temperature sensor. */
#pragma once

#include <stdbool.h>

/* Power the RF switch, select the antenna, start the temperature sensor. Call before
 * the Wi-Fi starts. */
void board_init(void);

void board_led(bool on);

/* The ESP32-C6's die temperature in degC (its internal sensor, error under 1 degC in
 * -10..80 degC); false if the sensor did not start or the reading failed. */
bool board_temperature(float *celsius);
