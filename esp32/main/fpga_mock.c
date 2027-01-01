/* Mock FPGA (docs/control-design.md section 5): answers the link in software, byte for
 * byte, as the Cmod A7 would, so the firmware and the web page work with the XIAO alone.
 * It takes the command frames the board core takes (docs/uart-link.md#commands), keeps
 * the state a status record reports, and sends records every 21 ms and after each 'T'.
 *
 * Simulated: inputs 1 (optical) and 2 (coax) have nothing connected (no activity,
 * unlocked, muted); input 3, the test generator, locks at its rate, and selecting it
 * silences the generator. A measurement sequence ends when its time is over; the FPGA's limit
 * of 5.8 minutes without a generator command is not simulated. The clock is clock
 * plan D's 90.625 MHz; the EQ is the Cmod A7's (32 biquads, 1024-word uploads, and A, X,
 * Y rejected while a crossfaded change runs, here for 100 ms). Uploads are checked as the
 * FPGA checks them: whole bank, then the CRC-32 in 'X'; the first one after a reset must clear,
 * and only then can the bypass (the dry tap) go off. Two slots as in the FPGA (docs/filter-sets.md): load only,
 * 'V', and what empties the spare one; a load only is taken at once, and a switch right after it waits as long as
 * the slot's warm-up. After a reset the output is muted until the
 * first 'M', as the FPGA's. Auto idle ('i') as in the FPGA. FIR uploads (H, J, Z) are checked as the FPGA checks them, and an EQ
 * can name a valid bank as its source. The board sensors in the records
 * are plausible fixed readings and an uptime counted from the XIAO's start. 'B' (the lock
 * test) counts a loss as long as it asks for plus the PLL's own time, and resets the
 * settings; the records do not pause. Each record carries one of the last 32
 * losses, as the FPGA's do.
 */
#include "fpga_transport.h"

#include <math.h>
#include <string.h>

#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/semphr.h"
#include "freertos/stream_buffer.h"
#include "fpga_proto.h"

#define CLK_HZ_A7        90625000u  /* the Cmod A7's (clock plan D) */
#define GATE_LOG2_A7     26         /* cmoda7_sensors' gate: 2^26 clocks */
#define RECORD_OUTPUTS   1024       /* a record every so many outputs at 48 kHz */
#define RECORD_PERIOD_US 21333
#define READINGS         105        /* of each rail per record */
#define OUT_BUF          (4 * FPGA_PACKET_LEN)
#define CHANGE_US        100000     /* how long a change runs here */
#define WAVE_SILENCE     5          /* 'W' */
#ifndef MOCK_IDLE_US
#define MOCK_IDLE_US     60000000   /* auto idle: without lock for so long */
#endif
#define WAVE_SEQUENCE    7
#define SEQ_ATTEN        6          /* least 'L' of a sequence that is not loud */
#define PATH_WORD        12         /* an upload's word with the source in bits 17..16: low half of
                                     * channel A's stage 0, k = 6 */

static const char *TAG = "fpga_mock";

static SemaphoreHandle_t s_lock;
static StreamBufferHandle_t s_out;
static fpga_status_t s_st;           /* what the next record reports */
static size_t s_bank_words;
static int64_t s_keep_us;           /* when the optical output last had a reason to be on */
static struct {
    bool open;
    bool clear;
    bool load;                      /* load only */
    uint16_t warm;
    size_t ptr;
    uint32_t crc;
    uint8_t src;                    /* the image's path */
    uint16_t d[2];
} s_up;
static struct {
    bool open;
    uint8_t bank;
    fpga_fir_scan_t scan;
} s_fir;
static uint8_t s_src_before;         /* the path before the change that runs */
static struct {
    uint8_t src;                    /* what record bytes 88 on show of the active one */
    uint16_t d[2];
} s_slot[2];                         /* the EQ banks' paths */
static int64_t s_settled;            /* the spare slot's filters have run for their warm-up */
static int64_t s_change_until;
static int64_t s_reset_us;           /* the last reset */
static int64_t s_seq_until;          /* the end of the measurement sequence */
static fpga_loss_log_t s_losses;     /* the FPGA's slots, and the one in the next record */
static uint32_t s_loss_ptr;
static uint8_t s_frame[FPGA_CMD_LEN];
static size_t s_frame_n;

/* IEC 60958-3 consumer fs code (channel-status bits 24..27) per rate code */
static const uint8_t CS_FS[] = {0, 0x3, 0x0, 0x2, 0x8, 0xA};

static void set_rate(uint8_t code)
{
    s_st.src_rate = code;
    const double fs = fpga_rate_hz(code);
    s_st.ui_inc = (uint32_t)(fs * 128.0 / s_st.clk_hz * 4294967296.0 + 0.5);
}

static bool changing(void)
{
    return esp_timer_get_time() < s_change_until;
}

static bool seq_runs(void)
{
    if (s_st.wave == WAVE_SEQUENCE && esp_timer_get_time() >= s_seq_until) {
        s_st.wave = WAVE_SILENCE;
    }
    return s_st.wave == WAVE_SEQUENCE;
}

/* 'W' 7: gaps before, between and after the sweeps of the pattern */
static void seq_start(void)
{
    uint32_t n = 0;
    while (n < 8 && (s_st.seq_pattern >> 2 * n & 3)) n++;
    const double sweep = s_st.sw_step
        ? (double)(s_st.sw_hi - s_st.sw_lo) * (1 << 24) / s_st.sw_step + 256 : 0;
    const double frames = (n + 1) * 64.0 * s_st.gen_gap + n * sweep;
    s_seq_until = esp_timer_get_time() + (int64_t)(frames / 48000 * 1e6);
    s_st.seq_seg = (uint8_t)(n - 1);
    s_st.seq_count++;
    s_st.sw_count += n;
}

/* The fields that follow from the input and the source, as the hardware would show. */
static void update_signal(void)
{
    const bool gen = s_st.input_sel == FPGA_INPUT_GEN && s_st.src_rate != 0;
    s_st.seq_run = seq_runs();
    s_st.src_on = s_st.src_rate != 0;
    s_st.rx_locked = gen;
    s_st.track_locked = gen;
    s_st.muted = !gen;
    s_st.rx_rate = gen ? s_st.src_rate : 0;
    s_st.cs = gen ? (uint64_t)CS_FS[s_st.src_rate] << 24 : 0;
    if (gen && s_st.ui_inc) {
        /* clocks per tracker input sample; 88.2 and 96 kHz pass the 2:1 decimator */
        const double per = 128.0 * 4294967296.0 / s_st.ui_inc * (s_st.src_rate >= 4 ? 2 : 1);
        s_st.period = (uint32_t)(per * 65536.0 + 0.5);
    } else {
        s_st.period = 0;
    }
    /* every waveform as if it were a sine of -1 dBFS; the EQ changes nothing here */
    const double peak = gen && s_st.wave != WAVE_SILENCE ? 7476354 * pow(10, -s_st.atten / 20.0) : 0;
    s_st.in_peak[0] = s_st.out_peak[0] = s_st.route_a ? (uint32_t)peak : 0;
    s_st.in_peak[1] = s_st.out_peak[1] = s_st.route_b ? (uint32_t)peak : 0;
    s_st.eq_change = changing();
    if (!s_st.auto_idle || s_st.rx_locked) s_keep_us = esp_timer_get_time();
    s_st.opt_off = esp_timer_get_time() - s_keep_us >= MOCK_IDLE_US;
    s_st.sensors.uptime_s = (uint32_t)(esp_timer_get_time() / 1000000);
    s_st.sensors.since_reset_s = (uint32_t)((esp_timer_get_time() - s_reset_us) / 1000000);
}

/* Queue a record. seq counts it even if the reader is too slow and it does not fit. */
static void emit(bool requested)
{
    update_signal();
    s_st.requested = requested;
    s_st.sensors.loss = s_losses.slot[s_loss_ptr];
    s_loss_ptr = (s_loss_ptr - 1) % FPGA_LOSSES;
    uint8_t pkt[FPGA_PACKET_LEN];
    fpga_status_packet(pkt, &s_st);
    s_st.seq++;
    if (xStreamBufferSpacesAvailable(s_out) >= sizeof pkt) {
        xStreamBufferSend(s_out, pkt, sizeof pkt, 0);
    }
}

/* XADC result register for a code (12 bits in bits 15..4) */
static uint16_t xadc(double code)
{
    return (uint16_t)((unsigned)(code + 0.5) << 4);
}

/* The Cmod A7's board sensors: 41 degC, nominal supplies, 3.28 V on DIP 15, nothing on
 * DIP 16, the 12 MHz 2.4 ppm low against X501, CFGMCLK at 66 MHz, no lock loss, build
 * 0123abc-dirty, configured when the XIAO started. */
static void init_sensors(void)
{
    static const double AVG[FPGA_RAILS] = {3.28 / FPGA_DIP_AIN_DIVIDER, 1.0 / 3, 1.8 / 3, 1.0 / 3};
    const double gate_s = (double)(1u << GATE_LOG2_A7) / s_st.clk_hz;
    fpga_sensors_t s = {
        .present = true,
        .xadc_ok = true,
        .count_ok = true,
        .gate_log2 = GATE_LOG2_A7,
        .temp_raw = xadc((41.0 + 273.15) * 4096 / 503.975),
        .readings = READINGS,
        .ref_count = (uint32_t)(FPGA_REF_NOMINAL_HZ * (1 - 2.4e-6) * gate_s + 0.5),
        .mon_count = (uint32_t)(66e6 * gate_s + 0.5),
        .build_id = 0xD0123ABC,
    };
    for (int i = 0; i < FPGA_RAILS; i++) {
        s.win[i].lo = xadc(AVG[i] * 4096 - 3);
        s.win[i].hi = xadc(AVG[i] * 4096 + 3);
        s.win[i].sum = (uint32_t)READINGS * xadc(AVG[i] * 4096);
    }
    s_st.sensors = s;
}

/* The core after its reset: everything but the sensors' counters. */
static void reset_core(void)
{
    const fpga_sensors_t keep = s_st.sensors;
    memset(&s_st, 0, sizeof s_st);
    s_st.sensors = keep;
    s_st.mute = s_st.mute_reset = true;
    s_st.clk_hz = CLK_HZ_A7;
    s_st.eq_kind = FPGA_EQ_KIND_A7;
    s_st.eq_stage_log2 = 5;
    s_st.input_sel = FPGA_INPUT_OPTICAL;
    set_rate(3);
    s_st.route_a = s_st.route_b = true;
    s_st.tap = FPGA_TAP_DRY;
    s_st.src = FPGA_SRC_DLY;
    s_st.latency = 2;
    s_st.gen_gap = 1500;
    s_st.seq_pattern = 0x79;
    s_st.fir_taps = FPGA_FIR_TAPS;
    for (int k = 0; k < 2; k++) {
        s_slot[k].src = FPGA_SRC_DLY;
        s_slot[k].d[0] = s_slot[k].d[1] = 0;
    }
    s_up.open = s_fir.open = false;
    s_change_until = 0;
    s_reset_us = esp_timer_get_time();
}

/* The spare slot holds nothing whole any more. */
static void empty_spare(void)
{
    s_st.slot_crc[s_st.eq_bank ^ 1] = 0;
    s_settled = 0;
}

/* The spare slot becomes the active one. wait_us: until its filters have settled. */
static void switch_slot(int64_t wait_us)
{
    s_src_before = s_st.src;
    s_st.eq_bank ^= 1;
    s_st.src = s_slot[s_st.eq_bank].src;
    s_st.d_a = s_slot[s_st.eq_bank].d[0];
    s_st.d_b = s_slot[s_st.eq_bank].d[1];
    s_settled = 0;
    s_change_until = esp_timer_get_time() + (wait_us > 0 ? wait_us : 0) + CHANGE_US;
}

static bool exec(char c, uint32_t d)
{
    switch (c) {
    case 'B': {
        if (d < 1 || d >= 1u << 24) return false;
        fpga_sensors_t *s = &s_st.sensors;
        s->lock_tests++;
        s->pll_losses++;
        s->wd_resets += d >> 20;
        const fpga_loss_t x = {
            .id = s->pll_losses,
            .uptime_s = (uint32_t)(esp_timer_get_time() / 1000000),
            .tick = (uint32_t)(esp_timer_get_time() * 66),      /* CFGMCLK at 66 MHz */
            .cycles = d + 4000,     /* about 60 us to lock again */
            .wd_resets = (uint16_t)(d >> 20),
            .test = true,
        };
        s_loss_ptr = x.id % FPGA_LOSSES;
        s_losses.slot[s_loss_ptr] = x;
        if (x.cycles > s->max_out) s->max_out = x.cycles;
        reset_core();
        return true;
    }
    case 'I':
        if (d < 1 || d > 3) return false;
        s_st.input_sel = (uint8_t)d;
        if (d == FPGA_INPUT_GEN) s_st.wave = WAVE_SILENCE;
        return true;
    case 'R':
        if (d > 5) return false;
        set_rate((uint8_t)d);
        if (seq_runs()) s_st.wave = WAVE_SILENCE;
        return true;
    case 'U':
        s_st.ui_inc = d;
        return true;
    case 'T':
    case 'N':
    case 'G':
        return true;
    case 'C':
        s_st.parity_err = s_st.frame_err = 0;
        s_st.rx_unlocks = s_st.track_unlocks = 0;
        return true;
    case 'i':
        if (d > 1) return false;
        s_st.auto_idle = d;
        return true;
    case 'M':
        s_st.mute = d & 1;
        s_st.mute_reset = false;
        return true;
    case 'W':
        if (d > 7 || (d == WAVE_SEQUENCE && s_st.atten < SEQ_ATTEN && !s_st.seq_loud)) return false;
        s_st.wave = (uint8_t)d;
        if (d == WAVE_SEQUENCE) seq_start();
        return true;
    case 'P':
        if (d < 1 || d > 65535 || seq_runs()) return false;
        s_st.gen_gap = (uint16_t)d;
        return true;
    case 'O':
        if (d >> 17 || !(d & 3) || seq_runs()) return false;
        s_st.seq_pattern = (uint16_t)d;
        s_st.seq_loud = d >> 16;
        return true;
    case 'F':
        if (d >= 1u << 31) return false;
        s_st.f_inc = d;
        return true;
    case 'L':
        if (d > 127 || (d < SEQ_ATTEN && !s_st.seq_loud && seq_runs())) return false;
        s_st.atten = (uint8_t)d;
        return true;
    case 'S':
        if (d < 1 || d >= 1u << 24 || seq_runs()) return false;
        s_st.sw_step = d;
        return true;
    case 'E': {
        const uint16_t lo = (uint16_t)d, hi = (uint16_t)(d >> 16);
        if (!(lo >= 28672 && lo < hi && hi <= 63487) || seq_runs()) return false;
        s_st.sw_lo = lo;
        s_st.sw_hi = hi;
        return true;
    }
    case 'K':
        if (d > 3 || seq_runs()) return false;
        s_st.route_a = d & 1;
        s_st.route_b = d & 2;
        return true;
    case 'A':
        s_up.open = s_st.eq_open = !changing();
        s_up.clear = d & 1;
        s_up.load = d & 2;
        s_up.warm = (uint16_t)(d >> 16);
        if (s_up.open) empty_spare();
        s_up.ptr = 0;
        s_up.crc = 0;
        return s_up.open;
    case 'D': {
        if (!s_up.open || s_up.ptr >= s_bank_words) {
            s_up.open = s_st.eq_open = false;
            return false;
        }
        const uint8_t b[4] = {(uint8_t)d, (uint8_t)(d >> 8), (uint8_t)(d >> 16), (uint8_t)(d >> 24)};
        s_up.crc = fpga_crc32(s_up.crc, b, sizeof b);
        if (s_up.ptr == PATH_WORD) {
            s_up.src = (d >> 16) & 3;
            s_up.d[0] = (uint16_t)d;
        } else if (s_up.ptr == PATH_WORD + s_bank_words / 2) {
            s_up.d[1] = (uint16_t)d;
        }
        s_up.ptr++;
        return true;
    }
    case 'H':
        s_fir.open = s_st.fir_open = false;
        if (d > 1 || s_st.src == FPGA_SRC_F0 + d || (changing() && s_src_before == FPGA_SRC_F0 + d)) {
            return false;
        }
        s_up.open = s_st.eq_open = false;
        if (s_slot[s_st.eq_bank ^ 1].src == FPGA_SRC_F0 + d) empty_spare();
        s_fir.open = s_st.fir_open = true;
        s_fir.bank = s_st.fir_bank = (uint8_t)d;
        s_st.fir_valid[d] = false;
        s_st.fir_crc[d] = 0;
        fpga_fir_scan_init(&s_fir.scan);
        return true;
    case 'J':
        if (!s_fir.open || s_fir.scan.words >= FPGA_FIR_WORDS) {
            s_fir.open = s_st.fir_open = false;
            return false;
        }
        fpga_fir_scan_add(&s_fir.scan, &d, 1);
        return true;
    case 'Z': {
        const uint8_t b = s_fir.bank;
        const bool ok = s_fir.open && !fpga_fir_scan_problem(&s_fir.scan) && d == s_fir.scan.bank_crc[b];
        s_fir.open = s_st.fir_open = false;
        if (ok) {
            s_st.fir_valid[b] = true;
            s_st.fir_crc[b] = d;
            s_st.fir_seals++;
        }
        return ok;
    }
    case 'X': {
        const bool fir = s_up.src == FPGA_SRC_F0 || s_up.src == FPGA_SRC_F1;
        const bool ok = !changing() && s_up.open && s_up.ptr == s_bank_words && d == s_up.crc &&
                        (s_up.src == 0 || s_up.clear ||
                         (s_up.src == s_st.src && s_up.d[0] == s_st.d_a && s_up.d[1] == s_st.d_b)) &&
                        (!fir || s_st.fir_valid[s_up.src - FPGA_SRC_F0]) &&
                        (s_up.src == 0 || (s_up.d[0] < FPGA_FIR_TAPS && s_up.d[1] < FPGA_FIR_TAPS)) &&
                        (s_up.clear || s_st.eq_commits);
        s_up.open = s_st.eq_open = false;
        if (ok) {
            const int spare = s_st.eq_bank ^ 1;
            s_slot[spare].src = s_up.src ? s_up.src : s_st.src;
            s_slot[spare].d[0] = s_up.src ? s_up.d[0] : s_st.d_a;
            s_slot[spare].d[1] = s_up.src ? s_up.d[1] : s_st.d_b;
            s_st.slot_crc[spare] = s_up.crc;
            s_st.eq_commits++;
            const int64_t warm_us = s_up.warm * 1000000LL / 3000;      /* x 16 samples */
            if (s_up.load) {
                s_settled = esp_timer_get_time() + warm_us;
            } else {
                switch_slot(warm_us);
            }
        }
        return ok;
    }
    case 'V':
        if (changing() || (d & 1) == s_st.eq_bank || !s_st.slot_crc[d & 1]) return false;
        switch_slot(s_settled - esp_timer_get_time());
        return true;
    case 'Y':
        d &= 3;
        if (changing() || d > FPGA_TAP_FIR || (d != FPGA_TAP_DRY && !s_st.eq_commits)) return false;
        if (d != s_st.tap) {
            s_src_before = s_st.src;
            s_change_until = esp_timer_get_time() + CHANGE_US;
        }
        s_st.tap = (uint8_t)d;
        return true;
    default:
        return false;
    }
}

static void on_frame(const uint8_t *frame)
{
    char c;
    uint32_t d;
    if (!fpga_cmd_decode(frame, &c, &d)) {
        s_st.cmd_bad++; /* checksum errors count as rejected */
        return;
    }
    s_st.frames_p2++;
    if (exec(c, d)) {
        s_st.cmd_ok++;
        if (c == 'T') emit(true);
    } else {
        s_st.cmd_bad++;
    }
}

static void mock_write(const uint8_t *data, size_t len)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    for (size_t i = 0; i < len; i++) {
        if (s_frame_n == 0 && data[i] != FPGA_CMD_SYNC) {
            continue; /* between frames the FPGA waits for the sync byte */
        }
        s_frame[s_frame_n++] = data[i];
        if (s_frame_n == FPGA_CMD_LEN) {
            on_frame(s_frame);
            s_frame_n = 0;
        }
    }
    xSemaphoreGive(s_lock);
}

static size_t mock_read(uint8_t *buf, size_t cap, TickType_t wait)
{
    return xStreamBufferReceive(s_out, buf, cap, wait);
}

static void on_period(void *arg)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    if (esp_timer_get_time() - s_reset_us >= RECORD_PERIOD_US) {     /* the first one comes that long after a reset */
        s_st.out_count += RECORD_OUTPUTS;
        emit(false);
    }
    xSemaphoreGive(s_lock);
}

static esp_err_t mock_init(void)
{
    s_lock = xSemaphoreCreateMutex();
    s_out = xStreamBufferCreate(OUT_BUF, 1);
    if (!s_lock || !s_out) {
        return ESP_ERR_NO_MEM;
    }

    /* the state after FPGA configuration and reset */
    reset_core();
    s_reset_us = 0;
    init_sensors();
    s_bank_words = fpga_eq_bank_words(s_st.eq_kind, s_st.eq_stage_log2);

    const esp_timer_create_args_t args = {.callback = on_period, .name = "fpga_mock"};
    esp_timer_handle_t timer;
    esp_err_t err = esp_timer_create(&args, &timer);
    if (err == ESP_OK) {
        err = esp_timer_start_periodic(timer, RECORD_PERIOD_US);
    }
    ESP_LOGW(TAG, "MOCK FPGA, nothing goes to the UART: Cmod A7's EQ, %u biquads per "
                  "channel, %u-word uploads",
             1u << s_st.eq_stage_log2, (unsigned)s_bank_words);
    return err;
}

static void mock_tx_enable(bool on) { }

const fpga_transport_t fpga_transport_mock = {
    .name = "mock",
    .init = mock_init,
    .write = mock_write,
    .read = mock_read,
    .tx_enable = mock_tx_enable,
};
