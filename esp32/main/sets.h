/* The filter sets in the `storage` partition (docs/filter-sets.md sections 4 to 6): a FIR and an EQ each,
 * made by the PC (host/sets.py), known by the number of their place, 1 to 8. Set 0 is "Default",
 * made here: a flat FIR and a flat EQ. With them the saved settings, one small file.
 *
 * Two directories, `a` and `b`, and the file `current` that says which one counts. An import goes
 * into the other one; renaming a new `current` over the old one is the single step that makes it count.
 *
 * Plain C and file functions, so it is also built and tested on the PC (esp32/test/sim). No locks here:
 * only the web server's task changes anything, and the calls marked (L) only between settings_begin()
 * and settings_end(), so that the settings' task never meets half a change. */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>

#include "fpga_proto.h"

#ifndef SETS_MOUNT
#define SETS_MOUNT    "/store"      /* the storage partition */
#endif
#define SETS_MAX      8
#define SETS_DEFAULT  0             /* the number of "Default" */
#define SETS_NAME_MAX 24            /* letters, digits, '-' and '_' */
#define SETS_WHY      128           /* length of a reason */
#define SETS_EQ_WORDS 1024          /* one upload of the Cmod A7's EQ */
#define SETS_BANDS    32            /* per channel */
#define SETS_WARM_MAX 15000         /* x 16 samples: 5 s */
#define SETS_HEAD_WORDS 32
#define SETS_FILE_MAX (4 * (SETS_HEAD_WORDS + 4 * 2 * SETS_BANDS + SETS_EQ_WORDS + FPGA_FIR_WORDS))

typedef struct {
    uint8_t id;                     /* 1 to 8; 0: "Default" */
    char name[SETS_NAME_MAX + 1];
    char fir[SETS_NAME_MAX + 1];    /* what the PC calls the FIR */
    uint32_t crc;                   /* of the whole set, its name too */
    uint32_t eq_crc[2];             /* as the FPGA reports them, with the FIR in F0, in F1: the EQ's */
    uint32_t fir_crc[2];            /* and the FIR bank's */
    uint16_t warm;                  /* the filters' warm-up before the fade, x 16 samples */
    uint8_t bands[2];               /* in the list, per channel */
    uint8_t bands_on[2];            /* of them switched on */
    float preamp_db;
    float peak[2];                  /* the FIR's main peak, samples */
} set_info_t;

typedef struct {
    uint8_t type;                   /* SET_BAND_* */
    uint8_t channel;                /* 0 left, 1 right */
    bool on;
    float f, gain_db, q;
} set_band_t;
enum { SET_BAND_PEAK, SET_BAND_LOW_SHELF, SET_BAND_HIGH_SHELF, SET_BAND_LOW_PASS, SET_BAND_HIGH_PASS,
       SET_BAND_NOTCH, SET_BAND_ALL_PASS, SET_BAND_RAW, SET_BAND_TYPES };

#define SETS_NONE 255               /* no set's number */

/* What is saved for a power-up. */
typedef struct {
    uint8_t input;                  /* 1 optical, 2 coax */
    uint8_t set;                    /* its number; from sets_saved() also SETS_NONE */
    bool bypass;
    bool auto_idle;                 /* the optical output goes dark without an input */
} saved_t;

/* ---- start ---- */

/* The storage is mounted: find the directory that counts, empty the other, read the sets' heads and what is
 * saved. Files of the scheme before this one are deleted. false: it can't be used, the reason in why. */
bool sets_start(char why[SETS_WHY]);
/* There is no storage: only "Default" is there. */
void sets_start_without(void);

/* What is saved. false and why empty: nothing is; else it can't be used. The set is known by the
 * checksums of what it sounds like: another one stored under its number since is not taken for it. set SETS_NONE: it is
 * missing or damaged. */
bool sets_saved(saved_t *out, char why[SETS_WHY]);
bool sets_save(const saved_t *s, char why[SETS_WHY]);                                       /* (L) */

/* ---- reading ---- */

/* By number, "Default" too; NULL: there is none. Valid until the next change. */
const set_info_t *sets_find(int id);
/* There is a file in this place that can't be used. It counts as no set; sets_place() gives it away first. */
bool sets_damaged(int id);
/* All by name, "Default" first; returns how many. */
int sets_list(const set_info_t *out[SETS_MAX + 1]);

/* The parts of a set, in the order of the file: its bands, the EQ's words, the FIR's. false: the file is
 * damaged (the EQ's words are checked), or there is none. */
bool sets_read_eq(int id, uint32_t words[SETS_EQ_WORDS]);
bool sets_read_bands(int id, set_band_t out[2 * SETS_BANDS]);
typedef struct {
    FILE *f;                        /* NULL: "Default" */
    size_t at;                      /* words read */
} set_fir_t;
bool sets_fir_open(int id, set_fir_t *r);
bool sets_fir_read(set_fir_t *r, uint32_t *words, size_t n);
void sets_fir_close(set_fir_t *r);

/* ---- a set that arrives ---- */

/* Checks a set's words as they pass by; nothing is stored. */
typedef struct {
    size_t at, size;                /* words so far; of the whole file, known after the head */
    uint32_t head[SETS_HEAD_WORDS];
    uint32_t eq[SETS_EQ_WORDS];
    uint32_t body_crc;
    fpga_fir_scan_t fir;
    set_info_t info;
} set_check_t;
void sets_check_init(set_check_t *c);
/* false: this is no set that the box can play, the reason in why. */
bool sets_check_add(set_check_t *c, const uint32_t *words, size_t n, char why[SETS_WHY]);
bool sets_check_done(set_check_t *c, char why[SETS_WHY]);      /* all has come: info is complete */

/* Store one: begin, add bytes as they come, finish; then keep or drop. */
typedef struct {
    FILE *f;
    set_check_t check;
    uint32_t part;                  /* a word not complete yet */
    size_t bytes;
} set_writer_t;
bool sets_begin(set_writer_t *w, char why[SETS_WHY]);
bool sets_add(set_writer_t *w, const uint8_t *data, size_t n, char why[SETS_WHY]);
bool sets_finish(set_writer_t *w, char why[SETS_WHY]);
/* The place for it: that of the set with its name, of a damaged one, or the first free one; 0: 8 are stored already. */
int sets_place(const set_info_t *s);
bool sets_keep(set_writer_t *w, int id, char why[SETS_WHY]);                                /* (L) */
void sets_drop(set_writer_t *w);

/* The name is allowed, and no other set than `but` has it. */
bool sets_name_ok(const char *name);
bool sets_name_free(const char *name, int but);
bool sets_rename(int id, const char *name, char why[SETS_WHY]);                             /* (L) */
bool sets_delete(int id, char why[SETS_WHY]);                                               /* (L) */

/* ---- backup ---- */

/* Reads one set's file whole: true if nothing in it is damaged. Also of "Default", which has no file. */
bool sets_whole(int id);
/* Whether all can go into a backup: reads every stored set whole. false: one is damaged, the reason names it. */
bool sets_verify(char why[SETS_WHY]);
/* After a change that failed for the flash's sake: one damaged file can make LittleFS refuse every write. Names it. */
void sets_explain(char why[SETS_WHY]);
/* The backup in pieces: writes it through put(), which returns false to stop. */
typedef bool (*sets_put_fn)(const void *data, size_t n, void *ctx);
bool sets_export(sets_put_fn put, void *ctx);

/* Take one in: begin, add bytes as they come, finish (checks it all); then sets_import_use() makes it
 * count. Until then nothing has changed; sets_import_drop() forgets it. */
typedef struct {
    FILE *f;                        /* the set in work */
    set_check_t check;
    uint32_t part, crc;
    size_t bytes;
    int state, n, left;
    size_t words_left;
    uint32_t id, head[5];
    char names[SETS_MAX][SETS_NAME_MAX + 1];
    uint32_t saved_eq, saved_fir;   /* the checksums of the saved set */
    uint16_t ids;
    bool done;
} set_import_t;
bool sets_import_begin(set_import_t *m, char why[SETS_WHY]);
bool sets_import_add(set_import_t *m, const uint8_t *data, size_t n, char why[SETS_WHY]);
bool sets_import_finish(set_import_t *m, char why[SETS_WHY]);
bool sets_import_use(char why[SETS_WHY]);                                                   /* (L) */
void sets_import_drop(set_import_t *m);
/* Empty the directory that doesn't count. */
void sets_tidy(void);
