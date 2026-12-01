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

- `rtl/<part>/` — portable VHDL cores, not tied to a board (`common`, `spdif`, `asrc`, `track`, `system`). They should move unchanged to a later board.
- `sim/tb/<part>/` — VUnit testbenches, one folder per `rtl/` part; `sim/run.py` is the runner.
- `model/` — Python reference models, filter design / coefficient generators and analysis (pytest tests in `model/tests/`).
- `max1000/` — everything specific to the MAX1000 board: top level, PLL, Quartus project, pin assignments, wiring notes, build/program scripts.
- `docs/` — design specs ([docs/rx-asrc-design.md](docs/rx-asrc-design.md): S/PDIF receiver + resampler).
- `tools/` — helper scripts (`env.sh`, `quartus_check.sh`).
- Root — project-wide files only (this file, README, pyproject, the design conversation record).

## Tools on this machine (Windows)

- **PATH:** in Git Bash run `. tools/env.sh` first; it adds uv, GHDL, NVC and Quartus, which a shell started before their install doesn't have.
- **Quartus Prime Lite 25.1std** at `C:\altera_lite\25.1std` (MAX 10 device support installed), tools in `quartus/bin64`. A full compile of a trivial design takes ~25 s. Lite has no `quartus_syn` (Pro only): use `quartus_map`. `tools/quartus_check.sh <top> <files...>` synthesizes VHDL for the 10M08 in a temp project to prove Quartus accepts it.
- **Simulators:** GHDL 6.0.0 (mcode) and NVC 1.23.1, both installed with winget 2026-11-29. No account needed. Questa (bundled with Quartus) needs a license and isn't used.
- **Python:** managed with **uv** (`pyproject.toml`, `.venv/`): `uv sync`, then `uv run ...`. Packages: numpy, scipy, vunit-hdl, pytest.
- **Tests:** `uv run python sim/run.py` (GHDL; `VUNIT_SIMULATOR=nvc` for NVC; `EQ_PARTS=spdif,...` limits compilation to those parts; `-o <dir>` for a separate output folder). Python: `uv run pytest`.
- **MAX1000 programming:** the board's Arrow USB Programmer2 (FTDI, serial AR1PA6Y0) needs Arrow's Quartus JTAG plug-in, setup version 2.4 or newer (2.5 is current; the "AR" serial prefix means a post-June-2020 module, which older drivers don't support). Download folder: https://www.trenz-electronic.de/Downloads/?path=Trenz_Electronic/Software/Drivers/Arrow_USB_Programmer. Installed 2026-11-29; `jtagconfig` lists `Arrow-USB-Blaster [AR1PA6Y0]`. Program SRAM with `quartus_pgm -c "Arrow-USB-Blaster [AR1PA6Y0]" -m JTAG -o "p;<file>.sof"` (lost on power-cycle; the flash keeps its own image). "No JTAG hardware available" means the plug-in is missing.
- Quartus 25.1 can drive the programmer natively ("USB-Blaster III mode") with no plug-in, but only after rewriting its FTDI EEPROM, which can't be undone with FTDI's own tool and stops the activity LED. Not used here.

## Current status (2026-11-29)

First code: S/PDIF receiver/transmitter and resampler (ASRC) per [docs/rx-asrc-design.md](docs/rx-asrc-design.md), verified in simulation.

- **First board:** Arrow MAX1000 (Intel MAX 10, already owned). JTAG reads the chip as **10M08SA**; part number 10M08SAU169C8G is assumed from the MAX1000 docs. Toolchain: Quartus Prime Lite.
- **Upgrade paths if it runs out:** Digilent Cmod A7-35T (Vivado) or Colorlight i9 + ext board (open toolchain).
- **Dev OS:** Ubuntu LTS; 24.04 recommended because both Quartus Lite and Vivado support it.
- **Development machine now:** Windows, no S/PDIF sound card, so testing is simulation-only for the moment. Later another computer with a sound card will be on the network and reachable over SSH for hardware-in-the-loop tests.
- **Test rig (HIL, planned):** ESI Juli@ sound card. Juli@ optical out → PLR135 receiver → MAX1000 → coax resistor network → Juli@ coax in. Keep the Juli@ on its internal clock.
- **Test bed PC (HIL):** `ssh -l user 192.168.3.54` (key login, host `phenom`), Debian 13 trixie, Python 3.13. The Juli@ is ALSA card 2 (`Juli`). It has two PCM devices: device 0 is analog and device 1 (`ICE1724 IEC958`) is S/PDIF, each with playback and capture. As of 2026-11-30:
  - Installed: uv 0.13.10 (through pipx, `~/.local/bin`), alsa-utils, build-essential (gcc 14.2), python3-dev, git, rsync, tmux, sox, libasound2-dev and libportaudio2 (for Python `sounddevice`). `user` is in the `audio` group.
  - No sudo, by the user's choice: anything that needs root goes through the user (`su -`).
  - Mixer: `Multi Track Internal Clock` is set to 48000 (internal clock, as planned). The S/PDIF output is on and carries PCM.
  - Nothing is connected to the card.
  - Second S/PDIF source: the onboard VIA VT1708S (card 0 `SB`, device 3 `VT1708S Digital`) has a rear **optical** S/PDIF out. It runs at 44.1/48/88.2/96/192 kHz, 16/20/24 bit, from its own crystal, independent of the Juli@: useful for a truly asynchronous ASRC test, and 192 kHz exercises the unsupported-rate mute. It has no S/PDIF input. `IEC958 Playback Switch` was off on 2026-11-30.
  - Card 1 `HDMI` is the Radeon HDMI audio going to the monitor; not useful.
- **Clock recovery:** option 4 (decode S/PDIF in logic, resample to a fixed local clock, 48 kHz out) is being implemented; options 1–4 are compared in Part 5 of the conversation record. For now the local clock is the MAX1000's 12 MHz through the PLL; a low-jitter XO can come later.

## Working conventions

- **HDL is VHDL** (user's choice, 2026-11-29). VHDL-2008, but RTL may only use what Quartus Prime Lite accepts: check with `tools/quartus_check.sh`. Testbenches may use full VHDL-2008 and VUnit. Every test must pass on both GHDL and NVC.
- **Simulator use:** NVC for the edit–test loop, because it is 4–8× faster than the GHDL mcode build here (full suite 151 s vs 624 s, 2026-11-30). Run both before a commit: each one's front end rejects some non-standard VHDL the other accepts, which catches code that only works in one tool.
- RTL style: one clock domain where possible, synchronous active-high reset, `numeric_std` (no `std_logic_arith`, no `fixed_pkg` in RTL), one-cycle strobes.
- Fixed-point hardware is checked bit-exactly against the Python model in `model/` where one exists.
- Python environments use uv, never a global pip install.

- Claude drives the hardware-in-the-loop tests where possible (PC S/PDIF out → FPGA → PC S/PDIF in).
- Prefer native / open-source Linux tools.
- Fixed-point rules of thumb: biquads need ≥32-bit coefficients and 48-bit accumulators; FIR budget is ~42 bits per tap per channel of block RAM.
- Lip sync limits linear-phase FIR length (4k taps ≈ 43 ms latency at 48 kHz).
- Pin assignments, wiring and part numbers in the conversation record are unverified against hardware; check them against the datasheets before relying on them (one DIX4192 RX1− hookup is explicitly marked "verify").

## Memories

<!-- Add durable facts, preferences and decisions here, newest last. One bullet each, with a date. -->

- 2026-11-29: All Claude memories for this repo live in this file so they can move between computers (see the Memory rule above).