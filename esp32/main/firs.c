/* The stored FIR filters; see firs.h. */
#include "firs.h"

#include <dirent.h>
#include <errno.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include "settings.h"

#define SUFFIX    ".fir"
#define FILE_NEW  SETTINGS_MOUNT "/fir.new"
#define MAGIC     0x31524946u       /* "FIR1" */
#define HEAD      4                 /* words: MAGIC, crc, bank_crc[2]; then FPGA_FIR_WORDS */
#define PATH_MAX_ (sizeof SETTINGS_MOUNT + 1 + FIRS_NAME_MAX + sizeof SUFFIX)
#define CHUNK     256               /* words read at a time */

static bool fail(char *why, const char *text)
{
    snprintf(why, FIRS_WHY, "%s", text);
    return false;
}

bool firs_name_ok(const char *name)
{
    size_t n = 0;
    for (; name[n]; n++) {
        const char c = name[n];
        const bool ok = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') ||
                        c == '-' || c == '_';
        if (!ok || n == FIRS_NAME_MAX) {
            return false;
        }
    }
    return n > 0;
}

static void path_of(char out[PATH_MAX_], const char *name)
{
    snprintf(out, PATH_MAX_, SETTINGS_MOUNT "/%s" SUFFIX, name);
}

/* The head of an open file, whose size must be right. */
static bool read_head(FILE *f, fir_info_t *info)
{
    uint32_t h[HEAD];
    struct stat st;
    if (fstat(fileno(f), &st) || st.st_size != (HEAD + FPGA_FIR_WORDS) * 4 || !firs_read(f, h, HEAD) ||
        h[0] != MAGIC) {
        return false;
    }
    info->crc = h[1];
    info->bank_crc[0] = h[2];
    info->bank_crc[1] = h[3];
    return true;
}

bool firs_read(FILE *f, uint32_t *words, size_t n)
{
    return fread(words, 4, n, f) == n;
}

FILE *firs_open(const char *name, fir_info_t *info, char why[FIRS_WHY])
{
    char path[PATH_MAX_];
    if (!firs_name_ok(name)) {
        fail(why, "a FIR's name has 1 to 24 letters, digits, '-' or '_'");
        return NULL;
    }
    path_of(path, name);
    FILE *f = fopen(path, "rb");
    if (!f) {
        snprintf(why, FIRS_WHY, "there is no stored FIR \"%s\"", name);
        return NULL;
    }
    strcpy(info->name, name);
    if (!read_head(f, info)) {
        fclose(f);
        snprintf(why, FIRS_WHY, "the stored FIR \"%s\" is damaged", name);
        return NULL;
    }
    return f;
}

bool firs_find(const char *name, fir_info_t *out, char why[FIRS_WHY])
{
    FILE *f = firs_open(name, out, why);
    if (f) {
        fclose(f);
    }
    return f != NULL;
}

static int by_name(const void *a, const void *b)
{
    return strcmp(((const fir_info_t *)a)->name, ((const fir_info_t *)b)->name);
}

int firs_list(fir_info_t out[FIRS_MAX])
{
    DIR *d = opendir(SETTINGS_MOUNT);
    int n = 0;
    for (struct dirent *e; d && n < FIRS_MAX && (e = readdir(d));) {
        const size_t len = strlen(e->d_name), tail = sizeof SUFFIX - 1;
        if (len <= tail || len > FIRS_NAME_MAX + tail || strcmp(&e->d_name[len - tail], SUFFIX)) {
            continue;
        }
        char name[FIRS_NAME_MAX + 1], why[FIRS_WHY];
        memcpy(name, e->d_name, len - tail);
        name[len - tail] = '\0';
        n += firs_find(name, &out[n], why);
    }
    if (d) {
        closedir(d);
    }
    qsort(out, (size_t)n, sizeof *out, by_name);
    return n;
}

/* ---- storing ------------------------------------------------------------------------------ */

static bool write_failed(char *why)
{
    snprintf(why, FIRS_WHY, "the flash could not be written (%s)", strerror(errno));
    return false;
}

bool firs_begin(firs_writer_t *w, char why[FIRS_WHY])
{
    static const uint32_t EMPTY[HEAD] = {0};        /* no MAGIC: not valid until it is finished */
    fpga_fir_scan_init(&w->scan);
    w->f = fopen(FILE_NEW, "wb");
    if (!w->f || fwrite(EMPTY, 4, HEAD, w->f) != HEAD) {
        write_failed(why);
        firs_drop(w);
        return false;
    }
    return true;
}

bool firs_add(firs_writer_t *w, const uint32_t *words, size_t n, char why[FIRS_WHY])
{
    fpga_fir_scan_add(&w->scan, words, n);
    return fwrite(words, 4, n, w->f) == n || write_failed(why);
}

bool firs_finish(firs_writer_t *w, const char *name, fir_info_t *info, char why[FIRS_WHY])
{
    const char *bad = fpga_fir_scan_problem(&w->scan);
    if (bad) {
        return fail(why, bad);
    }
    strcpy(info->name, name);
    info->crc = w->scan.crc;
    memcpy(info->bank_crc, w->scan.bank_crc, sizeof info->bank_crc);
    const uint32_t head[HEAD] = {MAGIC, info->crc, info->bank_crc[0], info->bank_crc[1]};
    bool ok = !fseek(w->f, 0, SEEK_SET) && fwrite(head, 4, HEAD, w->f) == HEAD;
    ok = !fclose(w->f) && ok;
    w->f = NULL;
    if (!ok) {
        return write_failed(why);
    }

    FILE *f = fopen(FILE_NEW, "rb");                /* what the flash has now */
    fir_info_t back;
    uint32_t *words = malloc(CHUNK * 4);
    fpga_fir_scan_t *scan = malloc(sizeof *scan);
    ok = f && words && scan && read_head(f, &back);
    if (ok) {
        fpga_fir_scan_init(scan);
        for (size_t i = 0; ok && i < FPGA_FIR_WORDS; i += CHUNK) {
            ok = firs_read(f, words, CHUNK);
            fpga_fir_scan_add(scan, words, ok ? CHUNK : 0);
        }
        ok = ok && scan->crc == info->crc && back.crc == info->crc &&
             !memcmp(back.bank_crc, info->bank_crc, sizeof back.bank_crc);
    }
    free(words);
    free(scan);
    if (f) {
        fclose(f);
    }
    return ok || fail(why, "the flash did not keep what was written");
}

bool firs_keep(const fir_info_t *info, char why[FIRS_WHY])
{
    char path[PATH_MAX_];
    path_of(path, info->name);
    return !rename(FILE_NEW, path) || write_failed(why);
}

void firs_drop(firs_writer_t *w)
{
    if (w->f) {
        fclose(w->f);
        w->f = NULL;
    }
    unlink(FILE_NEW);
}

bool firs_delete(const char *name, char why[FIRS_WHY])
{
    char path[PATH_MAX_];
    path_of(path, name);
    if (unlink(path)) {
        snprintf(why, FIRS_WHY, errno == ENOENT ? "there is no stored FIR \"%s\"" : "\"%s\" could not be deleted", name);
        return false;
    }
    return true;
}
