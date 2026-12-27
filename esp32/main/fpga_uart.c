/* The real link: UART1 at 1 Mbaud, 8N1, on D9 (GPIO20, TX -> FPGA ctl_rxd, Cmod A7 DIP
 * pin 5) and D10 (GPIO18, RX <- FPGA ctl_txd, DIP pin 4), docs/control-design.md
 * section 2 and 3 (on D4/D5, GPIO22/23, until 2026-12-14).
 * Works with the Cmod A7 (check_api.py passed, 2026-12-14). */
#include "fpga_transport.h"

#include "driver/gpio.h"
#include "driver/uart.h"
#include "esp_intr_alloc.h"
#include "fpga_proto.h"
#include "sdkconfig.h"

#define LINK_UART  UART_NUM_1
#define LINK_BAUD  1000000
#define PIN_TX     GPIO_NUM_20   /* D9 */
#define PIN_RX     GPIO_NUM_18   /* D10 */
#define RX_BUF     4096          /* 0.37 s of records */
/* The receiver's interrupt at 32 of its 128 bytes: a record (235) is longer than the FIFO, so
 * it must be emptied while the record arrives; this leaves 0.96 ms for it. The driver's own
 * value, 120, leaves 80 us. The interrupt is in IRAM (sdkconfig.defaults), so it also runs
 * while an update writes the flash. */
#define RX_FULL    32

#ifdef CONFIG_UART_ISR_IN_IRAM
#define INTR_FLAGS ESP_INTR_FLAG_IRAM
#else
#define INTR_FLAGS 0
#endif

/* Off: the pin floats, so an FPGA without power is not fed through its input. The FPGA's own
 * pull-up then holds the line idle. */
static void uart_tx_enable(bool on)
{
    if (on) {
        uart_set_pin(LINK_UART, PIN_TX, UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE);
        /* The output may have gone off in the middle of a command. These bytes end what the FPGA
         * has of it, which then fails its checksum; between commands they are ignored. */
        static const uint8_t END[FPGA_CMD_LEN] = {0};
        uart_write_bytes(LINK_UART, END, sizeof END);
    } else {
        gpio_set_direction(PIN_TX, GPIO_MODE_DISABLE);
        gpio_set_pull_mode(PIN_TX, GPIO_FLOATING);
    }
}

static esp_err_t uart_init(void)
{
    const uart_config_t cfg = {
        .baud_rate = LINK_BAUD,
        .data_bits = UART_DATA_8_BITS,
        .parity = UART_PARITY_DISABLE,
        .stop_bits = UART_STOP_BITS_1,
        .flow_ctrl = UART_HW_FLOWCTRL_DISABLE,
        .source_clk = UART_SCLK_DEFAULT,
    };
    esp_err_t err = uart_driver_install(LINK_UART, RX_BUF, 0, 0, NULL, INTR_FLAGS);
    if (err == ESP_OK) {
        err = uart_param_config(LINK_UART, &cfg);
    }
    if (err == ESP_OK) {
        err = uart_set_rx_full_threshold(LINK_UART, RX_FULL);
    }
    if (err == ESP_OK) {
        err = uart_set_pin(LINK_UART, UART_PIN_NO_CHANGE, PIN_RX, UART_PIN_NO_CHANGE,
                           UART_PIN_NO_CHANGE);
    }
    if (err == ESP_OK) {
        /* idle high while nothing is connected, instead of a floating input */
        err = gpio_pullup_en(PIN_RX);
    }
    uart_tx_enable(false);
    return err;
}

static void uart_write(const uint8_t *data, size_t len)
{
    uart_write_bytes(LINK_UART, data, len);
}

/* Wait for the first byte only, then take what has arrived: uart_read_bytes() alone
 * would wait for all `cap` bytes, holding a record back until the timeout. */
static size_t uart_read(uint8_t *buf, size_t cap, TickType_t wait)
{
    if (cap == 0 || uart_read_bytes(LINK_UART, buf, 1, wait) != 1) {
        return 0;
    }
    size_t avail = 0;
    uart_get_buffered_data_len(LINK_UART, &avail);
    if (avail > cap - 1) {
        avail = cap - 1;
    }
    const int n = avail ? uart_read_bytes(LINK_UART, buf + 1, avail, 0) : 0;
    return 1 + (n > 0 ? (size_t)n : 0);
}

const fpga_transport_t fpga_transport_uart = {
    .name = "uart",
    .init = uart_init,
    .write = uart_write,
    .read = uart_read,
    .tx_enable = uart_tx_enable,
};
