# EQ control: web service on a XIAO ESP32C6

How the EQ settings get into the FPGA: a web page on the local network, served by a
Seeed Studio XIAO ESP32C6 that talks to the FPGA (the Cmod A7-35T) over a UART.

Status 2026-12-14: the FPGA side is **built**: the second command port (2026-12-04) and
the EQ commands (2026-12-05), with the Cmod A7's EQ behind them (2026-12-06), tested in
simulation and on the board, from the PC over USB (2026-12-12) and from the XIAO
(2026-12-14; [section 4](#4-fpga-side)). The XIAO's firmware is **started**
(2026-12-07, [esp32/README.md](../esp32/README.md)): Wi-Fi, mDNS (`eq.local`), the FPGA
link, and part of the API (status, input, bypass) with a status page, all tested on the
XIAO over Wi-Fi; firmware updates over Wi-Fi with a password and rollback (2026-12-13).
Since 2026-12-14 the XIAO is wired to the Cmod A7 (DIP pins 4 and 5, powered from VU)
and the real UART link works ([control-board.md](control-board.md#checks-and-tests)).
Not yet: EQ settings and filter design, presets, WebSocket, the password on the other
changing requests. The wiring is in [control-board.md](control-board.md).

Marks as in [control-board.md](control-board.md): **unverified** (no primary source
read, or our own design), **our estimate**, **planned**.

## Contents

1. [Overview](#1-overview)
2. [The XIAO ESP32C6](#2-the-xiao-esp32c6)
3. [Link to the FPGA](#3-link-to-the-fpga)
4. [FPGA side](#4-fpga-side)
5. [ESP32 firmware](#5-esp32-firmware)
6. [HTTP API](#6-http-api)
7. [Coefficients: where they are computed](#7-coefficients-where-they-are-computed)
8. [Web page](#8-web-page)
9. [Measurement and REW](#9-measurement-and-rew)
10. [Security](#10-security)
11. [Testing](#11-testing)
12. [Order of work](#12-order-of-work)
13. [Open questions](#13-open-questions)
14. [Sources](#sources)

## 1. Overview

```
 browser / phone ──Wi-Fi──►  XIAO ESP32C6  ──UART──►  FPGA (Cmod A7)
   web page                   web server,              second command port,
   (bands, plot,              JSON API, presets,       shadow + active
    presets)                  filter design            coefficient banks, EQ
 PC: REW, Python ──HTTP──►    (same API)          ◄──  status records
                                                   USB UART (FT2232HQ) stays
                                                   the PC debug / test link
```

| Part | Does | Does not |
|---|---|---|
| FPGA | holds and applies the coefficients; switches banks between samples; reports what is loaded | networking, filter design, storing presets |
| XIAO ESP32C6 | web server and API, preset storage, filter design (parameters → quantized coefficients), loads the active preset after power-up | touch the audio; if it stops, the audio keeps the last settings |
| Browser | shows the page, draws the response from the coefficients the API returns | compute anything the FPGA uses |
| PC | measurement (REW, UMIK), FIR design, scripted tests: all through the same HTTP API | need a special path into the FPGA |

Rules that follow from this split:

- **The audio never depends on the control path.** If the XIAO is missing, reboots or
  crashes, the FPGA keeps playing with what it has. After FPGA configuration and reset
  the EQ is in **bypass**, so a box without a working XIAO is a clean pass-through.
- **One source of truth for numbers:** coefficient quantization is defined by the
  Python model in `model/`, and both the FPGA (bit-exact, as for the other cores) and
  the ESP32's C code are checked against it.
- **The XIAO owns persistence.** The FPGA keeps nothing over a power cycle; the XIAO
  stores the presets and reloads the active one.

## 2. The XIAO ESP32C6

Seeed Studio XIAO ESP32C6, in hand, wired to the Cmod A7 since 2026-12-14
([control-board.md](control-board.md#on-the-cmod-a7)). From the Seeed wiki (read
2026-12-03, page dated 2024-08-05):

| Item | Value |
|---|---|
| Chip | ESP32-C6: a 32-bit RISC-V high-performance core up to 160 MHz and a low-power core up to 20 MHz |
| Memory | 512 KB SRAM, 4 MB flash, no PSRAM |
| Radio | Wi-Fi 6 (802.11ax), **2.4 GHz only**; Bluetooth LE (the page says 5.0 in its table, 5.3 in its text); IEEE 802.15.4 (Thread, Zigbee) |
| Antenna | built-in ceramic, or external on a U.FL connector. GPIO3 low enables the RF switch; then GPIO14 low = ceramic (default), high = U.FL |
| Size | 21 × 17.8 mm, parts on one side |
| Power | 5 V on USB-C (also on the 5V pad), or a 3.7 V Li-ion cell on the battery pads (charged over USB-C; then no voltage on the 5V pad). 3V3 pad is an output |
| Current | modem sleep 30 mA, light sleep 3.1 mA, deep sleep 15 µA (typical, 3.8 V supply); Wi-Fi transmit current not stated |
| LED / buttons | user LED GPIO15; BOOT = GPIO9 (hold while plugging in USB for the bootloader); RESET = EN |

Pins (Seeed's pin map; where they sit on the board:
[top view](control-board.md#top-view)):

| Pad | GPIO | Seeed's label | Use here |
|---|---|---|---|
| D0 | GPIO0 | ADC | tied to GND on the breadboard (user, 2026-12-24), not used: never drive it (later: W5500 interrupt, if wired Ethernet) |
| D1 | GPIO1 | ADC | the 5 V rail (VU) through a 1:1 divider (since 2026-12-24: [control-board.md](control-board.md#measuring-the-rails)) |
| D2 | GPIO2 | ADC | the 3.3 V rail through a 1:1 divider (since 2026-12-24) |
| D3 | GPIO21 | – | free |
| D4 | GPIO22 | SDA | free (the UART to the FPGA until 2026-12-14) |
| D5 | GPIO23 | SCL | free (the same) |
| D6 | GPIO16 | TX | **not for the FPGA**: UART0, see below |
| D7 | GPIO17 | RX | **not for the FPGA**: UART0 |
| **D8** | **GPIO19** | SCK | **the FPGA's PLL lock** (Cmod A7 DIP pin 6), high = locked (firmware 2026-12-24, wire not fitted yet: [control-board.md](control-board.md#the-lock-wire)) |
| **D9** | **GPIO20** | MISO | **UART1 TX → FPGA `ctl_rxd`** (Cmod A7 DIP pin 5) |
| **D10** | **GPIO18** | MOSI | **UART1 RX ← FPGA `ctl_txd`** (Cmod A7 DIP pin 4) |
| 5V, GND, 3V3 | – | power | 5V from the Cmod A7's VU (DIP pin 24) since 2026-12-14, with the XIAO's USB-C unplugged; GND to the Cmod's DIP pin 25; 3V3 unused |

Why not the pads labelled TX/RX: on the ESP32-C6, GPIO16/GPIO17 are UART0,
where the boot ROM prints its log at every reset and where ESP-IDF puts its console by
default (our reading of the ESP32-C6 datasheet and ESP-IDF; **unverified** for this
board). On those pads the FPGA would receive boot text after every XIAO reset. The
ESP32's GPIO matrix routes UART1 to any pad, and GPIO18/20 are not strapping pins
(the ESP32-C6's strapping pins are GPIO4, 5, 8, 9 and 15; **unverified**). The UART
was on D4/D5 (GPIO22/23) until 2026-12-14, when the user moved it to D9/D10 for the
breadboard with the Cmod A7; so a W5500 would now need other pads for its SPI.

Also from the ESP32-C6 datasheet, not re-read for this document (**unverified**):
3.3 V I/O, **not 5 V tolerant**; a built-in USB Serial/JTAG controller (so USB-C
should show up as a COM port with no driver, for flashing and the console; the Seeed
page does not say); Wi-Fi transmit peaks of a few hundred mA.

**Wired LAN:** the ESP32-C6 has no Ethernet MAC. If Wi-Fi is not good enough in the
final place, add a WIZnet W5500 module on SPI, which ESP-IDF supports: data and
chip select on D3–D5, the clock on D7 (UART0's receive pin, which the boot ROM does not
drive; **unverified**), the interrupt on D0 once its wire to GND is gone. D9/D10 carry the
FPGA's UART, D8 its lock and D1/D2 the rail
dividers, so no pad is left for its reset, which is optional in ESP-IDF
(`reset_gpio_num = -1`). Not planned for now.

## 3. Link to the FPGA

- **UART, 8N1, 1 Mbaud** (our choice; generic `G_BAUD`). Traffic is small: a status
  record is 147 bytes every 85 ms (about 1.7 kB/s), a full biquad bank for both channels
  4 KB as data (1026 frames: 72 ms), a 4096-tap stereo FIR about 24 KB as data, about
  42 KB of 7-byte commands (about 0.4 s at 1 Mbaud). Both FPGA ports run at **one** baud rate: one
  transmitter drives both TX pins. The FPGA's 16 × baud tick must stay at or below half
  the clock ([uart-link.md](uart-link.md#link)), so at the 90.625 MHz core up to about
  2.8 Mbaud (90.625 MHz / 32); the FT2232HQ makes 1, 2 and 3 Mbaud exactly, so 2 Mbaud is
  the next step up (our arithmetic). Raise it only if FIR uploads become slow.
- **Same framing as the USB link**
  ([uart-link.md](uart-link.md#commands)): commands are 7 bytes,
  `5A cmd d0 d1 d2 d3 chk`; the FPGA sends `A5 5A type seq len payload crc` packets,
  status records only (format 7),
  the same bytes to both ports. One parser, one test suite, and
  `host/selftest_proto.py` can talk to either port.
- **Status on request:** the FPGA sends a record every 85 ms anyway (so the XIAO sees
  changes made over USB or with the button), and one right away for a `T` command,
  flagged as requested (byte 1 b4). After a command the XIAO sends `T` and waits for the
  next flagged record: about 1.5 ms at 1 Mbaud instead of up to 85 ms. If the PC also sends
  `T`, both hosts get the flag; a record is only ever newer than the request it answers.
- **Wiring:** two signal wires and a ground, with a 1 kΩ series resistor in each signal
  at the XIAO, on the Cmod A7's DIP pins 4 (`ctl_txd`) and 5 (`ctl_rxd`), which have
  no series resistors of their own; the XIAO's 5 V comes from the Cmod's VU (DIP pin
  24). Pins, wires and the reasons are in [control-board.md](control-board.md#on-the-cmod-a7).
- **Not SPI or I2C:** UART keeps the existing parser and needs one wire each way;
  neither the data rate nor the latency (one 7-byte command in 70 µs at 1 Mbaud) needs more.

## 4. FPGA side

The second command port (2026-12-04) and the EQ commands (2026-12-05) are **built**.
The letters in use are `I R U T B C N G W F L S E K` and `A D X Y` for the EQ (`M`, the
stream mode, and `V`, the sensor packet, are gone and now rejected); the test suite uses `Q` as
its example of a rejected letter, so `Q` stays unused.

**Second command port (built).** `ctl_rxd` and `ctl_txd` (the Cmod A7's DIP pins 5 and
4 since 2026-12-14) beside the USB port, equal rights, usable at the same time
([uart-link.md, Link](uart-link.md#link)):

- Each port (`st_cmd_port` in `rtl/system/selftest_uart.vhd`) has its own receiver and
  7-byte frame assembler with checksum check; a frame with a good checksum waits in its
  port until the decoder is free (no frame being decoded, no command waiting for the
  generator), port 1 first. A port's next frame is at least 20 µs away, so nothing is
  lost when both send at once. Checksum errors count in the rejected counter; good
  frames count per port (status bytes 24, 25), so the PC can see the XIAO's traffic.
- To save logic, all UART parts share one 16 × baud tick, and **one transmitter feeds
  both TX pins** (each through its own output register): both hosts get every status
  record.
- Tested in `tb_selftest`'s `ports` test (frames on both ports on the same clock,
  interleaved, a bad checksum on one against a good frame on the other, `T` on each).
  On hardware since 2026-12-14 (XIAO on DIP pins 4 and 5): the XIAO's
  `check_api.py` passed over the real link while the USB port was in use too
  ([control-board.md](control-board.md#checks-and-tests)).

**Coefficient banks (built).** Two banks in block RAM: **active** (the EQ reads it) and
**shadow** (commands write it), in the Cmod A7's EQ
([eq-iir-design.md](eq-iir-design.md#4-commands): 32 biquads, 48-bit coefficients,
crossfaded changes). Status byte 55 gives the EQ's kind and size: kind 1 is this EQ and
the only one the XIAO's protocol code (`fpga_eq_bank_words()`, twin of
`selftest_proto.eq_bank_words()`) gives a bank size; for any other kind it gives 0
words, and no upload may go to such a board (0 was the retired MAX1000's smaller EQ and
no longer occurs). The frame formats are in
[uart-link.md](uart-link.md#commands):

| Command | Data | Effect |
|---|---|---|
| `A` start | d0 bit 0 = clear, bits 7..4 fade code, bits 31..16 warm-up | opens an upload into the shadow bank (rejected while a change runs) |
| `D` word | one 32-bit word | the next word of the bank, in address order: 1024 words, two per coefficient |
| `X` commit | CRC-32 (zlib) of the words | if complete and the CRC matches: after the warm-up the shadow goes live, crossfaded (with clear if `A` asked for it); otherwise rejected, nothing changes |
| `Y` bypass | bit 0 = on, bits 7..4 fade code | EQ bypass, crossfaded (on after configuration and reset) |

- **Whole banks only** (decided 2026-12-05): the sender always writes the whole bank
  (72 ms at 1 Mbaud), so no copy engine is needed, and the CRC of the live upload
  identifies the whole active bank.
- The CRC in `X` means an interrupted upload, a lost frame or writes from both ports at
  once can never go live half-done: the commit is rejected and the sender starts again.
- **Clicks:** a bare bank swap between two samples would change the filters at once,
  and with the old history a low-frequency resonator can ring at full scale; a clear
  avoids that but starts the filters with a transient. **The Cmod A7's EQ removes both**
  (2026-12-06, [eq-iir-design.md](eq-iir-design.md#3-changes-bank-switches-bypass-crossfade)):
  both banks always run; a commit restarts the new bank (cleared, or from the old bank's
  history), lets it settle unheard for a warm-up, then crossfades to it; bypass
  crossfades too. The XIAO picks the warm-up from the new filters' slowest pole
  (`model.eq_iir.warm_code()`) and a fade of about 20 ms: a preset switch then deviates
  by −104 dBFS from the ideal transition, against −19 dBFS for a switch with clear and
  no warm-up. While a change runs, `A`, `X` and `Y` are rejected (status byte 61 b3):
  the XIAO waits for it to end.
- **Preamp:** no command of its own. It is the gain word in the bank (word 5 of stage 0
  per channel; unity 2^44), applied after the cascade, whose nodes have +24 dB of
  headroom.
- **Status record** (format 7): bypass, active bank, "upload open", the active
  bank's CRC, a commit counter, the EQ's kind and size and "change running" (bytes 55..61),
  and the existing counters for accepted and rejected commands. From the CRC the XIAO knows whether the FPGA holds the preset it expects,
  including after an FPGA reset or a new bitstream (then the CRC reads 0, and it
  reloads).
- **Precedence:** none. Both ports have equal rights, last command wins. The XIAO
  follows changes made over USB or with the button (the input select, for example)
  through the status record, and the web page shows them.
- **Word formats:** settled by the EQ core: 48-bit Q4.44 coefficients, range ±8, each
  sent as two 32-bit words (low word first), 5 per stage (`b0, b1, b2, −a1, −a2`), 32
  stages per channel, one gain word per channel
  ([eq-iir-design.md](eq-iir-design.md#2-number-formats)).

**Room in the XC7A35T:** the clock-plan-D build with the EQ and its commands uses 4,681
of 20,800 LUTs (22.5 %), 9.5 of 50 block RAM tiles and 16 of 90 DSP48E1 (2026-12-12,
[cmoda7/README.md](../cmoda7/README.md#results)). The FIR filters are planned in the
rest ([fir-plan.md](fir-plan.md)).

## 5. ESP32 firmware

**Started** 2026-12-07 in `esp32/` ([esp32/README.md](../esp32/README.md)), the web
page in `esp32/web/`. Decided 2026-12-07: the page is **embedded in the firmware**, not
stored on LittleFS, so an OTA update replaces firmware and page together and flashing
the firmware never overwrites the presets; LittleFS keeps the user's data only.

- **Toolchain: ESP-IDF v6.1.1** (Espressif's framework, open source, CMake, runs on Linux
  and Windows; installed 2026-12-07, see CLAUDE.md "Tools"). It has everything needed: Wi-Fi station, mDNS,
  HTTP server with WebSocket, NVS key-value storage, a LittleFS/SPIFFS file system,
  OTA updates, and a Linux host target for unit tests of plain C code. The Arduino core
  for the ESP32-C6 would also work, but makes host testing and partitioning harder.
- **Tasks:** Wi-Fi + mDNS (`eq.local`); HTTP server (static page + JSON API +
  WebSocket); FPGA link (UART1, sends commands, parses status records, keeps the latest
  status); preset store; filter design.
- **Storage** (4 MB flash): two OTA app slots (each with the web page), NVS for settings
  and Wi-Fi credentials, a file system for the presets (JSON, plus FIR taps later). Built
  2026-12-07 ([esp32/partitions.csv](../esp32/partitions.csv)): two 1.5 MB app slots,
  24 KB NVS, 832 KB LittleFS, 64 KB core dump; rollback on in the bootloader.
- **Start-up:** connect Wi-Fi; read a status record (`T`); if the FPGA's active checksum is not
  that of the active preset, upload the preset, commit, then clear bypass. The same
  check runs whenever a status record shows a checksum change the XIAO did not make
  (FPGA reset or reprogrammed).
- **Watching the FPGA** (built 2026-12-24, `main/monitor.c`, `lock_wire.c`): the FPGA's
  records stop whenever its PLL loses the lock, so the XIAO also reads the PLL's lock on a
  wire of its own (D8) and the two supply rails, and tells the cases apart: running, no
  records although locked (the UART), not locked, no power. It keeps the last 12 events
  (lock losses with their length and the rails' lowest values around them, new
  configuration, records stopped and back). When the FPGA has no power it also stops driving
  its UART output, so it feeds nothing into the unpowered chip. Restoring the settings and the
  EQ after a loss belongs to the presets (Start-up, above) and is not built.
- **Mock FPGA:** a build option that answers the link in software, so the firmware and
  the web page can be developed and tested with the XIAO alone, nothing wired. Built
  2026-12-07 (`esp32/main/fpga_mock.c`): it speaks the byte protocol (command frames in,
  status records out), so the firmware's parser and link code are the real ones and
  only the transport changes for the UART. It acts as the Cmod A7 (its EQ, 1024-word
  uploads, crossfaded changes, the board sensors). Since 2026-12-14 the default
  build uses the real UART (D9 TX, D10 RX); the mock stays a menuconfig option.
- **Console and logs** on USB-C (USB Serial/JTAG), also used for flashing, but only
  while the XIAO is off the Cmod's VU: on VU (since 2026-12-14) its USB-C stays
  unplugged and firmware goes on over Wi-Fi only (`esp32/host/ota.py`,
  [control-board.md](control-board.md#on-the-cmod-a7)).

## 6. HTTP API

JSON over HTTP on port 80, plus one WebSocket. A sketch; names will change. Built
2026-12-07: `GET /api/status`, `PUT /api/input`, `PUT /api/bypass`, and two debug
requests; the exact fields are in [esp32/README.md](../esp32/README.md#api).

| Method, path | Body / answer |
|---|---|
| `GET /api/status` | lock, input rate, selected input, muted, bypass, preamp, active preset and checksum, error counters, firmware version, Wi-Fi signal |
| `PUT /api/input` | `{"input": 1}`: 1 = optical (the optical board on Pmod JA, `spdif_in1` on JA-1, the default after reset), 2 = coax (`spdif_in2` on DIP pin 21), 3 = the FPGA's test generator |
| `GET`, `PUT /api/eq` | the parametric settings (below); `PUT` designs, uploads and commits them |
| `PUT /api/eq/coefficients` | raw quantized coefficients per channel and stage (from the PC), uploaded as they are |
| `POST /api/eq/import/rew?ch=L\|R\|both&fs=48000` | a REW coefficient file in miniDSP format, as text ([9](#9-measurement-and-rew)); answers with the `biquad` bands it read, or the reason it refused the file. Uploads nothing: the page adds the bands to the settings and sends `PUT /api/eq` |
| `GET /api/eq/response?points=N` | the quantized coefficients and the response they give, for the plot |
| `PUT /api/bypass`, `PUT /api/preamp` | bypass on / off; gain in dB |
| `GET /api/presets`, `PUT`, `DELETE /api/presets/{name}`, `POST /api/presets/{name}/apply` | stored presets |
| `GET /ws` | WebSocket: status pushed as it arrives (about 12 per s) |

Parametric settings (example):

```json
{
  "preamp_db": -6.0,
  "link": false,
  "channels": {
    "L": [
      {"type": "peak", "f": 63.0, "q": 4.0, "gain_db": -5.0, "on": true},
      {"type": "low_shelf", "f": 120.0, "q": 0.7, "gain_db": 2.0, "on": true}
    ],
    "R": []
  }
}
```

Filter types: peak, low and high shelf, low and high pass, notch, all-pass (the RBJ
"Audio EQ Cookbook" set), and `biquad`: raw coefficients for 48 kHz,
`{"type": "biquad", "b0": …, "b1": …, "b2": …, "a1": …, "a2": …, "on": true}`, in the
model's sign convention (H(z) = (b0 + b1 z⁻¹ + b2 z⁻²) / (1 + a1 z⁻¹ + a2 z⁻²), as
`model/biquad.py`'s `Biquad`; not miniDSP's, see [9](#9-measurement-and-rew)). The
REW import makes these, and they can sit in one list with designed bands (a REW set plus
a shelf of one's own). With `"link": true` the R list is ignored and L applies to
both channels. Requests are checked (frequency range, Q, gain limits, number of stages)
and rejected with a reason before anything reaches the FPGA.

## 7. Coefficients: where they are computed

Two ways in, both ending in quantized coefficients the FPGA uses as they are:

1. **Parameters → XIAO.** The ESP32 designs the biquads in double precision (no FPU,
   so in software, still well under a millisecond for a few dozen biquads; our
   estimate) and quantizes them exactly as the Python model does.
2. **Raw coefficients or FIR taps → XIAO → FPGA.** For anything designed on the PC
   (REW, Python, room-correction FIRs). The XIAO only checks the format and the limits.

Bit-exactness: the Python model is the reference for filter design and quantization:
[`model/eq_coef.py`](../model/eq_coef.py) (built 2026-12-07) takes the API's parametric
settings to the bank image and its CRC for the Cmod A7's EQ (engine `a7`, after
`model/eq_iir.py`), and defines the rules the C code
follows (disabled bands skipped, `link`, preamp as the gain word, error codes and their
order, rounding ties to even). It writes the golden vectors
[`model/golden/eq_coef.json`](../model/golden/eq_coef.json): 431 bands (every type, the
edges, every error, 120 random), 14 preamp values and 12 whole settings, each with the
reference doubles (hex floats), the `a7` engine's words (the file keeps one entry per
engine, under its kind, so its layout stays the same if another is added), and the
images and CRCs. The
ESP32's C filter-design code is built for the PC (ESP-IDF Linux target or plain gcc)
and must reproduce them; `eq_coef.compare()` is the rule: everything after the doubles
exactly, the doubles within 2^-48 of the reference (relative, above 1), and a word may
differ by one only where the reference lies that close to a rounding boundary. The libm
is why: the same Python on Windows and on Linux gives 9 of the 2,100 band doubles
different in the last bit (2026-12-07), and newlib on the ESP32 will too; no word
differed. The FPGA's EQ is checked against the same model's sample-by-sample output, as
the other cores are.

## 8. Web page

- Static files (HTML, JS, CSS) from the XIAO's flash; no external CDN, so it works on
  a network without internet.
- Per channel: a list of bands (type, frequency, Q, gain, on/off), preamp, link L/R,
  bypass; the magnitude response plotted from the **quantized** coefficients the API
  returns, so the plot is what the FPGA does; a warning when the summed boost can clip
  against the preamp.
- Presets: save, load, rename, delete, export / import as a JSON file.
- **Import from REW:** pick a REW coefficient file (miniDSP format) and the channel
  (L, R or both); the page sends it to `POST /api/eq/import/rew`, shows the bands it
  read and their response, and adds them to the channel's list on confirmation
  ([9](#9-measurement-and-rew)). Next to the button: which REW equaliser settings make
  48 kHz files.
- Status: input and lock, rate, mute, errors; input select (1 optical, 2 coax, 3
  generator).
- Changes are sent after a short pause in dragging (for example 150 ms), not on every
  mouse move.

## 9. Measurement and REW

- REW runs on a PC with the UMIK (REW API on localhost:4735, per the conversation
  record). A Python script on that PC reads REW's measurement or filter results and
  sends them to `PUT /api/eq` or `PUT /api/eq/coefficients`.
- REW can also export its EQ filters as text (type, frequency, gain, Q per filter:
  "Export filter settings as text"), but its **coefficient** file is the better way
  in (below): it needs no filter design on the XIAO, and REW's own filter types (which
  are not all RBJ's) arrive exactly.
- FIR correction later: designed on the PC (Python), uploaded as taps.

**REW import, miniDSP coefficient format** (planned, 2026-12-07). REW's EQ window has
"Save filter coefficients to file", which writes the biquad coefficients of the current
filters "in a format suitable for use with the miniDSP software" (REW help, equaliser
page, read 2026-12-07). The web page imports that file:

- **Sign convention:** "the a1 and a2 coefficients are negated in the miniDSP format"
  (REW help). miniDSP's a1, a2 are therefore our stored words −a1, −a2 (the FPGA keeps
  `b0, b1, b2, −a1, −a2`), and the importer turns them into the model's convention:
  `Biquad(b0, b1, b2, -a1_file, -a2_file)`. Getting this wrong mirrors every pole and
  makes most filters unstable, so the stability check below catches it.
- **Sample rate:** the file carries none, and our EQ runs at **48 kHz**. Coefficients
  made for 96 kHz play every filter at half its frequency, with no error anywhere. The
  REW equaliser setting decides the rate (REW help, read 2026-12-07):

  | REW equaliser setting | Rate | Filters | Use |
  |---|---|---|---|
  | Generic (export format: miniDSP) | the measurement's (48 kHz with the UMIK at 48 kHz) | 20 | **yes**, the default: most filters; check the measurement's rate |
  | MiniDSP Flex with Dirac Live | 48 kHz | 10 | yes |
  | MiniDSP C-DSP 8x12 DL | 48 kHz | 10 | yes |
  | MiniDSP 48 kHz plug-ins | 48 kHz | 6 | yes |
  | MiniDSP 2x4 HD, Flex, nanoAVR, 96 kHz plug-ins | 96 kHz | 10, 10, 10, 5 | **no** |
  | MiniDSP C-DSP 8x12 | 192 kHz | 10 | **no** |

  The API takes `fs` and refuses anything but 48000, so the user has to say which rate
  the file was made for. The page names the settings to use, and the response plot
  (drawn from the imported coefficients at 48 kHz) shows wrong-rate files as the REW
  curve shifted down an octave.
- **Layout (unverified):** REW's help does not show the file. Expected, from miniDSP's
  "advanced biquad" input: per filter a `biquadN,` line, then `b0=…,`, `b1=…,`,
  `b2=…,`, `a1=…,`, `a2=…` lines, decimal numbers. The parser is lenient: `name=value`
  pairs separated by commas, white space or line ends, grouped by the `biquadN`
  headers. A real REW export becomes the test fixture before the parser is written
  ([13](#13-open-questions)).
- **Checks** before anything is accepted: every biquad has all five numbers; identity
  stages (b0 = 1, the rest 0, as REW writes unused filters, **unverified**) are dropped;
  each stage is stable (|a2| < 1 and |a1| < 1 + a2); every coefficient is in the EQ's
  range (±8, enough for single bands up to about +18 dB); the stages fit next to the
  channel's other bands (32 per channel, from status byte 55). A file that fails one is
  refused whole, with the reason.
- **What it does not carry:** REW's preamp or overall gain; the page's preamp stays as
  it is, and its clipping warning covers the imported boosts too.
- **Where it runs:** on the XIAO (parse and check), as the rest of the filter
  handling; the quantization is the same code as for designed bands, checked against
  the model. The Python model gets the reference parser (planned, `model/rew_import.py`)
  with golden vectors (file in, `Biquad`s and quantized words out), and the PC scripts
  can use it to send a REW file through `PUT /api/eq/coefficients` without the page.

## 10. Security

- Local network only. No cloud service, no port forwarding, no UPnP.
- Plain HTTP; an optional password on the changing requests (HTTP basic). Enough on a
  home network; not safe on an untrusted one.
- Wi-Fi credentials never go into git: a local, git-ignored settings file at build time
  to start with; later ESP-IDF's provisioning (a temporary access point or BLE) to set
  them without rebuilding.
- OTA updates only from a request that carries the password.

## 11. Testing

| Level | How | Needs |
|---|---|---|
| Filter design and quantization | pytest: Python model against golden vectors; the ESP32's C code built on the PC against the same vectors | nothing |
| FPGA control port | VUnit: two UART ports and the arbiter (done: `tb_selftest` `ports`), shadow / commit, CRC reject, crossfade, the status record's EQ fields (done: `tb_eq_block`, `tb_selftest` `eq`); NVC as for every test | nothing |
| FPGA on the board | the existing USB UART: Python sends the new commands, checks the status record and the levels on the Juli@ (done 2026-12-12: `uv run python host/selftest.py`, whose EQ checks are on by default: upload, crossfade, bypass and edit, [cmoda7/README.md](../cmoda7/README.md#on-the-board)) | Cmod A7 on USB; the coax output (DIP pin 43, J304) wired to the Juli@ ([test-rig.md](test-rig.md)) |
| Firmware + web page | mock-FPGA build, or the real link; Claude runs HTTP requests (curl or Python: `esp32/host/check_api.py`) and a headless browser against the page | XIAO on Wi-Fi (on USB-C only while it is off the Cmod's VU); a network path from the PC running the tests |
| End to end | set an EQ through the web API; the test generator plays pink noise or a sweep (input 3); the test bed's Juli@ records the output (`host/juli.py`); compare the measured response to the model's | everything wired |

**Network for the tests:** the XIAO joins the user's 2.4 GHz Wi-Fi. The computer that
runs the tests must reach it: on the same Wi-Fi, or wired to a router that bridges
Wi-Fi and LAN (most home routers do; guest networks and "AP isolation" do not). The
Windows development PC is on the same Wi-Fi as the XIAO (since 2026-12-07; it ran
`check_api.py` against the XIAO from there). The test bed PC
`phenom` (192.168.137.14, over SSH) could also run the HTTP tests if the XIAO's network
reaches it. `eq.local` (mDNS) resolves on this Windows PC (2026-12-07); on Debian it
needs Avahi (**unverified** there); otherwise use the XIAO's DHCP address (its USB
console prints it, but on the Cmod's VU the XIAO has no USB: then the router's lease
list).

## 12. Order of work

1. **EQ core in the FPGA** with its coefficient banks (the EQ design itself, not part
   of this document), and the commands above on the **existing** USB UART; tested
   from Python. No XIAO needed. **Done:** the Cmod A7's EQ with crossfades 2026-12-06
   ([eq-iir-design.md](eq-iir-design.md)), in simulation; on the board 2026-12-12 (the
   full `host/selftest.py` with audio, [cmoda7/README.md](../cmoda7/README.md#on-the-board)).
2. **Second UART port** and arbiter; pins in the build; VUnit. **Done** 2026-12-04
   (before step 1, together with removing the UART audio stream); on the Cmod A7's DIP
   pins 4 and 5 since 2026-12-14.
3. **Filter design in the Python model**, golden vectors. The design functions
   (`model/biquad.py`) and the EQ's quantization (`model/eq_iir.py`) exist; settings to
   bank image and the golden vectors for the ESP32: `model/eq_coef.py`. **Done**
   2026-12-07 ([7](#7-coefficients-where-they-are-computed)).
4. **ESP32 firmware** with the mock FPGA: Wi-Fi, HTTP API, presets, the C filter
   design checked against the golden vectors. **Started** 2026-12-07 (ESP-IDF v6.1.1
   installed the same day): Wi-Fi, mDNS, the link with the mock, part of the API
   (status, input, bypass); OTA updates 2026-12-13 ([esp32/README.md](../esp32/README.md)).
   Not yet: presets, the C filter design, WebSocket.
5. **Web page**, tested over the network. **Started** 2026-12-07: a status page with
   input select and bypass, since then also the XIAO's and the Cmod A7's sensors; not
   yet the bands, the plot, presets or the REW import.
6. **Wire the XIAO** to the Cmod A7 ([control-board.md](control-board.md#on-the-cmod-a7)).
   **Done** 2026-12-14: on DIP pins 4 and 5, powered from VU; `esp32/host/check_api.py`
   passed over the real link. Not yet: the end-to-end test.
7. **REW workflow** on the measurement PC.

## 13. Open questions

- Fade on commit: settled (built 2026-12-06: warm-up and crossfade,
  [eq-iir-design.md](eq-iir-design.md#3-changes-bank-switches-bypass-crossfade)). Open:
  the firmware's exact choice of warm-up depth (40 dB for edits, 80 dB for presets is
  the suggestion) and fade length.
- Wi-Fi in the final place good enough, or a W5500 for wired LAN? External antenna if
  the box is metal. (On the breadboard the XIAO's signal was −66 dBm on 2026-12-14.)
- Where the XIAO sits in the final box, and the final box's 5 V supply for both boards
  (on the breadboard the XIAO runs from the Cmod's VU, which comes from the PC's USB).
- Whether the web page also controls the test generator (useful for measurements) or
  only the input select.
- REW import: the exact layout of REW's miniDSP coefficient file and how it writes
  unused filters. Save one real export (Generic equaliser, 48 kHz, a few filters of
  each type) into the repo as the parser's test fixture, and check its response
  against REW's plot.

## Sources

- Seeed Studio, "Getting Started with Seeed Studio XIAO ESP32C6" (wiki, page dated
  2024-08-05, read 2026-12-03): specifications, pin map, RF switch (GPIO3, GPIO14),
  battery and power notes, current figures, boot mode.
  <https://wiki.seeedstudio.com/xiao_esp32c6_getting_started/>. Not read yet: the
  schematic
  <https://files.seeedstudio.com/wiki/SeeedStudio-XIAO-ESP32C6/XIAO_ESP32_C6_v1.0_SCH_260114.pdf>
  and the pin multiplexing page (both should settle the **unverified** items above).
- Espressif, ESP32-C6 datasheet and ESP-IDF documentation: not re-read for this
  document; the items taken from them are marked **unverified**.
- [uart-link.md](uart-link.md): the command and record format;
  [cmoda7/README.md](../cmoda7/README.md#results): the resource use of the build.
- REW help, read 2026-12-07: "Equaliser"
  <https://www.roomeqwizard.com/help/help/html/equaliser.html> (equaliser settings,
  their sample rates and filter counts, the negated a1 and a2, the export formats miniDSP
  and SigmaStudio) and "EQ window"
  <https://www.roomeqwizard.com/help/help/html/eqwindow.html> ("Save filter
  coefficients to file", "Export filter settings as text"). Neither shows the
  coefficient file's layout.
- [fpga-room-eq-conversation.md](../fpga-room-eq-conversation.md): REW API, UMIK, FIR
  latency.
