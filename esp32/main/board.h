/* Seeed XIAO ESP32C6: the board-specific pins (RF switch, antenna select, user LED),
 * the chip's temperature sensor and the two supply rails on its ADC. */
#pragma once

#include <stdbool.h>
#include <stdint.h>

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

/* A supply rail over the last full second, in volts. The ADC takes 10,000 samples a second
 * of each rail; every value here is an average of 100 in a row (10 ms), which keeps most of a
 * disturbance inside the XIAO out of min and max.
 * Corrected once against a multimeter at the pins (2026-12-24); the 1 % divider resistors
 * still add up to +/-1 %. With no divider fitted the pin floats and the values mean nothing. */
typedef struct {
    float min, avg, max;
    float lowest;       /* the lowest value since the start */
} board_rail_values_t;

/* False in the first second after boot, or if the ADC does not deliver. */
bool board_rail(board_rail_t rail, board_rail_values_t *v);

/* The latest 10 ms average; the lowest one of the last 1 to 2 seconds. */
bool board_rail_now(board_rail_t rail, float *volts);
bool board_rail_recent_min(board_rail_t rail, float *volts);

/* Times the ADC fell silent and was started again. */
uint32_t board_adc_restarts(void);

/* Why the XIAO last started ("power-on", "software", "brownout", ...). */
const char *board_reset_reason(void);
