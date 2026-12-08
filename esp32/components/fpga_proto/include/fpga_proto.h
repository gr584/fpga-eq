/* The FPGA board core's UART protocol, as max1000/host/selftest_proto.py (the reference)
 * and max1000/README.md "Commands" / "Record format" define it. Plain C, no ESP-IDF:
 * also built for the PC (host tests).
 *
 * Host -> FPGA: 7-byte commands  5A cmd d0 d1 d2 d3 chk,  chk = ~(cmd + d0 + .. + d3).
 * FPGA -> host: packets  A5 5A type seq len payload[len] crc_hi crc_lo,  CRC-16/CCITT-FALSE
 * over type..payload; only status records (type 'T', len 63, format version 5).
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define FPGA_CMD_LEN        7
#define FPGA_CMD_SYNC       0x5A
#define FPGA_T_STATUS       0x54
#define FPGA_STATUS_LEN     63      /* format version 5 */
#define FPGA_STATUS_VERSION 5
#define FPGA_PACKET_MAX     (5 + FPGA_STATUS_LEN + 2)

enum { FPGA_EQ_KIND_M10 = 0, FPGA_EQ_KIND_A7 = 1 };
enum { FPGA_INPUT_ROW1 = 1, FPGA_INPUT_ROW2 = 2, FPGA_INPUT_GEN = 3 };

/* One status record; the fields of selftest_proto.Status. */
typedef struct {
    uint8_t seq;
    bool rx_locked, track_locked, muted, src_on;
    bool requested;             /* this record answers a 'T' command */
    uint8_t rx_rate, src_rate;  /* rate codes: 0 off, 1..5 = 32 / 44.1 / 48 / 88.2 / 96 kHz */
    uint32_t period;            /* tracker input period, clocks * 2^16 */
    uint16_t parity_err, frame_err, rx_unlocks, track_unlocks;
    uint8_t frames_p1, frames_p2; /* good command frames from port 1 (USB) / 2 (XIAO) */
    uint64_t cs;                /* received channel status bits 0..39 */
    uint32_t ui_inc;
    uint16_t k_a, k_b;
    uint32_t out_count;
    uint8_t cmd_ok, cmd_bad, status_drops, fifo_ovf, version;
    uint32_t clk_hz;
    uint8_t input_sel;          /* FPGA_INPUT_* */
    bool act1, act2;            /* activity on J6 row 1 / row 2 */
    uint8_t wave;
    bool route_a, route_b;
    uint8_t atten;
    uint32_t f_inc, sw_step;
    uint16_t sw_lo, sw_hi;
    uint8_t sw_count;
    bool eq_bypass;
    uint8_t eq_bank;
    bool eq_open;               /* an EQ upload is open */
    uint32_t eq_crc;            /* CRC-32 of the active bank's upload (0: none since reset) */
    uint8_t eq_commits;
    uint8_t eq_stage_log2;      /* log2 of the biquads per channel */
    uint8_t eq_kind;            /* FPGA_EQ_KIND_* */
    bool eq_change;             /* a crossfaded change is pending or running (Cmod A7) */
} fpga_status_t;

/* Rate code -> Hz (0 for off or unknown). */
uint32_t fpga_rate_hz(uint8_t code);

/* CRC-16/CCITT-FALSE: poly 0x1021, start with crc = 0xFFFF. */
uint16_t fpga_crc16(const uint8_t *data, size_t len, uint16_t crc);

/* zlib's CRC-32, chainable as zlib's crc32(): start with crc = 0. */
uint32_t fpga_crc32(uint32_t crc, const uint8_t *data, size_t len);

/* The 'X' value of an EQ upload: CRC-32 of the words as little-endian bytes. */
uint32_t fpga_eq_crc(const uint32_t *words, size_t n);

/* Words in one EQ upload: 2^(stage_log2 + 4) on the MAX1000, 2^(stage_log2 + 5) on the
 * Cmod A7 (two words per 48-bit coefficient). */
size_t fpga_eq_bank_words(uint8_t kind, uint8_t stage_log2);

/* Build a command frame. */
void fpga_cmd_frame(uint8_t out[FPGA_CMD_LEN], char cmd, uint32_t value);

/* Check a command frame (sync and checksum) and decode it; false if it is bad. */
bool fpga_cmd_decode(const uint8_t in[FPGA_CMD_LEN], char *cmd, uint32_t *value);

/* Decode a status payload. Shorter, older payloads (62, 57, 42 bytes) decode as in
 * selftest_proto: missing bytes read as 0, and without byte 62 the EQ is the MAX1000's
 * with 16 biquads. The caller checks st->version. */
void fpga_status_decode(fpga_status_t *st, uint8_t seq, const uint8_t *payload, size_t len);

/* Encode a status record (format 5) as a whole packet: FPGA_PACKET_MAX bytes. */
void fpga_status_packet(uint8_t out[FPGA_PACKET_MAX], const fpga_status_t *st);

/* Incremental packet parser with resynchronisation (selftest_proto.Parser). */
typedef struct {
    uint8_t buf[2 * FPGA_PACKET_MAX];
    size_t n;
    uint32_t bytes, packets, crc_errors, skipped;
    bool synced;                /* a valid packet has been seen */
} fpga_parser_t;

/* Called for each valid status record; `packet` is the whole packet (sync to CRC). */
typedef void (*fpga_status_cb)(const fpga_status_t *st, const uint8_t *packet, size_t len,
                               void *ctx);

void fpga_parser_init(fpga_parser_t *p);
void fpga_parser_feed(fpga_parser_t *p, const uint8_t *data, size_t len, fpga_status_cb cb,
                      void *ctx);
