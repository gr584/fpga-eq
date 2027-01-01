/* Named presets in the `storage` partition (docs/control-design.md, "Presets"): a sound under a
 * name, i.e. an EQ and, by its name and checksum, the stored FIR it was made with (firs.h). Input,
 * mute and what is saved for a power-up are not in them.
 *
 * One file each, of 4 KB, written when a preset is stored. A FIR that a preset uses must not be
 * deleted, nor replaced by another one (presets_use_fir()). Only the web server's task calls these. */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "firs.h"
#include "settings.h"

#define PRESETS_NAME_MAX FIRS_NAME_MAX      /* and the same characters: firs_name_ok() */
#define PRESETS_MAX      12                 /* 8 KB of flash each, beside 16 FIRs of 40 KB */

typedef struct {
    char name[PRESETS_NAME_MAX + 1];
    char fir[FIRS_NAME_MAX + 1];            /* empty: none */
    uint32_t fir_crc;
    uint32_t eq_crc;                        /* as settings_eq_t.crc */
    uint16_t warm;
} preset_info_t;

/* All of them, by name; returns how many. Damaged files are left out. */
int presets_list(preset_info_t out[PRESETS_MAX]);

/* The sound as settings, checked as those from outside: bypass off, the input not set. false: there
 * is none of this name, or it can't be used (the reason in why). */
bool presets_load(const char *name, settings_t *out, char why[SETTINGS_WHY]);

/* Store the FIR and EQ of s, also in place of an older preset. */
bool presets_store(const char *name, const settings_t *s, char why[SETTINGS_WHY]);
bool presets_delete(const char *name, char why[SETTINGS_WHY]);

/* Which of these uses the stored FIR `name`: its index, or -1. crc: only if it needs one with another
 * checksum; NULL: any. */
int presets_use_fir(const preset_info_t *all, int n, const char *name, const uint32_t *crc);
