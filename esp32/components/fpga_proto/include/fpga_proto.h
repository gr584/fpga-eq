/* The FPGA board core's UART protocol, as host/selftest_proto.py (the reference) and
 * docs/uart-link.md (#commands, #record-format) define it. Plain C, no ESP-IDF: also
 * built for the PC (host tests).
 *
 * Host -> FPGA: 7-byte commands  5A cmd d0 d1 d2 d3 chk,  chk = ~(cmd + d0 + .. + d3).
 * FPGA -> host: packets  A5 5A type seq len payload[len] crc_hi crc_lo,  CRC-16/CCITT-FALSE
 * over type..payload. The only type is the status record (type 'T', len 100, format 6;
 * payload byte 0 is the format version).
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define FPGA_CMD_LEN        7
#define FPGA_CMD_SYNC       0x5A
#define FPGA_T_STATUS       0x54
#define FPGA_STATUS_LEN     100
#define FPGA_STATUS_VERSION 6
#define FPGA_STATUS_LEN_MAX 200     /* longer 'T' packets are garbage, not another format */
#define FPGA_PACKET_LEN     (5 + FPGA_STATUS_LEN + 2)

/* Status byte 55 b3, the EQ's kind: 1 = the Cmod A7's (rtl/eq/), the only EQ. */
enum { FPGA_EQ_KIND_A7 = 1 };
/* Inputs ('I'): 1 = optical (Pmod JA-1), 2 = coax (DIP pin 21), 3 = test generator. */
enum { FPGA_INPUT_JA1 = 1, FPGA_INPUT_DIP21 = 2, FPGA_INPUT_GEN = 3 };

/* The board sensors in a status record (cmoda7/rtl/cmoda7_sensors.vhd); the fields of
 * selftest_proto.Sensors. */
typedef struct {
    bool present;               /* false: the board has none, the rest is 0 */
    bool xadc_ok;               /* XADC results have been read */
    bool count_ok;              /* a counting gate has completed */
    bool pll_locked;
    uint8_t gate_log2;          /* the gate: 2^n system clock cycles */
    uint16_t raw[6];            /* XADC result registers (12-bit code in bits 15..4):
                                   temperature, VCCINT, VCCAUX, VCCBRAM, DIP 15, DIP 16 */
    uint32_t count;             /* cycles of the board's 12 MHz in the gate */
    uint32_t build_id;          /* build identifier, see fpga_build_name() */
    uint32_t uptime_s;          /* since configuration */
    uint32_t since_reset_s;     /* since the design's last reset (a lock loss) */
    uint32_t pll_losses;        /* PLL lock losses since configuration */
    uint32_t wd_resets;         /* watchdog resets of the PLL since configuration */
} fpga_sensors_t;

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
    uint8_t cmd_ok, cmd_bad;
    uint32_t clk_hz;
    uint8_t input_sel;          /* FPGA_INPUT_* */
    bool act1, act2;            /* activity on input 1 (optical, JA-1) / 2 (coax, DIP 21) */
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
    bool eq_change;             /* a crossfaded change is pending or running */
    fpga_sensors_t sensors;
} fpga_status_t;

enum { FPGA_SENS_TEMP, FPGA_SENS_VCCINT, FPGA_SENS_VCCAUX, FPGA_SENS_VCCBRAM,
       FPGA_SENS_DIP15, FPGA_SENS_DIP16 };

/* The Cmod A7's divider in front of the XADC on DIP pins 15 and 16 (2.32 k over 1 k). */
#define FPGA_DIP_AIN_DIVIDER 3.32
#define FPGA_OSC_NOMINAL_HZ  50000000.0   /* X501 */
#define FPGA_REF_NOMINAL_HZ  12000000.0   /* the board's 12 MHz (the FT2232HQ's) */

/* Conversions as selftest_proto.Sensors (AMD UG480): */
double fpga_sens_temp_c(const fpga_sensors_t *s);
/* VCCINT, VCCAUX or VCCBRAM in volts (FPGA_SENS_VCC*). */
double fpga_sens_supply_v(const fpga_sensors_t *s, int which);
/* The voltage on DIP pin 15 or 16, through the board's divider; a pin at or above
 * 3.32 V reads as full scale (fpga_sens_full_scale). */
double fpga_sens_dip_v(const fpga_sensors_t *s, int pin);
bool fpga_sens_full_scale(const fpga_sensors_t *s, int pin);
/* X501's frequency, given the status record's nominal system clock clk_hz, with the
 * 12 MHz as the reference; 0 if not measured. */
double fpga_sens_osc_hz(const fpga_sensors_t *s, uint32_t clk_hz);
/* The 12 MHz measured against the nominal system clock; 0 if not measured. */
double fpga_sens_ref_hz(const fpga_sensors_t *s, uint32_t clk_hz);

/* The git commit in a build identifier (cmoda7/build.sh writes it into the bitstream):
 * bits 27..0 = the hash's first 7 hex digits, bits 31..28 = 0xC clean, 0xD built with
 * uncommitted changes. Written as git describe does: "0ec0e0e", "0ec0e0e-dirty". False
 * (and an empty string) if there is none. */
#define FPGA_BUILD_NAME_MAX 14
bool fpga_build_name(char out[FPGA_BUILD_NAME_MAX], uint32_t build_id);

/* Rate code -> Hz (0 for off or unknown). */
uint32_t fpga_rate_hz(uint8_t code);

/* CRC-16/CCITT-FALSE: poly 0x1021, start with crc = 0xFFFF. */
uint16_t fpga_crc16(const uint8_t *data, size_t len, uint16_t crc);

/* zlib's CRC-32, chainable as zlib's crc32(): start with crc = 0. */
uint32_t fpga_crc32(uint32_t crc, const uint8_t *data, size_t len);

/* The 'X' value of an EQ upload: CRC-32 of the words as little-endian bytes. */
uint32_t fpga_eq_crc(const uint32_t *words, size_t n);

/* Words in one EQ upload: 2^(stage_log2 + 5) for FPGA_EQ_KIND_A7 (two words per 48-bit
 * coefficient); 0 for any other kind, which no upload may go to. */
size_t fpga_eq_bank_words(uint8_t kind, uint8_t stage_log2);

/* Build a command frame. */
void fpga_cmd_frame(uint8_t out[FPGA_CMD_LEN], char cmd, uint32_t value);

/* Check a command frame (sync and checksum) and decode it; false if it is bad. */
bool fpga_cmd_decode(const uint8_t in[FPGA_CMD_LEN], char *cmd, uint32_t *value);

/* Decode a status payload of format FPGA_STATUS_VERSION, FPGA_STATUS_LEN bytes. */
void fpga_status_decode(fpga_status_t *st, uint8_t seq, const uint8_t payload[FPGA_STATUS_LEN]);

/* Encode a status record as a whole packet. */
void fpga_status_packet(uint8_t out[FPGA_PACKET_LEN], const fpga_status_t *st);

/* Incremental packet parser with resynchronisation (selftest_proto.Parser). */
typedef struct {
    uint8_t buf[2 * (5 + FPGA_STATUS_LEN_MAX + 2)];
    size_t n;
    uint32_t bytes, packets, crc_errors, skipped;
    uint32_t wrong_format;      /* records with a good CRC, but another length or version */
    bool synced;                /* a valid packet has been seen */
} fpga_parser_t;

/* Called for each valid status record; `packet` is the whole packet (sync to CRC). */
typedef void (*fpga_status_cb)(const fpga_status_t *st, const uint8_t packet[FPGA_PACKET_LEN],
                               void *ctx);

void fpga_parser_init(fpga_parser_t *p);
void fpga_parser_feed(fpga_parser_t *p, const uint8_t *data, size_t len, fpga_status_cb cb,
                      void *ctx);
