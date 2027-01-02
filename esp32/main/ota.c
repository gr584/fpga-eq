/* Firmware updates over Wi-Fi (ota.h).
 *
 * The image is the app .bin from idf.py build (build/eq_ctl.bin). It is written to the
 * OTA slot that is not running; only once ESP-IDF has checked the whole image (segment
 * checksum and the appended SHA-256) does the bootloader get told to boot it. The new
 * app then starts on trial: the bootloader goes back to this one at the next reset
 * unless the new one marks itself valid (main.c, once the Wi-Fi has an address).
 *
 * Before anything is erased, the image's first 288 bytes are checked: the image header
 * (magic byte, chip), then the app description that follows the first segment header
 * (magic word, project name), so a file from another project or chip never reaches the
 * flash. An update always overwrites the spare slot, which holds the previous app: a
 * failed one leaves no app to go back to until the next good update.
 */
#include "ota.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "esp_app_desc.h"
#include "esp_app_format.h"
#include "esp_log.h"
#include "esp_ota_ops.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "sdkconfig.h"

#include "wifi.h"

#define HEAD_LEN \
    (sizeof(esp_image_header_t) + sizeof(esp_image_segment_header_t) + sizeof(esp_app_desc_t))

_Static_assert(sizeof(esp_image_header_t) == 24, "image header layout");
_Static_assert(sizeof(esp_image_segment_header_t) == 8, "segment header layout");
_Static_assert(sizeof(esp_app_desc_t) == 256, "app description layout");

static const char *TAG = "ota";

struct ota_job {
    const esp_partition_t *part;
    esp_ota_handle_t handle;
    bool begun; /* esp_ota_begin done: the slot is being written */
    size_t size, done;
    uint8_t head[HEAD_LEN];
    esp_app_desc_t desc;
};

static void hex(char *out, const uint8_t *data, size_t len)
{
    for (size_t i = 0; i < len; i++) {
        sprintf(&out[2 * i], "%02x", data[i]);
    }
    out[2 * len] = '\0';
}

static void copy_field(char *out, size_t out_len, const char *in, size_t in_len)
{
    const size_t n = strnlen(in, in_len) < out_len - 1 ? strnlen(in, in_len) : out_len - 1;
    memcpy(out, in, n);
    out[n] = '\0';
}

static void fill_info(ota_info_t *info, const esp_partition_t *part, const esp_app_desc_t *d)
{
    copy_field(info->slot, sizeof info->slot, part->label, sizeof part->label);
    copy_field(info->version, sizeof info->version, d->version, sizeof d->version);
    char built[sizeof d->date + sizeof d->time + 1];
    snprintf(built, sizeof built, "%.*s %.*s", (int)strnlen(d->date, sizeof d->date), d->date,
             (int)strnlen(d->time, sizeof d->time), d->time);
    copy_field(info->built, sizeof info->built, built, sizeof built);
    hex(info->elf_sha256, d->app_elf_sha256, sizeof d->app_elf_sha256);
}

esp_err_t ota_open(size_t size, ota_job_t **job, char *why, size_t why_len)
{
    *job = NULL;
    const esp_partition_t *part = esp_ota_get_next_update_partition(NULL);
    if (!part) {
        snprintf(why, why_len, "no spare app slot (partition table without OTA slots?)");
        return ESP_ERR_NOT_FOUND;
    }
    if (size == 0) {
        snprintf(why, why_len, "no image: send the .bin as the body, with Content-Length");
        return ESP_ERR_INVALID_SIZE;
    }
    if (size < HEAD_LEN || size > part->size) {
        snprintf(why, why_len, "%u bytes: an app image is %u to %lu bytes", (unsigned)size,
                 (unsigned)HEAD_LEN, (unsigned long)part->size);
        return ESP_ERR_INVALID_SIZE;
    }
    ota_job_t *j = calloc(1, sizeof *j);
    if (!j) {
        snprintf(why, why_len, "out of memory");
        return ESP_ERR_NO_MEM;
    }
    j->part = part;
    j->size = size;
    *job = j;
    return ESP_OK;
}

/* The image's head is complete: check it, then start writing the slot. */
static esp_err_t check_head(ota_job_t *job, char *why, size_t why_len)
{
    const esp_image_header_t *h = (const esp_image_header_t *)job->head;
    if (h->magic != ESP_IMAGE_HEADER_MAGIC) {
        snprintf(why, why_len, "not an ESP app image (first byte 0x%02x, not 0x%02x): send "
                 "build/eq_ctl.bin", h->magic, ESP_IMAGE_HEADER_MAGIC);
        return ESP_ERR_INVALID_ARG;
    }
    if (h->chip_id != CONFIG_IDF_FIRMWARE_CHIP_ID) {
        snprintf(why, why_len, "image built for chip id %u, this is %u (%s)", h->chip_id,
                 CONFIG_IDF_FIRMWARE_CHIP_ID, CONFIG_IDF_TARGET);
        return ESP_ERR_INVALID_ARG;
    }
    memcpy(&job->desc, job->head + sizeof(esp_image_header_t) + sizeof(esp_image_segment_header_t),
           sizeof job->desc);
    if (job->desc.magic_word != ESP_APP_DESC_MAGIC_WORD) {
        snprintf(why, why_len, "image has no app description: not an app (a bootloader?)");
        return ESP_ERR_INVALID_ARG;
    }
    const char *mine = esp_app_get_description()->project_name;
    if (strncmp(job->desc.project_name, mine, sizeof job->desc.project_name) != 0) {
        snprintf(why, why_len, "image of project \"%.32s\", not \"%s\"", job->desc.project_name,
                 mine);
        return ESP_ERR_INVALID_ARG;
    }
    const esp_err_t err = esp_ota_begin(job->part, OTA_WITH_SEQUENTIAL_WRITES, &job->handle);
    if (err == ESP_ERR_OTA_ROLLBACK_INVALID_STATE) {
        snprintf(why, why_len, "the running app is still on trial: try again once it is valid");
        return ESP_ERR_INVALID_STATE;
    }
    if (err != ESP_OK) {
        snprintf(why, why_len, "esp_ota_begin: %s", esp_err_to_name(err));
        return err;
    }
    job->begun = true;
    ESP_LOGI(TAG, "writing %u bytes to %s: %.32s, version %.32s", (unsigned)job->size,
             job->part->label, job->desc.project_name, job->desc.version);
    return ESP_OK;
}

static esp_err_t write_slot(ota_job_t *job, const void *data, size_t len, char *why,
                            size_t why_len)
{
    const esp_err_t err = esp_ota_write(job->handle, data, len);
    if (err != ESP_OK) {
        snprintf(why, why_len, "esp_ota_write: %s", esp_err_to_name(err));
    }
    return err;
}

esp_err_t ota_feed(ota_job_t *job, const void *data, size_t len, char *why, size_t why_len)
{
    const uint8_t *p = data;
    if (len > job->size - job->done) {
        snprintf(why, why_len, "more bytes than announced");
        return ESP_ERR_INVALID_SIZE;
    }
    if (job->done < HEAD_LEN) {
        const size_t n = len < HEAD_LEN - job->done ? len : HEAD_LEN - job->done;
        memcpy(job->head + job->done, p, n);
        job->done += n;
        p += n;
        len -= n;
        if (job->done < HEAD_LEN) {
            return ESP_OK;
        }
        esp_err_t err = check_head(job, why, why_len);
        if (err == ESP_OK) {
            err = write_slot(job, job->head, HEAD_LEN, why, why_len);
        }
        if (err != ESP_OK) {
            return err;
        }
    }
    job->done += len;
    return len ? write_slot(job, p, len, why, why_len) : ESP_OK;
}

esp_err_t ota_finish(ota_job_t *job, ota_info_t *info, char *why, size_t why_len)
{
    esp_err_t err;
    if (!job->begun || job->done != job->size) {
        snprintf(why, why_len, "image incomplete (%u of %u bytes)", (unsigned)job->done,
                 (unsigned)job->size);
        ota_abort(job);
        return ESP_ERR_INVALID_SIZE;
    }
    err = esp_ota_end(job->handle); /* also on failure, the handle is gone */
    job->begun = false;
    if (err == ESP_ERR_OTA_VALIDATE_FAILED) {
        snprintf(why, why_len, "image check failed (checksum or SHA-256): truncated or "
                 "corrupted");
    } else if (err != ESP_OK) {
        snprintf(why, why_len, "esp_ota_end: %s", esp_err_to_name(err));
    } else {
        err = esp_ota_set_boot_partition(job->part);
        if (err != ESP_OK) {
            snprintf(why, why_len, "esp_ota_set_boot_partition: %s", esp_err_to_name(err));
        }
    }
    if (err == ESP_OK) {
        fill_info(info, job->part, &job->desc);
        ESP_LOGI(TAG, "%s is the boot app now: version %s, ELF SHA-256 %.16s...", info->slot,
                 info->version, info->elf_sha256);
    } else {
        ESP_LOGW(TAG, "update refused: %s", why);
    }
    free(job);
    return err;
}

void ota_abort(ota_job_t *job)
{
    if (!job) {
        return;
    }
    if (job->begun) {
        esp_ota_abort(job->handle);
    }
    free(job);
}

void ota_running(ota_info_t *info)
{
    fill_info(info, esp_ota_get_running_partition(), esp_app_get_description());
}

bool ota_on_trial(void)
{
    esp_ota_img_states_t state;
    return esp_ota_get_state_partition(esp_ota_get_running_partition(), &state) == ESP_OK &&
           state == ESP_OTA_IMG_PENDING_VERIFY;
}

static void restart(void *arg)
{
    (void)arg;
    ESP_LOGI(TAG, "restarting into the new app");
    wifi_leave_it();        /* a driver that hangs must not keep the new app, and so its trial, from starting */
    esp_restart();
}

void ota_restart_after(unsigned ms)
{
    const esp_timer_create_args_t args = {.callback = restart, .name = "ota_restart"};
    esp_timer_handle_t t;
    if (esp_timer_create(&args, &t) == ESP_OK && esp_timer_start_once(t, (uint64_t)ms * 1000) == ESP_OK) {
        return;
    }
    restart(NULL);
}
