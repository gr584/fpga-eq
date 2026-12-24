# EQ control firmware (XIAO ESP32C6)

Firmware for the Seeed XIAO ESP32C6 that will control the FPGA's EQ over Wi-Fi.
Design: [docs/control-design.md](../docs/control-design.md); hardware:
[docs/control-board.md](../docs/control-board.md); the FPGA's commands and status
records: [docs/uart-link.md](../docs/uart-link.md#commands).

**Status (2026-12-14): step 2, on the real UART link.** The XIAO joins the Wi-Fi
(reconnecting after any loss), announces itself as `eq.local`, talks to the FPGA over
the board core's protocol, and serves a JSON API and a status page: input select, EQ
bypass, the FPGA's status, and a Status card (the XIAO's firmware version, uptime, chip temperature and supply rails (5 V on D1, 3.3 V on D2; since 2026-12-24),
the FPGA's build and uptime, the Cmod A7's sensors: FPGA temperature, 3.3 V rail, supplies, oscillator, PLL). Since 2026-12-14 the build uses the **UART link** (D9 TX,
D10 RX) by default and runs on the XIAO, which sits on the breadboard with the Cmod
A7, powered from its VU, with no USB cable: updates go over Wi-Fi only. The link to
the real FPGA works: `host/check_api.py` passed over it the same day
([control-board.md](../docs/control-board.md#checks-and-tests)). Until then the FPGA
was the **mock** (in software), still available in menuconfig. Not yet: EQ settings and filter design,
presets, WebSocket, the password on the other changing requests.

**OTA (2026-12-13):** firmware updates over Wi-Fi (`POST /api/ota`, with the password)
work on the XIAO, with rollback; see [Updates over Wi-Fi](#updates-over-wi-fi).

## Files

| Path | What |
|---|---|
| `main/main.c` | start-up, LED, status log, marks an OTA app valid |
| `main/ota.c` | updates over Wi-Fi: checks an image, writes the spare slot, makes it the boot app |
| `main/board.c` | the XIAO's pins: RF switch, antenna select, LED; the chip's temperature sensor; the two supply rails on the ADC (D1, D2) |
| `main/wifi.c` | Wi-Fi station |
| `main/fpga_link.c` | the link: parses status records, keeps the latest, sends command sequences and waits for a newer record that shows the change |
| `main/fpga_uart.c` | the real transport: UART1, 1 Mbaud, D9 TX / D10 RX |
| `main/fpga_mock.c` | the mock FPGA, as the Cmod A7 (90.625 MHz, its EQ: 32 biquads, 1024-word uploads, crossfaded changes): takes command frames, keeps the FPGA's state, sends records every 85 ms and per `T`, with fixed sensor readings and build `0123abc-dirty`; checks EQ uploads (whole bank, CRC-32) |
| `main/web.c` | HTTP server, JSON API, the embedded page, mDNS |
| `components/fpga_proto/` | the protocol in plain C (frames, CRC-16, CRC-32, record decode and encode, parser), the C twin of [`host/selftest_proto.py`](../host/selftest_proto.py) ([docs/uart-link.md](../docs/uart-link.md#record-format)) |
| `web/` | the page (`index.html`, `app.js`, `style.css`), embedded in the firmware |
| `host/check_api.py` | checks the API and the link from the PC against `selftest_proto.py` |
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

The first build downloads cJSON and mDNS from the ESP Component Registry into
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

## API

JSON over HTTP on port 80 (`http://eq.local/` or the address on the console). The page
is at `/`.

| Request | Answer |
|---|---|
| `GET /api/status` | firmware, `app` (running slot, version, build time, ELF SHA-256, `on_trial`), Wi-Fi (address, signal), link (transport, records, CRC errors, age of the last record), `xiao` (`uptime_s`, `temperature_c`: the ESP32-C6's die, not the air; `rail_5v_v`, `rail_3v3_v`: VU on D1 and the 3.3 V rail on D2, in volts, averages over a second, `null` in the first second or if the ADC failed, meaningless without the [dividers](../docs/control-board.md#measuring-the-rails)), `fpga`: the latest record (input, lock and rate, mute, errors, command counters, EQ kind (`"Cmod A7"`, or `"unknown"` for any other), size, words per upload, bypass, bank, CRC, commits), `null` before the first; `fpga_sensors`: the same record's board sensors in units (`build`: the git commit the FPGA's bitstream was built from, written like the firmware's version, `"0ec0e0e"` or `"0ec0e0e-dirty"`, `null` if the bitstream has none; `uptime_s`: seconds since the FPGA was configured, and `since_reset_s`: since its design's last reset, which every PLL lock loss causes; temperature, VCCINT, VCCAUX, VCCBRAM, DIP 15 = the 3.3 V rail, DIP 16, oscillator Hz and ppm, the 12 MHz, PLL lock, lock losses, watchdog resets), `null` before the first record or without sensors |
| `PUT /api/input` `{"input": 1\|2\|3}` | 1 = optical (the optical board on Pmod JA, `spdif_in1` on JA-1, the default after reset), 2 = coax (`spdif_in2` on DIP pin 21), 3 = the FPGA's test generator |
| `PUT /api/bypass` `{"bypass": true\|false}` | EQ bypass |
| `GET /api/debug/record` | the latest record as received (hex) and decoded (`decoded`, `sensors`), the last 8 command frames sent |
| `POST /api/debug/commands` `{"commands": [["A", 0], ["D", 123], …]}` | raw commands (up to 1100, a whole Cmod A7 bank), then `T`; answers with the record |
| `POST /api/ota`, body: the app image | needs the password; see [Updates over Wi-Fi](#updates-over-wi-fi) |

A changing request answers once a status record newer than its command shows the
change: **200** with the status; **409** if the FPGA did not apply it (rejected, or a
crossfaded change running); **504** if no record came within 300 ms; **400** for a bad
request, with the reason in `{"error": …}`.

Check from the PC (all checks passed with the mock, 2026-12-07):

```sh
uv run python esp32/host/check_api.py --host eq.local
```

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
| nvs | 0x9000 | 24 KB | settings, Wi-Fi calibration |
| otadata | 0xF000 | 8 KB | which app slot boots |
| phy_init | 0x11000 | 4 KB | RF data (ESP-IDF default) |
| ota_0, ota_1 | 0x20000, 0x1A0000 | 1.5 MB each | the app (with the web page), two slots for updates over Wi-Fi |
| storage | 0x320000 | 832 KB | LittleFS: presets (FIR taps later); a USB flash does not touch it |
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
