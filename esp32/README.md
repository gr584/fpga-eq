# EQ control firmware (XIAO ESP32C6)

Firmware for the Seeed XIAO ESP32C6 that will control the FPGA's EQ over Wi-Fi.
Design: [docs/control-design.md](../docs/control-design.md); hardware:
[docs/control-board.md](../docs/control-board.md); the FPGA's commands and status
records: [docs/uart-link.md](../docs/uart-link.md#commands).

**Status (2026-12-14): step 2, on the real UART link.** The XIAO joins the Wi-Fi
(reconnecting after any loss), announces itself as `eq.local`, talks to the FPGA over
the board core's protocol, and serves a JSON API and a status page: input select, EQ
bypass, mute (2026-12-26), the S/PDIF errors, a XIAO card (whether it can be reached, firmware version,
uptime, chip temperature, supply rails: 5 V on D1, 3.3 V on D2, Wi-Fi, the status
records received, the lock wire's dips), an FPGA card: whether it runs and if not why,
its build and uptime, the Cmod A7's sensors (temperature, supplies, the USB chip's 12
MHz, the PLL's losses), the command frames and commands it counted, and, on a page of
its own (`/events`), a list of what happened: the FPGA's last 32 lock
losses and the XIAO's last 64 events. Values that are no longer current are
greyed out with their age (2026-12-24). Since 2026-12-14 the build uses the **UART
link** (D9 TX, D10 RX) by default and runs on the XIAO, which sits on the breadboard
with the Cmod A7, powered from its VU, with no USB cable: updates go over Wi-Fi only.
The link to the real FPGA works: `host/check_api.py` passed over it the same day
([control-board.md](../docs/control-board.md#checks-and-tests)). Until then the FPGA was
the **mock** (in software), still available in menuconfig. Since 2026-12-28 it
keeps the settings and restores them after every reset of the FPGA. Not yet: the EQ's bands and
filter design, presets, WebSocket, the password on the other changing requests.

**OTA (2026-12-13):** firmware updates over Wi-Fi (`POST /api/ota`, with the password)
work on the XIAO, with rollback; see [Updates over Wi-Fi](#updates-over-wi-fi).

## Files

| Path | What |
|---|---|
| `main/main.c` | start-up, LED, status log, marks an OTA app valid |
| `main/ota.c` | updates over Wi-Fi: checks an image, writes the spare slot, makes it the boot app |
| `main/board.c` | the XIAO's pins: RF switch, antenna select, LED; the chip's temperature sensor; the two supply rails on the ADC (D1, D2), 10,000 samples a second each, averaged over 20 ms |
| `main/lock_wire.c` | the FPGA's PLL lock on D8: level, dips and their length ([control-board.md](../docs/control-board.md#the-lock-wire)) |
| `main/monitor.c` | puts the records, the lock wire and the rails together: the FPGA's state, its stored lock losses and the XIAO's own events, its supplies over each second; lets the UART output float unless the lock has been steady for 100 ms ([control-board.md](../docs/control-board.md#when-the-xiao-talks-to-the-fpga)) |
| `main/wifi.c` | Wi-Fi station |
| `main/fpga_link.c` | the link: parses status records, keeps the latest, sends command sequences and waits for a newer record that shows the change |
| `main/fpga_uart.c` | the real transport: UART1, 1 Mbaud, D9 TX / D10 RX |
| `main/fpga_mock.c` | the mock FPGA, as the Cmod A7 (90.625 MHz, its EQ: 32 biquads, 1024-word uploads, crossfaded changes): takes command frames, keeps the FPGA's state, sends records every 21 ms and per `T`, with fixed sensor readings and build `0123abc-dirty`; checks EQ and FIR uploads as the FPGA does |
| `main/firs.c` | the stored FIR filters: one file each, checked and read back ([control-design.md](../docs/control-design.md#stored-firs)) |
| `main/presets.c` | the named presets: a FIR's name and an EQ in one file each ([control-design.md](../docs/control-design.md#presets)) |
| `main/settings.c` | the input, bypass, FIR and EQ: applied, saved in `storage`, and sent to the FPGA again after its every reset, before it unmutes ([control-design.md](../docs/control-design.md#apply-save-restore-and-mute)) |
| `main/web.c` | HTTP server, JSON API, the embedded page, mDNS |
| `components/fpga_proto/` | the protocol in plain C (frames, CRC-16, CRC-32, record decode and encode, parser), the C twin of [`host/selftest_proto.py`](../host/selftest_proto.py) ([docs/uart-link.md](../docs/uart-link.md#record-format)) |
| `web/` | the page (`index.html`, `app.js`, `sets.js`, `style.css`), embedded in the firmware |
| `host/check_api.py` | checks the API and the link from the PC against `selftest_proto.py` |
| `host/preview.py` | shows the page on the PC from `web/`, with the real XIAO's data; nothing built or flashed |
| `host/ota.py` | updates the firmware over Wi-Fi and checks that it came up; `--refusals` checks that bad uploads are refused |

## Wi-Fi credentials

Copy `main/wifi_secrets.h.example` to `main/wifi_secrets.h` and fill in the network
name and password. Git ignores `wifi_secrets.h`. The credentials are compiled into the
firmware, so they are in the XIAO's flash. Without the file the firmware still builds
(with a CMake warning), and the XIAO stays off the network and says so on the console.
The ESP32-C6 uses 2.4 GHz only; WPA2 and WPA3 (personal) both work.

The same file holds `EQ_PASSWORD` (8 to 64 characters), the password for updates over
Wi-Fi. A firmware built without it refuses them (403), so the next update has to go over
USB.

## Build, flash, console (Windows)

In PowerShell, with ESP-IDF v6.1.1 installed by EIM (see CLAUDE.md "Tools"):

```powershell
. C:\Espressif\tools\Microsoft.v6.1.1.PowerShell_profile.ps1
cd esp32
idf.py build
idf.py -p COM4 flash monitor     # Ctrl+] leaves the monitor
```

The first build downloads cJSON, mDNS and LittleFS from the ESP Component Registry into
`managed_components/` (git-ignored); `dependencies.lock` pins their versions.

The console is the USB-C port (USB Serial/JTAG). A reset also resets that port, so a
terminal reopened afterwards misses the first second of messages; the firmware logs its
state 5 s after boot and every minute after that, for example
`wifi: status: 192.168.1.23 on "home", channel 6, signal -52 dBm`.

`sdkconfig` is generated from `sdkconfig.defaults` only when it does not exist: after
changing `sdkconfig.defaults`, delete `sdkconfig` before building.

Options in `idf.py menuconfig` → `EQ controller`: host name (`eq`), external antenna,
**FPGA link** (UART, the default since 2026-12-14, or the mock, which acts as the Cmod A7),
debug API (on).

## Working on the page

```sh
uv run python esp32/host/preview.py                              # http://127.0.0.1:8088
uv run python esp32/host/preview.py --fake events --port 8089    # one of each, and many lock losses
uv run python esp32/host/preview.py --fake sets --port 8090      # the filter sets
```

**Since 2026-12-31 the page is ahead of the firmware:** it is made for the filter sets
([filter-sets.md](../docs/filter-sets.md)), which `main/` doesn't have yet (step S4). Until then look at
it with `--fake sets`, and don't install a build. The presets described under [API](#api) go away with that step.

The preview serves `web/` from the disk, so a reload shows the latest edit, and passes the
API on to the real XIAO: the values are live, and the page's buttons act on the board.
`--fake` shows states the board is not in: `sets` (the [filter sets](../docs/filter-sets.md), kept in the
preview; every button works without touching the board), `events`, `unlocked` (the FPGA stopped),
`not-seen` (no record yet), `unreachable`. Check a change on a wide window (1920 px) and
at 1280 px (three cards in a row at most), and on a phone (375 px), and in the fake states if it
touches them. The firmware on the board keeps its old page until the next build and update.

- **One `index.html` for all pages**, each a `<main>` in it; `showPage()` in `app.js` shows the
  one for the address, so moving between them loads nothing and works while the XIAO can't be
  reached. A new page needs its `<main>`, its case in `showPage()`, and its line in `FILES`
  in `main/web.c` (the preview reads the addresses from there). A large one, such as the EQ
  editor, gets a script of its own beside `app.js`.
- **Old values never look current:** `.fpga` marks what comes from the FPGA's records and is
  greyed while they are missing; without the XIAO everything is greyed and the buttons are off.
- **Lists in one card** that need notes between them go into one `.lists`, which lines up their
  columns. A card's explanatory note is its last element, with `class="note footer"`.

## API

JSON over HTTP on port 80 (`http://eq.local/` or the address on the console). The page
is at `/`, its event list at `/events`, a filter set at `/set?id=…`: one `index.html` for all, and its script shows the
part for the address.

| Request | Answer |
|---|---|
| `GET /api/status` | everything the page shows ([fields below](#the-status)) |
| `GET /api/events` | what happened ([fields below](#the-events)) |
| `PUT /api/input` `{"input": 1\|2\|3}` | 1 = optical (`spdif_in1` on DIP pin 36, the default after reset), 2 = coax (`spdif_in2` on DIP pin 21), 3 = the FPGA's test generator |
| `PUT /api/bypass` `{"bypass": true\|false}` | EQ bypass. After a reset of the FPGA it can't go off until an EQ has been uploaded (**409**, with this reason) |
| `PUT /api/mute` `{"mute": true\|false}` | silences the output or lets it sound again, faded over 1024 samples (21.3 ms); kept through a lock loss, but not through a power-down |
| `GET /api/settings` | the applied settings, the file that Export gives: `{"format": 2, "input": 1\|2, "bypass": …, "fir": null \| {"name", "crc"}, "eq": null \| {"crc", "warmup", "image"}}`. `image`: the 1,024 words of an upload (`model.eq_iir.bank_image()`) as 8,192 hex digits, little-endian (`model.eq_coef.image_hex()`), its source the delayed input, or F0 with a FIR; `crc`: their CRC-32 in hex; `warmup`: × 16 samples, at most 15,000 (`eq_iir.warm_code()`) |
| `PUT /api/settings`, such a file | checked whole (**400** with the reason, nothing changed), then applied; answers when the crossfades are over. Without an EQ the bypass must be on |
| `PUT /api/eq`, its `eq` object | the EQ alone; the FIR stays, and the EQ must be made for it (**409**) |
| `GET /api/firs` | the stored FIRs: `{"firs": [{"name", "crc", "in_use", "presets"}], "max": 16}`; `in_use`: by the applied or saved settings; `presets`: the names of those that use it |
| `PUT /api/firs/<name>`, body: 36,864 bytes | stores one: the 9,216 words of its upload (`model.fir_coef.fir_image()`), little-endian; `host/fir_load.py --store` does it. **400** with the reason; **409** if the settings or a preset use another one of this name, or 16 are stored |
| `GET /api/firs/<name>`, `DELETE /api/firs/<name>` | its words back; delete it (**409**: in use) |
| `GET /api/presets` | the stored [presets](../docs/control-design.md#presets): `{"presets": [{"name", "fir", "eq_crc"}], "max": 12}`; `fir`: its FIR's name or `null` |
| `POST /api/presets/<name>/store` | stores the applied FIR and EQ under this name, also in place of an older preset; answers with the list. **409**: no EQ is applied, or 12 are stored |
| `POST /api/presets/<name>/apply` | plays one: its FIR and EQ, the bypass off; input, mute and the saved settings stay |
| `GET`, `PUT`, `DELETE /api/presets/<name>` | one as a settings file; store the FIR and EQ of such a file without playing them; delete it |
| `POST /api/settings/save` | writes the applied settings to the flash, if it has others |
| `POST /api/settings/restore` | applies the saved ones (**409**: there are none) |
| `DELETE /api/settings` | forgets the saved ones |
| `PUT /api/settings/pause` `{"seconds": n}` | for tests: leaves the FPGA alone after a reset for so long (0: no longer) |
| `GET /api/debug/record` | the latest record as received (hex) and decoded (`decoded`, `sensors`, and `lock_loss`: the stored loss in this record, `null`: an empty slot), the last 8 command frames sent |
| `POST /api/debug/commands` `{"commands": [["A", 0], ["D", 123], …]}` | raw commands (up to 1100, a whole Cmod A7 bank), then `T`; answers with the record |
| `POST /api/ota`, body: the app image | needs the password; see [Updates over Wi-Fi](#updates-over-wi-fi) |

A changing request answers once a status record newer than its command shows the
change: **200** with the status; **409** if the FPGA did not apply it (rejected, or a
crossfaded change running); **504** if no record came within 300 ms; **503** if the FPGA's lock
has not been steady for 100 ms (nothing was sent); **502** if the lock was lost meanwhile (the
FPGA is then muted until the XIAO has restored the settings); **400** for a bad request. The reason is in
`{"error": …}`.

Check from the PC:

```sh
uv run python esp32/host/check_api.py --host eq.local
uv run python esp32/host/check_api.py --host eq.local --lock-test   # also drops the PLL's lock
```

It uploads random numbers as an EQ (with the bypass on), so at the end, also after an error,
it loads a flat EQ and puts the applied settings, the input, bypass and mute back. An EQ that was not
applied through the API is gone. `--flash` also checks Save, Restore and Delete.

`uv run pytest esp32/test` checks the C code's reading of a FIR upload against the model's golden vectors
(with gcc, here through WSL).

### The status

| Field | What |
|---|---|
| `firmware`, `app` | version; running slot, version, build time, ELF SHA-256, `on_trial` |
| `wifi` | address, signal |
| `xiao` | `uptime_s`; `last_reset`: why it last started; `adc_restarts`: times the ADC fell silent and was started again; `heap`: free memory now and at its lowest, bytes; `temperature_c`: the ESP32-C6's die, not the air; `rail_5v_v`, `rail_3v3_v`: VU on D1 and the 3.3 V rail on D2 over the last second as `{min, avg, max}` in volts, `null` in the first second or if the ADC failed, meaningless without the [dividers](../docs/control-board.md#measuring-the-rails); `rail_5v_lowest_v`, `rail_3v3_lowest_v`: the lowest since the start |
| `monitor` | `state`: `running`, or why not (`starting`: locked just now, `no_records` although locked, `unlocked`, `no_power`, `silent`: nor is the lock wire driven, so the FPGA is not configured or its wires are off, `not_seen` since the start, `wrong_format`: the two builds don't match, `wire_fault`: records arrive although the lock wire is low); `uart_output_on`: commands go out; `lock_wire`: `high`, `steady_ms` (high for so long without a dip; `null`: low), `driven` (false: the pin floats, so the wire is open or the FPGA not configured), `dips`, `last_us`, `longest_us`, `cut_offs` (pauses because of too many edges); `last_outage_us`, `longest_outage_us`: how long the PLL was unlocked, by the FPGA's own count; `events_total`: the XIAO's own [events](#the-events) since its start |
| `settings` | `state`: `idle`, or after a reset of the FPGA `waiting`, `restoring` or `paused`; `error`: why the last try failed; `saved`, `unsaved_changes`, `storage_ok`; the applied `input`, `bypass`, `fir` (its name, or `null`), `eq_crc` (`null`: no EQ); `fpga_differs`: which of `input`, `bypass`, `eq`, `fir` the FPGA has otherwise (input 3, or a change over USB or the debug API); `restores` since the start, `last_restore_ms`; `pause_s` |
| `link` | transport, records, CRC errors, `records_lost` (gaps in the sequence numbers), `age_ms` of the last record; **`stale`: true if that is more than 0.5 s old: `fpga` and `fpga_sensors` are then the last known values, not the present ones** |
| `fpga` | the latest record: input, lock and rate, `muted` (by itself: no valid input), `mute` (`on`, `fading` while its fade runs, `by_reset`: it is the FPGA's own after a reset, until the settings are back), errors, `commands` (counted by the FPGA since its last reset, 32 bits each: `frames_usb`, `frames_xiao`, the frames that came in whole on each port, and the commands `accepted` and `rejected`, a damaged frame counting as rejected), `path` (`tap`: `chain`, `dry` or `fir`; `source`: `f0`, `f1` or `delay`; `delay` of each channel), `fir` (`taps`; `banks`: the checksums of F0 and F1, `null`: no filter; `upload_open`), EQ kind (`"Cmod A7"`, or `"unknown"` for any other), size, words per upload, bypass, bank, CRC, commits; `null` before the first |
| `fpga_sensors` | `build`: the git commit of the FPGA's bitstream, written like the firmware's version (`"0ec0e0e"`, `"0ec0e0e-dirty"`), `null` if it has none; `uptime_s` since configuration, `since_reset_s` since the last lock loss; `temperature_c`; `dip15_v` (the 3.3 V rail), `vccint_v`, `vccaux_v`, `vccbram_v` as `{min, avg, max}` over the last second, from about 5,000 readings; `dip15_full_scale`: a reading reached the end of the range (3.32 V), so `avg` and `max` may be too low; `dip16_v`; `ref_12mhz_hz`, `ref_12mhz_ppm`: the USB chip's 12 MHz measured against the 50 MHz oscillator X501, which is the reference (0 Hz: it does not run); `watchdog_clock_hz`; `pll_lock_losses`, `watchdog_resets`, `lock_tests`, `longest_outage_cycles`; `null` before the first record or without sensors |

### The events

Two lists, each newest first. The page loads them only while its events page is open, and shows them
as one. `losses_total` and `events_total` are also in the status (`fpga_sensors.pll_lock_losses`,
`monitor.events_total`), so a program sees there when to load the lists again.

- **`losses`:** the FPGA's last 32 lock losses since it was configured, as it stores them
  ([uart-link.md](../docs/uart-link.md#stored-lock-losses)); `losses_total` counts all of them
  (`null`: no record yet). They arrive one per record, so for up to 0.7 s after a loss, or after the
  XIAO's start, some can be missing. `id`, `uptime_s` (the FPGA's), `tick`, `outage_cycles`,
  `watchdog_resets` and `lock_test` are the FPGA's; `outage_us`, `after_previous_us` (since the start
  of the loss before, exact; `null` if over 30 s) and `ago_s` (good to about 1 s) come from them. The
  rest is what the XIAO saw, `null` for a loss from before its start: `rail_5v_min_v`,
  `rail_3v3_min_v`, `dip15_min_v` (the rails' lowest readings around it, the same for all losses
  between two records), and for the last of these also `gap_ms` (between the two records) and
  `wire_us` (how long the lock wire was low).
- **`events`:** the last 64 that only the XIAO can see, `events_total` since its start. `kind`:
  `configured`, `records_stopped` (with the `state`) or `records_back`; `ago_s`, `gap_ms`,
  `wire_us` and the rails as above. `configured` means that the FPGA started afresh, which clears its
  losses: `before` has the last known `build`, `uptime_s`, `pll_lock_losses`, `watchdog_resets`,
  `lock_tests` and `longest_outage_us`.

## Updates over Wi-Fi

The first build with OTA goes on over USB (`idf.py -p COM4 flash`); after that:

```sh
idf.py build                                         # in esp32/, ESP-IDF shell
uv run python esp32/host/ota.py --host eq.local      # sends build/eq_ctl.bin
```

`POST /api/ota` takes the app image (`build/eq_ctl.bin`) as the body, with
Content-Length, and the password by HTTP basic authentication (any user name; `ota.py`
reads it from `wifi_secrets.h`). Before anything is erased the firmware checks the
image's head: an ESP app image, for the ESP32-C6, of this project (`eq_ctl`). It writes
the spare slot, checks the whole image (checksum, SHA-256), makes it the boot app,
answers **200** `{"installed": {slot, version, built, elf_sha256}, "restart_ms": 1000}`
and restarts. Refusals: **401** without the password, **403** if the firmware has none,
**400** for a wrong or corrupted image, **409** while the running app is still on trial.
A refused upload installs nothing, but one that got past the head check has overwritten
the spare slot, which held the previous app.

The new app runs on trial and marks itself valid once the Wi-Fi has an address; if it
never does, the next reset (power, button, or `python -m esptool --port COM4 --after
hard-reset chip-id`) goes back to the previous app. `ota.py` waits for the restart and
checks `/api/status`: the new slot, the image's ELF SHA-256 and `on_trial` false.

Tested on the XIAO 2026-12-13 (at −85 dBm): updates both ways (`ota_0` → `ota_1` →
`ota_0`), 1.06 MB in 7 to 9 s, back on the network 5 s later; `ota.py --refusals` (no or
wrong password, not an image, another chip, another project, empty, truncated: all
refused, the running app unchanged); rollback: a build without Wi-Fi credentials,
installed over Wi-Fi, ran on trial, and after a reset over USB the bootloader went back
to the previous app; an update into the slot it had left then worked.

## Flash layout

[partitions.csv](partitions.csv), 4 MB:

| Partition | Offset | Size | Use |
|---|---|---|---|
| nvs | 0x9000 | 24 KB | Wi-Fi calibration |
| otadata | 0xF000 | 8 KB | which app slot boots |
| phy_init | 0x11000 | 4 KB | RF data (ESP-IDF default) |
| ota_0, ota_1 | 0x20000, 0x1A0000 | 1.5 MB each | the app (with the web page), two slots for updates over Wi-Fi |
| storage | 0x320000 | 832 KB | LittleFS: the saved settings (`settings.json`) and the stored FIRs (`<name>.fir`) and the presets (`<name>.pre`); a USB flash does not touch it |
| coredump | 0x3F0000 | 64 KB | the last crash (`idf.py coredump-info`) |

The web page is in the app, not in `storage`: an OTA update replaces firmware and page
together, and flashing never overwrites the presets.

Only a USB flash can change this table, not an OTA update; after a change, flash with
`idf.py -p COM4 erase-flash flash`. Rollback is on in the bootloader: an app that an OTA
update installed runs on trial and marks itself valid once the Wi-Fi has an address;
otherwise the next reset goes back to the previous app. The app is 1.04 MB,
69 % of a slot (with OTA, 2026-12-13).

## On the board

- **User LED** (orange): blinks twice a second while the XIAO has no address, stays on
  once it has one.
- **Antenna:** the ceramic one on the board. For the U.FL connector, turn on
  `EQ controller → Use the external antenna` in `idf.py menuconfig`.
- **Host name** `eq`: in the DHCP request and by mDNS (`eq.local`, resolves on this
  Windows PC).
