/* EQ controller firmware for the Seeed XIAO ESP32C6 (docs/control-design.md).
 *
 * Step 1: join the Wi-Fi and stay on it. The user LED blinks while the XIAO has no
 * address and stays on once it has one; the state is logged on the USB-C console
 * 5 s after boot and then every minute.
 */
#include "esp_app_desc.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "nvs_flash.h"

#include "board.h"
#include "wifi.h"

#define TICK_MS          250
#define STATUS_FIRST_MS  5000
#define STATUS_EVERY_MS  60000

static const char *TAG = "main";

void app_main(void)
{
    ESP_LOGI(TAG, "EQ controller %s", esp_app_get_description()->version);
    board_init();

    /* The Wi-Fi driver needs NVS (calibration data) even with credentials in RAM. */
    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        err = nvs_flash_init();
    }
    ESP_ERROR_CHECK(err);
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());

    wifi_start();

    for (unsigned tick = 1;; tick++) {
        board_led(wifi_connected() || (tick & 1));
        /* Also once soon after boot: after a reset the PC reopens the USB port too late
         * to see the start-up messages. */
        if (tick == STATUS_FIRST_MS / TICK_MS || tick % (STATUS_EVERY_MS / TICK_MS) == 0) {
            wifi_log_status();
        }
        vTaskDelay(pdMS_TO_TICKS(TICK_MS));
    }
}
