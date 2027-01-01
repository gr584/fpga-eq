/* The named presets; see presets.h. */
#include "presets.h"

#include <dirent.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include "fpga_proto.h"

#define SUFFIX    ".pre"
#define FILE_NEW  SETTINGS_MOUNT "/preset.new"
#define MAGIC     0x31455250u       /* "PRE1" */
#define PATH_MAX_ (sizeof SETTINGS_MOUNT + 1 + PRESETS_NAME_MAX + sizeof SUFFIX)

/* The file: this, then the EQ's words, which eq_crc covers. */
typedef struct {
    uint32_t magic;
    uint32_t crc;                   /* of the words after it, up to the EQ's */
    uint32_t eq_crc, warm, fir_crc;
    char fir[28];                   /* zeros to its end */
} head_t;
#define HEAD_WORDS (sizeof(head_t) / 4)
_Static_assert(sizeof(head_t) == 48 && FIRS_NAME_MAX < 28, "a preset's head has no gaps");

static uint32_t head_crc(const head_t *h)
{
    uint32_t w[HEAD_WORDS];
    memcpy(w, h, sizeof w);
    return fpga_eq_crc(&w[2], HEAD_WORDS - 2);
}

static void path_of(char out[PATH_MAX_], const char *name)
{
    snprintf(out, PATH_MAX_, SETTINGS_MOUNT "/%s" SUFFIX, name);
}

/* The head of an open file, whose size must be right. */
static bool read_head(FILE *f, head_t *h)
{
    struct stat st;
    return !fstat(fileno(f), &st) && st.st_size == sizeof *h + 4 * SETTINGS_EQ_WORDS &&
           fread(h, sizeof *h, 1, f) == 1 && h->magic == MAGIC && h->crc == head_crc(h) &&
           !h->fir[sizeof h->fir - 1] && strlen(h->fir) <= FIRS_NAME_MAX;
}

/* A whole file. s: its EQ and FIR as they are there, not yet checked. */
static bool read_file(const char *path, settings_t *s)
{
    head_t h;
    memset(s, 0, sizeof *s);
    FILE *f = fopen(path, "rb");
    const bool ok = f && read_head(f, &h) && fread(s->eq.words, 4, SETTINGS_EQ_WORDS, f) == SETTINGS_EQ_WORDS;
    if (f) {
        fclose(f);
    }
    if (!ok) {
        return false;
    }
    s->has_eq = true;
    s->eq.crc = h.eq_crc;
    s->eq.warm = (uint16_t)h.warm;
    s->has_fir = h.fir[0] != '\0';
    strcpy(s->fir.name, h.fir);
    s->fir.crc = h.fir_crc;
    return fpga_eq_crc(s->eq.words, SETTINGS_EQ_WORDS) == h.eq_crc;
}

static int by_name(const void *a, const void *b)
{
    return strcmp(((const preset_info_t *)a)->name, ((const preset_info_t *)b)->name);
}

int presets_list(preset_info_t out[PRESETS_MAX])
{
    DIR *d = opendir(SETTINGS_MOUNT);
    int n = 0;
    for (struct dirent *e; d && n < PRESETS_MAX && (e = readdir(d));) {
        const size_t len = strlen(e->d_name), tail = sizeof SUFFIX - 1;
        if (len <= tail || len > PRESETS_NAME_MAX + tail || strcmp(&e->d_name[len - tail], SUFFIX)) {
            continue;
        }
        preset_info_t *p = &out[n];
        memcpy(p->name, e->d_name, len - tail);
        p->name[len - tail] = '\0';
        char path[PATH_MAX_];
        path_of(path, p->name);
        head_t h;
        FILE *f = fopen(path, "rb");
        if (f && read_head(f, &h)) {
            strcpy(p->fir, h.fir);
            p->fir_crc = h.fir_crc;
            p->eq_crc = h.eq_crc;
            p->warm = (uint16_t)h.warm;
            n++;
        }
        if (f) {
            fclose(f);
        }
    }
    if (d) {
        closedir(d);
    }
    qsort(out, (size_t)n, sizeof *out, by_name);
    return n;
}

bool presets_load(const char *name, settings_t *out, char why[SETTINGS_WHY])
{
    char path[PATH_MAX_];
    struct stat st;
    if (firs_name_ok(name)) {
        path_of(path, name);
    }
    if (!firs_name_ok(name) || stat(path, &st)) {
        snprintf(why, SETTINGS_WHY, "there is no such preset");
        return false;
    }
    if (!read_file(path, out)) {
        snprintf(why, SETTINGS_WHY, "the preset \"%s\" is damaged", name);
        return false;
    }
    return settings_complete(out, why);
}

bool presets_store(const char *name, const settings_t *s, char why[SETTINGS_WHY])
{
    head_t h = {.magic = MAGIC, .eq_crc = s->eq.crc, .warm = s->eq.warm};
    if (s->has_fir) {
        strcpy(h.fir, s->fir.name);
        h.fir_crc = s->fir.crc;
    }
    h.crc = head_crc(&h);
    settings_t *back = malloc(sizeof *back);
    if (!back) {
        snprintf(why, SETTINGS_WHY, "no memory");
        return false;
    }
    char path[PATH_MAX_];
    path_of(path, name);
    FILE *f = fopen(FILE_NEW, "wb");
    bool ok = f && fwrite(&h, sizeof h, 1, f) == 1 &&
              fwrite(s->eq.words, 4, SETTINGS_EQ_WORDS, f) == SETTINGS_EQ_WORDS;
    ok = f && !fclose(f) && ok;
    if (!ok) {
        snprintf(why, SETTINGS_WHY, "the flash could not be written (%s)", strerror(errno));
    } else if (!read_file(FILE_NEW, back) || back->eq.crc != s->eq.crc || back->eq.warm != s->eq.warm ||
               strcmp(back->fir.name, h.fir) || back->fir.crc != h.fir_crc) {
        snprintf(why, SETTINGS_WHY, "the flash did not keep what was written");
        ok = false;
    } else if (rename(FILE_NEW, path)) {
        snprintf(why, SETTINGS_WHY, "the new file could not take its place (%s)", strerror(errno));
        ok = false;
    }
    if (!ok) {
        unlink(FILE_NEW);
    }
    free(back);
    return ok;
}

bool presets_delete(const char *name, char why[SETTINGS_WHY])
{
    char path[PATH_MAX_];
    path_of(path, name);
    if (unlink(path)) {
        snprintf(why, SETTINGS_WHY, errno == ENOENT ? "there is no such preset" : "the preset could not be deleted");
        return false;
    }
    return true;
}

int presets_use_fir(const preset_info_t *all, int n, const char *name, const uint32_t *crc)
{
    for (int i = 0; i < n; i++) {
        if (!strcmp(all[i].fir, name) && (!crc || all[i].fir_crc != *crc)) {
            return i;
        }
    }
    return -1;
}
