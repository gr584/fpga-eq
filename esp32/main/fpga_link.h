/* The link to the FPGA (docs/control-design.md section 3): sends commands, parses the
 * status records and keeps the latest. Runs over the UART or the mock FPGA. */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "esp_err.h"
#include "fpga_proto.h"

typedef struct {
    const char *transport;      /* "uart" or "mock" */
    uint32_t records;           /* valid status records received */
    uint32_t crc_errors;        /* packets with a bad CRC after the first good one */
    uint32_t skipped;           /* bytes discarded while searching for a packet */
    uint32_t bytes;
    uint32_t wrong_format;      /* records of another format than this firmware's */
} fpga_link_stats_t;

void fpga_link_start(void);

/* The latest status record; false if none has arrived yet. age_ms (may be NULL): how
 * long ago it arrived. */
bool fpga_link_status(fpga_status_t *st, uint32_t *age_ms);

void fpga_link_stats(fpga_link_stats_t *stats);

/* The latest record as received (sync to CRC) and decoded, for the debug API; false if
 * none has arrived yet. */
bool fpga_link_last_packet(uint8_t buf[FPGA_PACKET_LEN], fpga_status_t *st);

/* The last command frames sent, oldest first; returns how many (at most `max`). */
size_t fpga_link_last_commands(uint8_t frames[][FPGA_CMD_LEN], size_t max);

/* Drive the output to the FPGA, or let its pin float (monitor). It starts off; while it is off,
 * no command is sent, and one under way ends. */
void fpga_link_tx_enable(bool on);

#define FPGA_ERR_NOT_READY ESP_ERR_INVALID_STATE    /* the output is off: nothing was sent */
#define FPGA_ERR_CUT_OFF   ESP_ERR_NOT_FINISHED     /* it went off meanwhile: the FPGA has lost
                                                       its lock, and with it all settings */

typedef bool (*fpga_check_fn)(const fpga_status_t *st, void *arg);

/* Send the commands cmds[i] with values[i], then 'T', and wait up to timeout_ms for a
 * record newer than the commands that passes `check` (NULL: the record answering the
 * 'T'). One sequence at a time. Returns ESP_OK; ESP_ERR_TIMEOUT if no record came;
 * ESP_FAIL if records came but none passed; FPGA_ERR_NOT_READY; FPGA_ERR_CUT_OFF. out (may be NULL): the last record seen. */
esp_err_t fpga_link_exec(const char *cmds, const uint32_t *values, size_t n,
                         fpga_check_fn check, void *arg, uint32_t timeout_ms,
                         fpga_status_t *out);

/* The same with commands made one by one, for uploads too long for the memory: next() gives the
 * next one, or false at the end. No other command goes out meanwhile. */
typedef bool (*fpga_next_fn)(char *cmd, uint32_t *value, void *ctx);
esp_err_t fpga_link_exec_from(fpga_next_fn next, void *ctx,
                              fpga_check_fn check, void *arg, uint32_t timeout_ms,
                              fpga_status_t *out);
