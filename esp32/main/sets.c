/* The stored filter sets; see sets.h. */
#include "sets.h"

#include <ctype.h>
#include <dirent.h>
#include <errno.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define MAGIC_SET    0x31544553u    /* "SET1" */
#define MAGIC_BACKUP 0x31425145u    /* "EQB1" */
#define MAGIC_SAVED  0x31564153u    /* "SAV1" */
#define CURRENT      SETS_MOUNT "/current"
#define CURRENT_NEW  SETS_MOUNT "/current.new"
#define PATH_LEN     (sizeof SETS_MOUNT + 16)
#define COEF_ONE     (1LL << 44)    /* Q4.44 */
/* Words of an EQ (model/eq_iir.py, bank_image()): per channel 32 stages of 8 numbers, each a low and a high
 * word; in stage 0 number 5 is the gain, 6 the path (the delay, in A's also the source), 7 the bypass's gain. */
#define CH_WORDS     (SETS_EQ_WORDS / 2)
#define STAGE_WORDS  16
#define PATH_WORD    12
#define PATH_F0      ((uint32_t)FPGA_SRC_F0 << 16)
#define CHUNK        256            /* words read or written at a time */

/* A file's head, words: MAGIC, CRC-32 of the head from word 2 on, CRC-32 of all behind the head, number of
 * bands (left | right << 8), warm-up, preamp (float), peaks (2 floats), EQ checksums (2), FIR checksums (2), the
 * name, the FIR's name (28 bytes each, filled up with zeros); the rest 0 */
enum { H_MAGIC, H_CRC, H_BODY, H_BANDS, H_WARM, H_PREAMP, H_PEAK, H_EQ = 8, H_FIR = 10, H_NAME = 12, H_FNAME = 19,
       H_END = 26 };
#define NAME_BYTES   28

static char s_dir;                  /* 'a' or 'b': the one that counts; 0: no storage */
static set_info_t s_set[SETS_MAX + 1];      /* by number; no name: none there */
static uint16_t s_damaged;          /* places (bits 1 to 8) with a file that can't be used */

static bool fail(char *why, const char *text)
{
    snprintf(why, SETS_WHY, "%s", text);
    return false;
}

static const char WRITE_FAILED[] = "the flash could not be written";

static bool write_failed(char *why)
{
    snprintf(why, SETS_WHY, "%s (%s)", WRITE_FAILED, strerror(errno));
    return false;
}

static char other(char dir)
{
    return dir == 'a' ? 'b' : 'a';
}

static void path_of(char out[PATH_LEN], char dir, const char *file)
{
    snprintf(out, PATH_LEN, SETS_MOUNT "/%c/%s", dir, file);
}

static void set_path(char out[PATH_LEN], char dir, int id)
{
    snprintf(out, PATH_LEN, SETS_MOUNT "/%c/%d.set", dir, id);
}

static void new_path(char out[PATH_LEN], char dir)
{
    path_of(out, dir, "new.tmp");
}

static float to_float(uint32_t w)
{
    float f;
    memcpy(&f, &w, sizeof f);
    return f;
}

static int64_t coef(const uint32_t *w)      /* 48 bits; the rest of the high word is ignored */
{
    return (int64_t)((uint64_t)(w[1] & 0xFFFF) << 48 | (uint64_t)w[0] << 16) >> 16;
}

/* ---- "Default" ------------------------------------------------------------------------------ */

/* Flat: one tap of 2^16, one half, at 1,024, and a gain of 2: exactly the input, 1,024 samples later. As
 * host/sets.py makes it (esp32/test/test_sim.py), which also checks the checksums. */
#define DEFAULT_EQ_F0  0x8a1cffbeu
#define DEFAULT_EQ_F1  0x0d04dbccu
#define DEFAULT_FIR_F0 0x1768b8f3u
#define DEFAULT_FIR_F1 0x08e94c33u
static const set_info_t DEFAULT = {
    .id = SETS_DEFAULT, .name = "Default", .fir = "flat", .peak = {1024, 1024},
    .crc = 0, .eq_crc = {DEFAULT_EQ_F0, DEFAULT_EQ_F1},
    .fir_crc = {DEFAULT_FIR_F0, DEFAULT_FIR_F1},
};

static void default_eq(uint32_t *words)
{
    memset(words, 0, 4 * SETS_EQ_WORDS);
    for (int i = 0; i < SETS_EQ_WORDS; i += STAGE_WORDS) {
        words[i + 1] = (uint32_t)(COEF_ONE >> 32);              /* b0 = 1 */
    }
    for (int ch = 0; ch < 2; ch++) {
        uint32_t *w = &words[ch * CH_WORDS];
        w[11] = (uint32_t)(2 * COEF_ONE >> 32);                 /* the gain */
        w[15] = (uint32_t)(COEF_ONE >> 32);                     /* the bypass's */
        w[PATH_WORD] = ch ? 0 : PATH_F0;
    }
}

/* Word i of its FIR: 18 bits a tap, LSB first; tap 1,024 of each channel is 2^16. */
static uint32_t default_fir(size_t i)
{
    for (size_t ch = 0; ch < 2; ch++) {
        const size_t bit = 18 * (ch * FPGA_FIR_TAPS + 1024) + 16;
        if (i == bit / 32) {
            return 1u << bit % 32;
        }
    }
    return 0;
}

/* ---- names ------------------------------------------------------------------------------------ */

static bool same_name(const char *a, const char *b)     /* in any spelling of upper and lower case */
{
    for (; *a && tolower((unsigned char)*a) == tolower((unsigned char)*b); a++, b++) {
    }
    return !*a && !*b;
}

static bool letters_ok(const char *name)
{
    size_t n = 0;
    for (; name[n]; n++) {
        const char c = name[n];
        const bool ok = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') ||
                        c == '-' || c == '_';
        if (!ok || n == SETS_NAME_MAX) {
            return false;
        }
    }
    return n > 0;
}

bool sets_name_ok(const char *name)
{
    return letters_ok(name) && !same_name(name, DEFAULT.name);
}

bool sets_name_free(const char *name, int but)
{
    for (int id = 1; id <= SETS_MAX; id++) {
        if (id != but && !strcmp(s_set[id].name, name)) {
            return false;
        }
    }
    return true;
}

/* A name in a head: its bytes, and zeros to the end. */
static bool take_name(const uint32_t *w, char out[SETS_NAME_MAX + 1])
{
    char b[NAME_BYTES];
    memcpy(b, w, sizeof b);
    const size_t n = strnlen(b, sizeof b);
    for (size_t i = n; i < sizeof b; i++) {
        if (b[i]) {
            return false;
        }
    }
    if (n > SETS_NAME_MAX) {
        return false;
    }
    memcpy(out, b, n + 1);
    return true;
}

/* ---- checking ------------------------------------------------------------------------------------ */

static bool take_head(const uint32_t h[SETS_HEAD_WORDS], set_info_t *s, char *why)
{
    memset(s, 0, sizeof *s);
    if (h[H_MAGIC] != MAGIC_SET) {
        return fail(why, "this is no filter set of this firmware's format");
    }
    if (h[H_CRC] != fpga_eq_crc(&h[2], SETS_HEAD_WORDS - 2)) {
        return fail(why, "the set's head is damaged");
    }
    for (int i = H_END; i < SETS_HEAD_WORDS; i++) {
        if (h[i]) {
            return fail(why, "the set is of a newer format");
        }
    }
    if (!take_name(&h[H_NAME], s->name) || !sets_name_ok(s->name)) {
        return fail(why, "a set's name has 1 to 24 letters, digits, '-' or '_', and is not \"Default\"");
    }
    if (!take_name(&h[H_FNAME], s->fir) || !letters_ok(s->fir)) {
        return fail(why, "the FIR's name has 1 to 24 letters, digits, '-' or '_'");
    }
    s->crc = h[H_CRC];
    s->bands[0] = h[H_BANDS] & 0xFF;
    s->bands[1] = h[H_BANDS] >> 8 & 0xFF;
    if (h[H_BANDS] >> 16 || s->bands[0] > SETS_BANDS || s->bands[1] > SETS_BANDS) {
        return fail(why, "a set has at most 32 bands per channel");
    }
    if (h[H_WARM] > SETS_WARM_MAX) {
        return fail(why, "the filters' warm-up is over 5 s");
    }
    s->warm = (uint16_t)h[H_WARM];
    s->preamp_db = to_float(h[H_PREAMP]);
    for (int i = 0; i < 2; i++) {
        s->peak[i] = to_float(h[H_PEAK + i]);
        s->eq_crc[i] = h[H_EQ + i];
        s->fir_crc[i] = h[H_FIR + i];
        if (!(s->peak[i] >= 0 && s->peak[i] < FPGA_FIR_TAPS)) {
            return fail(why, "the FIR's peak is not within its taps");
        }
        if (!s->eq_crc[i] || !s->fir_crc[i]) {
            return fail(why, "a checksum of 0 can't be told from an empty slot: change the set a little");
        }
    }
    if (!(fabsf(s->preamp_db) <= 100)) {
        return fail(why, "the preamp is not within 100 dB");
    }
    return true;
}

static size_t file_words(const set_info_t *s)
{
    return SETS_HEAD_WORDS + 4 * (size_t)(s->bands[0] + s->bands[1]) + SETS_EQ_WORDS + FPGA_FIR_WORDS;
}

static bool take_band(const uint32_t w[4], set_band_t *b)
{
    *b = (set_band_t){.type = w[0] & 0xFF, .channel = w[0] >> 8 & 0xFF, .on = w[0] >> 16 & 1,
                      .f = to_float(w[1]), .gain_db = to_float(w[2]), .q = to_float(w[3])};
    return w[0] >> 17 == 0 && b->type < SET_BAND_TYPES && b->channel < 2 && isfinite(b->f) &&
           isfinite(b->gain_db) && isfinite(b->q);
}

/* An EQ that the FPGA takes: as its checksums say, with the path of a set, and no filter runs away. */
static bool check_eq(uint32_t *eq, const set_info_t *s, char *why)
{
    if (eq[PATH_WORD] != PATH_F0 || eq[PATH_WORD + CH_WORDS]) {
        return fail(why, "the EQ's path must be the FIR, and no delay for the bypass");
    }
    if (fpga_eq_crc(eq, SETS_EQ_WORDS) != s->eq_crc[0]) {
        return fail(why, "the EQ is not the one of its checksum");
    }
    eq[PATH_WORD] = (uint32_t)FPGA_SRC_F1 << 16;
    const bool same = fpga_eq_crc(eq, SETS_EQ_WORDS) == s->eq_crc[1];
    eq[PATH_WORD] = PATH_F0;
    if (!same) {
        return fail(why, "the EQ's second checksum is wrong");
    }
    for (int ch = 0; ch < 2; ch++) {
        const uint32_t *w = &eq[ch * CH_WORDS];
        if (coef(&w[14]) != COEF_ONE) {
            return fail(why, "the bypass's gain must be 1");
        }
        for (int stage = 0; stage < CH_WORDS / STAGE_WORDS; stage++, w += STAGE_WORDS) {
            const int64_t a1 = coef(&w[6]), a2 = coef(&w[8]);       /* both negated */
            if (llabs(a2) >= COEF_ONE || llabs(a1) >= COEF_ONE - a2) {
                snprintf(why, SETS_WHY, "the EQ's channel %c, stage %d is unstable", 'A' + ch, stage);
                return false;
            }
        }
    }
    return true;
}

void sets_check_init(set_check_t *c)
{
    memset(c, 0, sizeof *c);
    fpga_fir_scan_init(&c->fir);
}

bool sets_check_add(set_check_t *c, const uint32_t *words, size_t n, char why[SETS_WHY])
{
    for (size_t i = 0; i < n;) {
        if (c->at < SETS_HEAD_WORDS) {
            c->head[c->at++] = words[i++];
            if (c->at == SETS_HEAD_WORDS) {
                if (!take_head(c->head, &c->info, why)) {
                    return false;
                }
                c->size = file_words(&c->info);
            }
            continue;
        }
        const size_t fir_at = c->size - FPGA_FIR_WORDS, eq_at = fir_at - SETS_EQ_WORDS;
        size_t k = 1;
        if (c->at >= c->size) {
            return fail(why, "the set is longer than its head says");
        } else if (c->at >= fir_at) {
            k = n - i < c->size - c->at ? n - i : c->size - c->at;
            fpga_fir_scan_add(&c->fir, &words[i], k);
        } else if (c->at >= eq_at) {
            c->eq[c->at - eq_at] = words[i];
        } else {                                            /* a band: its 4 words gather in eq */
            const size_t w = (c->at - SETS_HEAD_WORDS) % 4;
            c->eq[w] = words[i];
            set_band_t b;
            if (w == 3) {
                const size_t no = (c->at - SETS_HEAD_WORDS) / 4;
                if (!take_band(c->eq, &b) || b.channel != (no >= c->info.bands[0])) {
                    return fail(why, "the list of bands is damaged");
                }
                c->info.bands_on[b.channel] += b.on;
            }
        }
        for (size_t j = 0; j < k; j++) {
            const uint32_t w = words[i + j];
            const uint8_t b[4] = {(uint8_t)w, (uint8_t)(w >> 8), (uint8_t)(w >> 16), (uint8_t)(w >> 24)};
            c->body_crc = fpga_crc32(c->body_crc, b, sizeof b);
        }
        c->at += k;
        i += k;
        if (c->at == fir_at && !check_eq(c->eq, &c->info, why)) {
            return false;
        }
    }
    return true;
}

bool sets_check_done(set_check_t *c, char why[SETS_WHY])
{
    if (c->at < SETS_HEAD_WORDS || c->at != c->size) {
        return fail(why, "the set is not complete");
    }
    if (c->body_crc != c->head[H_BODY]) {
        return fail(why, "the set is damaged: its checksum is wrong");
    }
    const char *bad = fpga_fir_scan_problem(&c->fir);
    if (bad) {
        return fail(why, bad);
    }
    if (c->fir.bank_crc[0] != c->info.fir_crc[0] || c->fir.bank_crc[1] != c->info.fir_crc[1]) {
        return fail(why, "the FIR is not the one of its checksums");
    }
    return true;
}

/* ---- files ------------------------------------------------------------------------------------------- */

/* Reads n words; false also at the end of the file. */
static bool get(FILE *f, uint32_t *words, size_t n)
{
    return fread(words, 4, n, f) == n;
}

/* A whole file through the check, and its contents to put() (NULL: nowhere). c is the caller's: it is big. */
static bool scan_file(const char *path, set_check_t *c, sets_put_fn put, void *ctx, char *why)
{
    sets_check_init(c);
    uint32_t *buf = malloc(4 * CHUNK);
    FILE *f = buf ? fopen(path, "rb") : NULL;
    bool ok = f != NULL || fail(why, buf ? "the file is missing" : "out of memory");
    size_t n = 0;
    while (ok && (n = fread(buf, 1, 4 * CHUNK, f)) > 0) {
        ok = (n % 4 == 0 || fail(why, "the set is not complete")) && sets_check_add(c, buf, n / 4, why) &&
             (!put || put(buf, n, ctx) || fail(why, "the connection broke off"));
    }
    if (f) {
        fclose(f);
    }
    free(buf);
    return ok && sets_check_done(c, why);
}

/* The head of a stored file, and how many of its bands are on. */
static bool read_head(FILE *f, set_info_t *s, char *why)
{
    uint32_t h[SETS_HEAD_WORDS], w[4];
    struct stat st;
    set_band_t b;
    if (!get(f, h, SETS_HEAD_WORDS) || !take_head(h, s, why)) {
        return false;
    }
    if (fstat(fileno(f), &st) || (size_t)st.st_size != 4 * file_words(s)) {
        return fail(why, "its file has the wrong size");
    }
    for (int i = 0; i < s->bands[0] + s->bands[1]; i++) {
        if (!get(f, w, 4) || !take_band(w, &b)) {
            return fail(why, "its list of bands is damaged");
        }
        s->bands_on[b.channel] += b.on;
    }
    return true;
}

/* Everything in a directory goes, the directory stays. */
static void empty_dir(char dir)
{
    char path[PATH_LEN + 256];
    snprintf(path, sizeof path, SETS_MOUNT "/%c", dir);
    for (int round = 0; round < 64; round++) {      /* (a file deleted may disturb the listing) */
        DIR *d = opendir(path);
        char name[64] = "";
        for (struct dirent *e; d && !name[0] && (e = readdir(d));) {
            if (e->d_name[0] != '.') {
                snprintf(name, sizeof name, "%.63s", e->d_name);
            }
        }
        if (d) {
            closedir(d);
        }
        if (!name[0]) {
            return;
        }
        snprintf(path, sizeof path, SETS_MOUNT "/%c/%s", dir, name);
        if (unlink(path)) {
            return;
        }
        snprintf(path, sizeof path, SETS_MOUNT "/%c", dir);
    }
}

/* `current` names this directory from now on: one rename. */
static bool set_current(char dir, char *why)
{
    FILE *f = fopen(CURRENT_NEW, "wb");
    bool ok = f && fputc(dir, f) == dir;
    ok = f && !fclose(f) && ok;
    return (ok && !rename(CURRENT_NEW, CURRENT)) || write_failed(why);
}

static bool is_empty(char dir)
{
    char name[PATH_LEN];
    snprintf(name, sizeof name, SETS_MOUNT "/%c", dir);
    DIR *d = opendir(name);
    bool empty = d != NULL;
    for (struct dirent *e; empty && (e = readdir(d));) {
        empty = e->d_name[0] == '.';
    }
    if (d) {
        closedir(d);
    }
    return empty;
}

/* The directory that counts. At the first start there is no such file yet, and nothing in `b`; in any other case without
 * an answer the storage is damaged, and nothing may be tidied up. */
static char get_current(char *why)
{
    FILE *f = fopen(CURRENT, "rb");
    if (!f && errno == ENOENT && is_empty('b')) {
        return set_current('a', why) ? 'a' : 0;
    }
    const int c = f ? fgetc(f) : 0;
    if (f) {
        fclose(f);
    }
    if (c != 'a' && c != 'b') {
        fail(why, "the storage is damaged: it does not say where the sets are");
        return 0;
    }
    return (char)c;
}

/* Until 2026-12-31 the partition had settings.json, and FIRs and presets as <name>.fir, <name>.pre. */
static void delete_old_scheme(void)
{
    for (int round = 0; round < 64; round++) {
        DIR *d = opendir(SETS_MOUNT);
        char path[PATH_LEN + 64] = "";
        for (struct dirent *e; d && !path[0] && (e = readdir(d));) {
            const char *dot = strrchr(e->d_name, '.');
            if (dot && dot != e->d_name && (!strcmp(dot, ".fir") || !strcmp(dot, ".pre") || !strcmp(dot, ".json") || !strcmp(dot, ".new"))) {
                snprintf(path, sizeof path, SETS_MOUNT "/%.63s", e->d_name);
            }
        }
        if (d) {
            closedir(d);
        }
        if (!path[0] || unlink(path)) {
            return;
        }
    }
}

/* The heads of all sets in the directory that counts. One that can't be read is left out and remembered. */
static void read_index(void)
{
    char path[PATH_LEN], why[SETS_WHY];
    memset(s_set, 0, sizeof s_set);
    s_damaged = 0;
    s_set[SETS_DEFAULT] = DEFAULT;
    for (int id = 1; id <= SETS_MAX; id++) {
        set_path(path, s_dir, id);
        FILE *f = fopen(path, "rb");
        if (f) {
            set_info_t s;
            if (read_head(f, &s, why) && sets_name_free(s.name, id)) {
                s.id = (uint8_t)id;
                s_set[id] = s;
            }
            fclose(f);
        }
        if (!s_set[id].name[0] && (f || errno != ENOENT)) {
            s_damaged |= (uint16_t)(1u << id);
        }
    }
}

void sets_start_without(void)
{
    s_dir = 0;
    s_damaged = 0;
    memset(s_set, 0, sizeof s_set);
    s_set[SETS_DEFAULT] = DEFAULT;
}

bool sets_start(char why[SETS_WHY])
{
    sets_start_without();
    struct stat st;
    for (char dir = 'a'; dir <= 'b'; dir++) {
        char path[PATH_LEN];
        snprintf(path, sizeof path, SETS_MOUNT "/%c", dir);
        if (stat(path, &st) && mkdir(path, 0777)) {
            return write_failed(why);
        }
    }
    const char dir = get_current(why);
    if (!dir) {
        return false;
    }
    s_dir = dir;
    delete_old_scheme();
    sets_tidy();
    char path[PATH_LEN];
    new_path(path, s_dir);
    unlink(path);
    read_index();
    return true;
}

/* ---- what is saved ---------------------------------------------------------------------------------- */

/* MAGIC, input, set, switches (b0 bypass, b1 auto idle), the checksums of the set's EQ and FIR (for sets_saved()), CRC-32 of these */
#define SAVED_WORDS 7

static uint32_t switches_of(const saved_t *s)
{
    return (uint32_t)s->bypass | (uint32_t)s->auto_idle << 1;
}

static bool take_saved(const uint32_t w[3], saved_t *s)
{
    *s = (saved_t){.input = (uint8_t)w[0], .set = (uint8_t)w[1], .bypass = w[2] & 1, .auto_idle = w[2] & 2};
    return (w[0] == FPGA_INPUT_OPTICAL || w[0] == FPGA_INPUT_COAX) && w[1] <= SETS_MAX && w[2] <= 3;
}

static bool write_saved(char dir, const saved_t *s, uint32_t eq_crc, uint32_t fir_crc, char *why)
{
    uint32_t w[SAVED_WORDS] = {MAGIC_SAVED, s->input, s->set, switches_of(s), eq_crc, fir_crc}, back[SAVED_WORDS] = {0};
    w[SAVED_WORDS - 1] = fpga_eq_crc(w, SAVED_WORDS - 1);
    char tmp[PATH_LEN], path[PATH_LEN];
    new_path(tmp, dir);
    path_of(path, dir, "saved.cfg");
    FILE *f = fopen(tmp, "wb");
    bool ok = f && fwrite(w, 4, SAVED_WORDS, f) == SAVED_WORDS;
    ok = f && !fclose(f) && ok;
    if (!ok) {
        return write_failed(why);
    }
    f = fopen(tmp, "rb");
    ok = f && get(f, back, SAVED_WORDS) && !memcmp(back, w, sizeof w);
    if (f) {
        fclose(f);
    }
    if (!ok) {
        return fail(why, "the flash did not keep what was written");
    }
    return !rename(tmp, path) || write_failed(why);
}

static bool sounds_like(int id, uint32_t eq_crc, uint32_t fir_crc)
{
    const set_info_t *s = sets_find(id);
    return s && (!id || (s->eq_crc[0] == eq_crc && s->fir_crc[0] == fir_crc));
}

bool sets_saved(saved_t *out, char why[SETS_WHY])
{
    why[0] = '\0';
    if (!s_dir) {
        return fail(why, "the storage can't be opened");
    }
    char path[PATH_LEN];
    path_of(path, s_dir, "saved.cfg");
    struct stat st;
    if (stat(path, &st)) {
        return errno == ENOENT ? false : write_failed(why);
    }
    uint32_t w[SAVED_WORDS];
    FILE *f = fopen(path, "rb");
    const bool ok = f && get(f, w, SAVED_WORDS) && w[0] == MAGIC_SAVED &&
                    w[SAVED_WORDS - 1] == fpga_eq_crc(w, SAVED_WORDS - 1) && take_saved(&w[1], out);
    if (f) {
        fclose(f);
    }
    /* Its file may have been missing or damaged, and another set stored in its place, or the same one in another
     * place. The name says nothing: sets can be renamed. */
    if (ok && !sounds_like(out->set, w[4], w[5])) {
        out->set = SETS_NONE;
        for (int id = SETS_MAX; id >= 1; id--) {
            out->set = sounds_like(id, w[4], w[5]) ? (uint8_t)id : out->set;
        }
    }
    return ok || fail(why, "the file of the saved settings is damaged");
}

bool sets_save(const saved_t *s, char why[SETS_WHY])
{
    const set_info_t *set = sets_find(s->set);
    if (!s_dir || !set) {
        return fail(why, s_dir ? "the set is not there (any more)" : "the storage can't be opened");
    }
    return write_saved(s_dir, s, set->eq_crc[0], set->fir_crc[0], why);
}

/* ---- reading ------------------------------------------------------------------------------------------- */

bool sets_damaged(int id)
{
    return id >= 1 && id <= SETS_MAX && s_damaged >> id & 1;
}

const set_info_t *sets_find(int id)
{
    return id >= 0 && id <= SETS_MAX && s_set[id].name[0] ? &s_set[id] : NULL;
}

static int by_name(const void *a, const void *b)
{
    return strcmp((*(const set_info_t *const *)a)->name, (*(const set_info_t *const *)b)->name);
}

int sets_list(const set_info_t *out[SETS_MAX + 1])
{
    int n = 0;
    for (int id = 0; id <= SETS_MAX; id++) {
        if (s_set[id].name[0]) {
            out[n++] = &s_set[id];
        }
    }
    if (n > 1) {
        qsort(&out[1], (size_t)n - 1, sizeof *out, by_name);
    }
    return n;
}

/* A stored set's file, `words` behind its start; NULL: there is none, or another one than the index says. */
static FILE *open_at(int id, size_t words)
{
    char path[PATH_LEN];
    uint32_t h[2];
    const set_info_t *s = sets_find(id);
    if (!s || !id) {
        return NULL;
    }
    set_path(path, s_dir, id);
    FILE *f = fopen(path, "rb");
    if (f && (!get(f, h, 2) || h[H_CRC] != s->crc || fseek(f, (long)(4 * words), SEEK_SET))) {
        fclose(f);
        f = NULL;
    }
    return f;
}

static size_t eq_at(const set_info_t *s)
{
    return file_words(s) - FPGA_FIR_WORDS - SETS_EQ_WORDS;
}

bool sets_read_eq(int id, uint32_t words[SETS_EQ_WORDS])
{
    const set_info_t *s = sets_find(id);
    if (!s) {
        return false;
    }
    if (!id) {
        default_eq(words);
        return true;
    }
    FILE *f = open_at(id, eq_at(s));
    const bool ok = f && get(f, words, SETS_EQ_WORDS) && fpga_eq_crc(words, SETS_EQ_WORDS) == s->eq_crc[0];
    if (f) {
        fclose(f);
    }
    return ok;
}

bool sets_read_bands(int id, set_band_t out[2 * SETS_BANDS])
{
    const set_info_t *s = sets_find(id);
    const int n = s ? s->bands[0] + s->bands[1] : 0;
    if (!n) {
        return s != NULL;
    }
    FILE *f = open_at(id, SETS_HEAD_WORDS);
    uint32_t w[4];
    bool ok = f != NULL;
    for (int i = 0; ok && i < n; i++) {
        ok = get(f, w, 4) && take_band(w, &out[i]);
    }
    if (f) {
        fclose(f);
    }
    return ok;
}

bool sets_fir_open(int id, set_fir_t *r)
{
    const set_info_t *s = sets_find(id);
    *r = (set_fir_t){0};
    if (!id) {
        return true;
    }
    r->f = s ? open_at(id, file_words(s) - FPGA_FIR_WORDS) : NULL;
    return r->f != NULL;
}

bool sets_fir_read(set_fir_t *r, uint32_t *words, size_t n)
{
    if (r->f) {
        return get(r->f, words, n);
    }
    for (size_t i = 0; i < n; i++) {
        words[i] = default_fir(r->at++);
    }
    return true;
}

void sets_fir_close(set_fir_t *r)
{
    if (r->f) {
        fclose(r->f);
        r->f = NULL;
    }
}

/* ---- storing ----------------------------------------------------------------------------------------------- */

/* Bytes as they come, to whole words, low byte first. Returns whether *out is one now. */
static bool gather(uint32_t *part, size_t *bytes, uint8_t b, uint32_t *out)
{
    *part |= (uint32_t)b << 8 * (*bytes % 4);
    if (++*bytes % 4) {
        return false;
    }
    *out = *part;
    *part = 0;
    return true;
}

bool sets_begin(set_writer_t *w, char why[SETS_WHY])
{
    char path[PATH_LEN];
    w->f = NULL;
    w->part = 0;
    w->bytes = 0;
    sets_check_init(&w->check);
    if (!s_dir) {
        return fail(why, "the storage can't be opened");
    }
    new_path(path, s_dir);
    w->f = fopen(path, "wb");
    return w->f != NULL || write_failed(why);
}

bool sets_add(set_writer_t *w, const uint8_t *data, size_t n, char why[SETS_WHY])
{
    for (size_t i = 0; i < n; i++) {
        uint32_t word;
        if (gather(&w->part, &w->bytes, data[i], &word) && !sets_check_add(&w->check, &word, 1, why)) {
            return false;
        }
    }
    return fwrite(data, 1, n, w->f) == n || write_failed(why);
}

bool sets_finish(set_writer_t *w, char why[SETS_WHY])
{
    if (w->bytes % 4) {
        return fail(why, "the set is not complete");
    }
    if (!sets_check_done(&w->check, why)) {
        return false;
    }
    const bool ok = !fclose(w->f);
    w->f = NULL;
    if (!ok) {
        return write_failed(why);
    }
    char path[PATH_LEN];
    const uint32_t crc = w->check.info.crc;
    new_path(path, s_dir);                          /* what the flash has now */
    return (scan_file(path, &w->check, NULL, NULL, why) && w->check.info.crc == crc) ||
           fail(why, "the flash did not keep what was written");
}

int sets_place(const set_info_t *s)
{
    int free_id = 0, damaged_id = 0;
    for (int id = SETS_MAX; id >= 1; id--) {
        if (!strcmp(s_set[id].name, s->name)) {
            return id;
        }
        if (sets_damaged(id)) {
            damaged_id = id;
        } else if (!s_set[id].name[0]) {
            free_id = id;
        }
    }
    return damaged_id ? damaged_id : free_id;
}

bool sets_keep(set_writer_t *w, int id, char why[SETS_WHY])
{
    char tmp[PATH_LEN], path[PATH_LEN];
    new_path(tmp, s_dir);
    set_path(path, s_dir, id);
    if (rename(tmp, path)) {
        return write_failed(why);
    }
    s_set[id] = w->check.info;
    s_set[id].id = (uint8_t)id;
    s_damaged &= (uint16_t)~(1u << id);
    return true;
}

void sets_drop(set_writer_t *w)
{
    char path[PATH_LEN];
    if (w->f) {
        fclose(w->f);
        w->f = NULL;
    }
    if (s_dir) {
        new_path(path, s_dir);
        unlink(path);
    }
}

/* The file again with another name in its head; the rest is copied. */
bool sets_rename(int id, const char *name, char why[SETS_WHY])
{
    if (!sets_find(id) || !id) {
        return fail(why, "there is no such set");
    }
    FILE *f = open_at(id, 0);
    set_writer_t *w = malloc(sizeof *w);
    uint32_t *buf = malloc(4 * CHUNK);
    bool ok = f && w && buf;
    if (!ok) {
        fail(why, f ? "out of memory" : "the set's file is damaged");
    } else if ((ok = sets_begin(w, why))) {
        ok = get(f, buf, SETS_HEAD_WORDS) || fail(why, "the set's file is damaged");
        size_t n = SETS_HEAD_WORDS;
        if (ok) {
            char field[NAME_BYTES] = "";
            snprintf(field, sizeof field, "%s", name);
            memcpy(&buf[H_NAME], field, sizeof field);
            buf[H_CRC] = fpga_eq_crc(&buf[2], SETS_HEAD_WORDS - 2);
        }
        while (ok && n) {
            ok = sets_add(w, (const uint8_t *)buf, 4 * n, why);
            n = fread(buf, 4, CHUNK, f);
        }
        fclose(f);                      /* LittleFS renames nothing over an open file */
        f = NULL;
        ok = ok && sets_finish(w, why) && sets_keep(w, id, why);
        if (!ok) {
            sets_drop(w);
        }
    }
    if (f) {
        fclose(f);
    }
    free(w);
    free(buf);
    return ok;
}

bool sets_delete(int id, char why[SETS_WHY])
{
    char path[PATH_LEN];
    if ((!sets_find(id) && !sets_damaged(id)) || !id) {
        return fail(why, "there is no such set");
    }
    set_path(path, s_dir, id);
    if (unlink(path) && errno != ENOENT) {
        return write_failed(why);
    }
    memset(&s_set[id], 0, sizeof s_set[id]);
    s_damaged &= (uint16_t)~(1u << id);
    return true;
}

/* ---- backup ------------------------------------------------------------------------------------------------------ */

/* Words: MAGIC, number of sets, what is saved (input, set, switches as in saved.cfg); then per set its number, its length in
 * words and its file; at the end the CRC-32 of all before it. */
enum { IN_HEAD, IN_ID, IN_LENGTH, IN_SET, IN_CRC, IN_END };

typedef struct {
    sets_put_fn put;
    void *ctx;
    uint32_t crc;
} crc_put_t;

static bool put_with_crc(const void *data, size_t n, void *ctx)
{
    crc_put_t *p = ctx;
    p->crc = fpga_crc32(p->crc, data, n);
    return p->put(data, n, p->ctx);
}

/* With put NULL it only checks. */
static bool walk(sets_put_fn put, void *ctx, char *why)
{
    set_check_t *c = malloc(sizeof *c);
    bool ok = c != NULL || fail(why, "out of memory");
    for (int id = 1; ok && id <= SETS_MAX; id++) {
        char path[PATH_LEN], what[SETS_WHY];
        if (!s_set[id].name[0]) {
            continue;
        }
        const uint32_t w[2] = {(uint32_t)id, (uint32_t)file_words(&s_set[id])};
        set_path(path, s_dir, id);
        ok = (!put || put(w, sizeof w, ctx)) && scan_file(path, c, put, ctx, what) && c->info.crc == s_set[id].crc;
        if (!ok) {
            snprintf(why, SETS_WHY, "the set \"%s\" is damaged", s_set[id].name);
        }
    }
    free(c);
    return ok;
}

bool sets_whole(int id)
{
    const set_info_t *s = sets_find(id);
    if (!id || !s) {
        return s != NULL;
    }
    char path[PATH_LEN], why[SETS_WHY];
    set_check_t *c = malloc(sizeof *c);
    set_path(path, s_dir, id);
    const bool ok = c && scan_file(path, c, NULL, NULL, why) && c->info.crc == s->crc;
    free(c);
    return ok;
}

bool sets_verify(char why[SETS_WHY])
{
    saved_t s;
    for (int id = 1; id <= SETS_MAX; id++) {
        if (sets_damaged(id)) {
            snprintf(why, SETS_WHY, "the stored set number %d is damaged; the next set stored takes its place", id);
            return false;
        }
    }
    const bool saved = sets_saved(&s, why);
    if (!saved && why[0]) {
        return false;
    }
    if (saved && s.set == SETS_NONE) {
        return fail(why, "the saved set is missing: choose another one and save first");
    }
    return walk(NULL, NULL, why);
}

void sets_explain(char why[SETS_WHY])
{
    char text[SETS_WHY];
    if (strncmp(why, WRITE_FAILED, sizeof WRITE_FAILED - 1) || !s_dir) {
        return;
    }
    for (int id = 1; id <= SETS_MAX; id++) {
        if (sets_damaged(id)) {
            snprintf(why, SETS_WHY, "%s: set number %d is damaged, delete it first (sets.py delete '#%d')", WRITE_FAILED, id, id);
            return;
        }
    }
    if (!walk(NULL, NULL, text)) {
        snprintf(why, SETS_WHY, "%s: %.60s, delete it first", WRITE_FAILED, text);
    }
}

bool sets_export(sets_put_fn put, void *ctx)
{
    char why[SETS_WHY];
    saved_t s = {.input = FPGA_INPUT_OPTICAL, .set = SETS_DEFAULT};         /* nothing saved */
    if (!sets_saved(&s, why) && why[0]) {
        return false;
    }
    uint32_t n = 0;
    for (int id = 1; id <= SETS_MAX; id++) {
        n += s_set[id].name[0] != '\0';
    }
    crc_put_t p = {.put = put, .ctx = ctx};
    const uint32_t head[5] = {MAGIC_BACKUP, n, s.input, s.set, switches_of(&s)};
    if (!put_with_crc(head, sizeof head, &p) || !walk(put_with_crc, &p, why)) {
        return false;
    }
    return put(&p.crc, 4, ctx);
}

bool sets_import_begin(set_import_t *m, char why[SETS_WHY])
{
    memset(m, 0, sizeof *m);
    if (!s_dir) {
        return fail(why, "the storage can't be opened");
    }
    sets_tidy();
    return true;
}

static bool import_word(set_import_t *m, uint32_t w, char *why)
{
    char path[PATH_LEN];
    if (m->state == IN_CRC) {
        m->state = IN_END;
        m->done = w == m->crc;
        return m->done || fail(why, "the backup is damaged: its checksum is wrong");
    }
    if (m->state == IN_END) {
        return fail(why, "the backup is longer than it says");
    }
    const uint8_t b[4] = {(uint8_t)w, (uint8_t)(w >> 8), (uint8_t)(w >> 16), (uint8_t)(w >> 24)};
    m->crc = fpga_crc32(m->crc, b, sizeof b);
    saved_t s;
    switch (m->state) {
    case IN_HEAD:
        m->head[m->n++] = w;
        if (m->n == 1 && w != MAGIC_BACKUP) {
            return fail(why, "this is no backup of this firmware's format");
        }
        if (m->n < 5) {
            return true;
        }
        if (m->head[1] > SETS_MAX || !take_saved(&m->head[2], &s)) {
            return fail(why, "the backup is damaged: its head makes no sense");
        }
        m->n = 0;
        m->left = (int)m->head[1];
        m->state = m->left ? IN_ID : IN_CRC;
        return true;
    case IN_ID:
        if (w < 1 || w > SETS_MAX || m->ids >> w & 1) {
            return fail(why, "the backup is damaged: a set's number makes no sense");
        }
        m->ids |= (uint16_t)(1u << w);
        m->id = w;
        m->state = IN_LENGTH;
        return true;
    case IN_LENGTH:
        m->words_left = w;
        if (w < SETS_HEAD_WORDS + SETS_EQ_WORDS + FPGA_FIR_WORDS || 4 * (size_t)w > SETS_FILE_MAX) {
            return fail(why, "the backup is damaged: a set's length makes no sense");
        }
        sets_check_init(&m->check);
        set_path(path, other(s_dir), (int)m->id);
        m->f = fopen(path, "wb");
        m->state = IN_SET;
        return m->f != NULL || write_failed(why);
    default:
        if (!sets_check_add(&m->check, &w, 1, why)) {
            return false;
        }
        if (fwrite(&w, 4, 1, m->f) != 1) {
            return write_failed(why);
        }
        if (--m->words_left) {
            return true;
        }
        if (!sets_check_done(&m->check, why)) {
            return false;
        }
        for (int i = 0; i < m->n; i++) {
            if (!strcmp(m->names[i], m->check.info.name)) {
                return fail(why, "two sets in the backup have the same name");
            }
        }
        strcpy(m->names[m->n++], m->check.info.name);
        if (m->id == m->head[3]) {
            m->saved_eq = m->check.info.eq_crc[0];
            m->saved_fir = m->check.info.fir_crc[0];
        }
        const bool ok = !fclose(m->f);
        m->f = NULL;
        m->state = --m->left ? IN_ID : IN_CRC;
        return ok || write_failed(why);
    }
}

bool sets_import_add(set_import_t *m, const uint8_t *data, size_t n, char why[SETS_WHY])
{
    for (size_t i = 0; i < n; i++) {
        uint32_t word;
        if (gather(&m->part, &m->bytes, data[i], &word) && !import_word(m, word, why)) {
            return false;
        }
    }
    return true;
}

bool sets_import_finish(set_import_t *m, char why[SETS_WHY])
{
    saved_t s;
    if (!m->done || m->bytes % 4) {
        return fail(why, "the backup is not complete");
    }
    take_saved(&m->head[2], &s);
    if (s.set && !(m->ids >> s.set & 1)) {
        return fail(why, "the backup doesn't have the set that it wants to play");
    }
    /* what the flash has now */
    for (int id = 1; id <= SETS_MAX; id++) {
        char path[PATH_LEN];
        set_path(path, other(s_dir), id);
        if (m->ids >> id & 1 && !scan_file(path, &m->check, NULL, NULL, why)) {
            return fail(why, "the flash did not keep what was written");
        }
    }
    return write_saved(other(s_dir), &s, m->saved_eq, m->saved_fir, why);
}

bool sets_import_use(char why[SETS_WHY])
{
    if (!set_current(other(s_dir), why)) {
        return false;
    }
    s_dir = other(s_dir);
    read_index();
    return true;
}

void sets_import_drop(set_import_t *m)
{
    if (m->f) {
        fclose(m->f);
        m->f = NULL;
    }
    sets_tidy();
}

void sets_tidy(void)
{
    if (s_dir) {
        empty_dir(other(s_dir));
    }
}
