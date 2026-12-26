/* The wire from the FPGA's PLL (docs/control-board.md): Cmod A7 DIP pin 6 through R407
 * 1 kohm to D8 (GPIO19), high while the PLL is locked. It comes straight from the PLL, so
 * it works while the FPGA's logic stands still. The pin is pulled down, so it also reads low
 * when the wire is open or the FPGA not configured. To tell these from a lost lock, the XIAO
 * turns its pull-up on for a moment while the pin is low: an FPGA that drives it low wins
 * (1 kohm against about 45), an open pin goes high.
 *
 * Its edges are timed by the MCPWM peripheral's capture unit (6.25 ns), so a dip far shorter
 * than the CPU's reaction is measured, and one too short for that is still counted. */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

typedef struct {
    bool high;              /* the level now: the PLL is locked */
    bool driven;            /* the FPGA drives it, high or low; false: the wire is open, or
                               the FPGA not configured (at the last service) */
    uint32_t dips;          /* times it went low and came back */
    double last_us;         /* how long the last one lasted; 0 if there was none */
    double longest_us;
    int64_t steady_us;      /* high now: for how long, without a dip of any length; 0: low */
    int64_t fell_us;        /* esp_timer time of the last fall; 0: none since the start */
    uint32_t cut_offs;      /* times the capture was stopped because of too many edges */
} lock_wire_t;

void lock_wire_start(void);

/* Wake this task (a notification) as soon as the wire falls. */
void lock_wire_notify(TaskHandle_t task);

/* Call about every 100 ms: tests a low pin with the pull-up, and takes the capture up again
 * after too many edges. */
void lock_wire_service(void);

void lock_wire_get(lock_wire_t *w);
