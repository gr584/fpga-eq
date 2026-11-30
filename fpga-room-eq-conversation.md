# FPGA Stereo Room-Correction Project — Conversation Record

*Exported 2026-11-29. The early part of the conversation (before the eBay board search) only exists in condensed form, so it is summarized. Later turns are reproduced with their full technical content; inline drawings are given here as text diagrams and tables.*

---

## Project goal

Stereo frequency (room) correction box:

- **Input:** HDMI eARC or optical TOSLINK
- **Output:** optical TOSLINK or coaxial S/PDIF
- **Development:** Linux (Fedora at first; later "Ubuntu or Fedora, doesn't matter", then Ubuntu LTS), with as many native/open tools as possible
- **Test setup:** full hardware-in-the-loop (HIL) driven by Claude: PC S/PDIF out → FPGA → PC S/PDIF in
- **Measurements later:** miniDSP UMIK microphone, REW

---

## Part 1 — Earlier discussion (summary)

**Board suggestions.** First pick was the Arty S7-50. After the Fedora / AMD University Program requirement, the PYNQ-Z2. With the Arrow MAX1000 already owned and a Kria KR260 available to borrow: start on the MAX1000, move to the PYNQ-Z2 or KR260 later, skip the Basys 3.

**PYNQ-Z2 vs Basys 3** were compared. Then the KR260 and MAX1000 were added to the comparison.

**HIL setup.**
- Claude Code runs on Fedora and natively on Windows.
- Desktop computer use is available on macOS/Windows only.
- `uhubctl` USB power switching works on Linux.
- PC optical I/O options: HiFime S2 Digi, ESI U24 XL, MOTU UltraLite-mk5.

**IIR vs FIR.**
- IIR biquads need ≥32-bit coefficients and 48-bit accumulators.
- FIR frequency resolution ≈ fs/N.
- A linear-phase FIR delays by N/2 samples, so lip sync limits long linear-phase FIRs. 4k taps ≈ 43 ms at 48 kHz.

**Board FIR capacity.** Memory is the limit, at 42 bits per tap per channel and about 75% of block RAM usable:

| Board | FIR taps per channel |
|---|---|
| MAX1000 | ~3.5–5k |
| Basys 3 | ~16k |
| PYNQ-Z2 | ~32–48k |
| KR260 | ~200k |

Biquads are effectively unlimited on all of them.

**miniDSP comparison.**
- Products: 2x4 HD, Flex HTx, SHD Studio.
- Dirac Live is mixed-phase.
- The REW API is on localhost:4735.

**Measuring phase for FIR correction.** Use a log sweep to get the impulse response. With the UMIK, use REW's acoustic timing reference because its clock differs from the playback clock.

```
excess phase        φ_ex(f) = φ_measured(f) − φ_min(f)
excess group delay  τ_ex(f) = −(1/2π) · dφ_ex/df
FIR correction      H(f) = exp(−j[φ_ex(f) + 2πf·D]),  D ≥ max τ_ex in band
```

Tools: rePhase, DRC-FIR, Python.

**S/PDIF basics.**
- Biphase-mark coding.
- 16 Mb/s optical modules are good to 96 kHz.
- Optical parts: Everlight PLR135 (receiver) and PLT133 (transmitter).
- eARC input needs a receiver chip (e.g. Lattice SiI9437).
- TI DIX4192 was suggested for clean clocks; WM8804/WM8805 are discontinued.

---

## Part 2 — Sub-$100 boards better than the MAX1000 (eBay page review)

The uploaded eBay search page (60 listings) was parsed.

**Best on that page: Sipeed Tang Nano 20K** ($49–66 shipped; the US seller is $55.78 with free returns).
- GW2AR-18: 828 Kbit block RAM, 48 18×18 multipliers, 64 Mbit SDRAM.
- On-board debugger handling JTAG and UART, plus an MS5351 clock generator.
- Open toolchain (Yosys + nextpnr-himbaechel + Apicula). Program with `openFPGALoader -b tangnano20k`.
- Caveats:
  - Gowin DSP-block multiplier inference in Yosys is recent.
  - Ubuntu's packaged openFPGALoader is too old for this board; use a current OSS CAD Suite build.
  - The programmer needs a udev rule.

**Best overall (not on eBay): Colorlight i9 + ext board** (MuseLab, AliExpress, ~$70–80 for the kit; ~$54 is the module alone).
- ECP5 LFE5U-45F: 1,944 Kb RAM, 72 multipliers.
- Ext board adds a DAPLink JTAG/USB-serial debugger and 6 dual-Pmod headers.
- Most mature open toolchain. Program with `openFPGALoader -b colorlight-i9`.
- Don't confuse it with the i9+ (Xilinx XC7A50T).

**If staying on AMD: Digilent Cmod A7-35T** ($99 list).
- Artix-7 35T: 1,800 Kb RAM, 90 DSP48 blocks.
- 44 I/O on DIP pins, USB-JTAG/UART.
- Free Vivado; `openFPGALoader -b cmoda7_35t`.

| | MAX1000 | Tang Nano 20K | Colorlight i9 + ext | Cmod A7-35T |
|---|---|---|---|---|
| Price | owned | $49–66 | ~$70–80 | $99 + ship |
| Block RAM | 378/549 Kb | 828 Kb | 1,944 Kb | 1,800 Kb |
| Multipliers | 24/45 | 48 | 72 | 90 DSP48 |
| FIR taps/ch @48k | ~3.5–5k | ~7k | ~17k | ~16k |
| Toolchain | Quartus only | Open (newer) | Open (mature) | Vivado / openXC7 |

**Skip on that page:**
- **Kintex-7 325T boards (~$70):** undocumented, no returns.
- **K70T PCIe cards:** built for a PC slot, not general wiring.
- **MAX 10 dev kits:** Quartus-only. The $80 listing doesn't name the kit; the $108 one is the -A engineering-sample version.
- **Basys 3 ($120 or best offer):** over budget, and the seller has zero feedback.
- **Old or small parts:** Basys 2, Spartan-II/3, Cyclone II, ACEX, Tang Nano 9K, MachXO2/3 (no hardware multipliers).
- **Over budget:** DE0-CV, CrossLink-NX, PYNQ boards, iCESugar-Pro.

---

## Part 3 — MAX1000 + ESI Juli@ wiring (test setup)

The ESI Juli@ (PCI) has optical out (≤96 kHz), coax out, and coax in, with no optical in. It is ALSA-supported (snd-ice1724).

Loop: **Juli@ optical out → TOSLINK receiver → MAX1000 → coax network → Juli@ coax in**

MAX1000 Pmod header, top row (check the pin-1 mark): pin 1 = PIO_01 (PIN_M3), pin 2 = PIO_02 (PIN_L3), pin 3 = PIN_M2, pin 4 = PIN_M1, pin 5 = GND, pin 6 = 3.3 V.

```
TOSLINK INPUT
Juli@ optical out ──(TOSLINK cable)──> PLR135/T9 (3.3 V receiver)
   PLR135 pin 3 Vcc <── L1 47 µH <── Pmod pin 6 (3.3 V)
                    └── C1 100 nF to GND (within 7 mm of the receiver)
   PLR135 pin 2 GND ── Pmod pin 5
   PLR135 pin 1 Vout ──> Pmod pin 1 (PIN_M3)

COAX OUTPUT
Pmod pin 2 (PIN_L3) ── R1 220 Ω ── C2 100 nF ──┬── RCA centre ──(75 Ω cable)──> Juli@ coax in
                                               └── R2 110 Ω ── GND
RCA shield ── GND
→ ~73 Ω source, ~0.55 Vpp into 75 Ω (spec: 0.5 Vpp nominal, 0.6 max)
```

Why these values:
- C2 sits between R1 and R2, so the FPGA pin swings only ±6 mA, inside the MAX 10's maximum 8 mA drive for 3.3 V LVTTL. With the capacitor at the jack instead, the pin would source about 11 mA when high.
- The common 330 Ω / 100 Ω divider is for 5 V logic; at 3.3 V it gives about 0.38 Vpp, below the minimum.

**Quartus pin assignments**

| Signal | Pin | I/O standard |
|---|---|---|
| clk12m | PIN_H6 | 3.3-V LVTTL |
| spdif_in | PIN_M3 (Pmod 1) | 3.3 V Schmitt Trigger |
| spdif_out | PIN_L3 (Pmod 2) | 3.3-V LVTTL, 8 mA |
| led_lock | PIN_A8 (LED1) | 3.3-V LVTTL |

**Notes**
- Keep jumpers under 10 cm, with R1 at the Pmod end.
- The grounds are already shared over USB.
- Add a 1:1 pulse transformer (Pulse PE-65612NL) before connecting to a TV or AVR.
- Keep the Juli@ on its internal clock to avoid a clock loop.

---

## Part 4 — Adding the DIX4192 clock board and optical output (final-use configuration)

**System:** Optical in → PLR135/T9 → DIX4192 RX1 → (clock + I2S + SPI) ↔ MAX1000 → DIX4192 → TX+ → coax network → RCA, and AESOUT → PLT133/T10W → optical out.

```
DIX4192 board detail
PLR135 Vout ── 0.1 µF ──> RX1+ (pin 1)
RX1− (pin 2) ── 0.1 µF ── GND        (my reading of datasheet Fig. 74 — verify)
24.576 MHz oscillator ──> MCLK (pin 25)  (also used as receiver reference; tie RXCKI low)
TX+ (pin 32) ── 220 Ω ── 0.1 µF ──┬── RCA coax out ; 110 Ω to GND   (TX− unused)
AESOUT (pin 34) ──> PLT133/T10W Vin ──> optical out (0.1 µF decoupling within 7 mm)
```

**DIX4192 ↔ MAX1000 wiring (3.3 V logic)**

| DIX4192 pin | Dir | MAX1000 header | FPGA pin |
|---|---|---|---|
| RXCKO (12) | → | D3 | PIN_H4 (CLK1p clock input) |
| BCKA (37) | → | D4 | PIN_J1 |
| LRCKA (38) | → | D5 | PIN_J2 |
| SDOUTA (40) | → | D6 | PIN_L12 |
| SDINA (39) | ← | D7 | PIN_J12 |
| CS (19) | ← | D8 | PIN_J13 |
| CCLK (20) | ← | D9 | PIN_K11 |
| CDIN (21) | ← | D10 | PIN_K12 |
| CDOUT (22) | → | D13 | PIN_H13 |
| RST (24) | ← | D0 | PIN_H8 |
| INT (23) | → | D1 | PIN_K10 |

D11 and D12 are avoided because each shares its header pin with a second FPGA pin that has a pull-up.

**Board notes**
- **Power:** VDD18 = 1.8 V (own LDO). VDD33, VCC and VIO = 3.3 V. 0.1 µF X7R at each supply pin, and an RC or ferrite filter into VCC. Take 5 V from the MAX1000 header and regulate on the DIX board.
- **Control:** CPM (pin 18) low selects SPI. INT is open-drain and needs a 10 kΩ pull-up to VIO.

**Configuration the FPGA writes at startup**
- RXCKO stays high-impedance until RXCKOE is set, so the SPI configuration must run from the 12 MHz clock.
- RXCKO maxes out at 27.7 MHz: use 512× fs at 44.1/48 kHz and 256× fs at 88.2/96 kHz.
- Port A: master mode, 24-bit I2S, clocked from RXCKO (BCK = 64 × LRCK).
- Transmitter: clocked from RXCKO, audio taken from Port A.
- The recovery PLL stops on loss of lock by default; the FPGA must handle that.

**Testing**
- First test needs no FPGA logic: the DIX4192's bypass mode routes the receiver straight to the outputs.
- The Juli@ has no optical input, so test the optical output on a soundbar or AVR.

### Ready-made DIX4192 boards?
- **TI DIX4192EVM-PDK** is the only one found.
  - The daughterboard has no regulators, oscillators or jacks; those are on the USB motherboard.
  - Its software needs Windows 2000/XP. An external SPI header (J22) allows an outside controller.
  - Sold out at TI; about €310 at DigiKey Spain.
- **Plug-and-play alternative (about €90 total):**
  - Receiver: Audiophonics CS8416 module (€19.89). Coax and optical in, I2S plus a 256× fs MCLK out, 3.3 V logic.
  - Transmitter: Kaamos Tech SPDIF TX v3 (£55 before VAT, DIT4192). Coax, optical and AES outputs; slave mode with external MCLK.
  - No SPI configuration needed. Set the transmitter's rate jumper to the position labelled 96 kHz (that is the 256× ratio).
- **Custom assembled board:** have JLCPCB/PCBWay build a DIX4192 board (the chip is in stock at Mouser for about $7.28).

---

## Part 5 — Clock recovery inside the FPGA

| Option | Extra parts | Output timing | Effort |
|---|---|---|---|
| 1. Digital tracking loop in logic | None | Snaps to the FPGA clock grid (5–10 ns steps) | Low |
| 2. Loop fine-tuning the MAX 10 PLL phase (1/8 VCO ≈ 0.1 ns steps) | None | ~0.1 ns + PLL jitter | Medium |
| 3. Loop steering an external VCXO | VCXO + RC filter | Crystal-grade | Medium |
| 4. Resample to a fixed local clock (ASRC) | Optional oscillator | As clean as the local clock | High |

Option 2 example: 12 MHz ×213 ÷2 ÷52 = 24.577 MHz (+38 ppm), with a VCO of 1.28 GHz.

### Option 3 vs option 1

Benefits of option 3:
- Output jitter of ~1.5 ps RMS, versus 5–10 ns grid steps plus MAX 10 PLL jitter (up to 660 ps).
- The MAX1000's 12 MHz clock leaves the audio path.
- A real master clock locked to the source, which a DAC/ADC/codec can share later.
- Low input-jitter filtering bandwidth.

Costs of option 3:
- One VCXO covers one rate family (a second VCXO at 22.5792 MHz is needed for 44.1 kHz).
- The analog control path adds noise sensitivity.
- Slower lock.

**MAX1000 clock (SiTime SiT8008 MEMS).**
- ±20–50 ppm, ~1.8 ps RMS period jitter.
- In option 1 its offset and drift are tracked out, and its jitter is negligible next to the grid steps.
- In option 3 it isn't in the audio path at all.

**VCXO part:** SiTime SiT3808 MEMS VCXO, 24.576 MHz, 3.3 V, ±100–200 ppm pull range.
- Example: SIT3808AC-DF-33NH-24.576000T (7×5 mm, ±10 ppm, 200 ppm pull range).
- Avoid the "Z" (±1600 ppm) variant.
- Quartz alternative: ECS-VXO-73-245.76.
- Hookup:
  - VCXO output → D3 (PIN_H4); clock the S/PDIF output directly from that pin, not through the PLL.
  - Control pin ← PWM or sigma-delta from a free pin through 1 kΩ + 1 µF.
  - A second VCXO (22.5792 MHz) can go on D2 (PIN_H5).

### Option 4 with and without an external oscillator

| | Option 3: VCXO | Option 4, MAX1000 clock only | Option 4, external XO |
|---|---|---|---|
| Output timed by | VCXO locked to source | 12 MHz → PLL (~24.577 MHz) | Fixed crystal |
| Oscillator jitter | ~0.5 ps | up to ~660 ps (PLL spec) | ~0.05 ps |
| Input rates | 48k family per VCXO | Any | Any |
| Filter coefficient sets | One per rate | One | One |
| Bit-exact passthrough | Yes | No | No |
| On source/rate change | Output follows, receiver re-syncs | Output rate never changes | Output rate never changes |

- **The oscillator is different for option 4:** a fixed XO, not a VCXO. One 24.576 MHz part covers every input rate, and accuracy barely matters; phase noise does.
  - **NDK NSC5083D-24.576M** (NZ2520SDA series): 43 fs jitter typ, 2.5×2.0 mm, ~$2.94, needs a 0.01 µF bypass capacitor.
  - **Crystek CCHD-957-25-24.576:** 9×14 mm, ~$27, easy to solder.
  - Mount it on D3, or possibly on the MAX1000's spare CLK_X oscillator footprint (PIN_G5) if the pads match.
- **Resampler costs:**
  - A table-based design takes ~100–300 Kb of RAM; a lean design (2–4× oversampling + polynomial interpolation) takes ~20 Kb.
  - Output is not bit-exact, so testing becomes measurement-based.
  - Dolby/DTS bitstreams can't pass through; the TV must send PCM.

---

## Part 6 — Basys 2? and space for option 4 + FIR

The Basys 2 is **not** supported by Vivado. Its Spartan-3E needs ISE 14.7 (2013), now shipped as a Windows 10/11 VM. It's also retired, and smaller than the MAX1000 (72 Kb RAM / 4 multipliers, or 216 Kb / 12 multipliers).

FIR taps per channel left after the resampler (42 bits/tap/channel, ~75% of RAM usable):

| Board | Block RAM | Lean resampler | Table-based resampler | Tools on Ubuntu |
|---|---|---|---|---|
| Basys 2 (XC3S100E) | 72 Kb | ~400 | doesn't fit | ISE 14.7 only |
| Basys 2 (XC3S250E) | 216 Kb | ~1.7k | ~150 | ISE 14.7 only |
| MAX1000 (10M08) | 378 Kb | ~3.2k | ~1.6k | Quartus Lite |
| MAX1000 (10M16) | 549 Kb | ~4.8k | ~3.2k | Quartus Lite |
| Tang Nano 20K | 828 Kb | ~7.3k | ~5.7k | Open |
| Cmod A7-35T / Basys 3 | 1,800 Kb | ~16k | ~14.6k | Vivado (free) |
| Colorlight i9 | 1,944 Kb | ~17.5k | ~16k | Open |

**Recommendation:** skip the Basys 2. Start option 4 on the MAX1000 with a lean resampler; the 10M16 leaves about 4.8k taps per channel, more than lip sync allows anyway. Move to the Cmod A7-35T (Vivado) or Colorlight i9 (open tools) if you outgrow it.

---

## Part 7 — Vivado / Quartus Lite on Ubuntu 26.04 LTS

**Vivado**
- Ubuntu 26.04 LTS is supported only from **Vivado 2026.2** (released November 16, 2026). 2025.2 and 2026.1 are not supported on it.
- The free BASIC tier (2026.1+) covers all 7-series devices but needs an annual license renewal.
- Ubuntu needs libtinfo.so.5 (a compatibility library or symlink).

**Quartus Prime Lite 25.1std**
- Officially supports Ubuntu 20.04, 22.04 and 24.04. 26.04 isn't listed yet.

**Recommendation**
- Simplest: install **Ubuntu 24.04 LTS** (supported until May 2029). Both tools support it.
- Or: run 26.04 with Vivado 2026.2 natively and Quartus Lite inside an Ubuntu 24.04 container (Distrobox).
- Open-source tools (OSS CAD Suite) run on any recent Ubuntu.

---

## Key sources

- MAX1000 user guide: https://www.trenz-electronic.de/trenzdownloads/Trenz_Electronic/Modules_and_Module_Carriers/2.5x6.15/TEI0001/User_Guide/MAX1000%20User%20Guide.pdf
- DIX4192 datasheet: https://www.ti.com/lit/gpn/DIX4192
- DIX4192EVM user guide: https://ti.com/lit/pdf/sbou037
- ESI Juli@: https://www.esi-audio.com/products/julia/
- MAX 10 PLL dynamic phase shift: https://www.intel.com/content/www/us/en/docs/programmable/683047/21-1/dynamic-phase-configuration-with-advanced.html
- SiT3808 VCXO: https://www.sitime.com/datasheet/SiT3808
- NDK NZ2520SDA: https://www.doveonline.com/media/pdfs/c_NZ2520SDA_e.pdf
- Crystek CCHD-957: https://www.mouser.com/datasheet/2/94/CCHD_957-41401.pdf
- Kaamos SPDIF TX v3: https://kaamostech.com/product/spdif-tx-v3/
- Audiophonics CS8416 module: https://www.audiophonics.fr/en/selector-sources-module/cs8416-source-selector-module-2-spdif-inputs-to-1-i2s-output-p-12940.html
- miniDSP ASRC note: https://support.minidsp.com/support/solutions/articles/47000681738-what-sample-rate-does-the-digital-input-support-
- AMD OS support: https://www.amd.com/en/support/adaptive-socs-and-fpgas/installer-info-general.html
- Quartus 25.1std OS support: https://www.intel.com/content/www/us/en/docs/programmable/683593/25-1std/operating-system-support.html
- Apicula: https://github.com/yosysHQ/apicula
- openFPGALoader Gowin notes: https://trabucayre.github.io/openFPGALoader/vendors/gowin.html
