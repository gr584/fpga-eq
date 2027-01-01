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

bool fpga_crc_from_hex(const char *text, uint32_t *crc)
{
    uint32_t v = 0;
    for (int i = 0; i < 8; i++) {
        const char c = text[i];
        const int d = c >= '0' && c <= '9' ? c - '0' : c >= 'a' && c <= 'f' ? c - 'a' + 10
                    : c >= 'A' && c <= 'F' ? c - 'A' + 10 : -1;
        if (d < 0) {
            return false;           /* also the end of a short text */
        }
        v = v << 4 | (uint32_t)d;
    }
    *crc = v;
    return text[8] == '\0';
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

void fpga_fir_scan_init(fpga_fir_scan_t *s)
{
    memset(s, 0, sizeof *s);
    for (uint32_t bank = 0; bank < 2; bank++) {
        s->bank_crc[bank] = fpga_eq_crc(&bank, 1);
    }
}

void fpga_fir_scan_add(fpga_fir_scan_t *s, const uint32_t *words, size_t n)
{
    for (size_t i = 0; i < n; i++) {
        uint8_t b[4];
        put32(b, words[i]);
        s->crc = fpga_crc32(s->crc, b, sizeof b);
        s->bank_crc[0] = fpga_crc32(s->bank_crc[0], b, sizeof b);
        s->bank_crc[1] = fpga_crc32(s->bank_crc[1], b, sizeof b);
        s->acc |= (uint64_t)words[i] << s->bits;
        s->bits += 32;
        while (s->bits >= 18) {
            const int32_t m = (int32_t)((uint32_t)(s->acc & 0x3FFFF) << 14) >> 14;
            if (s->tap < 2 * FPGA_FIR_TAPS) {       /* more are refused by their number */
                s->sum[s->tap / FPGA_FIR_TAPS] += (uint32_t)(m < 0 ? -m : m);
            }
            s->tap++;
            s->acc >>= 18;
            s->bits -= 18;
        }
    }
    s->words += n;
}

const char *fpga_fir_scan_problem(const fpga_fir_scan_t *s)
{
    if (s->words != FPGA_FIR_WORDS) {
        return "a FIR has 9216 words (36864 bytes)";
    }
    if (s->sum[0] >= 1u << 21 || s->sum[1] >= 1u << 21) {
        return "the FIR's taps are too large: their absolute sum is 16 or more";
    }
    return NULL;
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
    st->mute = p[1] & 0x20;
    st->mute_fade = p[1] & 0x40;
    st->late = p[1] & 0x80;
    st->rx_rate = p[2] & 7;
    st->src_rate = (p[2] >> 4) & 7;
    st->input_sel = p[3] & 3;
    st->mute_reset = p[3] & 8;
    st->act1 = p[3] & 0x10;
    st->act2 = p[3] & 0x20;
    st->opt_off = p[3] & 0x40;
    st->auto_idle = p[3] & 0x80;
    st->clk_hz = get32(&p[4]);
    st->out_count = get32(&p[8]);
    st->period = get32(&p[12]);
    st->parity_err = get32(&p[16]);
    st->frame_err = get32(&p[20]);
    st->rx_unlocks = get32(&p[24]);
    st->track_unlocks = get32(&p[28]);
    st->frames_p1 = get32(&p[32]);
    st->frames_p2 = get32(&p[36]);
    st->cmd_ok = get32(&p[40]);
    st->cmd_bad = get32(&p[44]);
    st->cs = get32(&p[48]) | (uint64_t)p[52] << 32;
    st->wave = p[53] & 15;
    st->route_a = p[53] & 0x10;
    st->route_b = p[53] & 0x20;
    st->atten = p[54];
    st->sw_count = p[55];
    st->ui_inc = get32(&p[56]);
    st->f_inc = get32(&p[60]);
    st->k_a = get16(&p[64]);
    st->k_b = get16(&p[66]);
    st->sw_lo = get16(&p[68]);
    st->sw_hi = get16(&p[70]);
    st->sw_step = get24(&p[72]);
    st->eq_stage_log2 = p[75] & 7;
    st->eq_kind = (p[75] >> 3) & 1;
    st->slot_crc[0] = get32(&p[76]);
    st->slot_crc[1] = get32(&p[80]);
    st->eq_commits = get32(&p[84]);
    st->tap = p[88] & 3;
    st->eq_bank = (p[88] >> 2) & 1;
    st->eq_change = p[88] & 8;
    st->src = (p[88] >> 4) & 3;
    st->eq_open = p[88] & 0x40;
    st->fir_open = p[88] & 0x80;
    st->fir_bank = (p[89] >> 2) & 1;
    st->latency = p[89] >> 4;
    st->fir_taps = get16(&p[90]);
    st->d_a = get16(&p[92]);
    st->d_b = get16(&p[94]);
    st->fir_seals = get32(&p[104]);
    for (int i = 0; i < 2; i++) {
        st->fir_valid[i] = (p[89] >> i) & 1;
        st->fir_crc[i] = get32(&p[96 + 4 * i]);
        st->in_peak[i] = get32(&p[108 + 4 * i]);
        st->out_peak[i] = get32(&p[116 + 4 * i]);
    }
    st->out_sat = get32(&p[124]);
    st->node_sat = get32(&p[128]);
    st->gen_gap = get16(&p[132]);
    st->seq_seg = p[134] & 7;
    st->seq_run = p[134] & 8;
    st->seq_loud = p[134] & 0x10;
    st->seq_count = p[135];
    st->seq_pattern = get16(&p[136]);

    fpga_sensors_t *s = &st->sensors;
    s->present = p[138] & 0x80;
    if (!s->present) {
        return;
    }
    s->xadc_ok = p[138] & 1;
    s->count_ok = p[138] & 2;
    s->gate_log2 = p[139];
    s->temp_raw = get16(&p[140]);
    s->dip16_raw = get16(&p[142]);
    s->lock_tests = get16(&p[144]);
    s->readings = get16(&p[146]);
    for (int i = 0; i < FPGA_RAILS; i++) {
        s->win[i].lo = get16(&p[148 + 4 * i]);
        s->win[i].hi = get16(&p[150 + 4 * i]);
        s->win[i].sum = get32(&p[164 + 4 * i]);
    }
    s->ref_count = get32(&p[180]);
    s->mon_count = get32(&p[184]);
    s->build_id = get32(&p[188]);
    s->uptime_s = get32(&p[192]);
    s->since_reset_s = get32(&p[196]);
    s->pll_losses = get32(&p[200]);
    s->wd_resets = get32(&p[204]);
    s->max_out = get32(&p[208]);
    s->loss.id = get32(&p[212]);
    s->loss.uptime_s = get32(&p[216]);
    s->loss.tick = get32(&p[220]);
    s->loss.cycles = get32(&p[224]);
    s->loss.wd_resets = get16(&p[228]);
    s->loss.test = p[230] & 1;
}

static bool same_loss(const fpga_loss_t *a, const fpga_loss_t *b)
{
    return a->id == b->id && a->uptime_s == b->uptime_s && a->tick == b->tick &&
           a->cycles == b->cycles && a->wd_resets == b->wd_resets && a->test == b->test;
}

fpga_loss_result_t fpga_loss_log_add(fpga_loss_log_t *log, const fpga_sensors_t *s)
{
    const fpga_loss_t *x = &s->loss;
    if (!s->present || !x->id || x->id > s->pll_losses || s->pll_losses - x->id >= FPGA_LOSSES) {
        return FPGA_LOSS_NONE;
    }
    fpga_loss_t *old = &log->slot[x->id % FPGA_LOSSES];
    if (same_loss(old, x)) {
        return FPGA_LOSS_NONE;
    }
    if (old->id >= x->id) {
        return FPGA_LOSS_CONFLICT;
    }
    *old = *x;
    return FPGA_LOSS_NEW;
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
                     st->requested << 4 | st->mute << 5 | st->mute_fade << 6 |
                     st->late << 7);
    p[2] = (uint8_t)((st->rx_rate & 7) | (st->src_rate & 7) << 4);
    p[3] = (uint8_t)((st->input_sel & 3) | st->mute_reset << 3 | st->act1 << 4 | st->act2 << 5 |
                     st->opt_off << 6 | st->auto_idle << 7);
    put32(&p[4], st->clk_hz);
    put32(&p[8], st->out_count);
    put32(&p[12], st->period);
    put32(&p[16], st->parity_err);
    put32(&p[20], st->frame_err);
    put32(&p[24], st->rx_unlocks);
    put32(&p[28], st->track_unlocks);
    put32(&p[32], st->frames_p1);
    put32(&p[36], st->frames_p2);
    put32(&p[40], st->cmd_ok);
    put32(&p[44], st->cmd_bad);
    put32(&p[48], (uint32_t)st->cs);
    p[52] = (uint8_t)(st->cs >> 32);
    p[53] = (uint8_t)((st->wave & 15) | st->route_a << 4 | st->route_b << 5);
    p[54] = st->atten;
    p[55] = st->sw_count;
    put32(&p[56], st->ui_inc);
    put32(&p[60], st->f_inc);
    put16(&p[64], st->k_a);
    put16(&p[66], st->k_b);
    put16(&p[68], st->sw_lo);
    put16(&p[70], st->sw_hi);
    put24(&p[72], st->sw_step);
    p[75] = (uint8_t)((st->eq_stage_log2 & 7) | (st->eq_kind & 1) << 3);
    put32(&p[76], st->slot_crc[0]);
    put32(&p[80], st->slot_crc[1]);
    put32(&p[84], st->eq_commits);
    p[88] = (uint8_t)((st->tap & 3) | (st->eq_bank & 1) << 2 | st->eq_change << 3 |
                      (st->src & 3) << 4 | st->eq_open << 6 | st->fir_open << 7);
    p[89] = (uint8_t)(st->fir_valid[0] | st->fir_valid[1] << 1 | (st->fir_bank & 1) << 2 |
                      st->latency << 4);
    put16(&p[90], st->fir_taps);
    put16(&p[92], st->d_a);
    put16(&p[94], st->d_b);
    put32(&p[104], st->fir_seals);
    for (int i = 0; i < 2; i++) {
        put32(&p[96 + 4 * i], st->fir_crc[i]);
        put32(&p[108 + 4 * i], st->in_peak[i]);
        put32(&p[116 + 4 * i], st->out_peak[i]);
    }
    put32(&p[124], st->out_sat);
    put32(&p[128], st->node_sat);
    put16(&p[132], st->gen_gap);
    p[134] = (uint8_t)((st->seq_seg & 7) | st->seq_run << 3 | st->seq_loud << 4);
    p[135] = st->seq_count;
    put16(&p[136], st->seq_pattern);

    const fpga_sensors_t *s = &st->sensors;
    if (s->present) {
        p[138] = (uint8_t)(s->xadc_ok | s->count_ok << 1 | 0x80);
        p[139] = s->gate_log2;
        put16(&p[140], s->temp_raw);
        put16(&p[142], s->dip16_raw);
        put16(&p[144], s->lock_tests);
        put16(&p[146], s->readings);
        for (int i = 0; i < FPGA_RAILS; i++) {
            put16(&p[148 + 4 * i], s->win[i].lo);
            put16(&p[150 + 4 * i], s->win[i].hi);
            put32(&p[164 + 4 * i], s->win[i].sum);
        }
        put32(&p[180], s->ref_count);
        put32(&p[184], s->mon_count);
        put32(&p[188], s->build_id);
        put32(&p[192], s->uptime_s);
        put32(&p[196], s->since_reset_s);
        put32(&p[200], s->pll_losses);
        put32(&p[204], s->wd_resets);
        put32(&p[208], s->max_out);
        put32(&p[212], s->loss.id);
        put32(&p[216], s->loss.uptime_s);
        put32(&p[220], s->loss.tick);
        put32(&p[224], s->loss.cycles);
        put16(&p[228], s->loss.wd_resets);
        p[230] = s->loss.test;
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

/* Volts at full scale: supplies 3 V, DIP pin 15 1 V behind the board's divider. */
static const double RAIL_FS[FPGA_RAILS] = {FPGA_DIP_AIN_DIVIDER, 3.0, 3.0, 3.0};

void fpga_window_clear(fpga_window_t *w)
{
    memset(w, 0, sizeof *w);
    for (int i = 0; i < FPGA_RAILS; i++) {
        w->rail[i].lo = 0xFFFF;
    }
}

void fpga_window_add(fpga_window_t *w, const fpga_sensors_t *s)
{
    if (!s->readings) {
        return;
    }
    w->n += s->readings;
    for (int i = 0; i < FPGA_RAILS; i++) {
        if (s->win[i].lo < w->rail[i].lo) {
            w->rail[i].lo = s->win[i].lo;
        }
        if (s->win[i].hi > w->rail[i].hi) {
            w->rail[i].hi = s->win[i].hi;
        }
        w->rail[i].sum += s->win[i].sum;
    }
}

bool fpga_window_rail(const fpga_window_t *w, int rail, fpga_reading_t *r)
{
    memset(r, 0, sizeof *r);
    if (!w->n) {
        return false;
    }
    const double k = RAIL_FS[rail] / 65536;
    r->lo = w->rail[rail].lo * k;
    r->hi = w->rail[rail].hi * k;
    r->avg = (double)w->rail[rail].sum / w->n * k;
    r->full_scale = w->rail[rail].hi >= FPGA_FULL_SCALE;
    return true;
}

double fpga_sens_temp_c(const fpga_sensors_t *s)
{
    return s->temp_raw / 65536.0 * 503.975 - 273.15;
}

double fpga_sens_dip16_v(const fpga_sensors_t *s)
{
    return s->dip16_raw / 65536.0 * FPGA_DIP_AIN_DIVIDER;
}

double fpga_sens_ref_hz(const fpga_sensors_t *s, uint32_t clk_hz)
{
    return s->count_ok ? ldexp((double)s->ref_count * clk_hz, -s->gate_log2) : 0;
}

double fpga_sens_mon_hz(const fpga_sensors_t *s, uint32_t clk_hz)
{
    return s->count_ok ? ldexp((double)s->mon_count * clk_hz, -s->gate_log2) : 0;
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
        if (type != FPGA_T_STATUS || len < 1) {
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
