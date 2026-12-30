/* The box's settings: the input, the bypass and the EQ (docs/control-design.md, "Apply, Save,
 * Restore and Mute").
 *
 * There are three copies. The FPGA has the one in use and loses it with every reset (power,
 * configuration, a loss of its PLL's lock), after which it is muted and its records say so
 * (mute_reset). The `applied` one, in RAM here, is what was last set through the API; the saved
 * one is a file in the `storage` partition.
 *
 * A task watches for a reset of the FPGA: it applies the `applied` settings again, checks them in a
 * record, and only then lets the output sound (or leaves it muted, if the user had muted it). It
 * goes on until that has worked once; until then the box is silent, unless somebody unmutes it.
 * After the XIAO's own start `applied` is the saved copy. If there is one that can't be read, the box
 * stays muted until the user unmutes it: without its EQ it could be too loud. Anything else that changes the FPGA (a test on its USB port, the debug API) is
 * left alone and shows as a difference.
 *
 * The test generator (input 3) is no setting: it is neither saved nor restored. */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "cJSON.h"
#include "esp_err.h"

#define SETTINGS_FORMAT    1
#define SETTINGS_EQ_WORDS  1024     /* one upload of the Cmod A7's EQ */
#define SETTINGS_WARM_MAX  15000    /* x 16 samples: 5 s */
#define SETTINGS_WHY       128      /* length of a reason */
#define SETTINGS_PAUSE_MAX 86400    /* s */

typedef struct {
    uint32_t crc;                   /* of the words, as 'X' takes it */
    uint16_t warm;                  /* the filters' warm-up before the fade, x 16 samples */
    uint32_t words[SETTINGS_EQ_WORDS];
} settings_eq_t;

typedef struct {
    uint8_t input;                  /* 1 optical, 2 coax */
    bool bypass;                    /* always true without an EQ */
    bool has_eq;
    settings_eq_t eq;
} settings_t;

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
    bool saved;                     /* there is a saved copy */
    bool unsaved;                   /* the applied settings are not the saved ones */
    uint8_t input;                  /* the applied settings */
    bool bypass, has_eq;
    uint32_t eq_crc;
    bool diff_input, diff_path, diff_eq;    /* what the FPGA has otherwise, by its last record */
} settings_info_t;

/* Reads the saved settings and starts the task. After the link's and the monitor's start. */
void settings_start(void);

void settings_info(settings_info_t *out);

/* A single command that also changes a setting (or the mute): between begin and end nothing else
 * talks to the FPGA about settings. The note_* functions take it over once the FPGA has. */
void settings_begin(void);
void settings_end(void);
void settings_note_input(uint8_t input);
void settings_note_bypass(bool on);
void settings_note_mute(bool on);

/* The rest takes care of that by itself. The errors are fpga_link_exec()'s, or ESP_FAIL and the
 * reason in why. */

/* Send all of s to the FPGA; it becomes the applied settings. */
esp_err_t settings_apply(const settings_t *s, char why[SETTINGS_WHY]);
/* Only its EQ: the FPGA's input stays, also the test source. */
esp_err_t settings_apply_eq(const settings_eq_t *eq, char why[SETTINGS_WHY]);
/* The saved settings; ESP_ERR_NOT_FOUND if there are none. */
esp_err_t settings_restore(char why[SETTINGS_WHY]);
/* Write the applied settings to the flash, if it has others. */
esp_err_t settings_save(char why[SETTINGS_WHY]);
/* Forget the saved settings, also damaged ones; the applied ones stay. */
esp_err_t settings_forget(char why[SETTINGS_WHY]);

/* Leave the FPGA alone after a reset for so long (0: no longer), for tests. */
void settings_pause(uint32_t seconds);

/* As JSON: the file that Export gives and Import takes. NULL: no memory. */
cJSON *settings_json(void);
/* false, and the reason: not usable. */
bool settings_parse(const cJSON *json, settings_t *out, char why[SETTINGS_WHY]);
bool settings_parse_eq(const cJSON *json, settings_eq_t *out, char why[SETTINGS_WHY]);
