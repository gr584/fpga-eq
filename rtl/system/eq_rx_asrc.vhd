-- S/PDIF receiver + ASRC + IIR EQ + S/PDIF transmitter: the system glue of
-- docs/rx-asrc-design.md and docs/eq-iir-design.md.
--
--   spdif_i -> spdif_rx -> asrc_datapath <-> asrc_track -> eq_iir -> out_valid/out_a/out_b
--                                                                 -> spdif_tx -> spdif_o
-- The EQ's coefficient banks are loaded through the eq_* ports; after configuration
-- they hold identity filters and unity gain, so the EQ passes the signal unchanged
-- until something is loaded (the eq_* inputs default to that: bank 0, no bypass,
-- no clear, no writes).
--
-- Everything runs on clk (~98.304 MHz). Generated here:
--   * timebase: free-running 32-bit clock counter for spdif_rx and asrc_track.
--   * out_tick: one strobe every OUT_DIV (2048) clocks = 48 kHz output rate.
--   * ui_tick:  one strobe every OUT_DIV/128 (16) clocks = S/PDIF UI at 48 kHz.
--     Both come from one counter; out_tick coincides with every 128th ui_tick, so the
--     transmitter's frame starts (sample_req) sit at a fixed phase to the output ticks.
--
-- Mute / enable:
--   * rate_ok = rx locked and rate in {32, 44.1, 48, 88.2, 96 kHz}.
--   * asrc_track.enable = rate_ok and the rate equals the previous clock's rate, so
--     an rx unlock or a rate change resets the tracker (it then re-acquires).
--   * pcm_ok: the input carries linear PCM. Cleared on reset, rx unlock and rate change;
--     set from channel-status bit 1 (0 = PCM audio, 1 = non-audio) at every received
--     channel-status block (rx cs_valid, once per 192 frames: 4 ms at 48 kHz, 6 ms at
--     32 kHz, so it is usually known before the tracker locks).
--   * burst_hold: IEC 61937 burst preamble Pa/Pb (F872/4E1F in the top 16 bits of
--     channel A/B of one frame) seen within the last 8191 received frames
--     (171 ms at 48 kHz, longer than any S/PDIF burst repetition period). This
--     catches compressed streams from sources that leave bit 1 at 0. (DTS-CD style
--     14-bit streams are not recognised.)
--   * nonaudio = not pcm_ok or burst_hold active.
--   * mute = not (rate_ok and tracker locked and not nonaudio): the datapath outputs
--     zeros (out_valid keeps strobing once per out_tick, as the tracker issues
--     rd_valid every tick). The V (validity) bits are not used: sources set them for
--     concealed or paused PCM too, and muting per sample would click.
--
-- Output stream: out_valid/out_a/out_b = the EQ's output: one strobe per out_tick,
-- 397 clocks after the datapath's (which comes ~150..330 clocks after out_tick), so at
-- most ~730 clocks after out_tick. spdif_tx takes the EQ's output registers at its
-- next frame start (sample_req = the out_tick clock), i.e. one output period of
-- latency; they never change near an out_tick. The tracker issues rd_valid on every
-- out_tick, locked or not, so the datapath delivers a (zero while muted) sample every
-- period. While muted the EQ's input is zero; its output decays from the last audio to
-- exactly zero (filter tails; at once with the default identity filters).
-- Channel status: consumer, PCM, copying permitted, 48 kHz, 24 bits.
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

use work.eq_pkg.all;
use work.asrc_coef_pkg.all;

entity eq_rx_asrc is
  generic (
    G_CLK_HZ    : natural := CLK_HZ_NOMINAL;
    -- asrc_track gear schedule (defaults = hardware; simulations may use a faster one)
    G_KP_LAST   : natural := 13;
    G_DWELL_OFS : natural := 2;
    G_LOCK_KP   : natural := 6;
    G_EQ_STAGE_LOG2 : positive := 4     -- 2^G biquads per channel
  );
  port (
    clk, rst     : in  std_logic;
    spdif_i      : in  std_logic;     -- asynchronous S/PDIF input pin
    spdif_o      : out std_logic;     -- S/PDIF output, 48 kHz (registered)
    -- EQ (eq_iir): coefficient writes and per-sample controls
    eq_bank      : in  std_logic := '0';          -- coefficient bank in use
    eq_bypass    : in  std_logic := '0';          -- output = input * gain word
    eq_clear     : in  std_logic := '0';          -- restart the filters (one sample)
    eq_cw_en     : in  std_logic := '0';
    eq_cw_addr   : in  unsigned(G_EQ_STAGE_LOG2 + 4 downto 0) := (others => '0');
    eq_cw_data   : in  std_logic_vector(31 downto 0) := (others => '0');
    eq_busy      : out std_logic;                 -- the EQ is computing a sample (eq_ctl)
    -- output stream after the EQ (48 kHz; the EQ's input is zero while muted)
    out_valid    : out std_logic;
    out_a        : out sample_t;
    out_b        : out sample_t;
    -- timing strobes generated here
    out_tick     : out std_logic;     -- every OUT_DIV clocks
    ui_tick      : out std_logic;     -- every OUT_DIV/128 clocks
    -- status
    rx_locked    : out std_logic;
    rate         : out rate_t;
    track_locked : out std_logic;
    muted        : out std_logic;
    nonaudio     : out std_logic;     -- input is not linear PCM (muted); see pcm_ok/burst_hold
    -- debug / monitoring (may be left unconnected)
    rx_parity_err : out std_logic;                     -- strobe: receiver parity error
    rx_frame_err  : out std_logic;                     -- strobe: receiver coding violation
    rx_cs_valid   : out std_logic;                     -- strobe: rx_cs_bits updated
    rx_cs_bits    : out std_logic_vector(39 downto 0); -- received channel status 0..39
    track_period  : out unsigned(31 downto 0)          -- tracker input period, clocks, UQ16.16
  );
end entity;

architecture rtl of eq_rx_asrc is

  constant UI_DIV : natural := OUT_DIV / 128;   -- 16 clocks per output UI

  -- Channel status bits 0..39 (bit k = cs bit k), IEC 60958-3 consumer:
  --   0 = 0 consumer, 1 = 0 PCM audio, 2 = 1 copying permitted, 3..5 = 000 no
  --   pre-emphasis, 8..15 = 0 general category, 24..27 = 0100 (bit 25) 48 kHz,
  --   32 = 1 max word length 24 bits, 33..35 = 101 -> 24 bits.
  constant CS_48K_24 : std_logic_vector(39 downto 0) :=
    (2 => '1', 25 => '1', 32 => '1', 33 => '1', 35 => '1', others => '0');

  signal tb_cnt    : time_t := (others => '0');
  signal div_cnt   : unsigned(10 downto 0) := (others => '0');
  signal out_tk    : std_logic := '0';
  signal ui_tk     : std_logic := '0';

  -- rx
  signal rx_lock   : std_logic;
  signal rx_rate   : rate_t;
  signal fr_valid  : std_logic;
  signal fr_time   : time_t;
  signal fr_a      : sample_t;
  signal fr_b      : sample_t;

  -- datapath / tracker
  signal s_valid   : std_logic;
  signal s_time    : time_t;
  signal s_idx     : idx_t;
  signal rd_valid  : std_logic;
  signal rd_idx    : idx_t;
  signal rd_frac   : frac_t;
  signal trk_lock  : std_logic;
  signal dp_valid  : std_logic;
  signal dp_a      : sample_t;
  signal dp_b      : sample_t;

  -- control
  signal rate_q    : rate_t := RATE_UNKNOWN;
  signal rate_ok   : std_logic := '0';
  signal trk_en    : std_logic := '0';
  signal mute      : std_logic := '1';
  signal pcm_ok    : std_logic := '0';
  signal burst_hold : unsigned(12 downto 0) := (others => '0');
  signal na        : std_logic := '1';
  signal cs_v      : std_logic;
  signal cs_b      : std_logic_vector(39 downto 0);

  -- EQ output (registers in eq_iir, held between samples: the transmitter's input)
  signal eq_valid  : std_logic;
  signal eq_a      : sample_t;
  signal eq_b      : sample_t;

  function supported(r : rate_t) return boolean is
  begin
    return r = RATE_32K or r = RATE_44K1 or r = RATE_48K or r = RATE_88K2 or r = RATE_96K;
  end function;

begin

  ---------------------------------------------------------------------------
  -- Timebase and output-rate dividers
  ---------------------------------------------------------------------------
  p_div : process (clk)
  begin
    if rising_edge(clk) then
      tb_cnt  <= tb_cnt + 1;
      div_cnt <= div_cnt + 1;
      out_tk  <= '0';
      ui_tk   <= '0';
      if div_cnt = 0 then
        out_tk <= '1';
      end if;
      if div_cnt(3 downto 0) = 0 then
        ui_tk <= '1';
      end if;
      if rst = '1' then
        tb_cnt  <= (others => '0');
        div_cnt <= (others => '0');
        out_tk  <= '0';
        ui_tk   <= '0';
      end if;
    end if;
  end process;

  assert OUT_DIV = 2048 and UI_DIV = 16
    report "eq_rx_asrc: divider written for OUT_DIV = 2048" severity failure;

  ---------------------------------------------------------------------------
  -- Receiver
  ---------------------------------------------------------------------------
  u_rx : entity work.spdif_rx
    generic map (G_CLK_HZ => G_CLK_HZ)
    port map (
      clk => clk, rst => rst, timebase => tb_cnt, spdif_i => spdif_i,
      locked => rx_lock, rate => rx_rate,
      frame_valid => fr_valid, frame_time => fr_time,
      sample_a => fr_a, sample_b => fr_b,
      v_a => open, v_b => open, u_a => open, u_b => open,
      block_start => open, cs_valid => cs_v, cs_bits => cs_b,
      parity_err => rx_parity_err, frame_err => rx_frame_err);

  ---------------------------------------------------------------------------
  -- Mute and tracker enable
  ---------------------------------------------------------------------------
  p_ctrl : process (clk)
    variable ok : std_logic;
  begin
    if rising_edge(clk) then
      if rx_lock = '1' and supported(rx_rate) then ok := '1'; else ok := '0'; end if;
      rate_ok <= ok;
      rate_q  <= rx_rate;
      if ok = '1' and rx_rate = rate_q then
        trk_en <= '1';
      else
        trk_en <= '0';
      end if;
      -- linear PCM? (channel-status bit 1, per block)
      if ok = '0' or rx_rate /= rate_q then
        pcm_ok <= '0';
      elsif cs_v = '1' then
        pcm_ok <= not cs_b(1);
      end if;
      -- IEC 61937 burst preamble Pa/Pb
      if fr_valid = '1' then
        if fr_a(23 downto 8) = x"F872" and fr_b(23 downto 8) = x"4E1F" then
          burst_hold <= (others => '1');
        elsif burst_hold /= 0 then
          burst_hold <= burst_hold - 1;
        end if;
      end if;
      if pcm_ok = '1' and burst_hold = 0 then
        na <= '0';
      else
        na <= '1';
      end if;
      mute <= not (rate_ok and trk_en and trk_lock and not na);
      if rst = '1' then
        rate_ok    <= '0';
        rate_q     <= RATE_UNKNOWN;
        trk_en     <= '0';
        mute       <= '1';
        pcm_ok     <= '0';
        burst_hold <= (others => '0');
        na         <= '1';
      end if;
    end if;
  end process;

  ---------------------------------------------------------------------------
  -- Resampler
  ---------------------------------------------------------------------------
  u_dp : entity work.asrc_datapath
    port map (
      clk => clk, rst => rst,
      in_valid => fr_valid, in_time => fr_time, in_a => fr_a, in_b => fr_b, in_rate => rx_rate,
      s_valid => s_valid, s_time => s_time, s_idx => s_idx,
      rd_valid => rd_valid, rd_idx => rd_idx, rd_frac => rd_frac, mute => mute,
      out_valid => dp_valid, out_a => dp_a, out_b => dp_b);

  u_trk : entity work.asrc_track
    generic map (
      G_DELAY => ASRC_DELAY, G_KP_LAST => G_KP_LAST, G_DWELL_OFS => G_DWELL_OFS,
      G_LOCK_KP => G_LOCK_KP, G_MARGIN => ASRC_N / 2)
    port map (
      clk => clk, rst => rst, timebase => tb_cnt, enable => trk_en,
      s_valid => s_valid, s_time => s_time, s_idx => s_idx,
      out_tick => out_tk,
      rd_valid => rd_valid, rd_idx => rd_idx, rd_frac => rd_frac,
      locked => trk_lock, period => track_period);

  ---------------------------------------------------------------------------
  -- EQ
  ---------------------------------------------------------------------------
  u_eq : entity work.eq_iir
    generic map (G_STAGE_LOG2 => G_EQ_STAGE_LOG2)
    port map (
      clk => clk, rst => rst,
      in_valid => dp_valid, in_a => dp_a, in_b => dp_b,   -- held until the next dp_valid
      bank => eq_bank, bypass => eq_bypass, clear => eq_clear,
      cw_en => eq_cw_en, cw_addr => eq_cw_addr, cw_data => eq_cw_data,
      busy => eq_busy, out_valid => eq_valid, out_a => eq_a, out_b => eq_b);

  ---------------------------------------------------------------------------
  -- Transmitter (48 kHz, clocked by the same divider)
  ---------------------------------------------------------------------------
  u_tx : entity work.spdif_tx
    port map (
      clk => clk, rst => rst, ui_tick => ui_tk,
      sample_a => eq_a, sample_b => eq_b, sample_req => open,
      cs_bits => CS_48K_24, spdif_o => spdif_o);

  ---------------------------------------------------------------------------
  -- Outputs
  ---------------------------------------------------------------------------
  out_valid    <= eq_valid;
  out_a        <= eq_a;
  out_b        <= eq_b;
  out_tick     <= out_tk;
  ui_tick      <= ui_tk;
  rx_locked    <= rx_lock;
  rate         <= rx_rate;
  track_locked <= trk_lock;
  muted        <= mute;
  nonaudio     <= na;
  rx_cs_valid  <= cs_v;
  rx_cs_bits   <= cs_b;

end architecture;
