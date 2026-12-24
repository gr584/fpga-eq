-- S/PDIF (IEC 60958) receiver: oversampled biphase-mark decoder.
--
-- Pipeline (one clock per stage, all in the clk domain):
--   1. 2-FF synchronizer, edge detector, edge-to-edge interval counter (clocks),
--      silence timeout (no edge for ~4 UI at 32 kHz).
--   2. Interval classifier (two clocks): duty-cycle compensation (the skew is
--      subtracted from intervals at the high line level and added to low ones, see
--      "Duty-cycle skew" below), then 1, 2 or 3 UI (boundaries 0.5/1.5/2.5/3.5 UI)
--      or invalid.
--   3. Biphase / preamble decoder: Z/X/Y preambles (3,1,1,3 / 3,3,1,1 / 3,2,1,2,
--      either polarity), 28 data cells.  A subframe is complete when its 28th cell
--      ends, i.e. on the first edge of the next preamble.
--   4. Control: acquisition, UI tracking, lock, rate, frame assembly, channel status.
--
-- UI estimate (ui_q9 = UI in clocks * 512 = clocks per 4 frames):
--   * Acquisition: over a window of 256 edges, the largest sum of two consecutive
--     intervals = 6 UI (X preamble 3+3).  Pair sums cancel duty-cycle distortion
--     (rising edges skewed against falling edges).  ui_q9 = pair * 512 / 6.
--   * Decoding: every 4 good frames ui_q9 = clocks between channel-A preamble starts
--     4 frames apart (512 UI) - exact to 1/512 clock.  Preamble first edges always
--     have the same direction (even parity), so duty-cycle skew doesn't bias it.
--     The same measurement gives `rate` (+/-3 % windows around 4*G_CLK_HZ/fs).
--   A pair below 36 clocks (UI < 6 clocks, i.e. 176.4/192 kHz) is rejected: no lock.
--
-- Duty-cycle skew (optical receivers make high pulses longer or shorter than low ones:
-- PLR135 up to +/-25 ns = 31 % of a UI at 96 kHz, plus 15 ns jitter; the FCR684205R in
-- use is rated +/-20 ns and 10 ns):
--   * Acquisition: the largest pair (X preamble, 3 + 3 UI) has one high and one low
--     half; skew = (high - low) / 2 of that pair is the initial estimate.
--   * Decoding: every classified interval gives a measurement (interval - class * UI,
--     negated for low intervals); skew follows them with a first-order loop (1/64 per
--     interval).  It runs while decoding, locked or not.
--   With the intervals corrected, the margin is +/- 0.5 UI again, minus one clock of
--   quantization and the jitter: at 96 kHz (8 clocks per UI at 98.304 MHz) about +/- 1.5
--   clocks of edge jitter on top of any skew up to ~0.4 UI (a little less at the Cmod
--   A7's 90.625 MHz, 7.4 clocks per UI).
--
-- Lock: 17 consecutive good subframes (right preamble order and length, parity OK)
-- and two successive equal rate measurements.  Unlock: silence timeout; no complete
-- subframe within 255 edges; leaky error count (+4 per bad subframe, -1 per good)
-- reaching 16; the measured rate code changes; or a channel-A preamble arrives neither
-- 1 +/- 1/32 nor 1.5 .. 2.5 frame periods after the last frame (a rate change, caught
-- on its first frame; the last two cases relock without re-acquiring).
--
-- Timing (k = first clk edge after the pin edge):
--   frame_time  = value of timebase sampled at edge k+5 for the first edge of the
--                 frame's channel-A preamble (fixed offset, data independent).
--   frame_valid = registered at edge k+6 for the first edge of the NEXT frame's
--                 channel-A preamble, i.e. 128 UI + ~6.5 clocks after the edge that
--                 frame_time refers to.
--
-- parity_err / frame_err / cs_valid / frame_valid only pulse while locked.  A subframe
-- with a parity error repeats that channel's previous sample, V and U.
--
-- Concealment: a frame damaged by a coding violation (a glitch on the line) is not
-- dropped, because a missing frame_valid would make the frame_time sequence jump by
-- two periods and the ASRC tracker re-acquire (milliseconds of mute).  When the next
-- channel-A preamble is decoded 1.5 .. 2.5 frame periods after the last frame put
-- out, one substitute frame_valid is put out first (3 clocks after that preamble's
-- subframe completes, i.e. ~64 UI before the next regular one) with
--   frame_time = the midpoint between the last frame_time and the new preamble's,
--   sample_a/b = the channel received intact in the lost frame (parity OK), else the
--                previous sample (V/U likewise); block_start = 0.
-- A channel B whose A was lost (an "orphan") is used for this and counts neither as
-- good nor as an error.  Two or more consecutive lost frames are not concealed.
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use work.eq_pkg.all;

entity spdif_rx is
  generic (G_CLK_HZ : natural := CLK_HZ_NOMINAL);
  port (
    clk, rst    : in  std_logic;
    timebase    : in  time_t;
    spdif_i     : in  std_logic;                    -- asynchronous pin
    locked      : out std_logic;
    rate        : out rate_t;                       -- RATE_UNKNOWN unless locked and recognized
    frame_valid : out std_logic;                    -- strobe, one per received stereo frame
    frame_time  : out time_t;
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

architecture rtl of spdif_rx is

  function clog2(n : natural) return natural is
    variable r : natural := 0;
    variable v : natural := 1;
  begin
    while v < n loop
      v := v * 2;
      r := r + 1;
    end loop;
    return r;
  end function;

  -- Edge-silence timeout: ~4 UI at 32 kHz (96 clocks at the simulation default of
  -- 98.304 MHz, 89 at the Cmod A7's 90.625 MHz).
  constant C_TIMEOUT  : natural := (4 * G_CLK_HZ) / 4_096_000 + 1;
  constant IV_W       : natural := clog2(C_TIMEOUT + 1);          -- interval width
  -- Smallest acceptable 6-UI pair: UI = 6 clocks at 98.304 MHz, 36 clocks (33 at
  -- 90.625 MHz; a 96 kHz pair is 44, a 176.4 kHz pair 24 there).
  constant C_PAIR_MIN : natural := (6 * G_CLK_HZ) / 16_384_000;
  constant UQ_W       : natural := clog2((512 * C_TIMEOUT) / 3 + 1) + 1;  -- ui_q9 width
  constant TH_W       : natural := UQ_W;                          -- thresholds, clocks * 16

  constant C_LOCK_N   : natural := 16;   -- consecutive good subframes to lock
  constant C_ACQ_N    : natural := 255;  -- edges per acquisition window
  constant C_UNL_ERRS : natural := 15;   -- coding errors before re-acquiring (unlocked)

  -- Clocks per 4 frames (512 UI) at fs, and the +/-3 % window around it.
  function t_nom(fs : natural) return natural is
  begin
    return (4 * G_CLK_HZ + fs / 2) / fs;
  end function;
  function t_lo(fs : natural) return natural is
  begin
    return t_nom(fs) - (t_nom(fs) * 3) / 100;
  end function;
  function t_hi(fs : natural) return natural is
  begin
    return t_nom(fs) + (t_nom(fs) * 3) / 100;
  end function;

  -- Preamble types.
  subtype ptype_t is std_logic_vector(1 downto 0);
  constant P_Z : ptype_t := "01";
  constant P_X : ptype_t := "10";
  constant P_Y : ptype_t := "11";

  -- Stage 1
  signal sy      : std_logic_vector(2 downto 0) := (others => '0');
  signal cnt     : unsigned(IV_W - 1 downto 0) := (others => '0');
  signal los     : std_logic := '1';            -- no recent edge (interval invalid)
  signal los_p   : std_logic := '0';            -- strobe: silence timeout
  signal ev1     : std_logic := '0';
  signal iv1     : unsigned(IV_W - 1 downto 0) := (others => '0');
  signal lvl1    : std_logic := '0';            -- line level during iv1

  -- Stage 2
  constant SK_W  : natural := TH_W + 8;           -- skew accumulator, clocks * 1024
  signal th05, th15, th25, th35 : unsigned(TH_W - 1 downto 0) := (others => '1');
  signal ivc     : unsigned(TH_W - 1 downto 0) := (others => '0');  -- compensated interval
  signal ev1b, lvl1b : std_logic := '0';
  signal ivq1b   : unsigned(TH_W - 1 downto 0) := (others => '0');
  signal skew_r  : signed(TH_W + 1 downto 0) := (others => '0');
  signal ui1      : unsigned(TH_W - 1 downto 0);                       -- 1 UI, clocks * 16
  signal ui2, ui3 : unsigned(TH_W - 1 downto 0) := (others => '0');    -- 2, 3 UI
  signal c15, c25 : unsigned(UQ_W + 2 downto 0);        -- 1.5, 2.5 frame periods, clocks (wires)
  signal c_lo, c_hi : unsigned(UQ_W - 1 downto 0) := (others => '1');  -- (1 -/+ 1/32) periods
  signal ev2     : std_logic := '0';
  signal cls2    : unsigned(1 downto 0) := (others => '0');
  signal ivq2    : unsigned(TH_W - 1 downto 0) := (others => '0');
  signal lvl2    : std_logic := '0';
  -- duty-cycle skew (high intervals longer than nominal by skew, low ones shorter)
  signal skew_acc : signed(SK_W - 1 downto 0) := (others => '0');  -- clocks * 1024
  signal skew16   : signed(TH_W + 1 downto 0);                     -- clocks * 16
  signal sk_v     : std_logic := '0';
  signal sk_m     : signed(TH_W + 1 downto 0) := (others => '0');
  signal sk_s2    : std_logic := '0';
  signal sk_sum   : signed(SK_W - 1 downto 0) := (others => '0');
  signal sk_load  : std_logic := '0';
  signal sk_init  : signed(SK_W - 1 downto 0) := (others => '0');


  -- Stage 3
  type dstate_t is (S_SEARCH, S_P1, S_P2, S_P3, S_P4, S_DATA);
  signal dst     : dstate_t := S_SEARCH;
  signal ptype   : ptype_t := P_X;
  signal pst     : time_t := (others => '0');   -- start time of the current preamble
  signal last_te : time_t := (others => '0');   -- end time of the previous interval
  signal cells   : unsigned(4 downto 0) := (others => '0');
  signal half    : std_logic := '0';
  signal par     : std_logic := '0';
  signal sr      : std_logic_vector(27 downto 0) := (others => '0');
  signal sf_done : std_logic := '0';
  signal sf_type : ptype_t := P_X;
  signal sf_word : std_logic_vector(27 downto 0) := (others => '0');
  signal sf_par  : std_logic := '0';            -- '1' = parity OK
  signal sf_time : time_t := (others => '0');
  signal err3    : std_logic := '0';

  -- Stage 4
  type mode_t is (M_ACQ, M_CALC1, M_CALC2, M_CALC3, M_DEC);
  signal mode     : mode_t := M_ACQ;
  signal dec_run  : std_logic := '0';
  signal iv_prev  : unsigned(IV_W - 1 downto 0) := (others => '0');
  signal pmax     : unsigned(IV_W downto 0) := (others => '0');
  signal acq_n    : unsigned(7 downto 0) := (others => '0');
  signal calc_a   : unsigned(UQ_W + 1 downto 0) := (others => '0');
  signal calc_b   : unsigned(UQ_W + 1 downto 0) := (others => '0');
  signal ui_q9    : unsigned(UQ_W - 1 downto 0) := (others => '0');
  signal locked_i : std_logic := '0';
  signal rate_r   : rate_t := RATE_UNKNOWN;
  signal have_t   : std_logic := '0';
  signal good_n   : unsigned(4 downto 0) := (others => '0');
  signal bucket   : unsigned(4 downto 0) := (others => '0');
  signal unl_err  : unsigned(3 downto 0) := (others => '0');
  signal wd       : unsigned(7 downto 0) := (others => '0');
  signal exp_b    : std_logic := '0';
  signal a_word   : std_logic_vector(27 downto 0) := (others => '0');
  signal a_par    : std_logic := '0';
  signal a_time   : time_t := (others => '0');
  signal a_z      : std_logic := '0';
  signal meas_n   : unsigned(2 downto 0) := (others => '0');
  signal meas_t0  : time_t := (others => '0');
  signal m_dt     : time_t := (others => '0');            -- clocks per 4 frames
  signal m_tq     : unsigned(UQ_W - 1 downto 0) := (others => '0');
  signal m_tq2    : unsigned(UQ_W - 1 downto 0) := (others => '0');
  signal m_rc     : rate_t := RATE_UNKNOWN;
  signal m_p1, m_p2, m_p3 : std_logic := '0';
  signal blk_ok   : std_logic := '0';
  signal blk_idx  : unsigned(5 downto 0) := (others => '0');
  signal cs_ok    : std_logic := '0';
  signal cs_sr    : std_logic_vector(39 downto 0) := (others => '0');
  signal cs_pend  : std_logic := '0';
  -- acquisition: skew of the largest pair (high half - low half, clocks)
  signal lvl_prev : std_logic := '0';
  signal pdmax    : signed(IV_W + 1 downto 0) := (others => '0');
  -- concealment of a frame lost to a coding violation
  signal last_ft  : time_t := (others => '0');            -- time of the last frame out
  signal last_ok  : std_logic := '0';
  signal a_held   : std_logic := '0';    -- a_word: channel A of a frame whose B was lost
  signal orph     : std_logic := '0';    -- an error hit channel A: accept its orphan B
  signal ob_ok    : std_logic := '0';    -- ob_word: that orphan B (parity OK)
  signal ob_word  : std_logic_vector(25 downto 0) := (others => '0');
  signal cc_p     : std_logic := '0';    -- concealment candidate (A just decoded)
  signal cc_gap   : unsigned(UQ_W downto 0) := (others => '0');  -- its time - last_ft
                                         -- (mod 2^(UQ_W+1): gaps while locked are < 2^UQ_W)
  signal cc_q     : std_logic := '0';    -- decision ready (one clock after cc_p)
  signal cc_conc  : std_logic := '0';    -- gap 1.5 .. 2.5 periods: conceal one frame
  signal cc_bad   : std_logic := '0';    -- gap neither that nor 1 period +/- 1/32
  signal cc_a     : std_logic_vector(25 downto 0) := (others => '0');  -- U V sample
  signal cc_b     : std_logic_vector(25 downto 0) := (others => '0');

  -- Outputs
  signal o_fv     : std_logic := '0';
  signal o_ft     : time_t := (others => '0');
  signal o_sa     : sample_t := (others => '0');
  signal o_sb     : sample_t := (others => '0');
  signal o_va, o_vb, o_ua, o_ub : std_logic := '0';
  signal o_bs     : std_logic := '0';
  signal o_csv    : std_logic := '0';
  signal o_cs     : std_logic_vector(39 downto 0) := (others => '0');
  signal o_pe     : std_logic := '0';
  signal o_fe     : std_logic := '0';

begin

  locked      <= locked_i;
  rate        <= rate_r when locked_i = '1' else RATE_UNKNOWN;
  frame_valid <= o_fv;
  frame_time  <= o_ft;
  sample_a    <= o_sa;
  sample_b    <= o_sb;
  v_a         <= o_va;
  v_b         <= o_vb;
  u_a         <= o_ua;
  u_b         <= o_ub;
  block_start <= o_bs;
  cs_valid    <= o_csv;
  cs_bits     <= o_cs;
  parity_err  <= o_pe;
  frame_err   <= o_fe;

  ---------------------------------------------------------------------------
  -- Stage 1: synchronizer, edges, intervals, timeout
  ---------------------------------------------------------------------------
  p_edge : process (clk)
  begin
    if rising_edge(clk) then
      sy    <= sy(1 downto 0) & spdif_i;
      ev1   <= '0';
      los_p <= '0';
      if rst = '1' then
        cnt <= (others => '0');
        los <= '1';
      elsif sy(2) /= sy(1) then
        ev1    <= not los;
        iv1    <= cnt;
        lvl1   <= sy(2);                -- line level during the interval that just ended
        cnt    <= to_unsigned(1, IV_W);
        los    <= '0';
      elsif cnt < C_TIMEOUT then
        cnt <= cnt + 1;
      elsif los = '0' then
        los   <= '1';
        los_p <= '1';
      end if;
    end if;
  end process;

  ---------------------------------------------------------------------------
  -- Stage 2: classify interval against the current UI estimate
  ---------------------------------------------------------------------------
  p_class : process (clk)
    variable ivq : unsigned(TH_W - 1 downto 0);
    variable u3, u5, u7 : unsigned(UQ_W + 2 downto 0);
    variable vc  : signed(TH_W + 2 downto 0);
  begin
    if rising_edge(clk) then
      -- Thresholds in clocks * 16 at k/2 UI: k * ui_q9 / 64 for k = 1, 3, 5, 7.
      u3   := resize(ui_q9, UQ_W + 3) + shift_left(resize(ui_q9, UQ_W + 3), 1);
      u5   := resize(ui_q9, UQ_W + 3) + shift_left(resize(ui_q9, UQ_W + 3), 2);
      u7   := shift_left(resize(ui_q9, UQ_W + 3), 3) - resize(ui_q9, UQ_W + 3);
      th05 <= resize(shift_right(ui_q9, 6), TH_W);
      th15 <= resize(shift_right(u3, 6), TH_W);
      th25 <= resize(shift_right(u5, 6), TH_W);
      th35 <= resize(shift_right(u7, 6), TH_W);
      -- one frame period (ui_q9 / 4 clocks) -/+ 1/32
      c_lo <= resize(shift_right(ui_q9, 2), UQ_W) - resize(shift_right(ui_q9, 7), UQ_W);
      c_hi <= resize(shift_right(ui_q9, 2), UQ_W) + resize(shift_right(ui_q9, 7), UQ_W);
      skew_r <= skew16;
      ui2    <= th15 + th05;                        -- 2 UI, clocks * 16
      ui3    <= th25 + th05;                        -- 3 UI

      -- 2a: duty-cycle compensation.  High intervals are skew longer than nominal,
      -- low ones skew shorter: subtract / add it (saturated at 0 and full scale).
      ivq := shift_left(resize(iv1, TH_W), 4);
      if lvl1 = '1' then
        vc := signed(resize(ivq, TH_W + 3)) - resize(skew_r, TH_W + 3);
      else
        vc := signed(resize(ivq, TH_W + 3)) + resize(skew_r, TH_W + 3);
      end if;
      if vc < 0 then
        ivc <= (others => '0');
      elsif vc(TH_W + 2 downto TH_W) /= "000" then
        ivc <= (others => '1');
      else
        ivc <= unsigned(vc(TH_W - 1 downto 0));
      end if;
      ev1b  <= ev1;
      ivq1b <= ivq;
      lvl1b <= lvl1;

      -- 2b: classify the compensated interval
      ev2  <= ev1b;
      ivq2 <= ivq1b;
      lvl2 <= lvl1b;
      if ivc < th05 then
        cls2 <= "00";
      elsif ivc < th15 then
        cls2 <= "01";
      elsif ivc < th25 then
        cls2 <= "10";
      elsif ivc < th35 then
        cls2 <= "11";
      else
        cls2 <= "00";
      end if;
    end if;
  end process;

  ---------------------------------------------------------------------------
  -- Duty-cycle skew tracker (runs while decoding).  For every classified interval,
  -- m = (interval - class * UI) for a high interval, -(...) for a low one, i.e. the
  -- skew this interval shows; skew_acc follows it with a 1/64 first-order loop.
  -- Initial value from the acquisition (the X preamble's 3+3 UI pair has one high and
  -- one low half: their difference is twice the skew).
  ---------------------------------------------------------------------------
  p_skew : process (clk)
    variable cu : unsigned(TH_W - 1 downto 0);
    variable m  : signed(TH_W + 1 downto 0);
  begin
    if rising_edge(clk) then
      sk_v <= '0';
      if ev2 = '1' and dec_run = '1' and cls2 /= "00" then
        case cls2 is
          when "01"   => cu := ui1;
          when "10"   => cu := ui2;
          when others => cu := ui3;
        end case;
        m := signed(resize(ivq2, TH_W + 2)) - signed(resize(cu, TH_W + 2));
        if lvl2 = '0' then
          m := -m;
        end if;
        sk_m <= m;
        sk_v <= '1';
      end if;
      -- two pipeline steps (sum, then commit); updates are >= 6 clocks apart.
      -- No clamp needed: |m| < 2^(TH_W+1), so |skew_acc| < 2^(TH_W+7) < 2^(SK_W-1); a
      -- nonsense value (decoding garbage) ends in a re-acquisition, which reloads it.
      sk_s2  <= sk_v;
      sk_sum <= skew_acc + resize(sk_m, SK_W) - shift_right(skew_acc, 6);
      if sk_load = '1' then
        skew_acc <= sk_init;
      elsif sk_s2 = '1' then
        skew_acc <= sk_sum;
      end if;
      if rst = '1' then
        skew_acc <= (others => '0');
        sk_v     <= '0';
        sk_s2    <= '0';
      end if;
    end if;
  end process;

  skew16 <= resize(shift_right(skew_acc, 6), TH_W + 2);

  -- 1 UI in clocks * 16 from the thresholds (th05 = 0.5 UI); 2 and 3 UI: p_class
  ui1 <= shift_left(th05, 1);
  -- 1.5 and 2.5 frame periods (192 / 320 UI) in clocks = 8 * th15 / 8 * th25
  c15 <= shift_left(resize(th15, UQ_W + 3), 3);
  c25 <= shift_left(resize(th25, UQ_W + 3), 3);

  ---------------------------------------------------------------------------
  -- Stage 3: preamble and biphase-mark decoder
  -- A subframe is complete when its 28th cell ends.  That edge is the first edge
  -- of the next preamble, so completion time does not depend on the data.
  ---------------------------------------------------------------------------
  p_dec : process (clk)
    variable err     : boolean;
    variable restart : boolean;  -- class-3 interval: may start a preamble
    variable cell    : boolean;  -- a data cell ended with this interval
    variable b       : std_logic;
    variable w       : std_logic_vector(27 downto 0);
    variable p       : std_logic;
  begin
    if rising_edge(clk) then
      sf_done <= '0';
      err3    <= '0';
      -- Edge times: timebase now = (pin edge) + fixed pipeline delay.
      if ev2 = '1' then
        last_te <= timebase;
      end if;
      if rst = '1' or dec_run = '0' then
        dst <= S_SEARCH;
      elsif ev2 = '1' then
        err     := false;
        restart := cls2 = "11";
        cell    := false;
        b       := '0';
        case dst is
          when S_SEARCH =>
            if restart then
              dst <= S_P2;
              pst <= last_te;
            end if;

          when S_P1 =>                 -- first preamble interval (start time known)
            if restart then
              dst <= S_P2;
            else
              err := true;
            end if;

          when S_P2 =>
            dst <= S_P3;
            case cls2 is
              when "01"   => ptype <= P_Z;
              when "11"   => ptype <= P_X;
              when "10"   => ptype <= P_Y;
              when others => err := true;
            end case;
            restart := false;

          when S_P3 =>
            if cls2 = "01" then
              dst <= S_P4;
            else
              err := true;
            end if;

          when S_P4 =>
            if (ptype = P_Z and cls2 = "11") or (ptype = P_X and cls2 = "01") or
               (ptype = P_Y and cls2 = "10") then
              dst   <= S_DATA;
              cells <= (others => '0');
              half  <= '0';
              par   <= '0';
            else
              err := true;
            end if;

          when S_DATA =>
            case cls2 is
              when "01" =>
                if half = '0' then
                  half <= '1';
                else
                  half <= '0';
                  cell := true;
                  b    := '1';
                end if;
              when "10" =>
                if half = '1' then
                  err := true;
                else
                  cell := true;
                end if;
              when others =>
                err := true;
            end case;
        end case;

        if cell then
          w     := b & sr(27 downto 1);
          p     := par xor b;
          sr    <= w;
          par   <= p;
          cells <= cells + 1;
          if cells = 27 then
            sf_done <= '1';
            sf_type <= ptype;
            sf_word <= w;
            sf_par  <= not p;            -- even parity over slots 4..31
            sf_time <= pst;
            dst     <= S_P1;
            pst     <= timebase;         -- this edge starts the next preamble
          end if;
        end if;

        if err then
          err3 <= '1';
          if restart then          -- this 3-UI interval may be the next preamble
            dst <= S_P2;
            pst <= last_te;
          else
            dst <= S_SEARCH;
          end if;
        end if;
      end if;
    end if;
  end process;

  ---------------------------------------------------------------------------
  -- Stage 4: acquisition, lock, rate, frames, channel status
  ---------------------------------------------------------------------------
  p_ctl : process (clk)
    variable pair    : unsigned(IV_W downto 0);
    variable pm      : unsigned(IV_W downto 0);
    variable bad     : boolean;   -- structural problem (coding / order)
    variable good    : boolean;   -- complete subframe, right order, parity OK
    variable lose    : boolean;   -- drop lock and re-acquire
    variable unlock  : boolean;   -- drop lock, keep decoding
    variable is_a    : boolean;
    variable order_a : boolean;   -- channel A while channel B was expected
    variable skip    : boolean;   -- orphan channel B after an error in A: neither good nor bad
    variable pdiff   : signed(IV_W + 1 downto 0);
    variable g8      : unsigned(UQ_W + 2 downto 0);
    variable conc    : boolean;
    variable ft_c    : time_t;
  begin
    if rising_edge(clk) then
      o_fv  <= '0';
      o_csv <= '0';
      o_pe  <= '0';
      o_fe  <= '0';
      m_p1  <= '0';
      sk_load <= '0';

      bad     := false;
      order_a := false;
      good    := false;
      skip    := false;
      lose   := false;
      unlock := false;

      if rst = '1' then
        mode     <= M_ACQ;
        dec_run  <= '0';
        acq_n    <= (others => '0');
        pmax     <= (others => '0');
        iv_prev  <= (others => '0');
        locked_i <= '0';
        rate_r   <= RATE_UNKNOWN;
        have_t   <= '0';
        ui_q9    <= (others => '0');
        o_sa     <= (others => '0');
        o_sb     <= (others => '0');
        o_va     <= '0';
        o_vb     <= '0';
        o_ua     <= '0';
        o_ub     <= '0';
        o_bs     <= '0';
        o_cs     <= (others => '0');
        last_ok  <= '0';
        cc_p     <= '0';
        cc_q     <= '0';
        a_held   <= '0';
        orph     <= '0';
        ob_ok    <= '0';
      else
        -- Rate measurement pipeline: saturate, classify, then apply (in M_DEC).
        if m_dt(TIME_W - 1 downto UQ_W) /= 0 then
          m_tq <= (others => '1');
        else
          m_tq <= m_dt(UQ_W - 1 downto 0);
        end if;
        m_p2 <= m_p1;
        if m_tq >= t_lo(32_000) and m_tq <= t_hi(32_000) then
          m_rc <= RATE_32K;
        elsif m_tq >= t_lo(44_100) and m_tq <= t_hi(44_100) then
          m_rc <= RATE_44K1;
        elsif m_tq >= t_lo(48_000) and m_tq <= t_hi(48_000) then
          m_rc <= RATE_48K;
        elsif m_tq >= t_lo(88_200) and m_tq <= t_hi(88_200) then
          m_rc <= RATE_88K2;
        elsif m_tq >= t_lo(96_000) and m_tq <= t_hi(96_000) then
          m_rc <= RATE_96K;
        else
          m_rc <= RATE_UNKNOWN;
        end if;
        m_tq2 <= m_tq;
        m_p3  <= m_p2;

        case mode is
          -------------------------------------------------------------------
          when M_ACQ =>
            dec_run <= '0';
            if los = '1' then
              acq_n   <= (others => '0');
              pmax    <= (others => '0');
              iv_prev <= (others => '0');
            elsif ev1 = '1' then
              pair    := resize(iv_prev, IV_W + 1) + iv1;
              -- high half minus low half (consecutive intervals alternate in level)
              if lvl_prev = '1' then
                pdiff := signed(resize(iv_prev, IV_W + 2)) - signed(resize(iv1, IV_W + 2));
              else
                pdiff := signed(resize(iv1, IV_W + 2)) - signed(resize(iv_prev, IV_W + 2));
              end if;
              pm      := pmax;
              if pair > pm then
                pm    := pair;
                pdmax <= pdiff;
              end if;
              iv_prev  <= iv1;
              lvl_prev <= lvl1;
              acq_n   <= acq_n + 1;
              pmax    <= pm;
              if acq_n = C_ACQ_N then
                acq_n <= (others => '0');
                if pm >= C_PAIR_MIN then
                  mode <= M_CALC1;       -- pmax holds the window's largest pair
                else
                  pmax <= (others => '0');
                end if;
              end if;
            end if;

          when M_CALC1 =>
            -- ui_q9 = pair * 512 / 6 ~= pair * 341 / 4
            calc_a <= shift_left(resize(pmax, UQ_W + 2), 8) +
                      shift_left(resize(pmax, UQ_W + 2), 6) +
                      shift_left(resize(pmax, UQ_W + 2), 4);
            calc_b <= shift_left(resize(pmax, UQ_W + 2), 2) + resize(pmax, UQ_W + 2);
            mode   <= M_CALC2;

          when M_CALC2 =>
            calc_a <= calc_a + calc_b;
            mode   <= M_CALC3;

          when M_CALC3 =>
            pmax     <= (others => '0');
            ui_q9    <= resize(shift_right(calc_a, 2), UQ_W);
            mode     <= M_DEC;
            dec_run  <= '1';
            have_t   <= '0';
            good_n   <= (others => '0');
            unl_err  <= (others => '0');
            bucket   <= (others => '0');
            wd       <= (others => '0');
            exp_b    <= '0';
            meas_n   <= (others => '0');
            blk_ok   <= '0';
            cs_pend  <= '0';
            last_ok  <= '0';
            cc_p     <= '0';
            cc_q     <= '0';
            a_held   <= '0';
            orph     <= '0';
            ob_ok    <= '0';
            -- initial skew = (high - low) / 2 of the X-preamble pair, clocks * 1024
            sk_load  <= '1';
            sk_init  <= shift_left(resize(pdmax, SK_W), 9);

          -------------------------------------------------------------------
          when M_DEC =>
            -- Frame period check on every channel-A preamble (decoded in the previous
            -- clock), against the time of the last frame put out:
            --   1 period +/- 1/32: normal;
            --   1.5 .. 2.5 periods: exactly one frame was lost to a coding violation:
            --     put out a substitute for it now (the received half of it, else the
            --     previous samples), timed half way;
            --   anything else (the source changed its rate): unlock at once, so no
            --     frame goes out with a stale rate code (relock as after a rate change).
            cc_q <= cc_p;
            cc_p <= '0';
            if cc_p = '1' then
              g8 := resize(cc_gap, UQ_W + 3);               -- clocks
              conc    := g8 >= c15 and g8 < c25;
              cc_conc <= '0';
              cc_bad  <= '0';
              if conc then
                cc_conc <= '1';
              elsif cc_gap(UQ_W) = '1' or cc_gap(UQ_W - 1 downto 0) < c_lo or
                    cc_gap(UQ_W - 1 downto 0) > c_hi then
                cc_bad <= '1';
              end if;
            end if;
            if cc_q = '1' and locked_i = '1' then
              if cc_bad = '1' then
                unlock := true;
              end if;
              if cc_conc = '1' then
                o_fv    <= '1';
                ft_c    := last_ft + resize(shift_right(cc_gap, 1), TIME_W);
                o_ft    <= ft_c;
                last_ft <= ft_c;
                o_bs    <= '0';
                o_sa    <= signed(cc_a(23 downto 0));
                o_va    <= cc_a(24);
                o_ua    <= cc_a(25);
                o_sb    <= signed(cc_b(23 downto 0));
                o_vb    <= cc_b(24);
                o_ub    <= cc_b(25);
              end if;
            end if;
            if sf_done = '1' then
              orph <= '0';
            end if;

            if ev2 = '1' then
              if wd = 255 then
                bad  := true;
                lose := true;          -- no complete subframe for ~4 subframes
              else
                wd <= wd + 1;
              end if;
            end if;

            if err3 = '1' then
              bad := true;
            end if;

            if m_p3 = '1' then
              ui_q9  <= m_tq2;
              have_t <= '1';
              rate_r <= m_rc;
              if m_rc /= rate_r then
                unlock := true;
              end if;
            end if;

            if sf_done = '1' then
              is_a := sf_type /= P_Y;
              if is_a then
                -- concealment candidate: decided next clock from the gap to last_ft.
                -- Channel A of the lost frame = a_word if it was received (its B was
                -- lost: a_held, or exp_b in the order_a case) with good parity.
                cc_p   <= locked_i and last_ok;
                cc_gap <= sf_time(UQ_W downto 0) - last_ft(UQ_W downto 0);
                if (a_held = '1' or exp_b = '1') and a_par = '1' then
                  cc_a <= a_word(25 downto 0);
                else
                  cc_a <= std_logic_vector'(o_ua & o_va & std_logic_vector(o_sa));
                end if;
                if ob_ok = '1' then
                  cc_b <= ob_word;
                else
                  cc_b <= std_logic_vector'(o_ub & o_vb & std_logic_vector(o_sb));
                end if;
                a_held <= '0';
                ob_ok  <= '0';
                if exp_b = '1' then
                  bad     := true;     -- previous frame had no channel B,
                  order_a := true;     -- but this A still starts a new frame
                else
                  wd <= (others => '0');
                  good := sf_par = '1';
                end if;
                exp_b  <= '1';
                a_word <= sf_word;
                a_par  <= sf_par;
                a_time <= sf_time;
                if sf_type = P_Z then
                  a_z <= '1';
                else
                  a_z <= '0';
                end if;
                if sf_par = '0' and locked_i = '1' then
                  o_pe <= '1';
                end if;

                -- UI / rate measurement over 4 consecutive frames.
                if exp_b = '1' or meas_n = 0 then
                  meas_n  <= to_unsigned(1, 3);
                  meas_t0 <= sf_time;
                elsif meas_n = 4 then
                  m_dt    <= sf_time - meas_t0;   -- applied 3 clocks later
                  m_p1    <= '1';
                  meas_n  <= to_unsigned(1, 3);
                  meas_t0 <= sf_time;
                else
                  meas_n <= meas_n + 1;
                end if;

                -- Channel status: bits 0..39 of channel A from the Z frame on.
                if exp_b = '1' then
                  blk_ok <= '0';
                elsif sf_type = P_Z then
                  blk_ok  <= '1';
                  blk_idx <= to_unsigned(1, 6);
                  cs_ok   <= sf_par;
                  cs_sr   <= sf_word(26) & cs_sr(39 downto 1);
                  cs_pend <= '0';
                elsif blk_ok = '1' and blk_idx < 40 then
                  blk_idx <= blk_idx + 1;
                  cs_sr   <= sf_word(26) & cs_sr(39 downto 1);
                  cs_ok   <= cs_ok and sf_par;
                  if blk_idx = 39 then
                    cs_pend <= cs_ok and sf_par;
                  end if;
                end if;

              else  -- channel B
                if exp_b = '0' and orph = '1' then
                  -- channel B of a frame whose A was lost: keep it for the concealment
                  skip    := true;
                  ob_ok   <= sf_par;
                  ob_word <= sf_word(25 downto 0);
                elsif exp_b = '0' then
                  bad := true;
                else
                  wd   <= (others => '0');
                  good := sf_par = '1';
                  if sf_par = '0' and locked_i = '1' then
                    o_pe <= '1';
                  end if;
                  if locked_i = '1' then
                    o_fv    <= '1';
                    o_ft    <= a_time;
                    o_bs    <= a_z;
                    last_ft <= a_time;
                    last_ok <= '1';
                    if a_par = '1' then
                      o_sa <= signed(a_word(23 downto 0));
                      o_va <= a_word(24);
                      o_ua <= a_word(25);
                    end if;
                    if sf_par = '1' then
                      o_sb <= signed(sf_word(23 downto 0));
                      o_vb <= sf_word(24);
                      o_ub <= sf_word(25);
                    end if;
                    if cs_pend = '1' then
                      o_csv <= '1';
                      o_cs  <= cs_sr;
                    end if;
                  end if;
                  cs_pend <= '0';
                end if;
                exp_b <= '0';
              end if;
            end if;

            if bad and not order_a then
              exp_b   <= '0';
              meas_n  <= (others => '0');
              blk_ok  <= '0';
              cs_pend <= '0';
              if exp_b = '1' then
                a_held <= '1';         -- channel A received, its B lost
              elsif sf_done = '0' then
                orph   <= '1';         -- error while expecting A: its B will be orphaned
              end if;
            end if;
            if locked_i = '0' then
              last_ok <= '0';
            end if;

            -- Lock bookkeeping.
            if locked_i = '1' then
              if bad then
                o_fe <= '1';
              end if;
              if bad or (sf_done = '1' and not good and not skip) then
                if bucket >= 12 then
                  lose := true;
                else
                  bucket <= bucket + 4;
                end if;
              elsif good and bucket /= 0 then
                bucket <= bucket - 1;
              end if;
              if unlock then
                locked_i <= '0';
                have_t   <= '0';
                good_n   <= (others => '0');
              end if;
            else
              if bad then
                good_n <= (others => '0');
                if unl_err = C_UNL_ERRS then
                  lose := true;
                else
                  unl_err <= unl_err + 1;
                end if;
              elsif sf_done = '1' and not skip then
                if not good then
                  good_n <= (others => '0');
                elsif good_n < C_LOCK_N then
                  good_n <= good_n + 1;
                elsif have_t = '1' and not unlock then
                  locked_i <= '1';
                  bucket   <= (others => '0');
                end if;
              end if;
              if unlock then
                have_t <= '0';
                good_n <= (others => '0');
              end if;
            end if;

            if lose then
              mode     <= M_ACQ;
              dec_run  <= '0';
              locked_i <= '0';
              acq_n    <= (others => '0');
              pmax     <= (others => '0');
              iv_prev  <= (others => '0');
            end if;
        end case;

        -- Silence: drop everything, re-acquire.
        if los_p = '1' then
          mode     <= M_ACQ;
          dec_run  <= '0';
          locked_i <= '0';
          acq_n    <= (others => '0');
          pmax     <= (others => '0');
          iv_prev  <= (others => '0');
        end if;
      end if;
    end if;
  end process;

end architecture;
