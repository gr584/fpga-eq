/* The FPGA's UART protocol; see fpga_proto.h. Mirrors host/selftest_proto.py. */
#include "fpga_proto.h"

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

void fpga_status_decode(fpga_status_t *st, uint8_t seq, const uint8_t *payload, size_t len)
{
    uint8_t p[FPGA_STATUS_LEN] = {0};
    memcpy(p, payload, len < sizeof p ? len : sizeof p);
    const uint8_t f = p[0], r = p[1];
    const uint8_t e = len > 62 ? p[62] : 4; /* before version 5: kind 0, as selftest_proto */

    memset(st, 0, sizeof *st);
    st->seq = seq;
    st->rx_locked = f & 1;
    st->track_locked = f & 2;
    st->muted = f & 4;
    st->src_on = f & 8;
    st->requested = f & 0x10;
    st->eq_bypass = f & 0x20;
    st->eq_bank = (f >> 6) & 1;
    st->eq_open = f & 0x80;
    st->rx_rate = r & 7;
    st->src_rate = (r >> 4) & 7;
    st->period = get32(&p[2]);
    st->parity_err = get16(&p[6]);
    st->frame_err = get16(&p[8]);
    st->rx_unlocks = get16(&p[10]);
    st->track_unlocks = get16(&p[12]);
    st->frames_p1 = p[14];
    st->frames_p2 = p[15];
    st->cs = get32(&p[16]) | (uint64_t)p[20] << 32;
    st->ui_inc = get32(&p[21]);
    st->k_a = get16(&p[25]);
    st->k_b = get16(&p[27]);
    st->out_count = get32(&p[29]);
    st->cmd_ok = p[33];
    st->cmd_bad = p[34];
    st->status_drops = p[35];
    st->fifo_ovf = p[36];
    st->version = p[37];
    st->clk_hz = get32(&p[38]);
    st->input_sel = p[42] & 3;
    st->act1 = p[42] & 0x10;
    st->act2 = p[42] & 0x20;
    st->wave = p[43] & 7;
    st->route_a = p[43] & 0x10;
    st->route_b = p[43] & 0x20;
    st->atten = p[44];
    st->f_inc = get32(&p[45]);
    st->sw_step = get24(&p[49]);
    st->sw_lo = get16(&p[52]);
    st->sw_hi = get16(&p[54]);
    st->sw_count = p[56];
    st->eq_crc = get32(&p[57]);
    st->eq_commits = p[61];
    st->eq_stage_log2 = e & 7;
    st->eq_kind = (e >> 3) & 1;
    st->eq_change = e & 0x10;
}

void fpga_status_packet(uint8_t out[FPGA_PACKET_MAX], const fpga_status_t *st)
{
    uint8_t *p = &out[5];
    memset(out, 0, FPGA_PACKET_MAX);
    out[0] = 0xA5;
    out[1] = 0x5A;
    out[2] = FPGA_T_STATUS;
    out[3] = st->seq;
    out[4] = FPGA_STATUS_LEN;
    p[0] = (uint8_t)(st->rx_locked | st->track_locked << 1 | st->muted << 2 | st->src_on << 3 |
                     st->requested << 4 | st->eq_bypass << 5 | (st->eq_bank & 1) << 6 |
                     st->eq_open << 7);
    p[1] = (uint8_t)((st->rx_rate & 7) | (st->src_rate & 7) << 4);
    put32(&p[2], st->period);
    put16(&p[6], st->parity_err);
    put16(&p[8], st->frame_err);
    put16(&p[10], st->rx_unlocks);
    put16(&p[12], st->track_unlocks);
    p[14] = st->frames_p1;
    p[15] = st->frames_p2;
    put32(&p[16], (uint32_t)st->cs);
    p[20] = (uint8_t)(st->cs >> 32);
    put32(&p[21], st->ui_inc);
    put16(&p[25], st->k_a);
    put16(&p[27], st->k_b);
    put32(&p[29], st->out_count);
    p[33] = st->cmd_ok;
    p[34] = st->cmd_bad;
    p[35] = st->status_drops;
    p[36] = st->fifo_ovf;
    p[37] = st->version;
    put32(&p[38], st->clk_hz);
    p[42] = (uint8_t)((st->input_sel & 3) | st->act1 << 4 | st->act2 << 5);
    p[43] = (uint8_t)((st->wave & 7) | st->route_a << 4 | st->route_b << 5);
    p[44] = st->atten;
    put32(&p[45], st->f_inc);
    put24(&p[49], st->sw_step);
    put16(&p[52], st->sw_lo);
    put16(&p[54], st->sw_hi);
    p[56] = st->sw_count;
    put32(&p[57], st->eq_crc);
    p[61] = st->eq_commits;
    p[62] = (uint8_t)((st->eq_stage_log2 & 7) | (st->eq_kind & 1) << 3 | st->eq_change << 4);
    const uint16_t crc = fpga_crc16(&out[2], 3 + FPGA_STATUS_LEN, 0xFFFF);
    out[5 + FPGA_STATUS_LEN] = (uint8_t)(crc >> 8);
    out[6 + FPGA_STATUS_LEN] = (uint8_t)crc;
}

void fpga_sensors_decode(fpga_sensors_t *s, uint8_t seq, const uint8_t *payload, size_t len)
{
    uint8_t p[FPGA_SENSORS_LEN] = {0};
    memcpy(p, payload, len < sizeof p ? len : sizeof p);
    memset(s, 0, sizeof *s);
    s->seq = seq;
    s->xadc_ok = p[0] & 1;
    s->count_ok = p[0] & 2;
    s->pll_locked = p[0] & 4;
    s->version = p[1];
    for (int i = 0; i < 6; i++) {
        s->raw[i] = get16(&p[2 + 2 * i]);
    }
    s->count = get32(&p[14]);
    s->gate = get32(&p[18]);
    s->pll_losses = p[22];
    s->wd_resets = p[23];
    s->build_id = get32(&p[24]);
}

void fpga_sensors_packet(uint8_t out[FPGA_SENSORS_PACKET], const fpga_sensors_t *s)
{
    uint8_t *p = &out[5];
    out[0] = 0xA5;
    out[1] = 0x5A;
    out[2] = FPGA_T_SENSORS;
    out[3] = s->seq;
    out[4] = FPGA_SENSORS_LEN;
    p[0] = (uint8_t)(s->xadc_ok | s->count_ok << 1 | s->pll_locked << 2);
    p[1] = s->version;
    for (int i = 0; i < 6; i++) {
        put16(&p[2 + 2 * i], s->raw[i]);
    }
    put32(&p[14], s->count);
    put32(&p[18], s->gate);
    p[22] = s->pll_losses;
    p[23] = s->wd_resets;
    put32(&p[24], s->build_id);
    const uint16_t crc = fpga_crc16(&out[2], 3 + FPGA_SENSORS_LEN, 0xFFFF);
    out[5 + FPGA_SENSORS_LEN] = (uint8_t)(crc >> 8);
    out[6 + FPGA_SENSORS_LEN] = (uint8_t)crc;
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
    if (!s->gate || !s->count || !clk_hz) {
        return 0;
    }
    if (s->version >= 2) {
        return FPGA_REF_NOMINAL_HZ * s->gate / s->count * FPGA_OSC_NOMINAL_HZ / clk_hz;
    }
    return (double)s->count * clk_hz / s->gate;
}

double fpga_sens_ref_hz(const fpga_sensors_t *s, uint32_t clk_hz)
{
    return s->version >= 2 && s->gate ? (double)s->count * clk_hz / s->gate : 0;
}

void fpga_parser_init(fpga_parser_t *p)
{
    memset(p, 0, sizeof *p);
}

/* Payload lengths accepted (status: format 5 and older, so a host can report the
 * version mismatch; sensors: format 3 and older), as selftest_proto.LEN_OK. */
static bool len_ok(uint8_t type, uint8_t len)
{
    return (type == FPGA_T_STATUS && (len == 63 || len == 62 || len == 57 || len == 42)) ||
           (type == FPGA_T_SENSORS && (len == FPGA_SENSORS_LEN || len == FPGA_SENSORS_LEN_V2));
}

static void scan(fpga_parser_t *p, fpga_status_cb cb, fpga_sensors_cb scb, void *ctx)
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
        if (!len_ok(type, len)) {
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
        if (type == FPGA_T_SENSORS) {
            fpga_sensors_t s;
            fpga_sensors_decode(&s, seq, &b[i + 5], len);
            if (scb) {
                scb(&s, &b[i], end - i, ctx);
            }
        } else {
            fpga_status_t st;
            fpga_status_decode(&st, seq, &b[i + 5], len);
            if (cb) {
                cb(&st, &b[i], end - i, ctx);
            }
        }
        i = end;
    }
    memmove(b, &b[i], n - i);
    p->n = n - i;
}

void fpga_parser_feed(fpga_parser_t *p, const uint8_t *data, size_t len, fpga_status_cb cb,
                      fpga_sensors_cb scb, void *ctx)
{
    while (len) {
        const size_t room = sizeof p->buf - p->n;
        const size_t k = len < room ? len : room;
        memcpy(&p->buf[p->n], data, k);
        p->n += k;
        p->bytes += (uint32_t)k;
        data += k;
        len -= k;
        scan(p, cb, scb, ctx);
    }
}
