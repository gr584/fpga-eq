-- S/PDIF receiver + ASRC + EQ (FIR and IIR) + mute + S/PDIF transmitter: the system glue of
-- docs/rx-asrc-design.md, docs/eq-fir-design.md and docs/eq-iir-design.md.
--
--   spdif_i -> spdif_rx -> asrc_datapath <-> asrc_track -> EQ -> soft_mute
--                                                             -> out_valid/out_a/out_b
--                                                             -> spdif_tx -> spdif_o
-- The EQ is eq_block (rtl/eq/: a FIR of G_FIR_SEGS * 2^G_FIR_SEG_LOG2 taps, then
-- 2^G_EQ_STAGE_LOG2 biquads per channel, crossfaded changes), driven by the EQ commands
-- (eq_start 'A', eq_word 'D', eq_commit 'X', eq_set_tap 'Y', eq_switch 'V', eq_fopen 'H',
-- eq_fword 'J', eq_fseal 'Z'). After configuration and reset it plays its dry tap: the input, G_FIR_D
-- samples later, bit for bit; the eq_* command inputs default to idle.
--
-- soft_mute (rtl/common/) silences the output on request (mt_set, 'M'), with a short
-- fade, whatever the input does; the S/PDIF output keeps running. After configuration and rst
-- it is muted until the first 'M' (mt_st_rst). The automatic mute for want of a valid input ("Mute /
-- enable" below) is another matter.
--
-- Everything runs on clk: 90.625 MHz on the Cmod A7 (clock plan D, set by cmoda7_top);
-- the generics' defaults (G_CLK_HZ 98.304 MHz, G_OUT_DIV 2048, G_LANES 1) are the
-- simulation default. Generated here:
--   * timebase: free-running 32-bit clock counter for spdif_rx and asrc_track.
--   * out_tick: one strobe every G_OUT_DIV clocks = 48 kHz output rate (2048 at
--     98.304 MHz, 1888 at 90.625 MHz).
--   * ui_tick:  one strobe per S/PDIF UI at 48 kHz. The output is G_LANES serial bits
--     per clock (1, or 4 for a 4:1 serializer at 4 x clk in the board's top level), and
--     a UI is UI_BITS = G_LANES * G_OUT_DIV / 128 of those bits: 16 clocks with one lane
--     and 2048, 59 bits with four lanes and 1888 (clock plan D,
--     docs/cmoda7-board.md "Clock"). ui_tick marks the clock whose G_LANES bits
--     contain a UI start, ui_off which of them (0 = the first).
--     Both come from one counter; out_tick coincides with every 128th ui_tick (at
--     offset 0), so the transmitter's frame starts (sample_req) sit at a fixed phase to
--     the output ticks.
--   * spdif_o4: the transmitter's line as G_LANES bits per clock, bit 0 first (G_LANES
--     = 4: for an OSERDESE2, D1 = bit 0). Every UI edge sits exactly UI_BITS bits after
--     the previous UI start. spdif_tx changes its level on the clock after a ui_tick;
--     the packer delays the offset by that clock, so a word holds the old level before
--     the offset and the new one from it. With one lane spdif_o4 = spdif_o.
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
-- Resampler bypass (asrc_byp = '1', for tests: docs/eq-fir-design.md section 8): the EQ gets
-- the receiver's samples as they are instead of the resampler's. That needs a source that
-- runs at exactly the output's rate, i.e. from ui_tick (eq_board_core's internal source); its
-- frames must arrive at a clock of the period well away from T_IN, which takes them.
-- The receiver, the tracker and the mute work as always, so the bypass changes nothing but
-- the samples. Change it only while the output is muted.
--
-- The EQ takes its sample at T_IN = EQ_T_IN clocks after out_tick, whenever the datapath's came
-- (~150..330 clocks after out_tick), so that its latency is the same for every rate. One that
-- comes later cannot happen by that bound; eq_late reports it (the EQ then gets the sample
-- before it again).
--
-- Output stream: out_valid/out_a/out_b = the EQ's output after soft_mute: one strobe per
-- out_tick, eq_lat() + MUTE_LAT clocks after T_IN: on the Cmod A7 2173 clocks after the
-- sample's out_tick. spdif_tx takes soft_mute's output registers at its next frame start
-- (sample_req = the out_tick clock), so the processing takes eq_periods() output periods,
-- 2 on the Cmod A7; the registers never change near an out_tick (assertion). The delay of
-- the path (D samples) comes on top. The tracker issues rd_valid on every out_tick, locked or
-- not, so the datapath delivers a (zero while muted) sample every period. While muted the
-- EQ's input is zero; its output goes on for the D samples and the filters' tails.
--
-- Peak meters: the largest |sample| at the EQ's input (at T_IN) and at its output (before
-- soft_mute) since the last pk_snap (rtl/common/peak_meter.vhd).
-- Channel status: consumer, PCM, copying permitted, 48 kHz, 24 bits.
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

use work.eq_pkg.all;
use work.eq_fir_pkg.all;
use work.asrc_coef_pkg.all;

entity eq_rx_asrc is
  generic (
    G_CLK_HZ    : natural := CLK_HZ_NOMINAL;
    G_OUT_DIV   : positive := OUT_DIV;  -- clocks per output sample (48 kHz)
    G_LANES     : positive := 1;        -- output bits per clock: 1, or 4 (serializer)
    -- asrc_track gear schedule (defaults = hardware; simulations may use a faster one)
    G_KP_LAST   : natural := 13;
    G_DWELL_OFS : natural := 2;
    G_LOCK_KP   : natural := 6;
    G_EQ_STAGE_LOG2 : positive := 5;    -- the EQ: 2^G biquads per channel,
    G_FIR_SEG_LOG2  : positive := 10;   -- FIR: 2^G taps per segment,
    G_FIR_SEGS      : positive := 8;    -- segments per channel,
    G_FIR_D         : natural  := 0     -- delay after a reset, samples
  );
  port (
    clk, rst     : in  std_logic;
    spdif_i      : in  std_logic;     -- asynchronous S/PDIF input pin
    spdif_o      : out std_logic;     -- S/PDIF output, 48 kHz (registered; G_LANES = 1)
    spdif_o4     : out std_logic_vector(G_LANES - 1 downto 0);  -- the same, G_LANES bits
                                      -- per clock, bit 0 first (registered)
    asrc_byp     : in  std_logic := '0';    -- resampler bypass, see above
    -- EQ commands (one-clock strobes, one at a time, none while eq_busy; eq_data held
    -- while eq_busy) and status
    eq_start     : in  std_logic := '0';
    eq_word      : in  std_logic := '0';
    eq_commit    : in  std_logic := '0';
    eq_set_tap   : in  std_logic := '0';
    eq_switch    : in  std_logic := '0';
    eq_fopen     : in  std_logic := '0';
    eq_fword     : in  std_logic := '0';
    eq_fseal     : in  std_logic := '0';
    eq_data      : in  std_logic_vector(31 downto 0) := (others => '0');
    eq_busy      : out std_logic;                 -- a word's CRC update runs
    eq_ok        : out std_logic;                 -- verdict, one clock after the strobe
    eq_bad       : out std_logic;
    eq_st        : out eq_status_t;
    eq_sat_node  : out std_logic;                 -- strobes: in this output sample a node in
    eq_sat_out   : out std_logic;                 -- use, the output saturated
    eq_late      : out std_logic;                 -- strobe: no new sample at T_IN
    pk_snap      : in  std_logic := '0';          -- peak meters: the window ends
    pk_in_a      : out unsigned(SAMPLE_W - 1 downto 0);
    pk_in_b      : out unsigned(SAMPLE_W - 1 downto 0);
    pk_out_a     : out unsigned(SAMPLE_W - 1 downto 0);
    pk_out_b     : out unsigned(SAMPLE_W - 1 downto 0);
    -- mute on request (soft_mute): strobe; mt_data bit 0 = mute, bits 7..4 = fade code
    mt_set       : in  std_logic := '0';
    mt_data      : in  std_logic_vector(31 downto 0) := (others => '0');
    mt_st_on     : out std_logic;                 -- the setting (on after a reset)
    mt_st_fade   : out std_logic;                 -- its fade runs
    mt_st_rst    : out std_logic;                 -- it is the reset's: no mt_set since
    -- output stream after the EQ and soft_mute (48 kHz; the EQ's input is zero while muted)
    out_valid    : out std_logic;
    out_a        : out sample_t;
    out_b        : out sample_t;
    -- timing strobes generated here
    out_tick     : out std_logic;     -- every G_OUT_DIV clocks
    ui_tick      : out std_logic;     -- a UI starts in this clock's bits (see above)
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

  constant UI_BITS : natural := G_LANES * G_OUT_DIV / 128;   -- output bits per UI
  -- the clock after an out_tick at which soft_mute's output changes
  constant OUT_POS : natural :=
    (EQ_T_IN + eq_lat(G_EQ_STAGE_LOG2, G_FIR_SEG_LOG2) + MUTE_LAT) mod G_OUT_DIV;

  -- Channel status bits 0..39 (bit k = cs bit k), IEC 60958-3 consumer:
  --   0 = 0 consumer, 1 = 0 PCM audio, 2 = 1 copying permitted, 3..5 = 000 no
  --   pre-emphasis, 8..15 = 0 general category, 24..27 = 0100 (bit 25) 48 kHz,
  --   32 = 1 max word length 24 bits, 33..35 = 101 -> 24 bits.
  constant CS_48K_24 : std_logic_vector(39 downto 0) :=
    (2 => '1', 25 => '1', 32 => '1', 33 => '1', 35 => '1', others => '0');

  signal tb_cnt    : time_t := (others => '0');
  signal div_cnt   : natural range 0 to G_OUT_DIV - 1 := 0;
  signal ui_rem    : natural range 0 to UI_BITS - 1 := 0;  -- bits from this clock's first
                                                           -- to the next UI start
  signal out_tk    : std_logic := '0';
  signal ui_tk     : std_logic := '0';
  signal ui_off    : natural range 0 to G_LANES - 1 := 0;

  -- transmitter and its lane packer
  signal tx_lvl    : std_logic;
  signal pk_tk     : std_logic := '0';
  signal pk_off    : natural range 0 to G_LANES - 1 := 0;
  signal pk_lvl    : std_logic := '0';
  signal pk_word   : std_logic_vector(G_LANES - 1 downto 0) := (others => '0');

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

  -- resampler bypass: the receiver's last frame, and the EQ's input
  signal rx_a      : sample_t := (others => '0');
  signal rx_b      : sample_t := (others => '0');
  signal ei_a      : sample_t;
  signal ei_b      : sample_t;
  signal t_in      : std_logic := '0';     -- T_IN: the EQ takes ei_a, ei_b
  signal dp_new    : std_logic := '0';     -- the datapath's sample came since the last T_IN
  signal late      : std_logic := '0';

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

  -- EQ output, and after soft_mute (registers, held between samples: the transmitter's
  -- input)
  signal eq_valid  : std_logic;
  signal eq_a      : sample_t;
  signal eq_b      : sample_t;
  signal mt_valid  : std_logic;
  signal mt_a      : sample_t;
  signal mt_b      : sample_t;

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
      out_tk  <= '0';
      ui_tk   <= '0';
      if div_cnt = 0 then
        out_tk <= '1';
      end if;
      t_in    <= '0';
      if div_cnt = EQ_T_IN then
        t_in <= '1';
      end if;
      if div_cnt = G_OUT_DIV - 1 then
        div_cnt <= 0;
      else
        div_cnt <= div_cnt + 1;
      end if;
      -- UI starts: one in this clock's bits if fewer than G_LANES bits remain to it
      if ui_rem < G_LANES then
        ui_tk  <= '1';
        ui_off <= ui_rem;
        ui_rem <= ui_rem + UI_BITS - G_LANES;
      else
        ui_rem <= ui_rem - G_LANES;
      end if;
      if rst = '1' then
        tb_cnt  <= (others => '0');
        div_cnt <= 0;
        ui_rem  <= 0;
        out_tk  <= '0';
        ui_tk   <= '0';
        t_in    <= '0';
      end if;
    end if;
  end process;

  -- A frame (128 UI) is a whole number of clocks, so every 128th UI starts at offset 0
  -- of the out_tick clock; at most one UI starts per clock.
  assert (G_LANES = 1 or G_LANES = 4) and (G_LANES * G_OUT_DIV) mod 128 = 0
         and UI_BITS > G_LANES
    report "eq_rx_asrc: G_LANES must be 1 or 4, G_LANES * G_OUT_DIV a multiple of 128"
    severity failure;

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
  -- The EQ's input at T_IN: the datapath's sample, or with the resampler bypass the frame
  -- received last
  ---------------------------------------------------------------------------
  p_byp : process (clk)
  begin
    if rising_edge(clk) then
      if fr_valid = '1' then
        rx_a <= fr_a;
        rx_b <= fr_b;
      end if;
    end if;
  end process;

  p_late : process (clk)
  begin
    if rising_edge(clk) then
      late <= '0';
      if t_in = '1' then
        dp_new <= '0';
        late   <= not (dp_new or dp_valid);
      elsif dp_valid = '1' then
        dp_new <= '1';
      end if;
      if rst = '1' then
        dp_new <= '0';
        late   <= '0';
      end if;
      assert late = '0' report "eq_rx_asrc: the resampler's sample came after T_IN" severity error;
    end if;
  end process;
  eq_late <= late;

  ei_a <= dp_a when asrc_byp = '0' else rx_a when mute = '0' else (others => '0');
  ei_b <= dp_b when asrc_byp = '0' else rx_b when mute = '0' else (others => '0');

  ---------------------------------------------------------------------------
  -- EQ
  ---------------------------------------------------------------------------
  u_eq : entity work.eq_block
    generic map (
      G_STAGE_LOG2 => G_EQ_STAGE_LOG2, G_FIR_SEG_LOG2 => G_FIR_SEG_LOG2,
      G_FIR_SEGS => G_FIR_SEGS, G_FIR_D => G_FIR_D)
    port map (
      clk => clk, rst => rst, start => eq_start, word => eq_word, commit => eq_commit,
      set_tap => eq_set_tap, switch => eq_switch, f_open => eq_fopen, f_word => eq_fword, f_seal => eq_fseal,
      data => eq_data, busy => eq_busy, ok => eq_ok, bad => eq_bad,
      in_valid => t_in, in_a => ei_a, in_b => ei_b,
      out_valid => eq_valid, out_a => eq_a, out_b => eq_b,
      sat_node => eq_sat_node, sat_out => eq_sat_out, st => eq_st);

  -- the period leaves room for the chain, and its output stays put around the ticks
  assert eq_gap(G_EQ_STAGE_LOG2, G_FIR_SEG_LOG2) <= G_OUT_DIV
         and OUT_POS >= 16 and OUT_POS <= G_OUT_DIV - 16
    report "eq_rx_asrc: the EQ does not fit into the output period" severity failure;

  u_pk_ia : entity work.peak_meter
    port map (clk => clk, snap => pk_snap, en => t_in, x => ei_a, peak => pk_in_a);
  u_pk_ib : entity work.peak_meter
    port map (clk => clk, snap => pk_snap, en => t_in, x => ei_b, peak => pk_in_b);
  u_pk_oa : entity work.peak_meter
    port map (clk => clk, snap => pk_snap, en => eq_valid, x => eq_a, peak => pk_out_a);
  u_pk_ob : entity work.peak_meter
    port map (clk => clk, snap => pk_snap, en => eq_valid, x => eq_b, peak => pk_out_b);

  u_mute : entity work.soft_mute
    port map (
      clk => clk, rst => rst, set => mt_set, data => mt_data,
      in_valid => eq_valid, in_a => eq_a, in_b => eq_b,
      out_valid => mt_valid, out_a => mt_a, out_b => mt_b,
      st_mute => mt_st_on, st_fade => mt_st_fade, st_rst => mt_st_rst);

  ---------------------------------------------------------------------------
  -- Transmitter (48 kHz, clocked by the same divider)
  ---------------------------------------------------------------------------
  u_tx : entity work.spdif_tx
    port map (
      clk => clk, rst => rst, ui_tick => ui_tk,
      sample_a => mt_a, sample_b => mt_b, sample_req => open,
      cs_bits => CS_48K_24, spdif_o => tx_lvl);

  -- Lane packer: spdif_tx's level changes on the clock after a ui_tick; pk_tk / pk_off
  -- are that tick and its offset one clock later, pk_lvl the level before the change.
  lanes1 : if G_LANES = 1 generate
    pk_word(0) <= tx_lvl;
  end generate;

  lanes4 : if G_LANES > 1 generate
    p_pack : process (clk)
    begin
      if rising_edge(clk) then
        pk_tk  <= ui_tk;
        pk_off <= ui_off;
        pk_lvl <= tx_lvl;
        for i in 0 to G_LANES - 1 loop
          if pk_tk = '1' and i < pk_off then
            pk_word(i) <= pk_lvl;
          else
            pk_word(i) <= tx_lvl;
          end if;
        end loop;
      end if;
    end process;
  end generate;

  spdif_o  <= tx_lvl;
  spdif_o4 <= pk_word;

  ---------------------------------------------------------------------------
  -- Outputs
  ---------------------------------------------------------------------------
  out_valid    <= mt_valid;
  out_a        <= mt_a;
  out_b        <= mt_b;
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
