# S/PDIF receiver and resampler — design spec

Status: first implementation, 2026-11-29; in the Cmod A7 build and verified on the board
(2026-12-11 status checks, 2026-12-12 with audio: [cmoda7/README.md](../cmoda7/README.md#on-the-board)).
This is "option 4" from Part 5 of
[fpga-room-eq-conversation.md](../fpga-room-eq-conversation.md): decode S/PDIF in
FPGA logic and resample to a fixed local clock (ASRC). Implementation notes:
[asrc-tracker.md](asrc-tracker.md) (tracker), [asrc-numerics.md](asrc-numerics.md)
(interpolator and decimator); the EQ between the ASRC and the transmitter:
[eq-iir-design.md](eq-iir-design.md).

## Signal chain

```
spdif_in pin ─► spdif_rx ─► asrc_datapath ─────────────────► 48 kHz stereo ─► IIR EQ ─► spdif_tx ─► spdif_out pin
                  │  frame_time,   │ s_valid/s_time/s_idx ▲ rd_idx/rd_frac
                  │  rate, locked  └──────► asrc_track ───┘
                  └──────────────────────────────▲
                         timebase (free-running 32-bit clock counter) feeds rx and track
```

Everything runs in **one clock domain**, `clk`. On the Cmod A7 that is **90.625 MHz**
(clock plan D: the 50 MHz oscillator X501 × 29 / 16 through the PLL,
[cmoda7-board.md](cmoda7-board.md#clock)); the generics' defaults and most simulations
use 98.304 MHz (`CLK_HZ_NOMINAL` = 2048 × 48 kHz), the `_planD` simulations 90.624 MHz
(1888 × 48 kHz). The only asynchronous signal is the S/PDIF input pin. The output rate
is `clk / G_OUT_DIV` = 48 kHz: 1888 on the Cmod A7 (48.0005 kHz, +11 ppm plus X501's own
error), 2048 at 98.304 MHz. The same divider times `spdif_tx`: one UI every 16 clocks at
98.304 MHz; on the Cmod A7 the core gives 4 output bits per clock to an OSERDESE2 at
362.5 MHz, and a UI is 59 of those bits (`G_LANES` 4, see `eq_rx_asrc`'s header).

Supported inputs: 32, 44.1, 48 kHz directly; 88.2 and 96 kHz through a 2:1 half-band
decimator first. 176.4/192 kHz are not supported (the optical receiver's 16 Mb/s tops out
at 96 kHz anyway) and must result in muted output, not garbage.

Shared types and constants are in [rtl/common/eq_pkg.vhd](../rtl/common/eq_pkg.vhd).

## S/PDIF framing (IEC 60958) — reminders

- One frame = two subframes (A = left, B = right). One subframe = 32 time slots
  = 64 UI. `UI = 1 / (128 · fs)`: 81.4 ns at 96 kHz = 7.4 clocks at 90.625 MHz
  (8.0 at 98.304 MHz); 177 ns at 44.1 kHz = 16.1 clocks (17.4); 244 ns at 32 kHz
  = 22.1 clocks (24.0).
- Biphase-mark: a transition at every bit-cell boundary (2 UI); a `1` adds a
  mid-cell transition. Edge intervals in valid data are 1 UI or 2 UI.
- Preambles (slots 0–3, 8 UI) break the rule with a 3 UI interval. Edge-interval
  sequences: **Z/B** (block start, ch. A) = 3,1,1,3; **X/M** (ch. A) = 3,3,1,1;
  **Y/W** (ch. B) = 3,2,1,2. Preambles start with a transition.
- Slots 4–27: 24-bit audio, **LSB first** (slots 4–7 are the aux bits = 4 LSBs of
  a 24-bit sample). Slot 28 V (validity, 0 = valid), 29 U, 30 C (channel status),
  31 P (even parity over slots 4–31).
- Channel status: one bit per frame per channel, 192-frame block starting at the Z
  preamble. Bit 0 = consumer(0)/professional(1), bit 1 = non-audio (PCM = 0),
  bits 24–27 = sample frequency, bits 32–35 = word length.

## Module interfaces

All modules: rising-edge `clk`, synchronous active-high `rst`, `numeric_std`, no
latches. Strobes are one clock wide.

### spdif_rx (`rtl/spdif/spdif_rx.vhd`)

```vhdl
entity spdif_rx is
  generic (G_CLK_HZ : natural := CLK_HZ_NOMINAL);
  port (
    clk, rst    : in  std_logic;
    timebase    : in  time_t;
    spdif_i     : in  std_logic;                    -- asynchronous pin
    locked      : out std_logic;
    rate        : out rate_t;                       -- RATE_UNKNOWN unless locked and recognized
    frame_valid : out std_logic;                    -- strobe, one per received stereo frame
    frame_time  : out time_t;                       -- see "Timestamps" below
    sample_a    : out sample_t;                     -- channel A (left)
    sample_b    : out sample_t;                     -- channel B (right)
    v_a, v_b    : out std_logic;                    -- validity bits
    u_a, u_b    : out std_logic;                    -- user bits
    block_start : out std_logic;                    -- this frame started with a Z preamble
    cs_valid    : out std_logic;                    -- strobe: cs_bits updated (once per block)
    cs_bits     : out std_logic_vector(39 downto 0);-- channel A status bits 0..39; cs_bits(0) = bit 0
    parity_err  : out std_logic;                    -- strobe per subframe failing parity
    frame_err   : out std_logic                     -- strobe on any coding violation
  );
end entity;
```

Requirements:
- Locks to any supported rate **without configuration**, tolerating ±1000 ppm rate
  error, ±1 clock edge-quantization jitter, and edge timing distortion (optical
  receiver duty-cycle skew) of up to ±20 % of a UI.
- Lock only after several consecutive good subframes (right preamble order, right
  length, parity OK). Unlock after repeated errors or when edges stop (no edge for
  more than ~4 UI-at-32 kHz worth of time).
- `rate` from the measured frame period against `G_CLK_HZ` (window ±3 %).
- A subframe with a parity error: repeat that channel's previous sample, pulse
  `parity_err`. No `frame_valid` while unlocked.
- **Timestamps:** `frame_time` = `timebase` at the first transition of that frame's
  channel-A preamble (plus a fixed, data-independent latency). It must **not** be the
  time the frame happened to finish decoding: that varies with the parity bit's value
  and would add up to 1 UI of jitter.

### spdif_tx (`rtl/spdif/spdif_tx.vhd`)

```vhdl
entity spdif_tx is
  port (
    clk, rst   : in  std_logic;
    ui_tick    : in  std_logic;                     -- one pulse per UI (128·fs); '1' if clk = 128·fs
    sample_a   : in  sample_t;
    sample_b   : in  sample_t;
    sample_req : out std_logic;                     -- strobe: inputs latched for the frame now starting
    cs_bits    : in  std_logic_vector(39 downto 0); -- channel status 0..39 sent on both channels; 40..191 = 0
    spdif_o    : out std_logic                      -- registered
  );
end entity;
```

V = 0, U = 0, even parity. The caller has ≥ 64 UI after `sample_req` to present the
next frame's samples.

### asrc_track (`rtl/track/asrc_track.vhd`) — rate and phase tracker

```vhdl
entity asrc_track is
  generic (G_DELAY : natural := 40);                -- read point, in input samples behind the newest
  port (
    clk, rst  : in  std_logic;
    timebase  : in  time_t;
    enable    : in  std_logic;                      -- '0' = input not usable: unlock and reset
    s_valid   : in  std_logic;                      -- strobe per sample written to the buffer
    s_time    : in  time_t;                         -- timestamp of that sample
    s_idx     : in  idx_t;                          -- buffer index it was written at
    out_tick  : in  std_logic;                      -- strobe per output sample
    rd_valid  : out std_logic;                      -- strobe: rd_idx/rd_frac for the latest out_tick
    rd_idx    : out idx_t;
    rd_frac   : out frac_t;
    locked    : out std_logic;
    period    : out unsigned(31 downto 0)           -- debug: input sample period, clocks, UQ16.16
  );
end entity;
```

Meaning of the output: let `p(t)` be the continuous input-sample index at time `t`,
where integer `n` is the sample written with `s_idx = n mod 256` at time `s_time`.
At each `out_tick` (time `t_o`) the tracker outputs `rd_idx + rd_frac/2^24 = p(t_o) −
G_DELAY` (mod 256). `rd_valid` must follow `out_tick` within a fixed number of clocks
(≤ 64).

Requirements:
- Timestamps carry ±1 clock quantization plus source jitter. The tracker is a
  low-bandwidth loop (2nd order, gear-shifted: wide for fast acquisition, then
  narrow; final −3 dB jitter corner of a few Hz) so jitter barely moves the read
  position. Initialize the period from the first few timestamps so acquisition is
  quick.
- Locks (position error < 0.01 sample) within 30 ms of `enable` in simulation for
  any supported rate and ±1000 ppm; parameters for the narrow phase may be made
  generics so simulations stay short.
- If the read position would fall outside the written data (overrun/underrun), it
  re-centres and drops `locked` briefly; it never reads stale data silently.

### asrc_datapath (`rtl/asrc/asrc_datapath.vhd`) — decimator, buffer, interpolator

```vhdl
entity asrc_datapath is
  port (
    clk, rst  : in  std_logic;
    in_valid  : in  std_logic;                      -- from spdif_rx frame_valid
    in_time   : in  time_t;
    in_a      : in  sample_t;
    in_b      : in  sample_t;
    in_rate   : in  rate_t;                         -- selects 2:1 decimation for 88.2/96 kHz
    s_valid   : out std_logic;                      -- to tracker: sample written
    s_time    : out time_t;
    s_idx     : out idx_t;
    rd_valid  : in  std_logic;                      -- from tracker
    rd_idx    : in  idx_t;
    rd_frac   : in  frac_t;
    mute      : in  std_logic;                      -- '1': output zeros
    out_valid : out std_logic;                      -- strobe, one per rd_valid
    out_a     : out sample_t;
    out_b     : out sample_t
  );
end entity;
```

- **Decimator** (88.2/96 kHz only): 2:1 half-band FIR; passband to 20 kHz.
  `s_time` of a decimated sample = `in_time` of a fixed one of its input frames.
- **Buffer:** 256 samples per channel, inferred block RAM.
- **Interpolator:** polyphase windowed-sinc with `L` phases and `N` taps per phase,
  linear interpolation between adjacent phases. Output at position `r = rd_idx +
  rd_frac/2^24`: `y(r) = Σ x[rd_idx + k] · h(k − frac)`, `k = −N/2+1 … N/2`.
  The exact fixed-point algorithm (table layout, indexing, rounding, saturation) is
  defined by the Python model in `model/asrc_model.py`; the VHDL must match it
  **bit for bit**. Coefficients are generated into `rtl/asrc/asrc_coef_pkg.vhd`.
- Sequential MAC: there are 1888 clocks per output sample on the Cmod A7 (2048 at
  98.304 MHz), so one or two hardware multipliers suffice.

### System glue (`rtl/system/`)

`eq_rx_asrc` connects rx → datapath ↔ tracker, generates `out_tick` (every
`OUT_DIV` clocks) and the free-running `timebase`, and drives mute: output is zero
unless rx is locked, its rate is known, and the tracker is locked.

## Resources (Cmod A7-35T: 50 block RAM tiles of 36 Kb, 90 DSP48E1, 20,800 LUTs)

The receiver and resampler are small next to the FPGA. `asrc_datapath` alone (Vivado
2026.2, `tools/vivado_check.sh -c 90.625`, out of context, post-synthesis estimate,
2026-12-22): 864 LUTs, 788 registers, 3 block RAM tiles, 2 DSP48E1, setup slack
+4.149 ns at 90.625 MHz; `asrc_track`: 655 LUTs, 804 registers, no block RAM or DSP
([asrc-tracker.md](asrc-tracker.md#latency-hardware)). The whole board build (receiver,
ASRC, EQ, test generator, UART, sensors) takes 4,681 LUTs, 9.5 block RAM tiles and
16 DSP48E1 and meets timing at 90.625 MHz with +2.791 ns of setup slack
([cmoda7/README.md](../cmoda7/README.md#results), 2026-12-12). The rest is for the
room-correction FIR ([fir-plan.md](fir-plan.md)).

## Quality targets (checked in simulation)

- Interpolator alone (Python model, 44.1 → 48 kHz): passband ripple ≤ ±0.01 dB to
  20 kHz; image/alias rejection ≥ 90 dB; THD+N of a −1 dBFS 1 kHz tone ≤ −100 dB.
- Whole chain in VHDL simulation (tx → rx → ASRC, ±200 ppm source offset):
  THD+N ≤ −90 dB for a −1 dBFS 1 kHz tone at every supported input rate; output
  frequency correct; no clicks after lock.

## Testing

In simulation: VUnit testbenches on NVC (`sim/run.py`), bit-exact against the Python
models in `model/` (analysis with numpy/scipy). Most run at 98.304 MHz; the `_planD`
configurations of `tb_eq_system` run the chain at the Cmod A7's clock plan (90.624 MHz,
1888 clocks per output, the 4-lane output): the receiver at 96 kHz (7.4 clocks per UI)
with 25 ns of duty-cycle distortion and 7.5 ns of jitter, the tracker at 32 kHz
(2832 clocks per input sample), a rate change, a glitch and the EQ
([sim/tb/system/vunit_cfg.py](../sim/tb/system/vunit_cfg.py)). On hardware: `host/selftest.py` drives
the Cmod A7 over its USB UART and records its output on the test bed's Juli@ over SSH
([uart-link.md](uart-link.md#self-test), [test-rig.md](test-rig.md)).
