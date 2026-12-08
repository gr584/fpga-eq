# EQ control firmware (XIAO ESP32C6)

Firmware for the Seeed XIAO ESP32C6 that will control the FPGA's EQ over Wi-Fi.
Design: [docs/control-design.md](../docs/control-design.md); hardware:
[docs/control-board.md](../docs/control-board.md).

**Status (2026-12-07): step 1.** The XIAO joins the Wi-Fi, gets an address by DHCP,
reconnects after any loss and logs its state. The flash has its final layout (two OTA
slots, storage, core dump). No web page, API, OTA updates or FPGA link yet.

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

The console is the USB-C port (USB Serial/JTAG). A reset also resets that port, so a
terminal reopened afterwards misses the first second of messages; the firmware logs its
state 5 s after boot and every minute after that, for example
`wifi: status: 192.168.1.23 on "home", channel 6, signal -52 dBm`.

`sdkconfig` is generated from `sdkconfig.defaults` only when it does not exist: after
changing `sdkconfig.defaults`, delete `sdkconfig` before building.

## Flash layout

[partitions.csv](partitions.csv), 4 MB:

| Partition | Offset | Size | Use |
|---|---|---|---|
| nvs | 0x9000 | 24 KB | settings, Wi-Fi calibration |
| otadata | 0xF000 | 8 KB | which app slot boots |
| phy_init | 0x11000 | 4 KB | RF data (ESP-IDF default) |
| ota_0, ota_1 | 0x20000, 0x1A0000 | 1.5 MB each | the app, two slots for updates over Wi-Fi |
| storage | 0x320000 | 832 KB | LittleFS: web page, presets (FIR taps later) |
| coredump | 0x3F0000 | 64 KB | the last crash (`idf.py coredump-info`) |

Only a USB flash can change this table, not an OTA update; after a change, flash with
`idf.py -p COM4 erase-flash flash`. Rollback is on in the bootloader: an app that an OTA
update installed runs on trial and marks itself valid once the Wi-Fi has an address;
otherwise the next reset goes back to the previous app. The app (step 1) is 917 KB,
60 % of a slot.

## On the board

- **User LED** (orange): blinks twice a second while the XIAO has no address, stays on
  once it has one.
- **Antenna:** the ceramic one on the board. For the U.FL connector, turn on
  `EQ controller → Use the external antenna` in `idf.py menuconfig`.
- **Host name** `eq` in the DHCP request (also in menuconfig). mDNS (`eq.local`) comes
  later.
