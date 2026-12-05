-- End-to-end test of eq_rx_asrc: S/PDIF in -> rx -> ASRC -> EQ -> tx -> S/PDIF out.
--
-- EQ: during reset the testbench writes G_EQ_W0..4 into stage 0 and G_EQ_GAIN into
-- the gain word of both channels in bank 0 (defaults: identity, unity gain, i.e. the
-- EQ's start contents, so the output equals the ASRC's); bank 0, no bypass, no clear.
--
-- A testbench spdif_tx on its own clock (128 * fs * (1 + ppm), ui_tick = '1') sends
-- a -1 dBFS sine on each channel (A: 1000 Hz, B: 997 Hz, different phases; the
-- frequencies are in nominal-fs units, so a +ppm source raises them by ppm).
-- Source modes (G_SRC_MODE, after a mode switch G_SRC2_MODE):
--   0  PCM sines, channel status 0 (consumer, PCM)
--   1  non-audio: channel status bit 1 = 1, pseudo-random full-scale words (a
--      compressed bitstream as far as the receiver can tell)
--   2  IEC 61937-style bursts with channel status bit 1 = 0 (a non-compliant source):
--      Pa/Pb = F872/4E1F every 64 frames, then Pc/Pd, ~40 random words, zeros
-- The line goes through a channel model: duty-cycle distortion (rising edges delayed
-- by G_DCD_PS; negative = falling edges), uniform jitter +/- G_JIT_PS per edge, and
-- (glitch test) short inversions of the line.
-- The system runs at 98.304 MHz. Everything is logged; the analysis is the VUnit
-- post_check in vunit_cfg.py:
--   out.txt       one line per out_valid: a b mute mute_prev rx_locked track_locked phase
--                 nonaudio (mute / mute_prev = the system's mute at this and the
--                 previous clock)
--   spdif_o.txt   the system's spdif_o, one character per output UI, 128 per line
--
-- Tests (the generics choose rates and lengths):
--   tone         lock, then G_N_OUT outputs                          (phase 0)
--   unplug       lock, 96 outputs (phase 0); line dead for 1 ms (phase 1); line back,
--                relock, then G_N_OUT outputs (phase 2)
--   rate_change  lock at G_FS_HZ, 96 outputs (phase 0); the source switches to
--                G_FS2_HZ / G_PPM2 (phase 1); after relock G_N_OUT outputs (phase 2)
--   nonpcm       rx lock, then G_N_OUT outputs (phase 0): must stay muted
--   src_switch   rx lock + 400 outputs in G_SRC_MODE (phase 0); switch to G_SRC2_MODE
--                (phase 1) until locked and unmuted; then G_N_OUT outputs (phase 2)
--   glitch       lock, 200 outputs (phase 0); then G_N_GLITCH glitches of G_GLITCH_PS,
--                ~2.3 ms apart (phase k = after glitch k); G_N_OUT outputs after the last
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use ieee.math_real.all;
use std.textio.all;

library vunit_lib;
context vunit_lib.vunit_context;

library eq;
use eq.eq_pkg.all;

entity tb_eq_system is
  generic (
    runner_cfg  : string;
    output_path : string;
    G_FS_HZ     : natural := 48000;
    G_PPM       : integer := 0;
    G_FS2_HZ    : natural := 44100;   -- rate_change: second rate
    G_PPM2      : integer := 0;
    G_N_OUT     : natural := 1200;    -- outputs logged after the (last) lock
    G_SRC_MODE  : natural := 0;       -- source mode (see above)
    G_SRC2_MODE : natural := 0;       -- src_switch: mode after the switch
    G_DCD_PS    : integer := 0;       -- channel duty-cycle distortion
    G_JIT_PS    : natural := 0;       -- channel jitter, +/- per edge
    G_N_GLITCH  : natural := 4;       -- glitch test: number of glitches
    G_GLITCH_PS : natural := 20000;   -- glitch test: width of each glitch
    G_SEED      : positive := 7;
    -- asrc_track gear schedule (simulation: fast)
    G_KP_LAST   : natural := 10;
    G_DWELL_OFS : natural := 1;
    -- EQ stage 0 words (b0, b1, b2, -a1, -a2, Q3.29) and gain word (unity 2^20)
    G_EQ_W0     : integer := 2**29;
    G_EQ_W1     : integer := 0;
    G_EQ_W2     : integer := 0;
    G_EQ_W3     : integer := 0;
    G_EQ_W4     : integer := 0;
    G_EQ_GAIN   : integer := 2**20
  );
end entity;

architecture tb of tb_eq_system is
  constant CLK_HZ  : real := 98.304e6;
  constant T_CLK   : real := 1.0e15 / CLK_HZ;   -- fs
  constant AMP     : real := 10.0 ** (-1.0 / 20.0) * 8388607.0;
  constant F_A     : real := 1000.0;
  constant F_B     : real := 997.0;
  constant LOCK_TO : time := 25 ms;             -- lock timeout

  signal clk, clk_tx   : std_logic := '0';
  signal rst, rst_tx   : std_logic := '1';
  signal fs_nom        : real := real(G_FS_HZ);
  signal tx_freq       : real := 128.0 * real(G_FS_HZ) * (1.0 + real(G_PPM) * 1.0e-6);

  -- source
  signal tx_sa, tx_sb  : sample_t := (others => '0');
  signal tx_req        : std_logic;
  signal tx_out        : std_logic;
  signal line_on       : boolean := true;
  signal src_mode      : natural := G_SRC_MODE;
  signal src_cs        : std_logic_vector(39 downto 0) := (others => '0');
  signal line_src      : std_logic;
  signal line_ch       : std_logic := '0';
  signal glitch        : std_logic := '0';
  signal line_in       : std_logic;

  -- DUT
  signal spdif_o       : std_logic;
  signal out_valid     : std_logic;
  signal out_a, out_b  : sample_t;
  signal eq_cw_en      : std_logic := '0';
  signal eq_cw_addr    : unsigned(8 downto 0) := (others => '0');
  signal eq_cw_data    : std_logic_vector(31 downto 0) := (others => '0');
  signal out_tick      : std_logic;
  signal ui_tick       : std_logic;
  signal rx_locked     : std_logic;
  signal rate          : rate_t;
  signal track_locked  : std_logic;
  signal muted         : std_logic;
  signal nonaudio      : std_logic;

  -- logging
  signal phase         : natural := 0;
  signal n_out         : natural := 0;       -- out_valid count
  signal log_done      : boolean := false;

  function sl2i(s : std_logic) return integer is
  begin
    if s = '1' then return 1; else return 0; end if;
  end function;

begin

  ---------------------------------------------------------------------------
  -- Clocks (absolute edge times)
  ---------------------------------------------------------------------------
  p_clk : process
    variable k : real := 0.0;
  begin
    k := k + 1.0;
    wait for (1 fs * (k * T_CLK)) - now;
    clk <= '1';
    wait for (1 fs * ((k + 0.5) * T_CLK)) - now;
    clk <= '0';
  end process;

  -- The tx clock is generated by accumulating half periods (in fs) so a frequency
  -- change takes effect at the next edge.
  p_clk_tx : process
    variable t : real := 0.0;
  begin
    t := t + 0.5e15 / tx_freq;
    wait for (1 fs * t) - now;
    clk_tx <= not clk_tx;
  end process;

  ---------------------------------------------------------------------------
  -- Source: spdif_tx sending two sines
  ---------------------------------------------------------------------------
  u_src : entity eq.spdif_tx
    port map (
      clk => clk_tx, rst => rst_tx, ui_tick => '1',
      sample_a => tx_sa, sample_b => tx_sb, sample_req => tx_req,
      cs_bits => src_cs, spdif_o => tx_out);

  -- channel status: bit 1 = non-audio in mode 1 (spdif_tx takes it at the next block)
  src_cs <= (1 => '1', others => '0') when src_mode = 1 else (others => '0');

  p_src : process (clk_tx)
    variable ph_a : real := 0.3;
    variable ph_b : real := 1.3;
    variable lfsr : unsigned(31 downto 0) := x"1234_5678";
    variable fc   : natural := 0;
    variable rv   : sample_t;

    impure function rnd return sample_t is
    begin
      for i in 1 to 24 loop
        lfsr := lfsr(30 downto 0) & (lfsr(31) xor lfsr(21) xor lfsr(1) xor lfsr(0));
      end loop;
      return signed(lfsr(23 downto 0));
    end function;
  begin
    if rising_edge(clk_tx) then
      if rst_tx = '1' then
        tx_sa <= to_signed(integer(round(AMP * sin(ph_a))), 24);
        tx_sb <= to_signed(integer(round(AMP * sin(ph_b))), 24);
      elsif tx_req = '1' then
        ph_a := ph_a + MATH_2_PI * F_A / fs_nom;
        ph_b := ph_b + MATH_2_PI * F_B / fs_nom;
        if ph_a > MATH_2_PI then ph_a := ph_a - MATH_2_PI; end if;
        if ph_b > MATH_2_PI then ph_b := ph_b - MATH_2_PI; end if;
        fc := fc + 1;
        case src_mode is
          when 1 =>
            tx_sa <= rnd;
            tx_sb <= rnd;
          when 2 =>
            case fc mod 64 is
              when 0 =>                     -- Pa / Pb sync words (16-bit, MSB-aligned)
                tx_sa <= signed(std_logic_vector'(x"F872" & x"00"));
                tx_sb <= signed(std_logic_vector'(x"4E1F" & x"00"));
              when 1 =>                     -- Pc / Pd (AC-3, burst length)
                tx_sa <= signed(std_logic_vector'(x"0001" & x"00"));
                tx_sb <= signed(std_logic_vector'(x"0500" & x"00"));
              when 2 to 41 =>
                rv := rnd; tx_sa <= rv(23 downto 8) & x"00";
                rv := rnd; tx_sb <= rv(23 downto 8) & x"00";
              when others =>
                tx_sa <= (others => '0');
                tx_sb <= (others => '0');
            end case;
          when others =>
            tx_sa <= to_signed(integer(round(AMP * sin(ph_a))), 24);
            tx_sb <= to_signed(integer(round(AMP * sin(ph_b))), 24);
        end case;
      end if;
    end if;
  end process;

  line_src <= tx_out when line_on else '0';

  -- Channel: fixed delay, duty-cycle distortion and per-edge jitter; glitches on top.
  p_chan : process
    variable s1, s2 : positive := G_SEED;
    variable r      : real;
    variable d      : time;
    variable cur    : std_logic := '0';
  begin
    s2 := G_SEED + 17;
    loop
      wait on line_src;
      next when line_src = cur;
      cur := line_src;
      uniform(s1, s2, r);
      d := 30 ns + (1 fs * ((2.0 * r - 1.0) * real(G_JIT_PS) * 1000.0));
      if cur = '1' and G_DCD_PS > 0 then
        d := d + G_DCD_PS * 1 ps;
      elsif cur = '0' and G_DCD_PS < 0 then
        d := d - G_DCD_PS * 1 ps;
      end if;
      line_ch <= transport cur after d;
    end loop;
  end process;

  line_in <= line_ch xor glitch;

  ---------------------------------------------------------------------------
  -- DUT
  ---------------------------------------------------------------------------
  dut : entity eq.eq_rx_asrc
    generic map (G_KP_LAST => G_KP_LAST, G_DWELL_OFS => G_DWELL_OFS)
    port map (
      clk => clk, rst => rst, spdif_i => line_in, spdif_o => spdif_o,
      out_valid => out_valid, out_a => out_a, out_b => out_b,
      out_tick => out_tick, ui_tick => ui_tick,
      rx_locked => rx_locked, rate => rate, track_locked => track_locked, muted => muted,
      nonaudio => nonaudio,
      eq_cw_en => eq_cw_en, eq_cw_addr => eq_cw_addr, eq_cw_data => eq_cw_data);

  ---------------------------------------------------------------------------
  -- EQ load (during reset): stage 0 and the gain word of both channels, bank 0.
  -- Address = bank & ch & stage(4) & k(3).
  ---------------------------------------------------------------------------
  p_eq : process
    type words_t is array (0 to 5) of integer;
    constant W : words_t := (G_EQ_W0, G_EQ_W1, G_EQ_W2, G_EQ_W3, G_EQ_W4, G_EQ_GAIN);
  begin
    wait until rising_edge(clk);
    for ch in 0 to 1 loop
      for k in 0 to 5 loop
        eq_cw_en   <= '1';
        eq_cw_addr <= to_unsigned(ch * 128 + k, 9);
        eq_cw_data <= std_logic_vector(to_signed(W(k), 32));
        wait until rising_edge(clk);
      end loop;
    end loop;
    eq_cw_en <= '0';
    wait;
  end process;

  ---------------------------------------------------------------------------
  -- Loggers
  ---------------------------------------------------------------------------
  p_log : process (clk)
    file f_out     : text;
    file f_ui      : text;
    variable is_open : boolean := false;
    variable closed  : boolean := false;
    variable l     : line;
    variable mprev : std_logic := '1';
    variable uis   : string(1 to 128);
    variable nui   : natural := 0;
  begin
    if rising_edge(clk) then
      if not is_open and not closed then
        file_open(f_out, output_path & "out.txt", write_mode);
        file_open(f_ui, output_path & "spdif_o.txt", write_mode);
        is_open := true;
      end if;
      if not log_done and rst = '0' then
        if out_valid = '1' then
          write(l, to_integer(out_a)); write(l, ' ');
          write(l, to_integer(out_b)); write(l, ' ');
          write(l, sl2i(muted)); write(l, ' ');
          write(l, sl2i(mprev)); write(l, ' ');
          write(l, sl2i(rx_locked)); write(l, ' ');
          write(l, sl2i(track_locked)); write(l, ' ');
          write(l, phase); write(l, ' ');
          write(l, sl2i(nonaudio));
          writeline(f_out, l);
          n_out <= n_out + 1;
        end if;
        -- spdif_o changes only on ui_tick edges: its value before such an edge is the
        -- level of the previous UI.
        if ui_tick = '1' then
          nui := nui + 1;
          if spdif_o = '1' then uis(nui) := '1'; else uis(nui) := '0'; end if;
          if nui = 128 then
            write(l, uis);
            writeline(f_ui, l);
            nui := 0;
          end if;
        end if;
      end if;
      if log_done and is_open then
        file_close(f_out);
        file_close(f_ui);
        is_open := false;
        closed  := true;
      end if;
      mprev := muted;
    end if;
  end process;

  ---------------------------------------------------------------------------
  -- Test sequence
  ---------------------------------------------------------------------------
  p_main : process
    procedure wait_outputs(n : natural) is
      variable target : natural;
    begin
      target := n_out + n;
      while n_out < target loop
        wait until rising_edge(clk);
      end loop;
    end procedure;

    -- locked and unmuted (unmuting also needs the first channel-status block with
    -- bit 1 = 0: up to 192 + 40 frames, 7.3 ms at 32 kHz, after the rx lock)
    procedure wait_lock(what : string) is
    begin
      if not (rx_locked = '1' and track_locked = '1' and muted = '0') then
        wait until rx_locked = '1' and track_locked = '1' and muted = '0' for LOCK_TO;
      end if;
      check(rx_locked = '1' and track_locked = '1' and muted = '0',
            "no lock / unmute within " & to_string(LOCK_TO) & " " & what);
      info("locked " & what & " at " & to_string(now) & ", rate code " & to_string(to_integer(rate)));
    end procedure;
  begin
    test_runner_setup(runner, runner_cfg);
    rst    <= '1';
    rst_tx <= '1';
    wait for 1 us;
    wait until rising_edge(clk);
    rst <= '0';
    wait for 3.3 us;
    rst_tx <= '0';

    if run("tone") then
      wait_lock("(first)");
      wait_outputs(G_N_OUT);

    elsif run("unplug") then
      wait_lock("(first)");
      wait_outputs(96);
      phase   <= 1;
      line_on <= false;
      wait for 1 ms;
      check(rx_locked = '0', "rx still locked 1 ms after the line went dead");
      phase   <= 2;
      line_on <= true;
      wait_lock("(after replug)");
      wait_outputs(G_N_OUT);

    elsif run("rate_change") then
      wait_lock("(first rate)");
      wait_outputs(96);
      phase   <= 1;
      fs_nom  <= real(G_FS2_HZ);
      tx_freq <= 128.0 * real(G_FS2_HZ) * (1.0 + real(G_PPM2) * 1.0e-6);
      wait until rx_locked = '0' or track_locked = '0' for 2 ms;
      check(rx_locked = '0' or track_locked = '0', "no unlock after the rate change");
      wait_lock("(second rate)");
      phase   <= 2;
      wait_outputs(G_N_OUT);

    elsif run("nonpcm") then
      wait until rx_locked = '1' for LOCK_TO;
      check(rx_locked = '1', "rx: no lock");
      wait_outputs(G_N_OUT);
      check(rx_locked = '1', "rx lost lock");
      check(track_locked = '1', "tracker not locked (the mute must come from the non-PCM check)");
      check(muted = '1' and nonaudio = '1', "non-PCM input not muted");

    elsif run("src_switch") then
      wait until rx_locked = '1' for LOCK_TO;
      check(rx_locked = '1', "rx: no lock");
      wait_outputs(400);
      phase    <= 1;
      src_mode <= G_SRC2_MODE;
      wait until muted = '0' for 30 ms;
      check(muted = '0', "not unmuted after the switch to PCM");
      info("unmuted at " & to_string(now));
      phase    <= 2;
      wait_outputs(G_N_OUT);

    elsif run("glitch") then
      wait_lock("(first)");
      wait_outputs(200);
      for k in 1 to G_N_GLITCH loop
        phase  <= k;
        glitch <= '1';
        wait for G_GLITCH_PS * 1 ps;
        glitch <= '0';
        wait_outputs(110 + 3 * k);       -- vary the glitch position in the frame
      end loop;
      wait_outputs(G_N_OUT);
    end if;

    log_done <= true;
    wait until rising_edge(clk);
    wait until rising_edge(clk);
    test_runner_cleanup(runner);
  end process;

  test_runner_watchdog(runner, 100 ms);

end architecture;
