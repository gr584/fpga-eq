# Lip sync: the TV's sound against its picture

Status: **measured 2027-01-01, without the box**, in the room. **Target since that day (user decision): the longest
filter delay, 4,096 samples**, 86.2 ms for the whole box. Nothing is built for it yet
([what it takes](#what-the-target-takes)).

The box can only delay the sound. So what counts is how far the sound is ahead of the picture without it: up to
there, the filters' delay costs nothing.

## Result

Chain: source → HDMI → LG OLED C1 → optical → NAD M51 → JBL LSR308, files played with Plex. Minus = sound
**before** the picture.

| Source | Clip | TV settings | Sound against picture | Within the run |
|---|---|---|---|---|
| Apple TV | 60 fps | Bypass, Passthrough | **−79 ms** | steady (standard deviation 1 ms) |
| Apple TV | 60 fps | no Bypass, slider 0, Passthrough | **−81 ms** | steady (1 ms) |
| Apple TV | 60 fps | Bypass, PCM | **−82 ms** | steady (2 ms) |
| Apple TV | 24 fps | Bypass, Passthrough | **−108 ms** | steady (2 ms) |
| Apple TV | 24 fps | no Bypass, slider 0, Passthrough | **−132 ms** | steady (2 ms) |
| Apple TV | 24 fps | Bypass, PCM | **−151 ms** | steady (2 ms) |
| Xbox | 24 fps | Bypass, PCM | **−44 ms** on average | slides from −24 to −64 ms |
| Xbox | 60 fps | Bypass, PCM | **+72 ms** on average | slides from +81 to +64 ms |

"Bypass" and the slider are the TV's AV Sync Adjustment. In the Passthrough runs the HDMI input's audio format was
Bitstream, in the PCM runs PCM.

- **Apple TV, 60 fps: about 80 ms early,** whatever the settings. So at slider 0 the TV does not hold the sound
  back for its picture, with Bypass or without.
- **Apple TV, 24 fps: 108 to 151 ms early.** The three runs differ by 43 ms, about one frame of 24 fps (41.7 ms), so the
  offset probably changes with each start of the playback. Not proven: the settings differed too, and no run was repeated.
- **Xbox:** the slide of 1 ms per second, with a jump back of one frame, comes from the clips, which run at
  exactly 24 and 60 fps, while the Xbox seems to send 23.976 and 59.94. At 60 fps the picture showed no flicker from
  black frame insertion, unlike in the other runs, so the TV was perhaps in another picture mode (Game Optimizer); not checked.
  **Only Plex was measured, no game.**

### How exact

About ±5 ms.

- The phone's own offset is 0 within about 3 ms ([reference](#method)), so nothing was corrected for it.
- The distance from the speaker to the phone was not noted and not subtracted: each metre makes the sound 2.9 ms
  **earlier** than in the table.
- The `_aac` clips were played in the first four runs; for the later ones it was not noted. AAC files start with
  21.3 ms of padding, which the player has to skip. Whether Plex did, and whether it played the files
  directly or converted them, was not checked.

## With the box

Calculated from the table (Bypass, PCM for 60 fps; the whole range for 24 fps):

| | Box's delay | Apple TV 60 fps | Apple TV 24 fps | Xbox 24 fps | Xbox 60 fps |
|---|---|---|---|---|---|
| bypass | 0.9 ms | −81 ms | −150 to −107 ms | −43 ms | +73 ms |
| filters with the peak at 1,024 samples (default today) | 22.2 ms | −60 ms | −129 to −86 ms | −22 ms | +94 ms |
| **peak at 4,096 samples (target)** | **86.2 ms** | **+4 ms** | **−65 to −22 ms** | +42 ms | +158 ms |

- **Apple TV:** even the longest delay does not make the sound late by more than a few ms. So **lip sync does not limit
  the filters' delay there,** and 4,096 samples are better than less. This replaces the limit of 1,024 samples in
  [fir-plan.md, 4.3](fir-plan.md#43-budget).
- **If 24 fps films still look early,** the TV's AV Sync slider can add delay (Bypass off). How many ms a step adds was not measured,
  and it would make 60 fps later too.
- **Xbox:** used mostly for games (user, 2027-01-01), so its figures are only kept for reference. In games
  86 ms come on top of whatever delay the game's sound has. The box's own bypass (0.9 ms) avoids that.

## What the target takes

`host/design.py --delay 4096` is accepted today (its largest value; not tried yet), and the FPGA needs no new build for it. Still to be done:

- **"Default" has its peak at 1,024 samples,** in the XIAO's firmware (`esp32/main/sets.c`) and in `host/sets.py`. Against a set with 4,096 it would
  shift the sound by 64 ms, so it is no fair comparison until it moves too. All sets must have the same delay
  ([filter-sets.md, 2](filter-sets.md#2-how-the-box-behaves)).
- **`host/sets.py` warns** about every FIR whose peak is not near 1,024 samples, and `host/design.py` has 1,024 as its default.
- **The filter's tail gets shorter:** of 8,192 taps, 4,096 (85.3 ms) remain after the peak instead of 7,168 (149.3 ms). By the plan's rule
  that is a resolution of 11.7 Hz in the bass instead of 6.7 Hz, which misses its requirement Q3 (≤ 7 Hz). To be
  judged on the room's measurements: either the IIR takes the room's modes, as planned anyway, or a delay stage of its own in the FPGA keeps the whole tail
  ([filter-sets.md, 12](filter-sets.md#12-left-out)).
- **The box's bypass stays at 0.9 ms,** so with the Apple TV it is out of sync by about 80 ms, and switching it on and off shifts the sound by 85 ms.

## TV settings

- **Digital Sound Output: PCM.** The box and the M51 take nothing else; on Auto or Passthrough the TV may send Dolby Digital.
- **HDMI Input Audio Format: PCM** on both inputs: the source decodes.
- **AV Sync Adjustment: Bypass on,** as in the last runs.

## Method

The tools: [host/lipsync.py](../host/lipsync.py) makes the clips and evaluates the videos,
[host/lipsync_ref.py](../host/lipsync_ref.py) is the reference for the phone. They need ffmpeg, and the evaluation PyAV
(`--with av`), because Fedora's ffmpeg can't decode the phone's HEVC.

1. **Clips:** a white flash (83 ms) and a 1 kHz beep (80 ms) that start together every 2 s, within 0.5 ms (tested). For films,
   23.976 fps is closer to the real thing than the 24 fps used so far. With `--audio alac` there is no padding to skip.

       uv run python host/lipsync.py clips ~/Downloads --fps 60 23.976

2. **Film the TV** at 240 fps in slow motion, with sound, 20 s or more, a speaker close by; note the distance to it. The original file is needed, not
   an exported one.

       uv run --with av python host/lipsync.py measure --metres 0.5 tv60.MOV tv24.MOV

   It takes the time at which the picture reaches half of the flash's brightness, and the first rise of the beep out of the
   noise (in a room the tone builds up over 50 to 100 ms, so a share of its peak would come too late). Phones lose frames, so
   the frames' own time stamps count, not their number.
3. **The phone's own offset:** film the laptop's whole screen from 0.3 m while this runs, about 40 s, with nothing else playing. It uses the system's
   Python with GTK 4, not uv, and the laptop's speakers:

       python3 host/lipsync_ref.py
       uv run --with av python host/lipsync.py reference laptop.MOV --log measurements/lipsync_ref_....json --top left

   It puts each beep on the sample that plays when the flash's frame starts on the screen, and logs the real times of both (equal
   within 0.5 ms, as the compositor and ALSA report them). A video player would not do: it has an unknown offset of its own.
   `--top` is the side of the stored picture where the screen's top edge is, because the screen is drawn from there. The result goes
   into `measure --phone`; for the iPhone 17e it is −3 ms, or nearer to 0,
   because the laptop's screen lights up slowly. That is less than the method's error, so it was left at 0.

On the recordings of 2027-01-01 the tool gives the table's figures within 2 ms (they were first worked out with a slightly
different rule for the beep's start).

To be measured again after a change of the TV's firmware or picture mode, and with the box in the chain.
