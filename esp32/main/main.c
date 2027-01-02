/* EQ controller firmware for the Seeed XIAO ESP32C6 (docs/control-design.md).
 *
 * Joins the Wi-Fi and stays on it, talks to the FPGA (or the mock FPGA) and serves the
 * JSON API and the web page. The user LED blinks while the XIAO has no address and
 * stays on once it has one; the state is logged on the USB-C console 5 s after boot
 * and then every minute.
 *
 * An app installed by an OTA update starts on trial (rollback is on in the bootloader):
 * it marks itself valid once the Wi-Fi has an address. Without one for 5 minutes the XIAO
 * restarts (online.c), which undoes an update that cannot get on the network. Once valid, an app
 * never does that: it goes on trying to join.
 */
#include <stdbool.h>

#include "esp_app_desc.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_ota_ops.h"
#include "esp_task_wdt.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "nvs_flash.h"

#include "board.h"
#include "fpga_link.h"
#include "monitor.h"
#include "online.h"
#include "ota.h"
#include "settings.h"
#include "web.h"
#include "wifi.h"

#define TICK_MS          250
#define STATUS_FIRST_MS  5000
#define STATUS_EVERY_MS  60000
#define WATCHDOG_MS      60000   /* well over the longest time that this task may have to wait for the others */

static const char *TAG = "main";

static void log_app(void)
{
    const esp_partition_t *p = esp_ota_get_running_partition();
    ESP_LOGI(TAG, "EQ controller %s, running from %s (0x%06lx)%s",
             esp_app_get_description()->version, p->label, (unsigned long)p->address,
             ota_on_trial() ? ", on trial until the Wi-Fi is up" : "");
}

void app_main(void)
{
    log_app();
    ESP_LOGI(TAG, "last reset: %s", board_reset_reason());
    monitor_init();
    board_init();

    /* The Wi-Fi driver needs NVS (calibration data) even with credentials in RAM. */
    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        err = nvs_flash_init();
    }
    ESP_ERROR_CHECK(err);
    online_init();
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());

    fpga_link_start();
    monitor_start();
    settings_start();       /* before the Wi-Fi: the box is silent until they are back */
    wifi_start();
    web_start();

    /* This loop undoes an update that has no Wi-Fi, so if it stops, the XIAO restarts. (ESP-IDF's own use of this
     * watchdog, for the idle task, only prints a message.) */
    const esp_task_wdt_config_t dog = {.timeout_ms = WATCHDOG_MS, .trigger_panic = true};
    ESP_ERROR_CHECK(esp_task_wdt_reconfigure(&dog));
    ESP_ERROR_CHECK(esp_task_wdt_add(NULL));

    bool trial = ota_on_trial();
    for (unsigned tick = 1;; tick++) {
        board_led(wifi_connected() || (tick & 1));
        if (trial && wifi_connected()) {
            ESP_ERROR_CHECK(esp_ota_mark_app_valid_cancel_rollback());
            ESP_LOGI(TAG, "Wi-Fi is up: this app is now marked valid");
            trial = false;
        }
        online_tick(trial);
        esp_task_wdt_reset();
        /* Also once soon after boot: after a reset the PC reopens the USB port too late
         * to see the start-up messages. */
        if (tick == STATUS_FIRST_MS / TICK_MS) {
            log_app();
        }
        if (tick == STATUS_FIRST_MS / TICK_MS || tick % (STATUS_EVERY_MS / TICK_MS) == 0) {
            wifi_log_status();
        }
        vTaskDelay(pdMS_TO_TICKS(TICK_MS));
    }
}
