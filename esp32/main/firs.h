/* The FIR filters stored in the `storage` partition (docs/control-design.md, "Stored FIRs"): one file
 * each, with the 9,216 words of an upload as the PC made them (model.fir_coef.fir_image()). They are
 * written when they arrive; the settings only name the one to be used.
 *
 * A filter is identified by its name and the CRC-32 of its words, so settings can't get another
 * filter than the one they were made with. The FPGA's checksum of an upload has the bank in it
 * ('H' data word first), so there is one for each bank.
 *
 * The caller sees to it that a filter in use is not replaced or deleted (settings_uses_fir()). */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>

#include "esp_err.h"
#include "fpga_proto.h"

#define FIRS_NAME_MAX 24            /* letters, digits, '-' and '_' */
#define FIRS_MAX      16            /* of 21 that fit */
#define FIRS_WHY      128           /* length of a reason */

typedef struct {
    char name[FIRS_NAME_MAX + 1];
    uint32_t crc;                   /* of the words */
    uint32_t bank_crc[2];           /* as 'Z' takes it, for F0 and F1 */
} fir_info_t;

bool firs_name_ok(const char *name);

/* By name; false: there is none, or its file is damaged (the reason in why). Reads only the head. */
bool firs_find(const char *name, fir_info_t *out, char why[FIRS_WHY]);

/* All of them, by name; returns how many (at most FIRS_MAX). */
int firs_list(fir_info_t out[FIRS_MAX]);

/* Open one to read its words with firs_read(), and fclose() it. NULL: as firs_find(). */
FILE *firs_open(const char *name, fir_info_t *info, char why[FIRS_WHY]);
bool firs_read(FILE *f, uint32_t *words, size_t n);

/* Store one: begin, add all its words, finish (checks them, and reads the file back); then keep or
 * drop. Nothing is replaced before keep. One at a time. */
typedef struct {
    FILE *f;
    fpga_fir_scan_t scan;
} firs_writer_t;
bool firs_begin(firs_writer_t *w, char why[FIRS_WHY]);
bool firs_add(firs_writer_t *w, const uint32_t *words, size_t n, char why[FIRS_WHY]);
bool firs_finish(firs_writer_t *w, const char *name, fir_info_t *info, char why[FIRS_WHY]);
bool firs_keep(const fir_info_t *info, char why[FIRS_WHY]);
void firs_drop(firs_writer_t *w);

bool firs_delete(const char *name, char why[FIRS_WHY]);
