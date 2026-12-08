# EQ control firmware (XIAO ESP32C6)

Firmware for the Seeed XIAO ESP32C6 that will control the FPGA's EQ over Wi-Fi.
Design: [docs/control-design.md](../docs/control-design.md); hardware:
[docs/control-board.md](../docs/control-board.md).

**Status (2026-12-07): step 2, with the mock FPGA.** The XIAO joins the Wi-Fi
(reconnecting after any loss), announces itself as `eq.local`, talks to the FPGA over
the board core's protocol, and serves a JSON API and a status page: input select, EQ
bypass, the FPGA's status. The FPGA is the **mock** (in software) until the XIAO is
wired; the UART link is written but not tested. Not yet: EQ settings and filter design,
presets, WebSocket, OTA updates, password.

## Files

| Path | What |
|---|---|
| `main/main.c` | start-up, LED, status log, marks an OTA app valid |
| `main/board.c` | the XIAO's pins: RF switch, antenna select, LED |
| `main/wifi.c` | Wi-Fi station |
| `main/fpga_link.c` | the link: parses status records, keeps the latest, sends command sequences and waits for a newer record that shows the change |
| `main/fpga_uart.c` | the real transport: UART1, 1 Mbaud, D4 TX / D5 RX |
| `main/fpga_mock.c` | the mock FPGA: takes command frames, keeps the FPGA's state, sends format-5 records every 85 ms and per `T`; checks EQ uploads (whole bank, CRC-32) |
| `main/web.c` | HTTP server, JSON API, the embedded page, mDNS |
| `components/fpga_proto/` | the protocol in plain C (frames, CRC-16, CRC-32, record decode and encode, parser), the C twin of `max1000/host/selftest_proto.py` |
| `web/` | the page (`index.html`, `app.js`, `style.css`), embedded in the firmware |
| `host/check_api.py` | checks the API and the link from the PC against `selftest_proto.py` |

## Wi-Fi credentials

Copy `main/wifi_secrets.h.example` to `main/wifi_secrets.h` and fill in the network
name and password. Git ignores `wifi_secrets.h`. The credentials are compiled into the
firmware, so they are in the XIAO's flash. Without the file the firmware still builds
(with a CMake warning), and the XIAO stays off the network and says so on the console.
The ESP32-C6 uses 2.4 GHz only; WPA2 and WPA3 (personal) both work.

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
**FPGA link** (mock, the default for now, or UART), the mock's EQ (MAX1000, default, or
Cmod A7), debug API (on).

## API

JSON over HTTP on port 80 (`http://eq.local/` or the address on the console). The page
is at `/`.

| Request | Answer |
|---|---|
| `GET /api/status` | firmware, Wi-Fi (address, signal), link (transport, records, CRC errors, age of the last record), `fpga`: the latest record (input, lock and rate, mute, errors, command counters, EQ kind, size, bypass, bank, CRC, commits), `null` before the first |
| `PUT /api/input` `{"input": 1\|2\|3}` | 1 = J6 row 1, 2 = row 2, 3 = test generator |
| `PUT /api/bypass` `{"bypass": true\|false}` | EQ bypass |
| `GET /api/debug/record` | the latest record as received (hex) and decoded, the last 8 command frames sent |
| `POST /api/debug/commands` `{"commands": [["A", 0], ["D", 123], …]}` | raw commands (up to 1100, a whole Cmod A7 bank), then `T`; answers with the record |

A changing request answers once a status record newer than its command shows the
change: **200** with the status; **409** if the FPGA did not apply it (rejected, or a
Cmod A7 change running); **504** if no record came within 300 ms; **400** for a bad
request, with the reason in `{"error": …}`.

Check from the PC (all checks passed with the mock, 2026-12-07):

```sh
uv run python esp32/host/check_api.py --host eq.local
```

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
otherwise the next reset goes back to the previous app. The app (step 2) is 1.03 MB,
68 % of a slot.

## On the board

- **User LED** (orange): blinks twice a second while the XIAO has no address, stays on
  once it has one.
- **Antenna:** the ceramic one on the board. For the U.FL connector, turn on
  `EQ controller → Use the external antenna` in `idf.py menuconfig`.
- **Host name** `eq`: in the DHCP request and by mDNS (`eq.local`, resolves on this
  Windows PC).
