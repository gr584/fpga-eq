/* The byte link to the FPGA: the real UART or the mock FPGA (Kconfig EQ_FPGA_LINK_*). */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "esp_err.h"
#include "freertos/FreeRTOS.h"

typedef struct {
    const char *name;
    esp_err_t (*init)(void);            /* the output stays off until tx_enable(true) */
    /* Send bytes to the FPGA; returns once they are queued. */
    void (*write)(const uint8_t *data, size_t len);
    /* Read up to cap bytes from the FPGA, waiting at most `wait`; returns the count. */
    size_t (*read)(uint8_t *buf, size_t cap, TickType_t wait);
    /* Drive the output, or leave the pin alone (what is written meanwhile is lost). */
    void (*tx_enable)(bool on);
} fpga_transport_t;

extern const fpga_transport_t fpga_transport_uart;
extern const fpga_transport_t fpga_transport_mock;
