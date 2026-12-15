/* The link to the FPGA (docs/control-design.md section 3): sends commands, parses the
 * status records and sensor packets and keeps the latest of each. Runs over the UART or
 * the mock FPGA. */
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
    uint32_t wrong_version;     /* records of another format version than 5 */
    uint32_t sensor_packets;    /* valid sensor packets received */
} fpga_link_stats_t;

void fpga_link_start(void);

/* The latest status record; false if none has arrived yet. age_ms (may be NULL): how
 * long ago it arrived. */
bool fpga_link_status(fpga_status_t *st, uint32_t *age_ms);

void fpga_link_stats(fpga_link_stats_t *stats);

/* The latest sensor packet; false if none has arrived yet. age_ms (may be NULL): how
 * long ago it arrived. */
bool fpga_link_sensors(fpga_sensors_t *s, uint32_t *age_ms);

/* The latest sensor packet as received and decoded, for the debug API. Returns its
 * length, 0 if there is none. */
size_t fpga_link_last_sensor_packet(uint8_t buf[FPGA_SENSORS_PACKET], fpga_sensors_t *s);

/* Ask for a fresh sensor packet ('V') if the latest is older than max_age_ms and no
 * 'V' went out in that time, and wait up to timeout_ms for it. Only if the latest
 * status record says the board is a Cmod A7 (the board with sensors; the MAX1000
 * rejects 'V'), and only if no command sequence is running (then it does nothing). */
void fpga_link_refresh_sensors(uint32_t max_age_ms, uint32_t timeout_ms);

/* The latest record as received (sync to CRC) and decoded, for the debug API. Returns
 * its length, 0 if there is none. */
size_t fpga_link_last_packet(uint8_t buf[FPGA_PACKET_MAX], fpga_status_t *st);

/* The last command frames sent, oldest first; returns how many (at most `max`). */
size_t fpga_link_last_commands(uint8_t frames[][FPGA_CMD_LEN], size_t max);

typedef bool (*fpga_check_fn)(const fpga_status_t *st, void *arg);

/* Send the commands cmds[i] with values[i], then 'T', and wait up to timeout_ms for a
 * record newer than the commands that passes `check` (NULL: the record answering the
 * 'T'). One sequence at a time. Returns ESP_OK; ESP_ERR_TIMEOUT if no record came;
 * ESP_FAIL if records came but none passed. out (may be NULL): the last record seen. */
esp_err_t fpga_link_exec(const char *cmds, const uint32_t *values, size_t n,
                         fpga_check_fn check, void *arg, uint32_t timeout_ms,
                         fpga_status_t *out);
