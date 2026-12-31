/* The box's settings; see settings.h. */
#include "settings.h"

#include <assert.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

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
#define CMD_MS      300         /* as web.c: a 'T' answer takes 2.4 to 4.7 ms */
#define IDLE_MS     6500        /* the longest change: the warm-up's 5 s, a fade of 0.7 s */
#define FADE        10          /* 1024 samples: the EQ's and the mute's */
#define MOUNT       "/store"
#define PARTITION   "storage"
#define FILE_NAME   MOUNT "/settings.json"
#define FILE_NEW    MOUNT "/settings.new"
#define FILE_MAX    16384
#define COEF_ONE    (1LL << 44) /* Q4.44 */
/* Words of an upload (model/eq_iir.py, bank_image()): per channel 32 stages of 8 numbers, each a
 * low and a high word. Number 6 of stage 0: the channel's delay, in A's also the source. */
#define CH_WORDS    (SETTINGS_EQ_WORDS / 2)
#define STAGE_WORDS 16
#define PATH_WORD   12
#define DELAY_MAX   8191

static const char *TAG = "settings";

static SemaphoreHandle_t s_op;      /* one at a time with the FPGA's settings */
static SemaphoreHandle_t s_lock;    /* the fields below; never held for long. s_op comes first */
static settings_t s_applied, s_saved;
static bool s_have_saved, s_storage_ok;
static settings_state_t s_state;
static char s_error[SETTINGS_WHY], s_load_error[SETTINGS_WHY];
static uint32_t s_restores, s_restore_ms;
static int64_t s_pause_until;
static bool s_pending;              /* the FPGA was reset, and does not have its settings back */
static bool s_user_mute;            /* the mute as last set by somebody, not by a reset */

/* ---- checks and JSON ------------------------------------------------------------------ */

static bool fail(char *why, const char *text)
{
    snprintf(why, SETTINGS_WHY, "%s", text);
    return false;
}

static int64_t coef(const uint32_t *w)      /* 48 bits; the rest of the high word is ignored */
{
    return (int64_t)((uint64_t)(w[1] & 0xFFFF) << 48 | (uint64_t)w[0] << 16) >> 16;
}

/* An EQ that the FPGA takes and that can stand alone: its path is the delayed input, because after
 * a reset there is no FIR; and no filter runs away. */
static bool check_eq(const settings_eq_t *eq, char *why)
{
    if (fpga_eq_crc(eq->words, SETTINGS_EQ_WORDS) != eq->crc) {
        return fail(why, "the EQ's \"crc\" is not the one of its image");
    }
    if (((eq->words[PATH_WORD] >> 16) & 3) != FPGA_SRC_DLY) {
        return fail(why, "the EQ's source must be the delayed input (3): FIRs can't be stored yet");
    }
    for (int ch = 0; ch < 2; ch++) {
        const uint32_t *w = &eq->words[ch * CH_WORDS];
        if ((w[PATH_WORD] & 0xFFFF) > DELAY_MAX) {
            return fail(why, "the EQ's delay is over 8191 samples");
        }
        for (int stage = 0; stage < CH_WORDS / STAGE_WORDS; stage++, w += STAGE_WORDS) {
            const int64_t a1 = coef(&w[6]), a2 = coef(&w[8]);       /* both negated */
            if (llabs(a2) >= COEF_ONE || llabs(a1) >= COEF_ONE - a2) {
                snprintf(why, SETTINGS_WHY, "the EQ's channel %c, stage %d is unstable", 'A' + ch, stage);
                return false;
            }
        }
    }
    return true;
}

static int nibble(char c)
{
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

/* n little-endian words of 8 hex digits each */
static bool from_hex(const char *text, uint32_t *words, size_t n)
{
    if (strlen(text) != 8 * n) {
        return false;
    }
    for (size_t i = 0; i < n; i++) {
        words[i] = 0;
        for (int k = 0; k < 4; k++) {
            const int hi = nibble(text[8 * i + 2 * k]), lo = nibble(text[8 * i + 2 * k + 1]);
            if (hi < 0 || lo < 0) {
                return false;
            }
            words[i] |= (uint32_t)(hi << 4 | lo) << 8 * k;
        }
    }
    return true;
}

static bool is_whole(const cJSON *v, double lo, double hi)
{
    return cJSON_IsNumber(v) && v->valuedouble >= lo && v->valuedouble <= hi &&
           v->valuedouble == (double)(int32_t)v->valuedouble;
}

bool settings_parse_eq(const cJSON *json, settings_eq_t *out, char why[SETTINGS_WHY])
{
    const cJSON *crc = cJSON_GetObjectItemCaseSensitive(json, "crc");
    const cJSON *warm = cJSON_GetObjectItemCaseSensitive(json, "warmup");
    const cJSON *image = cJSON_GetObjectItemCaseSensitive(json, "image");
    char *end = NULL;
    if (!cJSON_IsString(crc) || strlen(crc->valuestring) != 8 || nibble(crc->valuestring[0]) < 0 ||
        (out->crc = strtoul(crc->valuestring, &end, 16), *end)) {
        return fail(why, "the EQ's \"crc\" must be 8 hex digits");
    }
    if (!is_whole(warm, 0, SETTINGS_WARM_MAX)) {
        return fail(why, "the EQ's \"warmup\" must be 0 to 15000 (x 16 samples)");
    }
    out->warm = (uint16_t)warm->valuedouble;
    if (!cJSON_IsString(image) || !from_hex(image->valuestring, out->words, SETTINGS_EQ_WORDS)) {
        return fail(why, "the EQ's \"image\" must be 8192 hex digits (1024 little-endian words)");
    }
    return check_eq(out, why);
}

bool settings_parse(const cJSON *json, settings_t *out, char why[SETTINGS_WHY])
{
    memset(out, 0, sizeof *out);
    const cJSON *format = cJSON_GetObjectItemCaseSensitive(json, "format");
    const cJSON *input = cJSON_GetObjectItemCaseSensitive(json, "input");
    const cJSON *bypass = cJSON_GetObjectItemCaseSensitive(json, "bypass");
    const cJSON *eq = cJSON_GetObjectItemCaseSensitive(json, "eq");
    if (!cJSON_IsObject(json) || !is_whole(format, SETTINGS_FORMAT, SETTINGS_FORMAT)) {
        return fail(why, "no settings of format 1");
    }
    if (!is_whole(input, FPGA_INPUT_OPTICAL, FPGA_INPUT_COAX)) {
        return fail(why, "\"input\" must be 1 (optical) or 2 (coax)");
    }
    if (!cJSON_IsBool(bypass)) {
        return fail(why, "\"bypass\" must be true or false");
    }
    if (!cJSON_IsObject(eq) && !cJSON_IsNull(eq)) {
        return fail(why, "\"eq\" must be an object or null");
    }
    out->input = (uint8_t)input->valuedouble;
    out->bypass = cJSON_IsTrue(bypass);
    out->has_eq = cJSON_IsObject(eq);
    if (!out->has_eq && !out->bypass) {
        return fail(why, "without an EQ the bypass must be on");
    }
    return !out->has_eq || settings_parse_eq(eq, &out->eq, why);
}

static cJSON *to_json(const settings_t *s)
{
    cJSON *o = cJSON_CreateObject();
    cJSON_AddNumberToObject(o, "format", SETTINGS_FORMAT);
    cJSON_AddNumberToObject(o, "input", s->input);
    cJSON_AddBoolToObject(o, "bypass", s->bypass);
    if (!s->has_eq) {
        cJSON_AddNullToObject(o, "eq");
        return o;
    }
    char crc[9];
    snprintf(crc, sizeof crc, "%08lx", (unsigned long)s->eq.crc);
    char *image = malloc(8 * SETTINGS_EQ_WORDS + 1);
    if (!image) {
        cJSON_Delete(o);
        return NULL;
    }
    for (int i = 0; i < SETTINGS_EQ_WORDS; i++) {
        const uint32_t w = s->eq.words[i];
        sprintf(&image[8 * i], "%02x%02x%02x%02x", (unsigned)(w & 0xFF), (unsigned)(w >> 8 & 0xFF),
                (unsigned)(w >> 16 & 0xFF), (unsigned)(w >> 24));
    }
    cJSON *eq = cJSON_AddObjectToObject(o, "eq");
    cJSON_AddStringToObject(eq, "crc", crc);
    cJSON_AddNumberToObject(eq, "warmup", s->eq.warm);
    const bool ok = cJSON_AddStringToObject(eq, "image", image) != NULL;
    free(image);
    if (!ok) {              /* the only big piece; a lost small one makes the file unusable, and
                             * settings_save() reads it back */
        cJSON_Delete(o);
        return NULL;
    }
    return o;
}

static bool same(const settings_t *a, const settings_t *b)
{
    return a->input == b->input && a->bypass == b->bypass && a->has_eq == b->has_eq &&
           (!a->has_eq || (a->eq.crc == b->eq.crc && a->eq.warm == b->eq.warm &&
                           !memcmp(a->eq.words, b->eq.words, sizeof a->eq.words)));
}

/* A copy of the applied settings on the heap; NULL: no memory. */
static settings_t *copy_applied(void)
{
    settings_t *s = malloc(sizeof *s);
    if (s) {
        xSemaphoreTake(s_lock, portMAX_DELAY);
        *s = s_applied;
        xSemaphoreGive(s_lock);
    }
    return s;
}

cJSON *settings_json(void)
{
    settings_t *s = copy_applied();
    cJSON *o = s ? to_json(s) : NULL;
    free(s);
    return o;
}

/* ---- the file --------------------------------------------------------------------------- */

static bool read_file(const char *name, settings_t *out, char *why)
{
    FILE *f = fopen(name, "rb");
    if (!f) {
        return fail(why, "no file");
    }
    char *text = malloc(FILE_MAX);
    const size_t n = text ? fread(text, 1, FILE_MAX - 1, f) : 0;
    fclose(f);
    cJSON *json = NULL;
    if (text) {
        text[n] = '\0';
        json = cJSON_Parse(text);
    }
    free(text);
    const bool ok = json ? settings_parse(json, out, why) : fail(why, "damaged, or no memory");
    cJSON_Delete(json);
    return ok;
}

/* The new file is complete and has been read back before it takes the old one's place. */
static bool write_file(const settings_t *s, char *why)
{
    cJSON *json = to_json(s);
    char *text = json ? cJSON_PrintUnformatted(json) : NULL;
    cJSON_Delete(json);
    settings_t *back = malloc(sizeof *back);
    bool ok = text && back;
    if (!ok) {
        fail(why, "no memory");
    } else {
        FILE *f = fopen(FILE_NEW, "wb");
        ok = f && fwrite(text, 1, strlen(text), f) == strlen(text);
        ok = f && !fclose(f) && ok;
        if (!ok) {
            snprintf(why, SETTINGS_WHY, "the flash could not be written (%s)", strerror(errno));
        } else if (!read_file(FILE_NEW, back, why) || !same(back, s)) {
            ok = fail(why, "the flash did not keep what was written");
        } else if (rename(FILE_NEW, FILE_NAME)) {
            snprintf(why, SETTINGS_WHY, "the new file could not replace the old one (%s)", strerror(errno));
            ok = false;
        }
    }
    cJSON_free(text);
    free(back);
    return ok;
}

static esp_err_t mount(bool format)
{
    const esp_vfs_littlefs_conf_t conf = {
        .base_path = MOUNT,
        .partition_label = PARTITION,
        .format_if_mount_failed = format,
    };
    return esp_vfs_littlefs_register(&conf);
}

/* ---- the FPGA ------------------------------------------------------------------------------- */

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

static bool tap_is(const fpga_status_t *st, void *arg)
{
    return st->tap == *(const uint8_t *)arg;
}

static bool crc_is(const fpga_status_t *st, void *arg)
{
    return st->eq_crc == *(const uint32_t *)arg;
}

static esp_err_t send_eq(const settings_eq_t *eq)
{
    const size_t n = SETTINGS_EQ_WORDS + 2;
    char *cmds = malloc(n);
    uint32_t *values = malloc(n * sizeof *values);
    esp_err_t res = ESP_ERR_NO_MEM;
    if (cmds && values) {
        memset(cmds, 'D', n);
        cmds[0] = 'A';
        values[0] = 1 | FADE << 4 | (uint32_t)eq->warm << 16;       /* 1: with fresh filters */
        memcpy(&values[1], eq->words, sizeof eq->words);
        cmds[n - 1] = 'X';
        values[n - 1] = eq->crc;
        uint32_t crc = eq->crc;
        res = fpga_link_exec(cmds, values, n, crc_is, &crc, CMD_MS, NULL);
    }
    free(cmds);
    free(values);
    return res;
}

static uint8_t tap_of(const settings_t *s)
{
    return s->bypass || !s->has_eq ? FPGA_TAP_DRY : FPGA_TAP_CHAIN;
}

/* The FPGA plays s: the test of a whole record. */
static bool plays(const fpga_status_t *st, const settings_t *s, bool with_input)
{
    return (!with_input || st->input_sel == s->input) && st->tap == tap_of(s) && (!s->has_eq || st->eq_crc == s->eq.crc);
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
static esp_err_t send_settings(const settings_t *s, bool with_input, char *why)
{
    const uint8_t tap = tap_of(s);
    fpga_status_t st;
    const char *step = "finish the change that runs";
    esp_err_t res = wait_idle(&st);
    if (res == ESP_OK && s->has_eq && fpga_eq_bank_words(st.eq_kind, st.eq_stage_log2) != SETTINGS_EQ_WORDS) {
        fail(why, "the FPGA's EQ has another size");
        return ESP_FAIL;
    }
    if (res == ESP_OK && with_input && st.input_sel != s->input) {
        step = "take over the input";
        const uint32_t value = s->input;
        uint8_t want = s->input;
        res = fpga_link_exec("I", &value, 1, input_is, &want, CMD_MS, &st);
    }
    if (res == ESP_OK && tap == FPGA_TAP_DRY) {     /* before a new EQ, which is not to be heard */
        step = "take over the bypass";
        res = set_tap(tap, &st);
    }
    if (res == ESP_OK && s->has_eq && st.eq_crc != s->eq.crc) {
        step = "take over the EQ";
        res = send_eq(&s->eq);
        if (res == ESP_OK) {
            res = wait_idle(&st);
        }
    }
    if (res == ESP_OK && tap != FPGA_TAP_DRY) {
        step = "switch the EQ on";
        res = set_tap(tap, &st);
    }
    if (res == ESP_OK && !plays(&st, s, with_input)) {
        step = "keep all of the settings";
        res = ESP_FAIL;
    }
    if (res != ESP_OK) {
        snprintf(why, SETTINGS_WHY, "the FPGA did not %s%s", step, res == ESP_ERR_NO_MEM ? ": no memory" : "");
    }
    return res;
}

typedef struct {
    const settings_t *s;
    bool mute;
} sounding_t;

static bool sounds(const fpga_status_t *st, void *arg)
{
    const sounding_t *w = arg;
    return !st->mute_reset && st->mute == w->mute && plays(st, w->s, true);
}

/* After a reset: the applied settings, then the mute as it was. With s_op held. */
static esp_err_t restore_after_reset(char *why)
{
    settings_t *s = copy_applied();
    if (!s) {
        fail(why, "no memory");
        return ESP_ERR_NO_MEM;
    }
    esp_err_t res = send_settings(s, true, why);
    if (res == ESP_OK) {
        sounding_t want = {.s = s, .mute = s_user_mute};     /* changed only with s_op held */
        uint32_t value = want.mute | FADE << 4;
        res = fpga_link_exec("M", &value, 1, sounds, &want, CMD_MS, NULL);
        if (res != ESP_OK) {
            /* Another reset just before the 'M' would leave the box sounding without its
             * settings. Silence, then: the next try starts from there. */
            fail(why, "the FPGA lost its settings again");
            value = 1;
            fpga_link_exec("M", &value, 1, NULL, NULL, CMD_MS, NULL);
        }
    }
    free(s);
    return res;
}

/* ---- the task ----------------------------------------------------------------------------------- */

static void load(void);

static void settings_task(void *arg)
{
    load();
    xTaskNotifyGive((TaskHandle_t)arg);
    int64_t since_us = 0;           /* the first record after the reset; 0: none waits */
    for (;; vTaskDelay(pdMS_TO_TICKS(POLL_MS))) {
        fpga_status_t st;
        settings_begin();           /* so no command is under way that the record does not know */
        if (!fpga_link_status(&st, NULL)) {
            settings_end();
            continue;
        }
        const int64_t now = esp_timer_get_time();
        xSemaphoreTake(s_lock, portMAX_DELAY);
        /* Any 'M' ends the reset's mute in the records, also the user's: what is to be done is kept
         * here until it is done. The mute they show is the user's only while nothing is. */
        if (st.mute_reset) {
            s_pending = true;
        } else if (!s_pending) {
            s_user_mute = st.mute;
        }
        const bool pending = s_pending, paused = now < s_pause_until;
        s_state = !pending ? SETTINGS_IDLE : paused ? SETTINGS_PAUSED : SETTINGS_RESTORING;
        xSemaphoreGive(s_lock);
        if (!pending) {
            since_us = 0;
        } else if (!since_us) {
            since_us = now;
        }
        if (!pending || paused) {
            settings_end();
            continue;
        }

        char why[SETTINGS_WHY] = "";
        const esp_err_t res = restore_after_reset(why);
        xSemaphoreTake(s_lock, portMAX_DELAY);
        s_state = res == ESP_OK ? SETTINGS_IDLE : SETTINGS_WAITING;
        if (res == ESP_OK) {
            s_pending = false;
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

/* ---- for the API ----------------------------------------------------------------------------------- */

void settings_begin(void)
{
    xSemaphoreTake(s_op, portMAX_DELAY);
}

void settings_end(void)
{
    xSemaphoreGive(s_op);
}

void settings_note_input(uint8_t input)
{
    if (input == FPGA_INPUT_OPTICAL || input == FPGA_INPUT_COAX) {
        xSemaphoreTake(s_lock, portMAX_DELAY);
        s_applied.input = input;
        xSemaphoreGive(s_lock);
    }
}

void settings_note_bypass(bool on)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_applied.bypass = on || !s_applied.has_eq;
    xSemaphoreGive(s_lock);
}

void settings_note_mute(bool on)
{
    xSemaphoreTake(s_lock, portMAX_DELAY);
    s_user_mute = on;
    xSemaphoreGive(s_lock);
}

/* With s_op held. */
static esp_err_t apply(const settings_t *s, bool with_input, char *why)
{
    const esp_err_t res = send_settings(s, with_input, why);
    if (res == ESP_OK) {
        xSemaphoreTake(s_lock, portMAX_DELAY);
        s_applied = *s;
        xSemaphoreGive(s_lock);
    }
    return res;
}

esp_err_t settings_apply(const settings_t *s, char why[SETTINGS_WHY])
{
    settings_begin();
    const esp_err_t res = apply(s, true, why);
    settings_end();
    return res;
}

esp_err_t settings_apply_eq(const settings_eq_t *eq, char why[SETTINGS_WHY])
{
    settings_begin();
    settings_t *s = copy_applied();
    esp_err_t res = ESP_ERR_NO_MEM;
    if (s) {
        s->has_eq = true;
        s->eq = *eq;
        res = apply(s, false, why);
        free(s);
    } else {
        fail(why, "no memory");
    }
    settings_end();
    return res;
}

esp_err_t settings_restore(char why[SETTINGS_WHY])
{
    settings_begin();
    esp_err_t res = ESP_ERR_NOT_FOUND;
    if (!s_have_saved) {
        fail(why, "no settings have been saved");
    } else {
        res = apply(&s_saved, true, why);     /* only changed with s_op held */
    }
    settings_end();
    return res;
}

esp_err_t settings_save(char why[SETTINGS_WHY])
{
    settings_begin();
    esp_err_t res = ESP_OK;
    if (!s_storage_ok) {
        fail(why, "the storage partition could not be opened");
        res = ESP_FAIL;
    } else if (!s_have_saved || !same(&s_applied, &s_saved)) {      /* s_applied: only with s_op */
        if (write_file(&s_applied, why)) {
            xSemaphoreTake(s_lock, portMAX_DELAY);
            s_saved = s_applied;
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

esp_err_t settings_forget(char why[SETTINGS_WHY])
{
    settings_begin();
    esp_err_t res = s_storage_ok ? ESP_OK : mount(true);    /* it could not be read: start afresh */
    if (res != ESP_OK) {
        snprintf(why, SETTINGS_WHY, "the storage can't be formatted (%s)", esp_err_to_name(res));
        res = ESP_FAIL;
    } else if (unlink(FILE_NAME) && errno != ENOENT) {
        snprintf(why, SETTINGS_WHY, "the file could not be deleted (%s)", strerror(errno));
        res = ESP_FAIL;
    } else {
        xSemaphoreTake(s_lock, portMAX_DELAY);
        s_storage_ok = true;
        s_have_saved = false;
        s_load_error[0] = '\0';
        xSemaphoreGive(s_lock);
    }
    settings_end();
    return res;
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
    out->unsaved = !s_have_saved || !same(&s_applied, &s_saved);
    out->input = s_applied.input;
    out->bypass = s_applied.bypass;
    out->has_eq = s_applied.has_eq;
    out->eq_crc = s_applied.has_eq ? s_applied.eq.crc : 0;
    if (have) {
        out->diff_input = st.input_sel != s_applied.input;
        out->diff_path = st.tap != tap_of(&s_applied);
        out->diff_eq = s_applied.has_eq && st.eq_crc != s_applied.eq.crc;
    }
    xSemaphoreGive(s_lock);
}

/* ---- start --------------------------------------------------------------------------------------------- */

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

/* Open the storage and read the saved settings. In the task: the main one's stack is small. */
static void load(void)
{
    char why[SETTINGS_WHY] = "";
    struct stat info;
    const esp_err_t err = mount(blank());
    s_storage_ok = err == ESP_OK;
    if (!s_storage_ok) {
        snprintf(why, sizeof why, "the storage can't be read (%s)", esp_err_to_name(err));
    } else if (stat(FILE_NAME, &info)) {        /* (LittleFS has no access()) */
        if (errno != ENOENT) {
            snprintf(why, sizeof why, "%s", strerror(errno));
        }
    } else if (read_file(FILE_NAME, &s_saved, why)) {
        s_applied = s_saved;
        s_have_saved = true;
        ESP_LOGI(TAG, "saved settings: input %u, bypass %s, %s", s_saved.input,
                 s_saved.bypass ? "on" : "off", s_saved.has_eq ? "an EQ" : "no EQ");
    }
    if (why[0]) {
        /* There may have been an EQ with a preamp: silence until the user decides. */
        strcpy(s_load_error, why);
        s_user_mute = true;
        ESP_LOGE(TAG, "the saved settings can't be used: %s", why);
    }
}

void settings_start(void)
{
    s_op = xSemaphoreCreateMutex();
    s_lock = xSemaphoreCreateMutex();
    assert(s_op && s_lock);
    s_applied.input = FPGA_INPUT_OPTICAL;
    s_applied.bypass = true;
    /* below the link, whose records it waits for, and the monitor */
    if (xTaskCreate(settings_task, "settings", 6144, xTaskGetCurrentTaskHandle(), 5, NULL) != pdPASS) {
        ESP_LOGE(TAG, "no memory for the settings task");
        return;
    }
    ulTaskNotifyTake(pdTRUE, portMAX_DELAY);        /* loaded: the API may use them */
}
