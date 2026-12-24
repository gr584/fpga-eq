/* The FPGA's UART protocol; see fpga_proto.h. Mirrors host/selftest_proto.py. */
#include "fpga_proto.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

static uint16_t get16(const uint8_t *p) { return (uint16_t)(p[0] | p[1] << 8); }
static uint32_t get24(const uint8_t *p) { return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16; }
static uint32_t get32(const uint8_t *p) { return get24(p) | (uint32_t)p[3] << 24; }

static void put16(uint8_t *p, uint16_t v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); }
static void put24(uint8_t *p, uint32_t v) { put16(p, (uint16_t)v); p[2] = (uint8_t)(v >> 16); }
static void put32(uint8_t *p, uint32_t v) { put24(p, v); p[3] = (uint8_t)(v >> 24); }

uint32_t fpga_rate_hz(uint8_t code)
{
    static const uint32_t hz[] = {0, 32000, 44100, 48000, 88200, 96000};
    return code < sizeof hz / sizeof hz[0] ? hz[code] : 0;
}

uint16_t fpga_crc16(const uint8_t *data, size_t len, uint16_t crc)
{
    while (len--) {
        crc ^= (uint16_t)(*data++ << 8);
        for (int k = 0; k < 8; k++) {
            crc = (crc & 0x8000) ? (uint16_t)(crc << 1 ^ 0x1021) : (uint16_t)(crc << 1);
        }
    }
    return crc;
}

uint32_t fpga_crc32(uint32_t crc, const uint8_t *data, size_t len)
{
    crc = ~crc;
    while (len--) {
        crc ^= *data++;
        for (int k = 0; k < 8; k++) {
            crc = (crc & 1) ? crc >> 1 ^ 0xEDB88320u : crc >> 1;
        }
    }
    return ~crc;
}

uint32_t fpga_eq_crc(const uint32_t *words, size_t n)
{
    uint32_t crc = 0;
    for (size_t i = 0; i < n; i++) {
        uint8_t b[4];
        put32(b, words[i]);
        crc = fpga_crc32(crc, b, sizeof b);
    }
    return crc;
}

size_t fpga_eq_bank_words(uint8_t kind, uint8_t stage_log2)
{
    return kind == FPGA_EQ_KIND_A7 ? (size_t)1 << (stage_log2 + 5) : 0;
}

void fpga_cmd_frame(uint8_t out[FPGA_CMD_LEN], char cmd, uint32_t value)
{
    out[0] = FPGA_CMD_SYNC;
    out[1] = (uint8_t)cmd;
    put32(&out[2], value);
    uint8_t sum = 0;
    for (int i = 1; i < 6; i++) {
        sum += out[i];
    }
    out[6] = (uint8_t)~sum;
}

bool fpga_cmd_decode(const uint8_t in[FPGA_CMD_LEN], char *cmd, uint32_t *value)
{
    uint8_t sum = 0;
    for (int i = 1; i < 6; i++) {
        sum += in[i];
    }
    if (in[0] != FPGA_CMD_SYNC || in[6] != (uint8_t)~sum) {
        return false;
    }
    *cmd = (char)in[1];
    *value = get32(&in[2]);
    return true;
}

void fpga_status_decode(fpga_status_t *st, uint8_t seq, const uint8_t p[FPGA_STATUS_LEN])
{
    memset(st, 0, sizeof *st);
    st->seq = seq;
    st->rx_locked = p[1] & 1;
    st->track_locked = p[1] & 2;
    st->muted = p[1] & 4;
    st->src_on = p[1] & 8;
    st->requested = p[1] & 0x10;
    st->rx_rate = p[2] & 7;
    st->src_rate = (p[2] >> 4) & 7;
    st->input_sel = p[3] & 3;
    st->act1 = p[3] & 0x10;
    st->act2 = p[3] & 0x20;
    st->clk_hz = get32(&p[4]);
    st->out_count = get32(&p[8]);
    st->period = get32(&p[12]);
    st->parity_err = get16(&p[16]);
    st->frame_err = get16(&p[18]);
    st->rx_unlocks = get16(&p[20]);
    st->track_unlocks = get16(&p[22]);
    st->frames_p1 = p[24];
    st->frames_p2 = p[25];
    st->cmd_ok = p[26];
    st->cmd_bad = p[27];
    st->cs = get32(&p[28]) | (uint64_t)p[32] << 32;
    st->wave = p[33] & 7;
    st->route_a = p[33] & 0x10;
    st->route_b = p[33] & 0x20;
    st->atten = p[34];
    st->sw_count = p[35];
    st->ui_inc = get32(&p[36]);
    st->f_inc = get32(&p[40]);
    st->k_a = get16(&p[44]);
    st->k_b = get16(&p[46]);
    st->sw_lo = get16(&p[48]);
    st->sw_hi = get16(&p[50]);
    st->sw_step = get24(&p[52]);
    st->eq_stage_log2 = p[55] & 7;
    st->eq_kind = (p[55] >> 3) & 1;
    st->eq_crc = get32(&p[56]);
    st->eq_commits = p[60];
    st->eq_bypass = p[61] & 1;
    st->eq_bank = (p[61] >> 1) & 1;
    st->eq_open = p[61] & 4;
    st->eq_change = p[61] & 8;

    fpga_sensors_t *s = &st->sensors;
    s->present = p[62] & 0x80;
    if (!s->present) {
        return;
    }
    s->xadc_ok = p[62] & 1;
    s->count_ok = p[62] & 2;
    s->pll_locked = p[62] & 4;
    s->gate_log2 = p[63];
    for (int i = 0; i < 6; i++) {
        s->raw[i] = get16(&p[64 + 2 * i]);
    }
    s->count = get32(&p[76]);
    s->build_id = get32(&p[80]);
    s->uptime_s = get32(&p[84]);
    s->since_reset_s = get32(&p[88]);
    s->pll_losses = get32(&p[92]);
    s->wd_resets = get32(&p[96]);
}

void fpga_status_packet(uint8_t out[FPGA_PACKET_LEN], const fpga_status_t *st)
{
    uint8_t *p = &out[5];
    memset(out, 0, FPGA_PACKET_LEN);
    out[0] = 0xA5;
    out[1] = 0x5A;
    out[2] = FPGA_T_STATUS;
    out[3] = st->seq;
    out[4] = FPGA_STATUS_LEN;
    p[0] = FPGA_STATUS_VERSION;
    p[1] = (uint8_t)(st->rx_locked | st->track_locked << 1 | st->muted << 2 | st->src_on << 3 |
                     st->requested << 4);
    p[2] = (uint8_t)((st->rx_rate & 7) | (st->src_rate & 7) << 4);
    p[3] = (uint8_t)((st->input_sel & 3) | st->act1 << 4 | st->act2 << 5);
    put32(&p[4], st->clk_hz);
    put32(&p[8], st->out_count);
    put32(&p[12], st->period);
    put16(&p[16], st->parity_err);
    put16(&p[18], st->frame_err);
    put16(&p[20], st->rx_unlocks);
    put16(&p[22], st->track_unlocks);
    p[24] = st->frames_p1;
    p[25] = st->frames_p2;
    p[26] = st->cmd_ok;
    p[27] = st->cmd_bad;
    put32(&p[28], (uint32_t)st->cs);
    p[32] = (uint8_t)(st->cs >> 32);
    p[33] = (uint8_t)((st->wave & 7) | st->route_a << 4 | st->route_b << 5);
    p[34] = st->atten;
    p[35] = st->sw_count;
    put32(&p[36], st->ui_inc);
    put32(&p[40], st->f_inc);
    put16(&p[44], st->k_a);
    put16(&p[46], st->k_b);
    put16(&p[48], st->sw_lo);
    put16(&p[50], st->sw_hi);
    put24(&p[52], st->sw_step);
    p[55] = (uint8_t)((st->eq_stage_log2 & 7) | (st->eq_kind & 1) << 3);
    put32(&p[56], st->eq_crc);
    p[60] = st->eq_commits;
    p[61] = (uint8_t)(st->eq_bypass | (st->eq_bank & 1) << 1 | st->eq_open << 2 |
                      st->eq_change << 3);

    const fpga_sensors_t *s = &st->sensors;
    if (s->present) {
        p[62] = (uint8_t)(s->xadc_ok | s->count_ok << 1 | s->pll_locked << 2 | 0x80);
        p[63] = s->gate_log2;
        for (int i = 0; i < 6; i++) {
            put16(&p[64 + 2 * i], s->raw[i]);
        }
        put32(&p[76], s->count);
        put32(&p[80], s->build_id);
        put32(&p[84], s->uptime_s);
        put32(&p[88], s->since_reset_s);
        put32(&p[92], s->pll_losses);
        put32(&p[96], s->wd_resets);
    }
    const uint16_t crc = fpga_crc16(&out[2], 3 + FPGA_STATUS_LEN, 0xFFFF);
    out[5 + FPGA_STATUS_LEN] = (uint8_t)(crc >> 8);
    out[6 + FPGA_STATUS_LEN] = (uint8_t)crc;
}

bool fpga_build_name(char out[FPGA_BUILD_NAME_MAX], uint32_t build_id)
{
    const uint32_t kind = build_id >> 28;
    if (kind != 0xC && kind != 0xD) {
        out[0] = '\0';
        return false;
    }
    snprintf(out, FPGA_BUILD_NAME_MAX, "%07lx%s", (unsigned long)(build_id & 0x0FFFFFFF),
             kind == 0xD ? "-dirty" : "");
    return true;
}

static unsigned sens_code(const fpga_sensors_t *s, int i)
{
    return s->raw[i] >> 4;
}

double fpga_sens_temp_c(const fpga_sensors_t *s)
{
    return sens_code(s, FPGA_SENS_TEMP) * 503.975 / 4096 - 273.15;
}

double fpga_sens_supply_v(const fpga_sensors_t *s, int which)
{
    return sens_code(s, which) / 4096.0 * 3.0;
}

double fpga_sens_dip_v(const fpga_sensors_t *s, int pin)
{
    return sens_code(s, pin == 15 ? FPGA_SENS_DIP15 : FPGA_SENS_DIP16) / 4096.0 *
           FPGA_DIP_AIN_DIVIDER;
}

bool fpga_sens_full_scale(const fpga_sensors_t *s, int pin)
{
    return sens_code(s, pin == 15 ? FPGA_SENS_DIP15 : FPGA_SENS_DIP16) >= 4095;
}

double fpga_sens_osc_hz(const fpga_sensors_t *s, uint32_t clk_hz)
{
    if (!s->count || !clk_hz) {
        return 0;
    }
    return ldexp(FPGA_REF_NOMINAL_HZ, s->gate_log2) / s->count * FPGA_OSC_NOMINAL_HZ / clk_hz;
}

double fpga_sens_ref_hz(const fpga_sensors_t *s, uint32_t clk_hz)
{
    return ldexp((double)s->count * clk_hz, -s->gate_log2);
}

void fpga_parser_init(fpga_parser_t *p)
{
    memset(p, 0, sizeof *p);
}

static void scan(fpga_parser_t *p, fpga_status_cb cb, void *ctx)
{
    uint8_t *b = p->buf;
    const size_t n = p->n;
    size_t i = 0;
    for (;;) {
        size_t j = i;
        while (j + 1 < n && !(b[j] == 0xA5 && b[j + 1] == 0x5A)) {
            j++;
        }
        if (j + 1 >= n) { /* no sync: keep a trailing A5 that may start one */
            const size_t keep = (n > i && b[n - 1] == 0xA5) ? 1 : 0;
            p->skipped += (uint32_t)(n - i - keep);
            i = n - keep;
            break;
        }
        p->skipped += (uint32_t)(j - i);
        i = j;
        if (n - i < 5) {
            break;
        }
        const uint8_t type = b[i + 2], seq = b[i + 3], len = b[i + 4];
        if (type != FPGA_T_STATUS || len < 1 || len > FPGA_STATUS_LEN_MAX) {
            i++;
            p->skipped++;
            continue;
        }
        const size_t end = i + 5 + len + 2;
        if (n < end) {
            break;
        }
        const uint16_t crc = (uint16_t)(b[end - 2] << 8 | b[end - 1]);
        if (fpga_crc16(&b[i + 2], 3 + (size_t)len, 0xFFFF) != crc) {
            if (p->synced) {
                p->crc_errors++;
            }
            i++;
            p->skipped++;
            continue;
        }
        p->synced = true;
        p->packets++;
        if (len == FPGA_STATUS_LEN && b[i + 5] == FPGA_STATUS_VERSION) {
            fpga_status_t st;
            fpga_status_decode(&st, seq, &b[i + 5]);
            if (cb) {
                cb(&st, &b[i], ctx);
            }
        } else {
            p->wrong_format++;
        }
        i = end;
    }
    memmove(b, &b[i], n - i);
    p->n = n - i;
}

void fpga_parser_feed(fpga_parser_t *p, const uint8_t *data, size_t len, fpga_status_cb cb,
                      void *ctx)
{
    while (len) {
        const size_t room = sizeof p->buf - p->n;
        const size_t k = len < room ? len : room;
        memcpy(&p->buf[p->n], data, k);
        p->n += k;
        p->bytes += (uint32_t)k;
        data += k;
        len -= k;
        scan(p, cb, ctx);
    }
}
