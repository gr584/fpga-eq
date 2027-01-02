# Filter sets: FIR and EQ as one, two slots in the FPGA

Status 2026-12-31: **built, installed on both boards and tested there** ([10](#10-order-of-work), [11](#11-tests)). The scheme before it, FIRs stored one
by one and settings that carry an EQ, is described in git (commit 2d04002). Where this document and
[control-design.md](control-design.md) differ, this one is right.

It comes from the user's decisions of 2026-12-31 ([9](#9-decisions)). The engines themselves stay as they
are: [eq-fir-design.md](eq-fir-design.md) (FIR, path changes), [eq-iir-design.md](eq-iir-design.md) (EQ).

## Contents

1. [Terms](#1-terms)
2. [How the box behaves](#2-how-the-box-behaves)
3. [FPGA](#3-fpga)
4. [A set and its file](#4-a-set-and-its-file)
5. [XIAO](#5-xiao)
6. [Export and Import](#6-export-and-import)
7. [Web page and API](#7-web-page-and-api)
8. [PC script](#8-pc-script)
9. [Decisions](#9-decisions)
10. [Order of work](#10-order-of-work)
11. [Tests](#11-tests)
12. [Left out](#12-left-out)

## 1. Terms

| Term | Meaning |
|---|---|
| **Set** | one FIR (both channels) and one EQ (up to 32 biquads per channel), under a name. They are made for each other and always used together |
| **Slot** | a place in the FPGA for one set, loaded and running. There are two, 0 and 1 |
| **Active slot** | the one that is heard; the other one is the **spare** slot |
| **"Default"** | the built-in set: flat FIR, flat EQ |
| **Bypass** | neither FIR nor EQ |

## 2. How the box behaves

| What plays | Delay of the box | Level |
|---|---|---|
| a set made with the normal delay, "Default" too | 1,066 samples, 22.2 ms | the set's own |
| bypass | 42 samples, 0.9 ms | full, samples unchanged |

(At 48 kHz input, calculated, plus at most two frames of S/PDIF framing:
[fir-plan.md, 4.2](fir-plan.md#42-our-latency).)

- **Between two sets** nothing shifts, because the delay is the same. A set can differ from another
  by a few samples per channel where it lines up speakers at different distances.
- **Bypass** shifts the sound by about 21 ms and is often louder than a set, whose preamp keeps it
  from clipping. So it is no fair comparison. "Default" has the right delay, and the PC script makes a
  copy of it at a set's level ([8](#8-pc-script)).
- **How fast:**

  | Change | Time |
  |---|---|
  | to the set in the spare slot | the crossfade, 21 ms |
  | to another set, its FIR already in the FPGA | 72 ms for the EQ, then its filters settle, then the crossfade |
  | to any other set | 0.65 s more for the FIR |

  The old set plays on until the crossfade. Times of the uploads: 1 Mbaud, calculated. Settling takes up to
  about 0.5 s for usual filters, and 1 to 2 s with narrow ones at the lowest frequencies (25 Hz, Q 8: 0.75 s;
  20 Hz, Q 10: 1.4 s; calculated with `model.eq_iir.warm_code()` for 90 dB). Every set carries its own value.
  Measured over the page's API on the box, 2026-12-31: 0.08 s to the set in the spare slot (median of 150, 0.15 s at most), 0.57 s with
  the FIR there already, 0.8 to 1.3 s with a new FIR.
- **After a power-up or a lock loss** the box is silent until its set is back. Measured:
  0.9 to 1.0 s.

## 3. FPGA

Almost everything is there: two IIR banks that always run, each with its own source and history, two FIR
banks, the crossfade, uploads only into what is not heard, and checksums. Missing are a way back to a
loaded bank without a new upload, a way to load without switching, and the spare slot's checksum.

**A slot is an IIR bank** with the source and the delays in its path words. The FIR banks stay
separate from the slots: an image names F0 or F1, so **both slots can use the same FIR bank**. Two sets
with one FIR need one upload, and EQ bands can later be edited without sending the FIR again.

### Commands

| Letter | Change |
|---|---|
| `A` start | **bit 1, new: load only.** After the `X` the slot is loaded and its filters start, but the other slot stays active. Opening an upload **empties the spare slot** |
| `X` commit | as today, or load only. "Load only" is a change like any other: byte 88 b3 is set until the next sample has taken it |
| `V` 0x56 **new: switch** | bit 0 = the slot to play, bits 7..4 = fade code. Accepted if no change is pending or running, that slot is loaded, and it is not the active one. The tap stays |
| `H` FIR open | as today. If the spare slot uses that bank, **the slot is emptied** |
| `Y`, `D`, `J`, `Z` | unchanged |

- **`V` names the slot** instead of toggling, so a command sent twice can't switch back.
- **A loaded slot is always whole:** anything that touches its coefficients empties it first, and `V`
  refuses an empty slot. After a reset both are empty.
- **Settling.** With "load only" a counter starts with `A`'s warm-up and runs down with every sample. `V`
  hands what is left of it to the engine as the warm-up, rounded up to 16 samples. So a switch too early
  waits by itself, and the host need not keep the time. After a switch the old slot goes on running,
  settled, and the way back is immediate. The counter belongs to the spare slot: whatever empties that slot
  sets it to 0, and after any switch it is 0.
- **No limit on the spare slot's age:** both slots get the same input all the time.

### In the RTL

- **`eq_iir`:** a bank switch has a third way to begin. Today the next bank restarts cleared or takes over
  the active bank's history; new is *keep*, which leaves its history alone. And a request that only
  restarts the spare bank, with no crossfade.
- **`eq_ctl`:** `V`; the load-only bit; the settling counter; a checksum per bank instead of one; the
  `committed` flag of the spare bank is cleared by `A`, and by an `H` for its FIR bank.
- **Decoder** in `eq_board_core`: the letter `V`.
- **Reset:** as today input 1, muted, the dry tap, both FIR banks invalid. New: the delay after a reset
  (`G_FIR_D`) is 0 instead of 1,024, so the bypass is short from the start.

### Bypass

It stays the dry tap. What makes it short and loud is in the images: **every set has D = 0 and a dry gain of
1** in its path and dry gain words. With a FIR as the source the FPGA uses D only for the dry tap, so the
set itself doesn't change. Both slots' dry signals are then the same, and a slot can be switched in
bypass without a trace.

D in the FPGA stays a free value: the source "delayed input" and delays up to 8,191 samples remain for the
tests.

### Status format 12

Four bytes more, inserted at byte 80; everything after it moves by 4. Payload 232 bytes, packet 239 bytes,
2.39 ms of every 21.3 ms.

| Byte | Format 11 | Format 12 |
|---|---|---|
| 0 | 11 | 12 |
| 76..79 | CRC of the active bank's upload | **slot 0:** the CRC-32 that committed it; 0: empty |
| 80..83 | commits | **slot 1:** the same |
| 84..87 | path, FIR, taps | commits |
| 88 on | the rest from byte 88 | format 11's bytes from 84 on, in the same order |

So the path byte is 88 (b2 = the active slot), the FIR checksums are at 96 to 103, the sensors at 138 to 231.
32-bit fields stay on multiples of 4.

**Each set has two pairs of checksums,** one for each FIR bank it can be in: a slot's checksum covers the path word
with the source (F0 or F1), and a FIR bank's covers the `H` word with the bank's number. A slot holds a set if
its checksum and that bank's are the set's pair for F0, or the one for F1. The FPGA keeps this true by itself, as an `H`
empties the slot that uses the bank.

## 4. A set and its file

One file holds all of a set, FIR included. The PC makes it, the XIAO stores it as it is, and Export
packs the same files. Little-endian, 32-bit words.

| Part | Bytes | Contents |
|---|---|---|
| Head | 128 | magic `SET1`; CRC-32 of the rest of the head; CRC-32 of everything after the head; number of bands per channel; warm-up; preamp in dB (float); the FIR's peak position per channel (float, samples); the [checksums the FPGA will report](#status-format-12): two for the EQ, two for the FIR; the set's name and the FIR's name (28 bytes each, filled up with zeros); the rest 0 |
| Bands | 16 each, at most 64 | type, channel, on or off; frequency, gain, Q (floats) |
| EQ | 4,096 | the 1,024 words of an upload, source F0, D = 0, dry gain 1 |
| FIR | 36,864 | the 9,216 words of an upload |

- **At most 42,112 bytes.**
- **The band list is for people:** the page shows it. What plays is the EQ's words. A raw biquad has its
  type in the list and no frequency. Nothing checks the list against the words except the PC that made both.
- **Number and name:** the XIAO gives every stored set the number of its place, 1 to 8 (the lowest free one); "Default"
  is 0. **Everything refers to a set by its number:** files, settings, API, the page's address. The name is only
  shown, so renaming changes one thing, the set's own file. A number that became free is used again; the slots of the FPGA
  have nothing to do with it.
- **Names:** 1 to 24 letters, digits, `-` and `_`, each only once. "Default" is taken, in any spelling of upper and lower
  case.
- **The checksums the FPGA will report** are in the head, so the XIAO knows all sets at its start from their heads alone. It
  calculates them itself when a set arrives, and refuses a set whose head says something else.
- **What the XIAO checks:** sizes and checksums, the name, the taps' sum rule, that every biquad is stable
  and every gain word allowed (as today), and that the path words are the ones above. It can't tell whether
  a set suits the room.

**"Default"** is made by the firmware, not stored: one tap of 2^16 (one half) at 1,024 in both channels, all
biquads flat, gain 2. One half times two is exact, so it passes every sample unchanged, 1,024 samples later
than the bypass. Its checksums, both pairs, are constants, checked against the model in a test.

## 5. XIAO

### What it does

- **At start** it reads what is saved: input, set, bypass, auto idle. Nothing saved means input 1, "Default", bypass and auto idle off.
- **After every reset of the FPGA** (power, configuration, lock loss):
  1. input, auto idle, then the set, then the tap;
  2. check a whole record, then unmute (or stay muted, if the user had muted it);
  3. with the sound on: load the other set into the spare slot, without switching. If that fails, the slot
     stays empty and the sound on.

  Uploads always go into the spare slot, so after a reset the first set lands in slot 1. The firmware goes by
  "active" and "spare" from the record, never by fixed numbers.
- **The other set** is the one that played before the present one. The XIAO remembers its number in RAM; a choice
  changes it, a reset doesn't, so two lock losses in a row lose nothing. After a start, and when that set is
  deleted or gone after an import, it is "Default"; nothing if "Default" is what plays.
- **Choosing a set** turns the bypass off and plays it:
  1. In the active slot already: only the tap.
  2. In the spare slot: `V`, then the tap.
  3. In neither: its FIR goes into a FIR bank, unless one holds it already; then the EQ with `A`, `D`,
     `X`. The bank is the one the active slot doesn't use.
- **It asks the FPGA, not its memory.** What a slot holds is taken from the latest record: the slot's
  checksum and its FIR bank's. So nothing is sent twice, also after a restart of the XIAO alone, and a
  load from the USB port is noticed: the slot then holds no known set.
- **A failure during a load** leaves the old set playing. The page says what failed.

### Storage

The `storage` partition (832 KB, LittleFS) has two directories, `a` and `b`, and a small file that says which
one counts. The other one is empty, except during an import.

- **In the directory:** one file per set, `1.set` to `8.set`, and `saved.cfg`: input, number of the set, bypass, and the set's two checksums for the FPGA.
  By these the saved set is known: another one stored under its number since is not taken for it, and a renamed one is still found.
- **At most 8 sets.** A set takes 11 blocks of 4 KB, so 8 old and 8 new ones fill most of the 832 KB: 182 of
  208 blocks at most, tried with LittleFS itself on the PC. That is where the limit comes from.
- **Every file** is written under another name, read back, and renamed, as today.
- **The set that is applied and the one that is saved** can't be deleted, nor replaced by another one. The applied set can therefore always be read again after a lock loss. Storing the same contents
  again is always allowed, and so is any set in the place of a missing or damaged one.
- **Renaming** is allowed for every stored set, also the chosen and the saved one. The XIAO writes the set's file again with
  the new name in its head; nothing is heard of it, because the FPGA knows only checksums.
- **If the saved set is missing or damaged** (it is read whole at the start), the box stays muted and says why, as today: another set could
  be much louder. Choosing a set or unmuting ends that, but choosing one does not undo a mute that the user has set. Once the set has been stored again, Restore works.
- **Another damaged set** is not listed, only its number. Export is refused as long as it is there. The next set stored takes its place,
  or it is deleted by its number. Real damage to the flash can make LittleFS refuse every write; the error then names the set to
  delete first.
- **If the storage can't be opened** at all, or doesn't say which directory counts, the box plays "Default", muted until the user unmutes it or chooses it, and
  says so. Save and storing are refused. **Import then formats the partition first:** it replaces everything
  anyway. That is the way out without USB, and it takes the place of today's `DELETE /api/settings`.
- **From the old scheme** nothing is taken over. Files of it are deleted at the first start; on 2026-12-31
  there are none (nothing saved, no FIR stored).

## 6. Export and Import

**Export** gives one file with all stored sets and what is **saved**: input, set, bypass, auto idle. Changes that are not saved
are not in it; the page says so then. "Default" and the Wi-Fi password are not in it either. If nothing is saved, the file says input 1,
"Default", bypass and auto idle off. The XIAO checks every set before it sends the first byte: if one is damaged, there is no
file, but a message that names the set.

**Import replaces everything** on the box with the file's contents. Before it starts, the page says that it
replaces all settings on the box.

| Part of the file | Contents |
|---|---|
| Head | magic `EQB1`, number of sets, what is saved: input, set, switches (bit 0 bypass, bit 1 auto idle; files from before 2027-01-01 have it off) |
| Sets | each one's number and file ([4](#4-a-set-and-its-file)) |
| End | CRC-32 of all before it |

At most about 340 KB. It is sent in one request and written to flash as it arrives, as a firmware update is; the
XIAO never holds it in RAM.

1. Empty the spare directory and write the file's sets and `saved.cfg` into it. The box plays on.
2. Check: the CRC at the end, every set as if it came alone, no number and no name twice, at most 8 sets, and the saved set is
   among them or is "Default".
3. Only then change the small file that says which directory counts, by renaming it. **That is the one
   step that decides:** before it the old contents are valid, after it the new ones, also if the power goes.
   In the same step, with the settings locked, the backup's input, set, bypass and auto idle become the chosen ones.
4. Play them, like a restore after a reset but without muting: the old set sounds until the crossfade. If that
   fails, or the lock is lost just then, the XIAO tries again until it works, with files that are all there.
   The old directory is emptied right before this step, as nothing needs it any more.

The answer is the status (200) as soon as step 3 is done and the first try of step 4 is over; if that try failed, the
reason is in `settings.error`. A refusal (400) always means that nothing has changed.
While the file arrives, the settings are not locked: after a lock loss in the meantime the old set comes back as usual.

If anything is wrong, the spare directory is emptied and the reason is shown. Nothing has changed then. At
every start the XIAO empties the directory that doesn't count.

## 7. Web page and API

| Card | Contents |
|---|---|
| **Input** | the inputs, receiver, activity, errors; under "Output": Mute, and whether it plays |
| **Filter sets** | Bypass, then one button per set, "Default" first. The chosen one is coloured; "Active": the one in the active slot, "Ready": the one in the spare slot. View opens the set's own page |
| **One set** (`/set?id=3`, a page of its own) | Apply, and Disable, which applies "Default" and works only while this set is the chosen one; FIR, preamp, delay; the curves of level and delay, and the EQ's bands; Rename, Delete. Editing the bands would go here |
| **Settings** | Save, Restore, Export, Import; the chosen set with its FIR and EQ, whether it is saved, whether the FPGA has it |
| **FPGA** | new: slot 0 and slot 1, with the name of their set, or "Deleted set" and the checksum if it is not on the box any more. The number of commits moves here |

The cards EQ, Presets and FIR filters go. Deleting a set leaves the FPGA alone. The Settings card says what was **chosen**, from the XIAO; the FPGA
card says what is **loaded**, from the FPGA's records.

**The two curves** are what the set does, FIR and EQ together, 120 points an octave. The browser calculates them from the words
that the FPGA gets (taps, biquads and the gain word, which also undoes the FIR's scale).

- **Level,** without the preamp: 0 dB is "unchanged".
- **Delay** (group delay) in ms, against the set's own filter delay (of the channel that is held back less): above 0 a
  frequency comes later, below 0 earlier. The speaker and the room have delays of their own, which the FIR takes back in part, so
  a bend is no fault by itself. The scale ends at ±50 ms.

**Every set has the same page,** a flat one too: the curves are then lines at 0, and the table says that there are no bands. Only
Rename and Delete are missing for "Default".

| Request | |
|---|---|
| `GET /api/sets` | `{"sets": [{"id", "name", "builtin", "fir", "bands": [left, right], "preamp_db", "delay": [left, right], "in_use", "crc"}], "max": 8, "damaged": [numbers]}`. `bands`: those that are on; `in_use`: applied or saved, so it can't be deleted; `crc`: of the set's file, so that any change shows. Sorted by name, "Default" first |
| `GET /api/sets/<id>` | the same for one set, and `"list"`: its bands, `"eq"`: the 1,024 words as hex digits |
| `GET /api/sets/<id>/fir` | the FIR's 9,216 words, 36,864 bytes, for the curves |
| `POST /api/sets` | body: a set's file. Stores it, plays nothing. Takes the place of the set with the same name, if there is one; answers with the number |
| `DELETE /api/sets/<id>` | **409** if it is in use or built in |
| `POST /api/sets/<id>/play` | answers with the status when it plays |
| `POST /api/sets/<id>/rename` | `{"name": new}`; answers with the status. **409** if there is a set of that name already, or it is built in |
| `GET`, `PUT /api/backup` | [Export and Import](#6-export-and-import) |
| `POST /api/settings/save`, `/restore`; `PUT /api/settings/pause` | as today |

- **Status:** sets are given by their number. `settings` has `input`, `set`, `bypass`, `auto_idle`, `saved`, `unsaved_changes` and `fpga_differs`;
  `fpga.slots` is `[{"set", "crc"}, …]` (`set` `null`: none that the XIAO knows; `crc` `null`: empty) and
  `fpga.slot` the active one.
- **Removed:** `/api/firs`, `/api/presets`, `PUT /api/eq`, `GET`, `PUT` and `DELETE /api/settings`. The old presets never
  reached the box.

## 8. PC script

`host/sets.py`, over Wi-Fi. It takes names and looks up the numbers:

| Command | |
|---|---|
| `add NAME fir.npy --eq bands.json [--preamp dB] [--play]` | makes the set's file and stores it. Takes what the design tool writes; the checks are `fir_load.py`'s |
| `flat NAME --like SET` | a copy of "Default" at the preamp of another set, for fair comparisons |
| `list`, `play NAME`, `rename NAME NEW`, `delete NAME` | |
| `export FILE`, `import FILE` | as on the page |

- It warns if the FIR's peak is more than 48 samples (1 ms) away from 1,024: switching to such a set shifts the sound.
- The design tool already gives the variants of one design the same loudness, so a flat set like one of them fits
  them all.
- `host/fir_load.py` keeps loading over USB for tests and loses its storing options.
- **Tools that changed with it,** in S4: `host/soak.py --optical` (its filters are a set now), `host/sets_bench.py` (was
  `fir_store_bench.py`: two sets loaded, switched and restored after a lock loss, bit for bit),
  `esp32/host/check_api.py`, and the command that `host/design.py` prints
  ([filter-design.md](filter-design.md)). In S3, for the delay after a reset and the record: `selftest.py`,
  `selftest_proto.py`, `fir_bench.py`, `latency.py`, `latency_clock.py`, `measure.py` and their tests.

## 9. Decisions

User decisions, 2026-12-31:

- FIR and EQ always belong together, in two slots; the XIAO loads the one that is not heard and
  keeps track of what the FPGA holds.
- The FPGA starts in bypass and muted, and waits for the XIAO to fill the slots. It could fill them with "Default"
  itself, but after a lock loss that takes extra logic, and nobody would hear it.
- "Default" is built in and can't be deleted. Its FIR is a real one, with the delay of the other sets, so
  that switching shifts nothing.
- Bypass skips both FIR and EQ, and their delay, at full level.
- Sets come from the PC. Editing bands on the page may come later.
- Import replaces everything; the page doesn't count what it replaces.
- No lip sync delay until the TV has been measured ([12](#12-left-out)). Measured 2027-01-01; the target is now a
  peak at 4,096 samples for every set, "Default" too, not built yet ([lip-sync.md](lip-sync.md#what-the-target-takes)).

Settled while writing this, to be changed if the user wants it otherwise:

| Here | Instead of | Why |
|---|---|---|
| each set's file has its own FIR | sets with the same FIR share one copy, deleted with the last of them | 8 sets fit twice anyway, and there is nothing to keep track of. In the FPGA a FIR is still shared |
| 8 sets | 12 | old and new ones fit side by side during an import |

## 10. Order of work

| Step | | |
|---|---|---|
| S1 | this document | 2026-12-31 |
| S2 | the page, in the preview, with made-up sets: `uv run python esp32/host/preview.py --fake sets` | 2026-12-31, for the user to judge |
| S3 | FPGA: model, RTL, simulation, `selftest_proto.py`, the host tests that use the record or the delay after a reset | 2026-12-31, in simulation: everything of [11](#11-tests)'s first point, also through the board core and its UART; `host/fir_bench.py` has the slots for the board. Full build: see [cmoda7/README.md](../cmoda7/README.md) |
| S4 | XIAO firmware, `host/sets.py` and the [tools that change with it](#8-pc-script), tested against the mock FPGA | 2026-12-31: the firmware's own C code runs on this PC with the mock FPGA (`esp32/test/sim/`), and `esp32/test/test_sim.py` and `esp32/host/check_api.py` test it over HTTP. |
| S5 | both boards together: FPGA build into the flash, firmware over Wi-Fi; then the tests on the board | 2026-12-31, both from commit ba4f5f1: [results](#on-the-board). Open: a soak of a night and a day with this build |

- When the status format changes, both sides of the link change at once. The firmware first: an FPGA of another format only
  shows as such, and OTA updates go on working.

## 11. Tests

- **Model and simulation:** `V` at every critical clock around T_IN and T_IIR, like `X` and `Y`; refused for an
  empty and for the active slot; switching to and fro in steady state equals the crossfade of two chains that
  were never touched, bit for bit; load only leaves the output bit for bit alone; `V` during settling, and after a load that
  was given up;
  `A` and `H` empty the spare slot, and `H` only if the slot uses that bank; both slots on one FIR bank; a reset at
  every step; format 12.
- **"Default"** against the input, bit for bit, in the model and on the board.
- **Firmware:** sets in either FIR bank recognised, "Default" too; files cut off, with a wrong checksum, too big, with an unstable biquad or a bad name;
  the directories after a power cut at every step of an import (on the PC, with the file functions
  in between); 8 sets imported over 8 others; a lock loss and a
  failed load right after step 3; a storage partition that can't be opened; a saved set that is damaged, then stored again;
  the chosen and the saved set renamed.
- **On the board:** every set bit for bit against the model through the resampler bypass; switching times;
  lock losses while loading, switching and importing; the restored pair of slots; then the soaks.

### On the board

2026-12-31, FPGA and firmware from commit ba4f5f1:

| Test | Result |
|---|---|
| `esp32/host/check_api.py --flash --lock-test` | all 237 checks. 8 full sets imported over 8 others in 10.3 s |
| `host/sets_bench.py` | two sets loaded, switched and restored after a lock loss: every sample equal to the model |
| 60 lock losses in 70 s, at random moments while sets were applied and backups imported | never unmuted without a set; at the end the set chosen last played, and all files were whole |
| `host/selftest.py --rates 44.1k,48k,88.2k,96k --fir`, `--lock-test` | pass, the FIR and all path changes bit for bit |
| `host/latency.py`, `host/latency_clock.py` (optical input) | no change of the latency; 22.38 ms with a set, 1.05 ms in bypass, both sound cards' small delays included |
| `host/soak.py --optical` | half an hour through 8,192 taps and 32 biquads per channel: 1,785 s of audio without a fault, no lock loss, no lost record. **Failed on one reading,** 12 s before the end: the XIAO's ADC had the 3.3 V rail at 3.199 V for a moment (limit 3.2), while the FPGA's measurement of the same rail stayed at 3.279 to 3.288 V. Noise of the XIAO's ADC under Wi-Fi load, seen before ([control-board.md](control-board.md#rail-results)); why it rose in the last minute is not known. **Passed the second time,** the same evening: 1,790 s of audio without a fault, the XIAO's lowest reading 3.268 V. The soak's limit is ±5 % since then ([why](cmoda7-wiring.md#6-33-v-power-budget)), which made no difference to this run |

## 12. Left out

- **A lip sync delay** for the whole box, on top of the filters' delay. The TV has been measured (2027-01-01,
  [lip-sync.md](lip-sync.md)): from the Apple TV the sound is 80 to 151 ms early. First come sets made with a later peak
  (`host/design.py --delay 4096`), which need no new FPGA build but do nothing for the bypass and shorten the FIR's tail. A delay stage of its own, up to 85 ms, would take about 6 of
  the 14 free block RAM tiles (our estimate) and a new build.
- **Editing bands on the page,** which needs the filter design in C on the XIAO
  ([control-design.md, 7](control-design.md#7-coefficients-where-they-are-computed)).
- **FIR and EQ as separate curves,** and the impulse response, on the page.
- **Loudness matching** by the box itself.
