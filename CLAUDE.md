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

## Current status (2026-11-29)

Design stage only: no HDL, scripts or build files yet.

- **First board:** Arrow MAX1000 (Intel MAX 10, already owned; 10M08 or 10M16 variant to confirm). Toolchain: Quartus Prime Lite.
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
