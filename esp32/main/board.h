/* Seeed XIAO ESP32C6: the board-specific pins (RF switch, antenna select, user LED),
 * the chip's temperature sensor and the two supply rails on its ADC. */
#pragma once

#include <stdbool.h>

/* Power the RF switch, select the antenna, start the temperature sensor and the
 * ADC. Call before the Wi-Fi starts. */
void board_init(void);

void board_led(bool on);

/* The ESP32-C6's die temperature in degC (its internal sensor, error under 1 degC in
 * -10..80 degC); false if the sensor did not start or the reading failed. */
bool board_temperature(float *celsius);

typedef enum {
    BOARD_RAIL_5V,  /* the Cmod A7's VU, on D1 */
    BOARD_RAIL_3V3, /* the breadboard's 3.3 V rail, on D2 */
} board_rail_t;

/* A supply rail in volts, the average over the last full second; false in the first
 * second after boot, or if the ADC did not start or the readings failed. Corrected once against a multimeter at the pins (2026-12-24);
 * the 1 % divider resistors still add up to +/-1 %. With no divider fitted the pin floats and
 * the value means nothing. */
bool board_rail(board_rail_t rail, float *volts);
