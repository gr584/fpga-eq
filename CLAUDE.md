# CLAUDE.md

## Memory rule (read first)

In this repo, **all memories go in this file**, not in Claude Code's per-machine memory directory (`~/.claude/projects/.../memory/`). The repo is cloned onto more than one computer, and only what is committed travels with it.

- When asked to remember something, or when you learn a durable fact, preference or decision worth keeping, add it to the [Memories](#memories) section at the end of this file.
- Before adding, check whether an existing entry covers it; update or remove that entry instead of adding a duplicate.
- Write absolute dates (e.g. 2026-11-29), not "today" or "last week".
- Don't record what the code, git history or [fpga-room-eq-conversation.md](fpga-room-eq-conversation.md) already says.

## Project

Stereo room-correction (frequency EQ) box built on an FPGA.

- **Input:** optical TOSLINK (HDMI eARC later; needs a receiver chip such as Lattice SiI9437).
- **Output:** optical TOSLINK and/or coaxial S/PDIF.
- **Processing:** IIR biquads and/or FIR correction filters, stereo.
- **Measurement (later):** miniDSP UMIK microphone + REW (REW API on localhost:4735).

The full design discussion so far (board choice, wiring, clock recovery, toolchains) is in [fpga-room-eq-conversation.md](fpga-room-eq-conversation.md). Read the relevant part of it before making hardware or architecture decisions.

## Repo layout

- `max1000/` — everything specific to the MAX1000 board goes here: HDL, Quartus project files, pin assignments, board wiring notes and test scripts.
- Root — project-wide files only (this file, README, the design conversation record).

## Tools on this machine (Windows)

- **Quartus Prime Lite 25.1std** at `C:\altera_lite\25.1std` (MAX 10 device support installed). Tools are in `quartus/bin64` and are not on PATH by default, so call them by full path (e.g. `quartus_sh --flow compile <proj>`; a full compile of a trivial design takes ~25 s).
- **MAX1000 programming:** the board's Arrow USB Programmer2 (FTDI, serial AR1PA6Y0) needs Arrow's Quartus JTAG plug-in, setup version 2.4 or newer (2.5 is current; the "AR" serial prefix means a post-June-2020 module, which older drivers don't support). Download folder: https://www.trenz-electronic.de/Downloads/?path=Trenz_Electronic/Software/Drivers/Arrow_USB_Programmer. Installed 2026-11-29; `jtagconfig` lists `Arrow-USB-Blaster [AR1PA6Y0]`. Program SRAM with `quartus_pgm -c "Arrow-USB-Blaster [AR1PA6Y0]" -m JTAG -o "p;<file>.sof"` (lost on power-cycle; the flash keeps its own image). "No JTAG hardware available" means the plug-in is missing.
- Quartus 25.1 can drive the programmer natively ("USB-Blaster III mode") with no plug-in, but only after rewriting its FTDI EEPROM, which can't be undone with FTDI's own tool and stops the activity LED. Not used here.

## Current status (2026-11-29)

Design stage only: no HDL, scripts or build files yet.

- **First board:** Arrow MAX1000 (Intel MAX 10, already owned). JTAG reads the chip as **10M08SA**; part number 10M08SAU169C8G is assumed from the MAX1000 docs. Toolchain: Quartus Prime Lite.
- **Upgrade paths if it runs out:** Digilent Cmod A7-35T (Vivado) or Colorlight i9 + ext board (open toolchain).
- **Dev OS:** Ubuntu LTS; 24.04 recommended because both Quartus Lite and Vivado support it.
- **Test rig (HIL):** ESI Juli@ sound card. Juli@ optical out → PLR135 receiver → MAX1000 → coax resistor network → Juli@ coax in. Keep the Juli@ on its internal clock.
- **Clock recovery:** leaning toward option 4 (fixed low-jitter XO + lean ASRC in the FPGA) on the MAX1000. Not final; options 1–4 are compared in Part 5 of the conversation record.

## Working conventions

- Claude drives the hardware-in-the-loop tests where possible (PC S/PDIF out → FPGA → PC S/PDIF in).
- Prefer native / open-source Linux tools.
- Fixed-point rules of thumb: biquads need ≥32-bit coefficients and 48-bit accumulators; FIR budget is ~42 bits per tap per channel of block RAM.
- Lip sync limits linear-phase FIR length (4k taps ≈ 43 ms latency at 48 kHz).
- Pin assignments, wiring and part numbers in the conversation record are unverified against hardware; check them against the datasheets before relying on them (one DIX4192 RX1− hookup is explicitly marked "verify").

## Memories

<!-- Add durable facts, preferences and decisions here, newest last. One bullet each, with a date. -->

- 2026-11-29: All Claude memories for this repo live in this file so they can move between computers (see the Memory rule above).