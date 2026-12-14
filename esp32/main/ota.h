/* Firmware updates over Wi-Fi: an app image goes into the spare OTA slot, is checked,
 * and becomes the boot app (docs/control-design.md section 10; esp32/README.md "OTA"). */
#pragma once

#include <stdbool.h>
#include <stddef.h>

#include "esp_err.h"

typedef struct {
    char slot[17];       /* partition label: ota_0 or ota_1 */
    char version[33];
    char built[34];      /* "Dec 13 2026 14:05:00" */
    char elf_sha256[65]; /* hex */
} ota_info_t;

typedef struct ota_job ota_job_t;

/* Start an update of `size` bytes. Nothing is erased until the image's header has
 * passed its checks (ota_feed). Errors: ESP_ERR_INVALID_SIZE (empty, too short or too
 * long), ESP_ERR_NOT_FOUND (no spare slot), ESP_ERR_NO_MEM; `why` says which. */
esp_err_t ota_open(size_t size, ota_job_t **job, char *why, size_t why_len);

/* Pass the next part of the image. The first 288 bytes are checked before anything is
 * written: an ESP app image (ESP_ERR_INVALID_ARG if not), for this chip, of this
 * project. ESP_ERR_INVALID_STATE if the running app is still on trial (no update until
 * it has marked itself valid). On an error the job stays open: call ota_abort. */
esp_err_t ota_feed(ota_job_t *job, const void *data, size_t len, char *why, size_t why_len);

/* All bytes passed: check the whole image (ESP_ERR_OTA_VALIDATE_FAILED if its hash or
 * checksum is wrong) and make it the boot app. Frees the job in every case. */
esp_err_t ota_finish(ota_job_t *job, ota_info_t *info, char *why, size_t why_len);

/* Give up: the spare slot is left half written and never booted. Frees the job. */
void ota_abort(ota_job_t *job);

/* The running app. */
void ota_running(ota_info_t *info);

/* True while the running app was installed by an update and has not yet marked itself
 * valid (main.c does once the Wi-Fi has an address). */
bool ota_on_trial(void);

/* Restart in `ms` milliseconds (after the HTTP answer has gone out). */
void ota_restart_after(unsigned ms);
