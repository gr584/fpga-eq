/* What the box plays; see settings.h. */
#include "settings.h"

#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "esp_littlefs.h"
#include "esp_log.h"
#include "esp_partition.h"
#include "esp_timer.h"
#include "fpga_link.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"

#define POLL_MS     20
#define RETRY_MS    500         /* after a failed try */
#define CMD_MS      300         /* as web.c: a 'T' answer takes 2.4 to 4.8 ms */
#define IDLE_MS     6500        /* the longest change: the warm-up's 5 s, a fade of 0.7 s */
#define FADE        10          /* 1024 samples: the sets', the bypass's and the mute's */
#define PARTITION   "storage"
#define PATH_WORD   12          /* of an EQ's words: bits 17..16 are its source */

static const char *TAG = "settings";

static SemaphoreHandle_t s_op;      /* one at a time with the FPGA's settings and the stored sets */
static SemaphoreHandle_t s_lock;    /* the fields below; never held for long. s_op comes first */
static saved_t s_chosen, s_saved;
static bool s_have_saved, s_storage_ok;
static uint8_t s_other;             /* the set that played before the chosen one */
static bool s_fill;                 /* the other set is still to go into the spare slot */
static bool s_again;                /* the chosen settings have not been played yet (after an import) */
static settings_state_t s_state;
static char s_error[SETTINGS_WHY], s_load_error[SETTINGS_WHY];
static uint32_t s_restores, s_restore_ms;
static int64_t s_pause_until;
static bool s_pending;              /* the FPGA was reset, and does not have its settings back */
static bool s_user_mute;            /* the mute as last set by somebody, not by a reset */
static bool s_hold;                 /* the saved settings can't be used: after a reset the box stays
                                     * muted until somebody unmutes it or chooses a set */
static bool s_release;              /* a set was chosen: the silence of s_hold is still to end */
static uint32_t s_losses;           /* the PLL's losses, as the FPGA had counted them when it was last seen in order */
static bool s_seen;                 /* there was a record, so that s_losses is known */
static bool s_unsure;               /* the FPGA may have been unmuted without its settings */

static bool fail(char *why, const char *text)
{
    snprintf(why, SETTINGS_WHY, "%s", text);
    return false;
}

static bool same(const saved_t *a, const saved_t *b)
{
    return a->input == b->input && a->set == b->set && a->bypass == b->bypass &&
           a->auto_idle == b->auto_idle;
}

/* ---- the FPGA's slots, by a record ------------------------------------------------------------ */

/* The slot has this set, with its FIR in either bank. */
static bool holds(const fpga_status_t *st, int slot, const set_info_t *set)
{
    for (int k = 0; k < 2; k++) {
        if (st->slot_crc[slot] == set->eq_crc[k] && st->fir_valid[k] && st->fir_crc[k] == set->fir_crc[k]) {
            return true;
        }
    }
    return false;
}

/* The active slot if it has the set, else the other one; -1: neither. */
static int slot_with(const fpga_status_t *st, const set_info_t *set)
{
    return holds(st, st->eq_bank, set) ? st->eq_bank : holds(st, st->eq_bank ^ 1, set) ? st->eq_bank ^ 1 : -1;
}

int settings_set_in(const fpga_status_t *st, int slot)
{
    /* two sets may differ in their names alone: then it is the chosen one */
    xSemaphoreTake(s_lock, portMAX_DELAY);
    const int chosen = s_chosen.set;
    xSemaphoreGive(s_lock);
    for (int i = -1; i <= SETS_MAX; i++) {
        const int id = i < 0 ? chosen : i;
        const set_info_t *set = sets_find(id);
        if (set && holds(st, slot, set)) {
            return id;
        }
    }
    return -1;
}

static uint8_t tap_of(const saved_t *s)
{
    return s->bypass ? FPGA_TAP_DRY : FPGA_TAP_CHAIN;
}

/* The FPGA plays s: the test of a whole record. Here and below, whole: with the input and auto idle too, not
 * just the set and the bypass. */
static bool plays(const fpga_status_t *st, const saved_t *s, bool whole)
{
    const set_info_t *set = sets_find(s->set);
    return (!whole || (st->input_sel == s->input && st->auto_idle == s->auto_idle)) && st->tap == tap_of(s) && set && holds(st, st->eq_bank, set);
}

/* ---- commands to the FPGA ------------------------------------------------------------------------ */

static bool no_change_runs(const fpga_status_t *st, void *arg)
{
    return !st->eq_change;
}

/* Wait until no crossfaded change runs: the FPGA refuses the next one until then. */
static esp_err_t wait_idle(fpga_status_t *st)
{
    return fpga_link_exec(NULL, NULL, 0, no_change_runs, NULL, IDLE_MS, st);
}

static bool input_is(const fpga_status_t *st, void *arg)
{
    return st->input_sel == *(const uint8_t *)arg;
}

static bool auto_idle_is(const fpga_status_t *st, void *arg)
{
    return st->auto_idle == *(const bool *)arg;
}

static bool tap_is(const fpga_status_t *st, void *arg)
{
    return st->tap == *(const uint8_t *)arg;
}

/* A switch to this slot runs or is over. */
static bool goes_to(const fpga_status_t *st, void *arg)
{
    return st->eq_bank == *(const int *)arg || st->eq_change;
}

typedef struct {
    int at;                         /* slot or FIR bank */
    uint32_t crc;
} sum_t;

static bool fir_is(const fpga_status_t *st, void *arg)
{
    const sum_t *w = arg;
    return st->fir_valid[w->at] && st->fir_crc[w->at] == w->crc;
}

static bool slot_is(const fpga_status_t *st, void *arg)
{
    const sum_t *w = arg;
    return st->slot_crc[w->at] == w->crc;
}

/* An upload, command by command: the opening one, the words, the one with the checksum. */
typedef struct {
    char open, word, close;
    uint32_t first, last;           /* the opening one's value, the checksum */
    size_t n, size;                 /* commands made, words in all */
    set_fir_t *fir;                 /* the words come from here, in pieces through buf, */
    const uint32_t *words;          /* or from here */
    uint32_t buf[64];
} upload_t;

static bool next_of(char *cmd, uint32_t *value, void *ctx)
{
    upload_t *u = ctx;
    const size_t i = u->n++;
    if (i == 0) {
        *cmd = u->open;
        *value = u->first;
        return true;
    }
    if (i > u->size) {
        *cmd = u->close;
        *value = u->last;
        return i == u->size + 1;
    }
    const size_t k = (i - 1) % 64;
    if (u->fir && k == 0 && !sets_fir_read(u->fir, u->buf, 64)) {
        return false;               /* no checksum: the bank stays invalid, and that shows */
    }
    *cmd = u->word;
    *value = u->fir ? u->buf[k] : u->words[i - 1];
    return true;
}

/* A set's FIR into a bank that is not in use: nothing to hear. 0.65 s. */
static esp_err_t send_fir(const set_info_t *set, int bank, fpga_status_t *st)
{
    set_fir_t fir;
    upload_t *u = calloc(1, sizeof *u);
    if (!u) {
        return ESP_ERR_NO_MEM;
    }
    esp_err_t res = ESP_FAIL;
    if (sets_fir_open(set->id, &fir)) {
        sum_t want = {bank, set->fir_crc[bank]};
        *u = (upload_t){.open = 'H', .word = 'J', .close = 'Z', .first = (uint32_t)bank, .last = want.crc,
                        .size = FPGA_FIR_WORDS, .fir = &fir};
        res = fpga_link_exec_from(next_of, u, fir_is, &want, CMD_MS, st);
        sets_fir_close(&fir);
    }
    free(u);
    return res;
}

/* A set into the spare slot, which then plays, or with load_only only waits there. st: a record with no
 * change running; on ESP_OK the latest one. */
static esp_err_t send_set(const set_info_t *set, bool load_only, fpga_status_t *st, const char **step)
{
    int bank = -1;                  /* the FIR bank that has its FIR already, else the one not in use */
    for (int k = 0; k < 2; k++) {
        bank = st->fir_valid[k] && st->fir_crc[k] == set->fir_crc[k] ? k : bank;
    }
    esp_err_t res = ESP_OK;
    if (bank < 0) {
        bank = st->src == FPGA_SRC_F0;
        *step = "take the FIR";
        res = send_fir(set, bank, st);
    }
    uint32_t *words = malloc(4 * SETS_EQ_WORDS);
    upload_t *u = calloc(1, sizeof *u);
    if (!words || !u) {
        res = ESP_ERR_NO_MEM;
    }
    if (res == ESP_OK) {
        *step = "take the EQ";
        if (sets_read_eq(set->id, words)) {
            words[PATH_WORD] = (uint32_t)(FPGA_SRC_F0 + bank) << 16;
            sum_t want = {st->eq_bank ^ 1, set->eq_crc[bank]};
            /* 1: with filters that start from silence, 2: load only */
            const uint32_t how = 1 | (load_only ? 2 : 0) | FADE << 4 | (uint32_t)set->warm << 16;
            *u = (upload_t){.open = 'A', .word = 'D', .close = 'X', .first = how, .last = want.crc,
                            .size = SETS_EQ_WORDS, .words = words};
            res = fpga_link_exec_from(next_of, u, slot_is, &want, CMD_MS, st);
        } else {
            *step = "get the set: its file is damaged";
            res = ESP_FAIL;
        }
    }
    free(words);
    free(u);
    return res == ESP_OK ? wait_idle(st) : res;
}

/* Set the tap if it is another one, and wait for its fade. */
static esp_err_t set_tap(uint8_t tap, fpga_status_t *st)
{
    if (st->tap == tap) {
        return ESP_OK;
    }
    const uint32_t value = tap | FADE << 4;
    const esp_err_t res = fpga_link_exec("Y", &value, 1, tap_is, &tap, CMD_MS, st);
    return res == ESP_OK ? wait_idle(st) : res;
}

/* Make the FPGA play s, changing only what differs. With s_op held. */
static esp_err_t send_settings(const saved_t *s, bool whole, char *why)
{
    const set_info_t *set = sets_find(s->set);
    if (!set) {
        fail(why, "the set is not there (any more)");
        return ESP_FAIL;
    }
    fpga_status_t st;
    const char *step = "finish the change that runs";
    esp_err_t res = wait_idle(&st);
    if (res == ESP_OK && (st.fir_taps != FPGA_FIR_TAPS ||
                          fpga_eq_bank_words(st.eq_kind, st.eq_stage_log2) != SETS_EQ_WORDS)) {
        fail(why, "the FPGA's build has a FIR or an EQ of another size");
        return ESP_FAIL;
    }
    if (res == ESP_OK && whole && st.input_sel != s->input) {
        step = "take the input";
        const uint32_t value = s->input;
        uint8_t want = s->input;
        res = fpga_link_exec("I", &value, 1, input_is, &want, CMD_MS, &st);
    }
    if (res == ESP_OK && whole && st.auto_idle != s->auto_idle) {
        step = "take auto idle";
        const uint32_t value = s->auto_idle;
        bool want = s->auto_idle;
        res = fpga_link_exec("i", &value, 1, auto_idle_is, &want, CMD_MS, &st);
    }
    if (res == ESP_OK && s->bypass) {               /* before a new set, which is not to be heard */
        step = "take the bypass";
        res = set_tap(FPGA_TAP_DRY, &st);
    }
    if (res == ESP_OK) {
        int slot = slot_with(&st, set);
        if (slot < 0) {
            res = send_set(set, false, &st, &step);
            if (res == ESP_FAIL && !sets_whole(s->set)) {
                snprintf(why, SETTINGS_WHY, "the set \"%s\" is damaged: store it again, or choose another one", set->name);
                return res;
            }
        } else if (slot != st.eq_bank) {
            step = "switch to the set";
            const uint32_t value = (uint32_t)slot | FADE << 4;
            res = fpga_link_exec("V", &value, 1, goes_to, &slot, CMD_MS, &st);
            if (res == ESP_OK) {
                res = wait_idle(&st);
            }
        }
    }
    if (res == ESP_OK && !s->bypass) {
        step = "switch the bypass off";
        res = set_tap(FPGA_TAP_CHAIN, &st);
    }
    if (res == ESP_OK && !plays(&st, s, whole)) {
        step = "keep all of the settings";
        res = ESP_FAIL;
    }
    if (res != ESP_OK) {
        snprintf(why, SETTINGS_WHY, "the FPGA did not %s%s", step, res == ESP_ERR_NO_MEM ? ": no memory" : "");
    }
    return res;
}

/* The other set into the spare slot, so that the way back to it is immediate. With s_op held. */
static esp_err_t fill_spare(void)
{
    if (!sets_find(s_other) || s_other == s_chosen.set) {
        s_other = SETS_DEFAULT;                     /* deleted since, or none has played before */
    }
    const set_info_t *set = sets_find(s_other);
    fpga_status_t st;
    esp_err_t res = s_other == s_chosen.set ? ESP_OK : wait_idle(&st);
    if (res == ESP_OK && s_other != s_chosen.set && slot_with(&st, set) < 0) {
        const char *step;
        res = send_set(set, true, &st, &step);
    }
    return res;
}

typedef struct {
    const saved_t *s;
    bool mute, whole;
} sounding_t;

static bool sounds(const fpga_status_t *st, void *arg)
{
    const sounding_t *w = arg;
    return !st->mute_reset && st->mute == w->mute && plays(st, w->s, w->whole);
}

static bool is_muted(const fpga_status_t *st, void *arg)
{
    return st->mute;
}

/* After a reset: the chosen settings, then the mute as it was. With s_op held. */
static esp_err_t restore_after_reset(char *why)
{
    const saved_t s = s_chosen;         /* changed only with s_op held, as are the flags below */
    esp_err_t res = ESP_OK;
    if (s_unsure) {                     /* silence first: what follows takes a second or more */
        const uint32_t on = 1;
        res = fpga_link_exec("M", &on, 1, is_muted, NULL, CMD_MS, NULL);
        if (res != ESP_OK) {
            fail(why, "the FPGA did not take the mute");
            return res;
        }
        s_unsure = false;
    }
    res = send_settings(&s, true, why);
    if (res == ESP_OK) {
        sounding_t want = {.s = &s, .mute = s_user_mute || s_hold, .whole = true};
        const uint32_t value = want.mute | FADE << 4;
        fpga_status_t st;
        res = fpga_link_exec("M", &value, 1, sounds, &want, CMD_MS, &st);
        if (res == ESP_OK) {
            s_losses = st.sensors.pll_losses;       /* (there may have been one more before all this) */
        } else {
            /* Another reset just before the 'M' would leave the box sounding without its
             * settings, and right now it takes no commands: the next try mutes it first. */
            fail(why, "the FPGA lost its settings again");
            s_unsure = !want.mute;
        }
    }
    return res;
}

/* A set has been chosen and plays: the silence from the start, for want of the saved one, ends. With s_op held. */
static void release(void)
{
    if (!s_release || s_pending) {      /* (the task unmutes after its restoring) */
        return;
    }
    sounding_t want = {.s = &s_chosen, .mute = false, .whole = false};
    const uint32_t value = FADE << 4;
    const bool ok = fpga_link_exec("M", &value, 1, sounds, &want, CMD_MS, NULL) == ESP_OK;
    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_release = false;
    if (!ok) {                          /* perhaps it was reset just before: everything again, silence first */
        s_pending = s_unsure = true;
    }
    xSemaphoreGive(s_lock);
}

/* ---- the task ------------------------------------------------------------------------------------- */

static void load(void);

/* What is left to do when the FPGA has its settings. With s_op held. */
static void catch_up(void)
{
    char why[SETTINGS_WHY] = "";
    if (s_again) {                      /* an import whose settings could not be played at once */
        const esp_err_t res = send_settings(&s_chosen, true, why);
        xSemaphoreTake(s_lock, portMAX_DELAY);
        s_again = res != ESP_OK;
        if (res != FPGA_ERR_NOT_READY) {
            strcpy(s_error, why);
        }
        xSemaphoreGive(s_lock);
        if (res == ESP_OK) {
            release();
        }
    } else if (s_fill) {
        const esp_err_t res = fill_spare();
        if (res != FPGA_ERR_NOT_READY && res != FPGA_ERR_CUT_OFF) {
            s_fill = false;             /* one try: without it the way back takes a second, no more */
            if (res != ESP_OK) {
                ESP_LOGW(TAG, "the spare slot stays empty (%s)", esp_err_to_name(res));
            }
        }
    }
}

static void settings_task(void *arg)
{
    load();
    xTaskNotifyGive((TaskHandle_t)arg);
    int64_t since_us = 0;           /* the first record after the reset; 0: none waits */
    for (;; vTaskDelay(pdMS_TO_TICKS(POLL_MS))) {
        fpga_status_t st;
        uint32_t age_ms;
        settings_begin();           /* so no command is under way that the record does not know */
        if (!fpga_link_status(&st, &age_ms)) {
            settings_end();
            continue;
        }
        const int64_t now = esp_timer_get_time();
        xSemaphoreTake(s_lock, portMAX_DELAY);
        /* Any 'M' ends the reset's mute in the records, also the user's: what is to be done is kept
         * here until it is done. The mute they show is the user's only while nothing is. */
        if (st.mute_reset) {
            s_pending = true;
        } else if (!s_pending && (!st.eq_commits || (s_seen && st.sensors.pll_losses != s_losses))) {
            /* It was reset all the same: nothing has been loaded since, or its count of the losses, which
             * survives them, has gone on. An 'M' came just after that and took the reset's mute away. */
            s_pending = true;
            s_unsure = !st.mute;
        } else if (!s_pending && !s_release) {      /* (s_release: that mute is not the user's) */
            s_user_mute = st.mute;
        }
        s_losses = st.sensors.pll_losses;
        s_seen = true;
        const bool pending = s_pending, paused = now < s_pause_until;
        s_state = !pending ? SETTINGS_IDLE : paused ? SETTINGS_PAUSED : SETTINGS_RESTORING;
        xSemaphoreGive(s_lock);
        if (!pending) {
            since_us = 0;
        } else if (!since_us) {
            since_us = now;
        }
        if (!pending || paused) {
            const bool tried = !pending && !paused && (s_again || s_fill) && age_ms < CMD_MS;
            if (tried) {
                catch_up();
            }
            settings_end();
            if (tried && (s_again || s_fill)) {
                vTaskDelay(pdMS_TO_TICKS(RETRY_MS));
            }
            continue;
        }

        char why[SETTINGS_WHY] = "";
        const esp_err_t res = restore_after_reset(why);
        xSemaphoreTake(s_lock, portMAX_DELAY);
        s_state = res == ESP_OK ? SETTINGS_IDLE : SETTINGS_WAITING;
        if (res == ESP_OK) {
            s_pending = s_again = s_release = false;
            s_fill = true;
            s_restores++;
            s_restore_ms = (uint32_t)((esp_timer_get_time() - since_us) / 1000);
            s_error[0] = '\0';
        } else if (res != FPGA_ERR_NOT_READY) {     /* (it is not there yet: no failure) */
            strcpy(s_error, why);
        }
        xSemaphoreGive(s_lock);
        settings_end();
        if (res == ESP_OK) {
            ESP_LOGI(TAG, "the FPGA has its settings back after %lu ms", (unsigned long)s_restore_ms);
            since_us = 0;
        } else if (res != FPGA_ERR_NOT_READY) {
            ESP_LOGW(TAG, "restoring after a reset: %s (%s)", why, esp_err_to_name(res));
            vTaskDelay(pdMS_TO_TICKS(RETRY_MS));
        }
    }
}

/* ---- for the API ------------------------------------------------------------------------------------- */

void settings_begin(void)
{
    xSemaphoreTake(s_op, portMAX_DELAY);
}

void settings_end(void)
{
    xSemaphoreGive(s_op);
}

bool settings_hold(uint32_t wait_ms)
{
    if (!xSemaphoreTake(s_op, pdMS_TO_TICKS(wait_ms))) {
        return false;
    }
    xSemaphoreTake(s_lock, portMAX_DELAY);
    const bool still = !s_pending || esp_timer_get_time() < s_pause_until;
    xSemaphoreGive(s_lock);
    if (!still) {
        settings_end();
    }
    return still;
}

void settings_note_input(uint8_t input)
{
    if (input == FPGA_INPUT_OPTICAL || input == FPGA_INPUT_COAX) {
        xSemaphoreTake(s_lock, portMAX_DELAY);
        s_chosen.input = input;
        xSemaphoreGive(s_lock);
    }
}

void settings_note_bypass(bool on)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_chosen.bypass = on;
    xSemaphoreGive(s_lock);
}

void settings_note_auto_idle(bool on)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_chosen.auto_idle = on;
    xSemaphoreGive(s_lock);
}

void settings_note_mute(bool on)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_user_mute = on;
    s_hold = s_release = false;         /* from now on it is as the user wants it */
    xSemaphoreGive(s_lock);
}

void settings_note_deleted(int id)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_other = s_other == id ? SETS_DEFAULT : s_other;       /* its number may go to another set */
    xSemaphoreGive(s_lock);
}

bool settings_uses_set(int id)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    const bool uses = id == s_chosen.set || (s_have_saved && id == s_saved.set);
    xSemaphoreGive(s_lock);
    return uses;
}

/* The chosen settings from now on. */
static void choose(const saved_t *s)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    if (s->set != s_chosen.set) {
        s_other = s_chosen.set;
    }
    s_chosen = *s;
    if (s_hold) {                       /* the mute was not the user's, though the records show one */
        s_hold = s_user_mute = false;
        s_release = true;
    }
    xSemaphoreGive(s_lock);
}

/* With s_op held. */
static esp_err_t apply(const saved_t *s, bool whole, char *why)
{
    const esp_err_t res = send_settings(s, whole, why);
    if (res == ESP_OK) {
        choose(s);
        xSemaphoreTake(s_lock, portMAX_DELAY);
        s_again = false;
        xSemaphoreGive(s_lock);
        release();
    }
    return res;
}

esp_err_t settings_play(int id, char why[SETTINGS_WHY])
{
    settings_begin();
    const saved_t s = {.input = s_chosen.input, .set = (uint8_t)id, .bypass = false, .auto_idle = s_chosen.auto_idle};
    const esp_err_t res = apply(&s, false, why);
    settings_end();
    return res;
}

esp_err_t settings_restore(char why[SETTINGS_WHY])
{
    settings_begin();
    esp_err_t res = ESP_ERR_NOT_FOUND;
    saved_t s;
    why[0] = '\0';
    if (!sets_saved(&s, why)) {
        if (!why[0]) {
            fail(why, "nothing has been saved");
        }
    } else if (!sets_find(s.set)) {
        fail(why, "the saved set is missing or damaged: store it again, or choose another one");
    } else {
        res = apply(&s, true, why);
        if (res == ESP_OK) {
            xSemaphoreTake(s_lock, portMAX_DELAY);
            s_saved = s;                    /* (perhaps it has been stored again since the start) */
            s_have_saved = true;
            s_load_error[0] = '\0';
            xSemaphoreGive(s_lock);
        }
    }
    settings_end();
    return res;
}

esp_err_t settings_save(char why[SETTINGS_WHY])
{
    settings_begin();
    esp_err_t res = ESP_OK;
    if (!s_have_saved || !same(&s_chosen, &s_saved)) {      /* changed only with s_op held */
        if (sets_save(&s_chosen, why)) {
            xSemaphoreTake(s_lock, portMAX_DELAY);
            s_saved = s_chosen;
            s_have_saved = true;
            s_load_error[0] = '\0';
            xSemaphoreGive(s_lock);
            ESP_LOGI(TAG, "saved");
        } else {
            ESP_LOGE(TAG, "not saved: %s", why);
            res = ESP_FAIL;
        }
    }
    settings_end();
    return res;
}

bool settings_use_import(char why[SETTINGS_WHY])
{
    settings_begin();
    saved_t s;
    if (!sets_import_use(why)) {
        settings_end();
        return false;
    }
    if (!sets_saved(&s, why)) {             /* just written and read back: can't be */
        s = (saved_t){.input = FPGA_INPUT_OPTICAL, .set = SETS_DEFAULT};
    }
    choose(&s);
    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_saved = s;
    s_have_saved = s_again = s_fill = true;
    s_other = SETS_DEFAULT;
    s_load_error[0] = s_error[0] = '\0';
    xSemaphoreGive(s_lock);
    sets_tidy();                            /* nothing needs the old sets any more */
    if (!s_pending) {
        catch_up();
    }
    settings_end();
    return true;
}

void settings_pause(uint32_t seconds)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_pause_until = seconds ? esp_timer_get_time() + seconds * 1000000LL : 0;
    xSemaphoreGive(s_lock);
}

void settings_info(settings_info_t *out)
{
    memset(out, 0, sizeof *out);
    fpga_status_t st;
    const bool have = fpga_link_status(&st, NULL);
    xSemaphoreTake(s_lock, portMAX_DELAY);
    const int64_t left = s_pause_until - esp_timer_get_time();
    out->state = s_state;
    strcpy(out->error, s_error);
    strcpy(out->load_error, s_load_error);
    out->restores = s_restores;
    out->restore_ms = s_restore_ms;
    out->pause_s = left > 0 ? (uint32_t)((left + 999999) / 1000000) : 0;
    out->storage_ok = s_storage_ok;
    out->saved = s_have_saved;
    out->unsaved = !s_have_saved || !same(&s_chosen, &s_saved);
    out->chosen = s_chosen;
    xSemaphoreGive(s_lock);
    if (have) {
        const set_info_t *set = sets_find(out->chosen.set);
        out->diff_input = st.input_sel != out->chosen.input;
        out->diff_bypass = st.tap != tap_of(&out->chosen);
        out->diff_auto_idle = st.auto_idle != out->chosen.auto_idle;
        out->diff_set = !set || !holds(&st, st.eq_bank, set);
    }
}

/* ---- start ------------------------------------------------------------------------------------------------ */

static esp_err_t mount(bool format)
{
    const esp_vfs_littlefs_conf_t conf = {
        .base_path = SETS_MOUNT,
        .partition_label = PARTITION,
        .format_if_mount_failed = format,
    };
    return esp_vfs_littlefs_register(&conf);
}

/* The partition has never been written. */
static bool blank(void)
{
    const esp_partition_t *p = esp_partition_find_first(ESP_PARTITION_TYPE_DATA, ESP_PARTITION_SUBTYPE_ANY,
                                                        PARTITION);
    uint32_t buf[64];
    for (size_t at = 0; p && at < 2 * p->erase_size; at += sizeof buf) {   /* LittleFS's root */
        if (esp_partition_read(p, at, buf, sizeof buf) != ESP_OK) {
            return false;
        }
        for (size_t i = 0; i < sizeof buf / sizeof buf[0]; i++) {
            if (buf[i] != UINT32_MAX) {
                return false;
            }
        }
    }
    return p != NULL;
}

static bool open_storage(bool format, char *why)
{
    const esp_err_t err = mount(format);
    if (err != ESP_OK) {
        snprintf(why, SETTINGS_WHY, "the storage can't be opened (%s)", esp_err_to_name(err));
    }
    return err == ESP_OK && sets_start(why);
}

/* Open the storage and read what is saved. In the task: the main one's stack is small. */
static void load(void)
{
    char why[SETTINGS_WHY] = "";
    saved_t s;
    s_storage_ok = open_storage(blank(), why);
    if (!s_storage_ok) {
        sets_start_without();                       /* "Default" alone */
    } else if (sets_saved(&s, why)) {
        s_chosen = s;
        if (sets_whole(s.set)) {
            s_saved = s;
            s_have_saved = true;
            ESP_LOGI(TAG, "saved: input %u, set \"%s\", bypass %s", s.input, sets_find(s.set)->name, s.bypass ? "on" : "off");
        } else {
            fail(why, "the saved set is missing or damaged");
            s_chosen.set = SETS_DEFAULT;
        }
    }
    if (why[0]) {
        /* There may have been a set with a preamp: silence until the user decides. */
        strcpy(s_load_error, why);
        s_hold = true;
        ESP_LOGE(TAG, "the saved settings can't be used: %s", why);
    }
}

bool settings_repair_storage(char why[SETTINGS_WHY])
{
    settings_begin();
    if (!s_storage_ok) {
        ESP_LOGW(TAG, "formatting the storage");
        esp_vfs_littlefs_unregister(PARTITION);     /* (it may be open, and full of errors) */
        esp_littlefs_format(PARTITION);
        const bool ok = open_storage(true, why);
        xSemaphoreTake(s_lock, portMAX_DELAY);
        s_storage_ok = ok;
        xSemaphoreGive(s_lock);
    }
    settings_end();
    return s_storage_ok;
}

void settings_start(void)
{
    s_op = xSemaphoreCreateMutex();
    s_lock = xSemaphoreCreateMutex();
    assert(s_op && s_lock);
    s_chosen = (saved_t){.input = FPGA_INPUT_OPTICAL, .set = SETS_DEFAULT};
    /* below the link, whose records it waits for, and the monitor */
    if (xTaskCreate(settings_task, "settings", 6144, xTaskGetCurrentTaskHandle(), 5, NULL) != pdPASS) {
        ESP_LOGE(TAG, "no memory for the settings task");
        return;
    }
    ulTaskNotifyTake(pdTRUE, portMAX_DELAY);        /* loaded: the API may use them */
}
