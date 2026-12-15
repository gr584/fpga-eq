/* Mock FPGA (docs/control-design.md section 5): answers the link in software, byte for
 * byte, so the firmware and the web page work with the XIAO alone. It takes the command
 * frames the board core takes (max1000/README.md "Commands"), keeps the state a status
 * record reports, and sends format-5 records every 85 ms and after each 'T'.
 *
 * Simulated: inputs 1 and 2 have nothing connected (no activity, unlocked, muted); input
 * 3, the test generator, locks at its rate. The EQ is the MAX1000's (16 biquads, 256-word
 * uploads, instant switches) or, with EQ_FPGA_MOCK_A7, the Cmod A7's (32 biquads,
 * 1024 words, and A, X, Y rejected while a change runs, here for 100 ms). Uploads are
 * checked as the FPGA checks them: whole bank, then the CRC-32 in 'X'. As the Cmod A7
 * it also answers 'V' with a sensor packet (format 2) of plausible fixed readings; as
 * the MAX1000 it rejects 'V', as that board does.
 */
#include "fpga_transport.h"

#include <string.h>

#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/semphr.h"
#include "freertos/stream_buffer.h"
#include "fpga_proto.h"
#include "sdkconfig.h"

#define CLK_HZ_M10       98307692u  /* the MAX1000's core clock (12 MHz through the PLL) */
#define CLK_HZ_A7        90625000u  /* the Cmod A7's (clock plan D) */
#define GATE_A7          (1u << 26) /* cmoda7_sensors' gate */
#define RECORD_PERIOD_US 85333      /* every 4096 outputs at 48 kHz */
#define OUT_FIFO         256        /* the FPGA's status FIFO: three records */
#define CHANGE_US        100000     /* Cmod A7: how long a change runs here */

static const char *TAG = "fpga_mock";

static SemaphoreHandle_t s_lock;
static StreamBufferHandle_t s_out;
static fpga_status_t s_st;           /* what the next record reports */
static size_t s_bank_words;
static struct {
    bool open;
    size_t ptr;
    uint32_t crc;
} s_up;
static int64_t s_change_until;
static uint8_t s_frame[FPGA_CMD_LEN];
static size_t s_frame_n;
static uint8_t s_sens_seq;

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
    return s_st.eq_kind == FPGA_EQ_KIND_A7 && esp_timer_get_time() < s_change_until;
}

/* The fields that follow from the input and the source, as the hardware would show. */
static void update_signal(void)
{
    const bool gen = s_st.input_sel == FPGA_INPUT_GEN && s_st.src_rate != 0;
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
    s_st.eq_change = changing();
}

/* Queue a record; one that does not fit is dropped whole, as in the FPGA. */
static void emit(bool requested)
{
    update_signal();
    s_st.requested = requested;
    uint8_t pkt[FPGA_PACKET_MAX];
    fpga_status_packet(pkt, &s_st);
    if (xStreamBufferSpacesAvailable(s_out) < sizeof pkt) {
        s_st.status_drops++;
        return;
    }
    xStreamBufferSend(s_out, pkt, sizeof pkt, 0);
    s_st.seq++;
}

/* XADC result register for a code (12 bits in bits 15..4) */
static uint16_t xadc(double code)
{
    return (uint16_t)((unsigned)(code + 0.5) << 4);
}

/* The Cmod A7's answer to 'V': 41 degC, nominal supplies, 3.28 V on DIP 15, nothing on
 * DIP 16, X501 at +2.4 ppm, PLL locked since configuration. */
static void emit_sensors(void)
{
    const double ppm = 2.4;
    fpga_sensors_t s = {
        .seq = s_sens_seq,
        .xadc_ok = true,
        .count_ok = true,
        .pll_locked = true,
        .version = 2,
        .raw = {xadc((41.0 + 273.15) * 4096 / 503.975), xadc(1.0 / 3 * 4096),
                xadc(1.8 / 3 * 4096), xadc(1.0 / 3 * 4096),
                xadc(3.28 / FPGA_DIP_AIN_DIVIDER * 4096), 0},
        .gate = GATE_A7,
        .count = (uint32_t)(FPGA_REF_NOMINAL_HZ * GATE_A7 / s_st.clk_hz / (1 + ppm * 1e-6) + 0.5),
    };
    uint8_t pkt[FPGA_SENSORS_PACKET];
    fpga_sensors_packet(pkt, &s);
    if (xStreamBufferSpacesAvailable(s_out) >= sizeof pkt) {
        xStreamBufferSend(s_out, pkt, sizeof pkt, 0);
        s_sens_seq++;
    }
}

static bool exec(char c, uint32_t d)
{
    const bool a7 = s_st.eq_kind == FPGA_EQ_KIND_A7;
    switch (c) {
    case 'I':
        if (d < 1 || d > 3) return false;
        s_st.input_sel = (uint8_t)d;
        return true;
    case 'R':
        if (d > 5) return false;
        set_rate((uint8_t)d);
        return true;
    case 'U':
        s_st.ui_inc = d;
        return true;
    case 'V':
        return a7;
    case 'T':
    case 'N':
    case 'G':
        return true;
    case 'C':
        s_st.parity_err = s_st.frame_err = 0;
        s_st.rx_unlocks = s_st.track_unlocks = 0;
        s_st.status_drops = s_st.fifo_ovf = 0;
        return true;
    case 'W':
        if (d > 5) return false;
        s_st.wave = (uint8_t)d;
        return true;
    case 'F':
        if (d >= 1u << 31) return false;
        s_st.f_inc = d;
        return true;
    case 'L':
        if (d > 127) return false;
        s_st.atten = (uint8_t)d;
        return true;
    case 'S':
        if (d < 1 || d >= 1u << 24) return false;
        s_st.sw_step = d;
        return true;
    case 'E': {
        const uint16_t lo = (uint16_t)d, hi = (uint16_t)(d >> 16);
        if (!(lo >= 28672 && lo < hi && hi <= 63487)) return false;
        s_st.sw_lo = lo;
        s_st.sw_hi = hi;
        return true;
    }
    case 'K':
        if (d > 3) return false;
        s_st.route_a = d & 1;
        s_st.route_b = d & 2;
        return true;
    case 'A':
        if (changing()) return false;
        s_up.open = true;
        s_up.ptr = 0;
        s_up.crc = 0;
        s_st.eq_open = true;
        return true;
    case 'D': {
        if (!s_up.open || s_up.ptr >= s_bank_words) {
            s_up.open = s_st.eq_open = false;
            return false;
        }
        const uint8_t b[4] = {(uint8_t)d, (uint8_t)(d >> 8), (uint8_t)(d >> 16), (uint8_t)(d >> 24)};
        s_up.crc = fpga_crc32(s_up.crc, b, sizeof b);
        s_up.ptr++;
        return true;
    }
    case 'X': {
        const bool ok = !changing() && s_up.open && s_up.ptr == s_bank_words && d == s_up.crc;
        s_up.open = s_st.eq_open = false;
        if (ok) {
            s_st.eq_crc = s_up.crc;
            s_st.eq_bank ^= 1;
            s_st.eq_commits++;
            if (a7) s_change_until = esp_timer_get_time() + CHANGE_US;
        }
        return ok;
    }
    case 'Y':
        if (changing()) return false;
        if (a7 && (bool)(d & 1) != s_st.eq_bypass) {
            s_change_until = esp_timer_get_time() + CHANGE_US;
        }
        s_st.eq_bypass = d & 1;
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
        if (c == 'V') emit_sensors();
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
    s_st.out_count += 4096;
    emit(false);
    xSemaphoreGive(s_lock);
}

static esp_err_t mock_init(void)
{
    s_lock = xSemaphoreCreateMutex();
    s_out = xStreamBufferCreate(OUT_FIFO, 1);
    if (!s_lock || !s_out) {
        return ESP_ERR_NO_MEM;
    }

    /* the state after FPGA configuration and reset */
    memset(&s_st, 0, sizeof s_st);
    s_st.version = FPGA_STATUS_VERSION;
#if CONFIG_EQ_FPGA_MOCK_A7
    s_st.clk_hz = CLK_HZ_A7;
    s_st.eq_kind = FPGA_EQ_KIND_A7;
    s_st.eq_stage_log2 = 5;
#else
    s_st.clk_hz = CLK_HZ_M10;
    s_st.eq_kind = FPGA_EQ_KIND_M10;
    s_st.eq_stage_log2 = 4;
#endif
    s_st.input_sel = FPGA_INPUT_ROW1;
    set_rate(3);
    s_st.route_a = s_st.route_b = true;
    s_st.eq_bypass = true;
    s_bank_words = fpga_eq_bank_words(s_st.eq_kind, s_st.eq_stage_log2);

    const esp_timer_create_args_t args = {.callback = on_period, .name = "fpga_mock"};
    esp_timer_handle_t timer;
    esp_err_t err = esp_timer_create(&args, &timer);
    if (err == ESP_OK) {
        err = esp_timer_start_periodic(timer, RECORD_PERIOD_US);
    }
    ESP_LOGW(TAG, "MOCK FPGA, nothing goes to the UART: %s's EQ, %u biquads per channel, "
                  "%u-word uploads",
             s_st.eq_kind == FPGA_EQ_KIND_A7 ? "Cmod A7" : "MAX1000",
             1u << s_st.eq_stage_log2, (unsigned)s_bank_words);
    return err;
}

const fpga_transport_t fpga_transport_mock = {
    .name = "mock",
    .init = mock_init,
    .write = mock_write,
    .read = mock_read,
};
