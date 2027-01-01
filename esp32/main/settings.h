/* What the box plays: the input, a filter set and the bypass (docs/filter-sets.md section 5); and auto idle,
 * whether the optical output goes dark without an input.
 *
 * The FPGA holds two sets in its slots and loses them with every reset (power, configuration, a loss of
 * its PLL's lock), after which it is muted and its records say so (mute_reset). The chosen settings, in
 * RAM here, are what was last set through the API; the saved ones are a file (sets.h).
 *
 * A task watches for a reset of the FPGA: it loads the chosen set again, checks a record, and only then
 * lets the output sound (or leaves it muted, if the user had muted it). It goes on until that has worked
 * once; until then the box is silent, unless somebody unmutes it. Then it loads the other set, the one
 * that played before, into the spare slot. After the XIAO's own start the saved settings are the chosen
 * ones. If they can't be read, the box stays muted until the user unmutes it or chooses a set: another
 * set could be much louder. Anything else that changes the FPGA (a test on its USB port, the debug
 * API) is left alone and shows as a difference.
 *
 * What the slots hold is never remembered but read from the records, by checksums: a slot's covers its
 * path word, so it also says which FIR bank it uses, and the FPGA empties a slot whose FIR goes.
 *
 * The test generator (input 3) is no setting: it is neither saved nor restored. */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "esp_err.h"
#include "fpga_proto.h"
#include "sets.h"

#define SETTINGS_WHY       SETS_WHY
#define SETTINGS_PAUSE_MAX 86400    /* s */

typedef enum {
    SETTINGS_IDLE,                  /* nothing to do */
    SETTINGS_WAITING,               /* the FPGA was reset; its settings are not back yet */
    SETTINGS_RESTORING,
    SETTINGS_PAUSED,                /* it was reset, but a test wants it left alone */
} settings_state_t;

typedef struct {
    settings_state_t state;
    char error[SETTINGS_WHY];       /* why the last try after a reset failed; empty: it did not */
    char load_error[SETTINGS_WHY];  /* why the saved settings can't be used; empty: they can */
    uint32_t restores;              /* after a reset, since the XIAO's start */
    uint32_t restore_ms;            /* the last one: from the first record to the unmuting */
    uint32_t pause_s;               /* what is left of it */
    bool storage_ok;
    bool saved;                     /* something is saved */
    bool unsaved;                   /* the chosen settings are not the saved ones */
    saved_t chosen;
    bool diff_input, diff_bypass, diff_set, diff_auto_idle;     /* what the FPGA has otherwise, by its last record */
} settings_info_t;

/* Opens the storage, reads what is saved and starts the task. After the link's and the monitor's start. */
void settings_start(void);

void settings_info(settings_info_t *out);

/* The number of the set in a slot of the FPGA, by a record; -1: empty, or none of this box. */
int settings_set_in(const fpga_status_t *st, int slot);

/* A single command that also changes a setting (or the mute), or a change of the stored sets: between
 * begin and end nothing else talks to the FPGA about settings, and the task reads no set. The note_*
 * functions take a command over once the FPGA has. */
void settings_begin(void);
void settings_end(void);
/* Before a restart of the XIAO: settings_begin(), but only if the FPGA has its settings (or a test wants it left
 * alone), and false after wait_ms. */
bool settings_hold(uint32_t wait_ms);
void settings_note_input(uint8_t input);
void settings_note_bypass(bool on);
void settings_note_auto_idle(bool on);
void settings_note_mute(bool on);
/* With settings_begin(): the set is chosen or saved, so it must not be deleted or replaced. */
bool settings_uses_set(int id);
/* The same: the set has been deleted. */
void settings_note_deleted(int id);

/* The rest takes care of begin and end by itself. The errors are fpga_link_exec()'s, or ESP_FAIL and the
 * reason in why. */

/* Play a set, with the bypass off. The input stays, also the test source, and so do auto idle and the mute. */
esp_err_t settings_play(int id, char why[SETTINGS_WHY]);
/* The saved settings; ESP_ERR_NOT_FOUND if there are none. */
esp_err_t settings_restore(char why[SETTINGS_WHY]);
/* Write the chosen settings to the flash, if it has others. */
esp_err_t settings_save(char why[SETTINGS_WHY]);
/* A backup has been taken in and checked (sets_import_finish()): it counts from now on, and its settings
 * are the chosen ones. false: nothing has changed. Then one try to play them, whose failure is in
 * settings_info(); the task goes on trying. */
bool settings_use_import(char why[SETTINGS_WHY]);

/* Before an import: if the storage can't be opened, format it. */
bool settings_repair_storage(char why[SETTINGS_WHY]);

/* Leave the FPGA alone after a reset for so long (0: no longer), for tests. */
void settings_pause(uint32_t seconds);
