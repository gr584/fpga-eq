# MAX1000 build: S/PDIF in → ASRC → S/PDIF out

Board: Arrow MAX1000, Intel MAX 10 **10M08SAU169C8G**, Quartus Prime Lite.
The design is the portable `eq_rx_asrc` (`rtl/system/`, spec in
[docs/rx-asrc-design.md](../docs/rx-asrc-design.md)) plus a board top level with the
PLL and reset: any S/PDIF input at 32 / 44.1 / 48 / 88.2 / 96 kHz is resampled to
48 kHz and sent out again (the room-correction EQ will later go between the ASRC and
the transmitter).

## Files

| File | What |
|---|---|
| `rtl/max1000_top.vhd` | Top level: altpll (12 MHz → 98.3077 MHz), reset from PLL lock, `eq_rx_asrc`, lock LED |
| `quartus/eq_max1000.qpf`, `.qsf` | Project: device, VHDL-2008, all sources, on-board pins, I/O standards |
| `quartus/pins.tcl` | External pin locations (Pmod J6 and MKR J2), sourced by the .qsf |
| `quartus/eq_max1000.sdc` | Timing constraints |
| `build.sh` | Full compile from the command line; prints the pins as placed, resources, PLL settings, timing; fails on a misplaced pin or negative slack |
| `build_common.sh` | The compile and report steps shared by `build.sh` and `build_selftest.sh` |
| `program.sh` | Loads the `.sof` into the FPGA's SRAM over JTAG (`program.sh <file.sof>` for another bitstream) |
| `rtl/max1000_selftest_top.vhd`, `rtl/selftest_*.vhd` | Self-test design (see [Self-test](#self-test)) |
| `quartus_selftest/eq_selftest.*`, `pins.tcl`, `build_selftest.sh` | Self-test Quartus project, its pin file and build |
| `host/selftest.py`, `host/selftest_proto.py` | Self-test host program and stream parser (`host/test_selftest_proto.py`: pytest) |
| `host/gen_sine_pkg.py` | Generates `rtl/selftest_sine_pkg.vhd` (the source's sine table) |

Build products (`quartus/db/`, `incremental_db/`, `output_files/`) are git-ignored.

## Pins

From Part 3 of [fpga-room-eq-conversation.md](../fpga-room-eq-conversation.md), changed
on 2026-12-01 to one pin set. **External wiring** (MKR header pin map and the perfboard
carrier under the board, Pmod J6 and the optical daughter board with its ribbon cable,
optical receiver and transmitter, isolated coax output, proposed coax input, the planned
24.576 MHz oscillator, 3.3 V budget, bring-up checklist) is in
[docs/max1000-wiring.md](../docs/max1000-wiring.md), checked against the board
schematics and part datasheets.

The external pins are in `quartus/pins.tcl` (sourced by the .qsf, so `build.sh` and the
Quartus GUI build the same thing); everything else is in the .qsf.

- **Pmod J6** (bank 2): only the optical ports. A short 12-way ribbon cable (W201)
  takes J6 to the optical daughter board with U201 PLR135 and U202 PLT133
  ([section 3](../docs/max1000-wiring.md#3-pmod-header-j6-and-the-optical-daughter-board)).
- **MKR J2** (bank 5): coax output and, in the self-test build, `test_out` (test
  point TP101). This board's MKR headers are male pins pointing down, so these parts,
  and the planned oscillator X101, sit on a perfboard carrier under it, on the J2 side
  ([section 2](../docs/max1000-wiring.md#2-mkr-headers-j1j2-and-the-carrier)).

| Signal | Pin | I/O standard | Connection |
|---|---|---|---|
| `clk12m` | PIN_H6 | 3.3-V LVTTL | 12 MHz board oscillator |
| `spdif_in` | PIN_M3, Pmod J6-1 (PIO_01) | 3.3 V Schmitt Trigger | ← U201 PLR135/T9 Vout through R202 47 Ω (TOSLINK receiver, daughter board, via W201) |
| `spdif_opt` | PIN_M1, Pmod J6-4 (PIO_04) | 3.3-V LVTTL, 8 mA, fast output register | → R201 220 Ω → U202 PLT133/T10W Vin (TOSLINK transmitter, daughter board, via W201); same stream as `spdif_out` |
| `spdif_out` | PIN_G12, MKR J2-9 (D14) | 3.3-V LVTTL, 8 mA, fast output register | → R101 220 Ω → C102 100 nF → R102 110 Ω to GND, T101 primary across R102; T101 secondary (isolated) → screw terminal J101 → panel RCA J103 ([section 6](../docs/max1000-wiring.md#6-coax-output-isolated-screw-terminal)) |
| `led_lock` | PIN_A8 | 3.3-V LVTTL, 8 mA | LED1: on while the receiver and the ASRC tracker are locked |

Reserved, no port yet: MKR J2-3 (D8, PIN_J13) for the proposed coax input; MKR J1-12
(D3, PIN_H4, CLK1p) for the planned oscillator X101. All other pins are reserved as
inputs, tri-stated. Supply: Pmod J6-5/11 = GND, J6-6/12 = 3.3 V to the daughter board
(the PLR135 takes its 3.3 V through L201 47 µH); J2-11 = GND, J2-12 = 3.3 V on the
carrier. Leave MKR J2-10 (RESET, the FPGA's nCONFIG), J2-13 (VIN), J2-14 (5V), J1-1
(AREF) and J2-6/J2-7 (D11/D12, linked by board resistors) unconnected.

## Clock

altpll: 12 MHz × 213 / 26 = **98.3077 MHz** (+35 ppm against the nominal 98.304 MHz;
the design only needs to be close). Quartus implements it as N = 2, M = 213, C0 = 13
(odd, 7/6): PFD 6 MHz, VCO 1278 MHz (MAX 10 VCO range 600–1300 MHz). Output rate =
clk / 2048 = 48.0018 kHz, the S/PDIF output UI = 16 clocks.

**Planned (final target, 2026-12-01):** an external low-jitter 24.576 MHz oscillator
(X101) replaces the 12 MHz as the audio clock: × 4 = 98.304 MHz = exactly 2048 × 48 kHz
for the core, with the S/PDIF output register clocked from the oscillator pin itself,
not through the PLL. X101 sits on the J2 side of the carrier; its OUT is wired across
(about 25–30 mm) to MKR J1-12 (D3, PIN_H4, CLK1p), because no J2 pin can feed the PLL (Quartus
Error 176554 on J2 pins; only CLK0/CLK1 reach PLL1 on this package). Not implemented
yet; see
[docs/max1000-wiring.md](../docs/max1000-wiring.md#8-planned-external-24576-mhz-oscillator).

The PLL is declared in `max1000_top.vhd` with its own minimal `altpll` component (not
`altera_mf_components`): with the library's full declaration Quartus gets every
default generic as an explicit value and fails to compute the PLL (errors 14024/14125).

## Build and program

```sh
max1000/build.sh           # ~1 min; output: max1000/quartus/output_files/eq_max1000.sof
max1000/program.sh         # JTAG, SRAM only (lost at power-off); cable "Arrow-USB-Blaster [AR1PA6Y0]"
```

The build scripts take no arguments (any argument: usage message, exit 2). They print
the user pins as placed by the fitter, and fail if a pin from `pins.tcl` is elsewhere,
has the wrong I/O standard (inputs 3.3 V Schmitt Trigger, outputs 3.3-V LVTTL) or, for
an output, did not get its register packed into the I/O cell. Logs: `output_files/<revision>.build.log`.

`program.sh` needs Arrow's USB Programmer2 plug-in (see CLAUDE.md). It does not write
the configuration flash; the board boots its previous flash image after a power cycle
or a RESET. That image is what first drives the external pins, so write one of this
project's images to the flash before the carrier or the optical daughter board is first
connected
([docs/max1000-wiring.md](../docs/max1000-wiring.md#10-bring-up-and-test-checklist)). Each build also writes a .pof next to the .sof; from the repo root
(**unverified**: not yet run on this board):

```sh
quartus_pgm -c "Arrow-USB-Blaster [AR1PA6Y0]" -m JTAG -o "p;max1000/quartus_selftest/output_files/eq_selftest.pof"
```

Required project setting: `INTERNAL_FLASH_UPDATE_MODE "SINGLE IMAGE WITH ERAM"` (in the
.qsf). Without it the initialized coefficient ROM (block RAM) fails with error 276003.

Expected Quartus messages:
- Critical Warning 127004 (MIF depth 4096 vs ROM depth 2560): Quartus's own MIF for the
  ASRC coefficient ROM; contents 0..2559 were verified correct (see asrc_coef_rom.vhd).
  Shown when the ROM is synthesized afresh; an incremental rebuild may not repeat it.
- Critical Warning 16562: generic reminder to review the power analyzer report.

## Results (2026-12-01, Quartus Prime Lite 25.1std)

| Resource | Used | 10M08 | Budget (rx + ASRC) |
|---|---|---|---|
| Logic elements | 4,902 | 8,064 (61 %) | – |
| Registers | 3,006 | – | – |
| M9K blocks | 8 | 42 (19 %) | ≤ 12 |
| 18×18 multipliers (9-bit elements) | 3 (6) | 24 (48) | ≤ 4 |
| PLL | 1 | 1 | – |

Timing (98.3077 MHz, all corners met): slow 1200 mV 85 °C setup slack +1.404 ns, hold
+0.302 ns; minimum pulse width +3.922 ns; Fmax 114.1 MHz. Fit report: `spdif_in` on M3
(bank 2, 3.3 V Schmitt Trigger), `spdif_opt` on M1 (bank 2) and `spdif_out` on G12
(bank 5), both 8 mA with the output register in the I/O cell. Earlier pin placements
gave 4,896–4,900 LEs and Fmax 108.5–112.5 MHz: placement noise, since the I/O ports
are false paths. (Before the 2026-11-30 review fixes, duty-cycle compensation, frame
concealment and the non-PCM mute: 4,256 LEs, +1.58 ns.)

## Self-test

A second bitstream that needs nothing but the USB cable. An internal S/PDIF source feeds
`eq_rx_asrc` on-chip; its 48 kHz output and status are streamed to the PC over the
FT2232H's second channel (the board's COM port, USB serial number `AR1PA6Y0B`), where
`host/selftest.py` checks lock, rate, channel status, THD+N, frequency and level, then
injects glitches (each must be concealed: no unlock, no mute) and switches the source
to non-audio channel status (the output must mute, and unmute when it is cleared).

```sh
max1000/build_selftest.sh                                          # ~1.5 min, timing must be met
max1000/program.sh max1000/quartus_selftest/output_files/eq_selftest.sof   # SRAM only
uv run python max1000/host/selftest.py --rates 44.1k,96k            # exit 0 = all checks pass
uv run python max1000/host/selftest.py --rates 32k,48k,88.2k,off,44.1k --seconds 2
uv run python max1000/host/selftest.py --rates 48k --ppm -1000      # any source offset
uv run python max1000/host/selftest.py --monitor 10                 # status lines only
uv run python max1000/host/selftest.py --no-robust                  # skip glitch / non-audio
```

**Design** (`rtl/selftest_core.vhd`, clock and reset as in `max1000_top`):

- Source: `spdif_tx` with its `ui_tick` from a 32-bit NCO, so the source runs at
  128 × fs × (1 + ppm) from the system clock (single UIs jitter by one clock, ~10 ns).
  Rate after configuration: 44.1 kHz, +150 ppm (generics `G_FS_CODE`, `G_PPM` of the
  top). Channel A / B: −1 dBFS sines from a 1024-entry quarter-wave table (3 M9K) with
  an integer phase step k per frame on a 4096-point period, so tone = k × fs / 4096,
  exactly periodic (no phase-truncation spurs); k is the odd number nearest 997 Hz (A)
  and 1503 Hz (B). Channel status: consumer PCM, the source's fs code, 24-bit.
- The source line goes straight into `eq_rx_asrc` and is copied to `test_out` for a
  scope; `spdif_out` is the system's S/PDIF output. Pins from
  `quartus_selftest/pins.tcl`, both on the carrier: `test_out` PIN_K11 = MKR J2-4 (D9)
  to test point TP101 (TP102 = GND next to it), `spdif_out` PIN_G12 = J2-9 (D14) to
  the coax output network.
- LEDs: LED1 rx locked, LED2 tracker locked, LED3 output unmuted, LED4..6 rx rate code
  (bit 0 = LED4), LED7 source on, LED8 heartbeat (~1.5 Hz).
- USER_BTN cycles the source 32 → 44.1 → 48 → 88.2 → 96 kHz → off → 32 kHz.
- `eq_rx_asrc` got monitoring outputs for this (`rx_parity_err`, `rx_frame_err`,
  `rx_cs_valid`, `rx_cs_bits`, `track_period`); the normal top leaves them open.

Both source and output run from the same clock, so the output tone is known exactly:
cycles per output sample = k × ui_inc / 2^40 (ui_inc = the NCO increment), independent
of the crystal's error. Likewise the tracker's input period must equal 128 × 2^32 /
ui_inc clocks (× 2 at 88.2 / 96 kHz, after the half-band decimator).

**Link:** UART 8N1 at **6 Mbaud** (FT2232H: 12 MHz / 2, exact; bit timing from a
fractional accumulator, average error 0, ±1 clock per edge). PC → FPGA on PIN_A4,
FPGA → PC on PIN_B4. Full-rate stereo needs 104 bytes per 16 frames = 312 kB/s, about
half of the 600 kB/s the link carries, so the whole 48 kHz stereo stream is sent
continuously (no bursts). At 3 Mbaud (300 kB/s) only one channel would fit (mode 1/2,
168 kB/s).

**Stream format** (FPGA → PC, parsed by `host/selftest_proto.py`):

    A5 5A type seq len payload[len] crc_hi crc_lo      CRC-16/CCITT-FALSE over type..payload

| type | len | payload |
|---|---|---|
| `S` 0x53 | 97 | 16 frames × (A, B), 24-bit little-endian signed; flags |
| `A` 0x41 / `B` 0x42 | 49 | 16 samples of one channel; flags |
| `T` 0x54 | 42 | status record, every 4096 outputs (85 ms) |

Audio flags: b0 a sample of the packet was muted, b1 rx locked, b2 tracker locked,
b3 source on. `seq` counts audio packets (status records separately); a packet the FPGA
cannot fit into its 1 KiB byte FIFO is skipped whole, but `seq` still advances, so the
host sees every gap.

Status record (little-endian): 0 flags (b0 rx locked, b1 tracker locked, b2 muted,
b3 source on, b5..4 stream mode); 1 rx rate code (b2..0) and source rate code (b6..4);
2..5 tracker period (clocks per input sample, UQ16.16); 6..7 parity errors; 8..9 coding
errors; 10..11 rx unlocks; 12..13 tracker unlocks; 14..15 audio packets dropped;
16..20 received channel status bits 0..39; 21..24 source NCO increment; 25..26 k_a;
27..28 k_b; 29..32 output sample counter; 33 commands accepted; 34 commands rejected;
35 status records dropped; 36 FIFO overflows; 37 format version (1); 38..41 nominal
clock in Hz.

**Commands** (PC → FPGA, 7 bytes): `5A cmd d0 d1 d2 d3 chk`, chk = ~(cmd + d0 + … + d3)
& 0xFF. `R` d0 = source rate code (0 off, 1..5 = 32 / 44.1 / 48 / 88.2 / 96 kHz, with
the bitstream's ppm offset); `U` d0..d3 = NCO increment (any rate / offset; UI rate =
inc / 2^32 × clk); `M` d0 = stream mode (0 stereo, 1 A only, 2 B only, 3 status only);
`C` clears the error, unlock and drop counters; `N` d0 bit 0 = the source sends
channel-status bit 1 (non-audio); `G` one glitch: the source line is inverted for 2
clocks in the middle of a UI (always one coding violation).

**Simulation:** `sim/tb/selftest/tb_selftest.vhd` runs `selftest_core` (no PLL) and
receives its UART output with ideal timing; the post_check parses it with
`selftest_proto.py` and checks CRCs, sequence numbers, status, commands and the decoded
sines (`EQ_PARTS=selftest uv run python sim/run.py`).

Resources (2026-12-01): 6,343 LEs (79 %), 3,897 registers, 12 M9K (receiver + ASRC 8,
sine table 3, FIFO 1), 6 nine-bit multipliers; timing met at all corners (slow 85 °C
setup slack +1.477 ns, hold +0.301 ns, minimum pulse width +3.922 ns, Fmax
115.0 MHz). Fit report: `test_out` on K11 and `spdif_out` on G12 (bank 5, 8 mA, output
register in the I/O cell).

### Hardware results (2026-11-30)

MAX1000 with only the USB cable, `selftest.py`, 2–20 s captures, hardware gear
schedule, 1 s settling after lock:

| Source | THD+N A / B (dB) | Tracker period vs NCO | Tone error |
|---|---|---|---|
| 32 kHz +150 ppm | −108.0 / −107.4 | −0.000 ppm | 0.000 ppm |
| 44.1 kHz +150 ppm | −107.7 / −107.9 | −0.001 ppm | 0.000 ppm |
| 48 kHz +150 ppm | −107.6 / −108.0 | −0.005 ppm | 0.000 ppm |
| 88.2 kHz +150 ppm | −107.7 / −107.9 | −0.001 ppm | 0.000 ppm |
| 96 kHz +150 ppm | −107.6 / −108.0 | −0.003 ppm | 0.000 ppm |
| 48 kHz, period exactly 2048 clocks | −143.3 / −143.1 | +0.000 ppm | 0.000 ppm |
| 96 kHz, exactly 2 × 1024 clocks | −142.0 / −142.2 | +0.002 ppm | 0.000 ppm |
| 44.1 kHz −1000 ppm | −107.7 / −107.9 | −0.005 ppm | 0.000 ppm |
| 96 kHz +1000 ppm | −107.5 / −107.9 | −0.001 ppm | 0.000 ppm |
| 32 kHz −5000 ppm | −108.0 / −107.5 | −0.001 ppm | 0.000 ppm |

Level +0.006 / −0.003 dB re −1 dBFS. In every run: receiver and tracker locked,
correct rate and channel-status fs code, no parity / coding errors, no unlocks, no
muted packets, no CRC errors or lost packets (20 s at 44.1 kHz: 960,480 consecutive
stereo samples). Source off: the receiver unlocks and the output mutes; it relocks
when the source returns. Lock after a rate change is reported within 0.05–0.11 s
(status records come every 85 ms).

After the review fixes (2026-11-30; THD+N now from the band-limited sine-fit residual,
which hides nothing near the tone; the windowed figure agrees within 0.5 dB): −107.4 to
−108.0 dB at all five rates. 10 glitches per rate gave 10 (one run 11) coding errors,
no unlock and no muted packet; non-audio channel status muted the output within
0.05–0.11 s with receiver and tracker still locked, and clearing it unmuted within
0.05–0.10 s.
