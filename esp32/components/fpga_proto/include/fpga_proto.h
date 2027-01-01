/* The FPGA board core's UART protocol, as host/selftest_proto.py (the reference) and
 * docs/uart-link.md (#commands, #record-format) define it. Plain C, no ESP-IDF: also
 * built for the PC (host tests).
 *
 * Host -> FPGA: 7-byte commands  5A cmd d0 d1 d2 d3 chk,  chk = ~(cmd + d0 + .. + d3).
 * FPGA -> host: packets  A5 5A type seq len payload[len] crc_hi crc_lo,  CRC-16/CCITT-FALSE
 * over type..payload. The only type is the status record (type 'T', len 232, format 12;
 * payload byte 0 is the format version).
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define FPGA_CMD_LEN        7
#define FPGA_CMD_SYNC       0x5A
#define FPGA_T_STATUS       0x54
#define FPGA_STATUS_LEN     232
#define FPGA_STATUS_VERSION 12
#define FPGA_STATUS_LEN_MAX 255     /* what the length byte can say, in any format */
#define FPGA_PACKET_LEN     (5 + FPGA_STATUS_LEN + 2)

/* Status byte 75 b3, the EQ's kind: 1 = the Cmod A7's (rtl/eq/), the only EQ. */
enum { FPGA_EQ_KIND_A7 = 1 };
/* Inputs ('I'): 1 = optical, 2 = coax, 3 = test generator. */
enum { FPGA_INPUT_OPTICAL = 1, FPGA_INPUT_COAX = 2, FPGA_INPUT_GEN = 3 };
/* What the output plays ('Y'): the FIR and the IIR EQ, the delayed input (the bypass, the only
 * one before the first commit after a reset), or the FIR alone. */
enum { FPGA_TAP_CHAIN, FPGA_TAP_DRY, FPGA_TAP_FIR };
/* What feeds the IIR EQ: a FIR bank or the delayed input. */
enum { FPGA_SRC_F0 = 1, FPGA_SRC_F1, FPGA_SRC_DLY };

/* The rails with a window of readings, in record order (selftest_proto.RAILS). */
enum { FPGA_RAIL_DIP15, FPGA_RAIL_VCCINT, FPGA_RAIL_VCCAUX, FPGA_RAIL_VCCBRAM, FPGA_RAILS };

/* One loss of the PLL's lock, as the FPGA stored it (rtl/common/lock_monitor.vhd);
 * selftest_proto.LockLoss. */
typedef struct {
    uint32_t id;                /* counted from 1 since configuration; 0: an empty slot */
    uint32_t uptime_s;          /* fpga_sensors_t.uptime_s when the lock went */
    uint32_t tick;              /* CFGMCLK cycles since configuration, mod 2^32: the exact time
                                   between losses close together */
    uint32_t cycles;            /* time unlocked, CFGMCLK cycles, 1 to 3 too long */
    uint16_t wd_resets;         /* watchdog resets during it */
    bool test;                  /* made by a 'B' command */
} fpga_loss_t;

/* The board sensors in a status record (cmoda7/rtl/cmoda7_sensors.vhd); the fields of
 * selftest_proto.Sensors. Readings are XADC result registers, 65536 = full scale. */
typedef struct {
    bool present;               /* false: the board has none, the rest is 0 */
    bool xadc_ok;               /* XADC results have been read since the last reset */
    bool count_ok;              /* the two clock counts are valid */
    uint8_t gate_log2;          /* the counting gate: 2^n system clock cycles */
    uint16_t temp_raw;          /* temperature, DIP pin 16: the latest reading */
    uint16_t dip16_raw;
    uint16_t lock_tests;        /* 'B' commands since configuration */
    uint16_t readings;          /* of each rail since the record before */
    struct {
        uint16_t lo, hi;        /* the lowest and highest of them */
        uint32_t sum;
    } win[FPGA_RAILS];
    uint32_t ref_count;         /* cycles in the gate: the board's 12 MHz */
    uint32_t mon_count;         /* CFGMCLK, the clock of the watchdog and the lock monitor */
    uint32_t build_id;          /* build identifier, see fpga_build_name() */
    uint32_t uptime_s;          /* since configuration */
    uint32_t since_reset_s;     /* since the design's last reset (a lock loss) */
    uint32_t pll_losses;        /* PLL lock losses since configuration */
    uint32_t wd_resets;         /* watchdog resets of the PLL since configuration */
    uint32_t max_out;           /* time unlocked at the longest loss, CFGMCLK cycles */
    fpga_loss_t loss;           /* one of the last 32 losses (fpga_loss_log_t) */
} fpga_sensors_t;

/* One status record; the fields of selftest_proto.Status. */
typedef struct {
    uint8_t seq;
    bool rx_locked, track_locked, muted, src_on;
    bool requested;             /* this record answers a 'T' command */
    bool mute;                  /* the user's mute ('M'); `muted` is the automatic one */
    bool mute_fade;             /* its fade runs */
    bool mute_reset;            /* it is the reset's: muted since then, no 'M' yet */
    bool late;                  /* a late sample of the resampler was seen ('C' clears it) */
    uint8_t rx_rate, src_rate;  /* rate codes: 0 off, 1..5 = 32 / 44.1 / 48 / 88.2 / 96 kHz */
    uint32_t period;            /* tracker input period, clocks * 2^16 */
    uint32_t parity_err, frame_err, rx_unlocks, track_unlocks;
    uint32_t frames_p1, frames_p2; /* good command frames from port 1 (USB) / 2 (XIAO) */
    uint64_t cs;                /* received channel status bits 0..39 */
    uint32_t ui_inc;
    uint16_t k_a, k_b;
    uint32_t out_count;
    uint32_t cmd_ok, cmd_bad;   /* commands accepted, rejected (bad checksums too) */
    uint32_t clk_hz;
    uint8_t input_sel;          /* FPGA_INPUT_* */
    bool act1, act2;            /* activity on input 1 (optical) / 2 (coax) */
    bool opt_off;               /* the optical output is idle (dark): auto idle, and no lock for a minute */
    bool auto_idle;             /* auto idle is on ('i') */
    uint8_t wave;
    bool route_a, route_b;
    uint8_t atten;
    uint32_t f_inc, sw_step;
    uint16_t sw_lo, sw_hi;
    uint8_t sw_count;
    uint8_t tap;                /* FPGA_TAP_* */
    uint8_t eq_bank;            /* the active slot */
    bool eq_open;               /* an EQ upload is open */
    uint32_t slot_crc[2];       /* CRC-32 of each slot's EQ upload (0: empty) */
    uint32_t eq_commits;
    uint8_t eq_stage_log2;      /* log2 of the biquads per channel */
    uint8_t eq_kind;            /* FPGA_EQ_KIND_* */
    bool eq_change;             /* a crossfaded change is pending or running */
    uint8_t src;                /* FPGA_SRC_* */
    bool fir_open;              /* a FIR upload is open */
    bool fir_valid[2];          /* F0, F1 hold a sealed filter */
    uint8_t fir_bank;           /* the bank of the open or last FIR upload */
    uint8_t latency;            /* output periods from a sample's tick to its output, without D */
    uint16_t fir_taps;          /* per channel; 0: no FIR */
    uint16_t d_a, d_b;          /* the path's delays, samples */
    uint32_t fir_crc[2];        /* CRC-32 that sealed F0, F1 (0: invalid) */
    uint32_t fir_seals;         /* FIR seals accepted */
    uint32_t in_peak[2];        /* peak |sample| of A, B since the last record, 0..2^23: before */
    uint32_t out_peak[2];       /* the FIR; after the EQ, before the mute */
    uint32_t out_sat;           /* samples with a saturated output */
    uint32_t node_sat;          /* samples with a saturated node in a bank in use */
    uint16_t gen_gap;           /* the generator's gap ('P') and measurement sequence ('O') */
    uint8_t seq_seg;
    bool seq_run, seq_loud;
    uint8_t seq_count;
    uint16_t seq_pattern;
    fpga_sensors_t sensors;
} fpga_status_t;

/* The FPGA's last 32 lock losses, put together from the records: each carries one, the latest in
 * the first record after a reset, then the one before it, round and round. Number n is in slot
 * n mod 32, as in the FPGA. The twin of selftest_proto.LossLog. All zeros: empty. */
#define FPGA_LOSSES 32
typedef struct {
    fpga_loss_t slot[FPGA_LOSSES];
} fpga_loss_log_t;

typedef enum {
    FPGA_LOSS_NONE,             /* nothing new: an empty slot, or known already */
    FPGA_LOSS_NEW,              /* taken */
    FPGA_LOSS_CONFLICT,         /* not taken, it contradicts what is known: the FPGA was
                                   configured again, so clear the log and add it again */
} fpga_loss_result_t;
fpga_loss_result_t fpga_loss_log_add(fpga_loss_log_t *log, const fpga_sensors_t *s);

/* The Cmod A7's divider in front of the XADC on DIP pins 15 and 16 (2.32 k over 1 k). */
#define FPGA_DIP_AIN_DIVIDER 3.32
#define FPGA_REF_NOMINAL_HZ  12000000.0   /* the board's 12 MHz (the FT2232HQ's) */
#define FPGA_FULL_SCALE      0xFFF0       /* a reading of 4095: at or above the range's end */

/* The rails' readings over one record or several. */
typedef struct {
    uint32_t n;
    struct {
        uint16_t lo, hi;
        uint64_t sum;
    } rail[FPGA_RAILS];
} fpga_window_t;

/* An empty window has n = 0. */
void fpga_window_clear(fpga_window_t *w);
void fpga_window_add(fpga_window_t *w, const fpga_sensors_t *s);

/* A rail over a window in volts; false if the window is empty. full_scale: a reading
 * reached the end of the range, so hi and avg may be too low. */
typedef struct {
    double lo, avg, hi;
    bool full_scale;
} fpga_reading_t;
bool fpga_window_rail(const fpga_window_t *w, int rail, fpga_reading_t *r);

/* Conversions as selftest_proto.Sensors (AMD UG480): */
double fpga_sens_temp_c(const fpga_sensors_t *s);
double fpga_sens_dip16_v(const fpga_sensors_t *s);
/* The board's 12 MHz measured against X501 (the nominal system clock clk_hz, from the
 * status record), and CFGMCLK; 0 if not measured or not running. */
double fpga_sens_ref_hz(const fpga_sensors_t *s, uint32_t clk_hz);
double fpga_sens_mon_hz(const fpga_sensors_t *s, uint32_t clk_hz);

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

/* A checksum written as 8 hex digits; false: it is not that. */
bool fpga_crc_from_hex(const char *text, uint32_t *crc);

/* The 'X' value of an EQ upload: CRC-32 of the words as little-endian bytes. */
uint32_t fpga_eq_crc(const uint32_t *words, size_t n);

/* Words in one EQ upload: 2^(stage_log2 + 5) for FPGA_EQ_KIND_A7 (two words per 48-bit
 * coefficient); 0 for any other kind, which no upload may go to. */
size_t fpga_eq_bank_words(uint8_t kind, uint8_t stage_log2);

/* The words of a FIR upload ('J') as they pass by: their checksums and the taps' absolute sums
 * (docs/eq-fir-design.md section 7: 18-bit taps, LSB first, channel A's 8,192, then B's). */
#define FPGA_FIR_TAPS  8192             /* per channel */
#define FPGA_FIR_WORDS 9216
typedef struct {
    size_t words;
    uint32_t crc;               /* of the words alone */
    uint32_t bank_crc[2];       /* with the 'H' word of bank F0, F1 first: the 'Z' value */
    uint64_t acc;               /* bits not used yet */
    int bits;
    uint32_t tap;               /* taps complete */
    uint32_t sum[2];            /* of |tap|, per channel */
} fpga_fir_scan_t;
void fpga_fir_scan_init(fpga_fir_scan_t *s);
void fpga_fir_scan_add(fpga_fir_scan_t *s, const uint32_t *words, size_t n);
/* Why the FPGA would refuse to seal them; NULL: it takes them. */
const char *fpga_fir_scan_problem(const fpga_fir_scan_t *s);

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
