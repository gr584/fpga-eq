-- Testbench for asrc_track.
--
-- An ideal source at G_FS * (1 + G_PPM_M/1e9) produces samples; timestamps are
-- the true sample times rounded to the clock (+ optional Gaussian jitter);
-- s_valid comes G_LATENCY clocks after the sample. out_tick every OUT_DIV
-- clocks. The ideal read position p(t_o) - G_DELAY is computed in real
-- arithmetic and compared with rd_idx + rd_frac/2^24 whenever locked = '1'.
--
-- Times are counted in clock edges: rising edge c (c >= 1) is at 10c - 5 ns and
-- the DUT sees timebase = TB0 + c there; a sample with true time t (edges) gets
-- s_time = TB0 + round(t). Stimulus changes happen on falling edges, and the
-- stimulus process sleeps between events (simulation speed; timebase is only
-- correct on stimulus edges, which include every out_tick edge).
--
-- Scenarios (VUnit test names): track, enable_toggle, rate_step, dropout,
-- phase_jump, idx_skip. Every run writes events.txt (inputs by edge) and rd.txt (every
-- rd_valid) to output_path; the VUnit post_check replays them through
-- model/track_model.py and requires bit-exact agreement.
--
-- Generics are integers because GHDL cannot override real generics.
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use ieee.math_real.all;
use std.textio.all;

library vunit_lib;
context vunit_lib.vunit_context;

use work.eq_pkg.all;

entity tb_asrc_track is
  generic (
    runner_cfg    : string;
    output_path   : string;
    G_FS          : positive := 48000;   -- source rate, Hz
    G_PPM_M       : integer  := 0;       -- source offset, ppm * 1000
    G_JITTER_PS   : natural  := 2000;    -- RMS source jitter
    G_TB0_WRAP    : natural  := 0;       -- > 0: timebase starts this many clocks before 2^32
    G_DUR_US      : positive := 60000;
    G_LATENCY     : natural  := 300;     -- s_valid delay after the sample time (clocks)
    G_SEED        : positive := 1;
    G_EVENT_US    : natural  := 30000;   -- disturbance time (enable_toggle .. phase_jump)
    G_OFF_US      : natural  := 1000;    -- enable_toggle: enable low this long
    G_STEP_PPM_M  : integer  := 500000;  -- rate_step: new source offset, ppm * 1000
    G_DROP_N      : natural  := 40;      -- dropout: samples not delivered
    G_JUMP        : integer  := 2000;    -- phase_jump: timestamps jump by this (clocks)
    G_SKIP        : natural  := 5;       -- idx_skip: s_idx jumps ahead by this (buffer restart)
    G_RMS_FROM_US : integer  := -1;      -- RMS window start (< 0: last quarter of the run)
    G_RMS_MAX_PS  : natural  := 0;       -- > 0: require steady-state RMS error below this
    -- DUT generics (simulation may shorten the gear schedule)
    G_KP_LAST     : natural  := 13;
    G_DWELL_OFS   : natural  := 2;
    G_LOCK_KP     : natural  := 6
  );
end entity;

architecture tb of tb_asrc_track is

  constant CLK_HZ     : real    := real(CLK_HZ_NOMINAL);
  constant T_CLK      : time    := 10 ns;
  constant DELAY      : natural := 40;
  constant MARGIN     : natural := 26;
  constant L_DIV      : natural := 33;
  constant TICK_PHASE : natural := 5;
  constant LOCK_MAX   : real    := 30.0e-3 * CLK_HZ;   -- edges
  constant EN_ON      : integer := 1000;
  constant NEVER      : integer := 1_000_000_000;   -- "no such edge" (no overflow in sums)

  function u32(x : real) return unsigned is
    variable hi, lo : integer;
  begin
    hi := integer(floor(x / 65536.0));
    lo := integer(x - real(hi) * 65536.0);
    return to_unsigned(hi mod 65536, 16) & to_unsigned(lo, 16);
  end function;

  function tb0_value return unsigned is
  begin
    if G_TB0_WRAP > 0 then
      return u32(4294967296.0 - real(G_TB0_WRAP));
    end if;
    return to_unsigned(0, 32);
  end function;

  function wrap256(x : real) return real is
  begin
    return x - 256.0 * floor((x + 128.0) / 256.0);
  end function;

  constant TB0     : unsigned(31 downto 0) := tb0_value;
  constant N_CYC   : integer := integer(real(G_DUR_US) * 1.0e-6 * CLK_HZ);
  constant EV_EDGE : integer := integer(real(G_EVENT_US) * 1.0e-6 * CLK_HZ);
  constant PER     : real    := CLK_HZ / (real(G_FS) * (1.0 + real(G_PPM_M) * 1.0e-9));
  constant PER2    : real    := CLK_HZ / (real(G_FS) * (1.0 + real(G_STEP_PPM_M) * 1.0e-9));

  type scen_t is (SC_TRACK, SC_ENABLE, SC_STEP, SC_DROP, SC_JUMP, SC_SKIP);

  signal clk      : std_logic := '0';
  signal rst      : std_logic := '1';
  signal timebase : time_t := TB0 + 1;
  signal enable   : std_logic := '0';
  signal s_valid  : std_logic := '0';
  signal s_time   : time_t := (others => '0');
  signal s_idx    : idx_t := (others => '0');
  signal out_tick : std_logic := '0';
  signal rd_valid : std_logic;
  signal rd_idx   : idx_t;
  signal rd_frac  : frac_t;
  signal locked   : std_logic;
  signal period   : unsigned(31 downto 0);
  signal stop_clk : boolean := false;

  -- main -> monitor
  signal scen_s      : scen_t := SC_TRACK;
  signal tick_edge_s : integer := -1000;
  signal ideal_s     : real := 0.0;
  signal skip_s      : boolean := false;
  signal newest_s    : integer := -1;
  signal n_deliv_s   : integer := 0;
  signal ref_edge_s  : integer := EN_ON;
  signal gap_end_s   : integer := NEVER;
  signal en_off_s    : integer := NEVER;
  signal finish      : boolean := false;
  -- monitor -> main
  signal mon_done    : boolean := false;

begin

  clk <= not clk after T_CLK / 2 when not stop_clk;

  dut : entity work.asrc_track
    generic map (
      G_DELAY => DELAY, G_KP_LAST => G_KP_LAST, G_DWELL_OFS => G_DWELL_OFS,
      G_LOCK_KP => G_LOCK_KP, G_MARGIN => MARGIN)
    port map (
      clk => clk, rst => rst, timebase => timebase, enable => enable,
      s_valid => s_valid, s_time => s_time, s_idx => s_idx, out_tick => out_tick,
      rd_valid => rd_valid, rd_idx => rd_idx, rd_frac => rd_frac,
      locked => locked, period => period);

  ------------------------------------------------------------------ stimulus
  main : process
    variable scen     : scen_t := SC_TRACK;
    file fout         : text;
    variable ln       : line;
    variable k_ev     : integer := NEVER;   -- first sample affected by the event
    variable t_ev     : real := 1.0e30;            -- its true time (before a jump)
    constant T_FIRST  : real := 2000.25;
    variable k        : integer := 0;
    variable t_k      : real;
    variable sv_edge  : integer;
    variable st_k     : integer;
    variable s1, s2   : positive := 1;
    variable u1, u2   : real;
    variable n_deliv  : integer := 0;
    variable next_tick : integer;
    variable en_ev    : integer;   -- next enable change edge
    variable en_lvl   : std_logic;
    variable en_back  : integer := NEVER;
    variable en_off   : integer := NEVER;
    variable gap_seen : boolean := false;
    variable x        : integer;
    variable idx_k    : integer;
    variable cur      : integer := 0;   -- now = falling edge after rising edge cur

    impure function true_time(kk : integer) return real is
    begin
      if scen = SC_STEP and kk >= k_ev then
        return t_ev + real(kk - k_ev) * PER2;
      elsif scen = SC_JUMP and kk >= k_ev then
        return T_FIRST + real(kk) * PER + real(G_JUMP);
      else
        return T_FIRST + real(kk) * PER;
      end if;
    end function;

    impure function true_pos(c : real) return real is
    begin
      if scen = SC_STEP and c >= t_ev then
        return real(k_ev) + (c - t_ev) / PER2;
      elsif scen = SC_JUMP and c >= t_ev then
        return (c - real(G_JUMP) - T_FIRST) / PER;
      elsif scen = SC_SKIP and c >= t_ev then
        return (c - T_FIRST) / PER + real(G_SKIP);
      else
        return (c - T_FIRST) / PER;
      end if;
    end function;

    procedure next_sample is
      variable g : real;
    begin
      loop
        t_k := true_time(k);
        g := 0.0;
        if G_JITTER_PS > 0 then
          uniform(s1, s2, u1);
          uniform(s1, s2, u2);
          g := sqrt(-2.0 * log(u1 + 1.0e-300)) * cos(MATH_2_PI * u2) * real(G_JITTER_PS) * 1.0e-12 * CLK_HZ;
        end if;
        st_k    := integer(floor(t_k + g + 0.5));
        sv_edge := integer(ceil(t_k)) + G_LATENCY;
        exit when not (scen = SC_DROP and k >= k_ev and k < k_ev + G_DROP_N);
        k := k + 1;
      end loop;
    end procedure;

    procedure log_line(s : string) is
    begin
      write(ln, s);
      writeline(fout, ln);
    end procedure;

    function min2(a, b : integer) return integer is
    begin
      if a < b then return a; else return b; end if;
    end function;

  begin
    test_runner_setup(runner, runner_cfg);
    while test_suite loop
      if run("track") then
        scen := SC_TRACK;
      elsif run("enable_toggle") then
        scen := SC_ENABLE;
      elsif run("rate_step") then
        scen := SC_STEP;
      elsif run("dropout") then
        scen := SC_DROP;
      elsif run("phase_jump") then
        scen := SC_JUMP;
      elsif run("idx_skip") then
        scen := SC_SKIP;
      end if;
      scen_s <= scen;

      file_open(fout, output_path & "events.txt", write_mode);
      s1 := G_SEED;
      s2 := G_SEED + 7;
      if scen = SC_STEP or scen = SC_DROP or scen = SC_JUMP or scen = SC_SKIP then
        k_ev := integer(ceil((real(EV_EDGE) - T_FIRST) / PER));
        t_ev := T_FIRST + real(k_ev) * PER;
      end if;
      if scen = SC_ENABLE then
        en_off  := EV_EDGE;
        en_back := EV_EDGE + integer(real(G_OFF_US) * 1.0e-6 * CLK_HZ);
        en_off_s <= en_off;
      end if;
      info("scenario " & scen_t'image(scen) & ": fs=" & integer'image(G_FS) & " ppm*1000="
           & integer'image(G_PPM_M) & " jitter_ps=" & integer'image(G_JITTER_PS) & " tb0=" & to_hstring(TB0)
           & " period=" & real'image(PER) & " clocks");
      next_sample;
      next_tick := TICK_PHASE + OUT_DIV;
      en_ev  := EN_ON;
      en_lvl := '1';

      loop
        x := min2(min2(next_tick, sv_edge), min2(en_ev, N_CYC));
        exit when x >= N_CYC;
        -- stimulus for rising edge x is applied at the falling edge before it
        wait for (x - 1 - cur) * T_CLK;
        cur := x - 1;
        if x >= 6 then rst <= '0'; end if;
        -- timebase value of edge x. It is only written on stimulus edges: a per-clock
        -- 32-bit counter costs ~4 us/clock in GHDL (mcode), and asrc_track reads
        -- timebase only at the out_tick edge (its position snapshot).
        timebase <= TB0 + to_unsigned(x, 32);

        if x = en_ev then
          enable <= en_lvl;
          log_line("E " & integer'image(x) & " " & std_logic'image(en_lvl)(2));
          if en_lvl = '1' then
            ref_edge_s <= x;
          end if;
          if en_lvl = '1' and en_off /= NEVER and x < en_off then
            en_ev  := en_off;
            en_lvl := '0';
          elsif en_lvl = '0' then
            en_ev  := en_back;
            en_lvl := '1';
          else
            en_ev := NEVER;
          end if;
        end if;

        if x = next_tick then
          out_tick    <= '1';
          tick_edge_s <= x;
          ideal_s     <= true_pos(real(x)) - real(DELAY);
          skip_s      <= (scen = SC_JUMP or scen = SC_SKIP) and real(x) >= t_ev - 2.0 * PER
                         and real(x) <= t_ev + 3.0 * PER + real(G_LATENCY) + 200.0;
          log_line("O " & integer'image(x) & " " & to_hstring(TB0 + to_unsigned(x, 32)));
          next_tick := next_tick + OUT_DIV;
        end if;

        if x = sv_edge then
          s_valid <= '1';
          s_time  <= TB0 + to_unsigned(st_k, 32);
          idx_k   := k mod 256;
          if scen = SC_SKIP and k >= k_ev then
            idx_k := (k + G_SKIP) mod 256;
          end if;
          s_idx   <= to_unsigned(idx_k, 8);
          log_line("S " & integer'image(x) & " " & to_hstring(TB0 + to_unsigned(st_k, 32))
                   & " " & integer'image(idx_k));
          n_deliv   := n_deliv + 1;
          n_deliv_s <= n_deliv;
          newest_s  <= idx_k;
          if (scen = SC_DROP or scen = SC_JUMP or scen = SC_SKIP) and k >= k_ev and not gap_seen then
            gap_seen   := true;
            gap_end_s  <= x;
            ref_edge_s <= x;     -- relock is timed from the first sample after the disturbance
          end if;
          if scen = SC_STEP and k = k_ev then
            ref_edge_s <= x;
          end if;
          k := k + 1;
          next_sample;
        end if;

        -- strobes last one clock: clear them at the next falling edge
        wait for T_CLK;
        cur := x;
        s_valid  <= '0';
        out_tick <= '0';
      end loop;
      wait for (N_CYC - cur) * T_CLK;
      file_close(fout);
      finish <= true;
      wait until mon_done;
    end loop;
    stop_clk <= true;
    test_runner_cleanup(runner);
  end process;

  ------------------------------------------------------------------ checker
  monitor : process
    file fr           : text;
    variable ln       : line;
    variable edge     : integer;
    variable est, err : real;
    variable max_err  : real := 0.0;
    variable n_chk    : integer := 0;
    variable rms_from : integer;
    variable sum, sum2 : real := 0.0;
    variable n_rms    : integer := 0;
    variable mean, rms : real;
    variable lock_prev : std_logic := '0';
    variable n_lock_rise, n_unlock : integer := 0;
    variable unlock_in_gap : boolean := false;
    variable worst_lock : real := 0.0;
    variable dist     : integer;
    variable n_dist_bad : integer := 0;
    variable dt_lock  : real;
  begin
    file_open(fr, output_path & "rd.txt", write_mode);
    if G_RMS_FROM_US < 0 then
      rms_from := (3 * N_CYC) / 4;
    else
      rms_from := integer(real(G_RMS_FROM_US) * 1.0e-6 * CLK_HZ);
    end if;
    loop
      wait on rd_valid, locked, finish;
      exit when finish;
      wait for 1 ns;                              -- let every output of this edge settle
      edge := (now - 1 ns + T_CLK / 2) / T_CLK;   -- rising edge number

      if locked /= lock_prev then
        dt_lock := real(edge - ref_edge_s);
        if locked = '1' then
          n_lock_rise := n_lock_rise + 1;
          info("locked at " & real'image(real(edge) / CLK_HZ * 1.0e3) & " ms, "
               & real'image(dt_lock / CLK_HZ * 1.0e3) & " ms after the reference event");
          if dt_lock > worst_lock then worst_lock := dt_lock; end if;
          check(dt_lock <= LOCK_MAX, "lock within 30 ms");
        else
          n_unlock := n_unlock + 1;
          info("unlocked at " & real'image(real(edge) / CLK_HZ * 1.0e3) & " ms");
          if scen_s = SC_DROP and edge > EV_EDGE and edge < gap_end_s then
            unlock_in_gap := true;
          end if;
          if scen_s = SC_ENABLE and edge >= en_off_s and edge < en_off_s + 3 then
            unlock_in_gap := true;
          end if;
        end if;
        lock_prev := locked;
      end if;

      if rd_valid = '1' then
        check_equal(edge - tick_edge_s, L_DIV, "rd_valid latency after out_tick");
        write(ln, integer'image(edge) & " " & integer'image(to_integer(rd_idx))
              & " " & integer'image(to_integer(rd_frac)) & " " & std_logic'image(locked)(2)
              & " " & integer'image(to_integer(period)));
        writeline(fr, ln);
        if n_deliv_s > 300 and not (scen_s = SC_SKIP and skip_s) then
          dist := (newest_s - to_integer(rd_idx)) mod 256;
          if dist < MARGIN or dist > DELAY + 1 then
            n_dist_bad := n_dist_bad + 1;
          end if;
        end if;
        if locked = '1' and not skip_s then
          est := real(to_integer(rd_idx)) + real(to_integer(rd_frac)) / 2.0**24;
          err := wrap256(est - ideal_s);
          n_chk := n_chk + 1;
          if abs(err) > max_err then max_err := abs(err); end if;
          if abs(err) >= 0.01 then
            error("position error " & real'image(err) & " samples at edge " & integer'image(edge));
          end if;
          if tick_edge_s >= rms_from then
            sum  := sum + err;
            sum2 := sum2 + err * err;
            n_rms := n_rms + 1;
          end if;
        end if;
      end if;
    end loop;

    file_close(fr);
    if n_rms > 1 then
      mean := sum / real(n_rms);
      rms  := sqrt(realmax(sum2 / real(n_rms) - mean * mean, 0.0));
    else
      rms := -1.0;
    end if;
    info("checked " & integer'image(n_chk) & " locked outputs; max |err| = " & real'image(max_err)
         & " samples; steady-state RMS = " & real'image(rms) & " samples = "
         & real'image(rms * PER) & " clocks = " & real'image(rms / real(G_FS) * 1.0e12) & " ps over "
         & integer'image(n_rms) & " outputs");
    if rms > 0.0 then
      info("implied 20 kHz jitter sideband: "
           & real'image(20.0 * log10(MATH_2_PI * 20.0e3 * rms / real(G_FS))) & " dB");
    end if;
    info("worst lock time " & real'image(worst_lock / CLK_HZ * 1.0e3) & " ms; lock rises "
         & integer'image(n_lock_rise) & ", unlocks " & integer'image(n_unlock));
    check(n_chk > 100, "enough locked outputs checked");
    check_equal(locked, '1', "locked at the end of the run");
    check_equal(n_dist_bad, 0, "read point always inside the written data window");
    case scen_s is
      when SC_TRACK =>
        check_equal(n_lock_rise, 1, "locks once");
        check_equal(n_unlock, 0, "never unlocks");
        check(rms > 0.0, "steady-state RMS measured");
        if G_RMS_MAX_PS > 0 then
          check(rms / real(G_FS) < real(G_RMS_MAX_PS) * 1.0e-12, "steady-state RMS below G_RMS_MAX_PS");
        end if;
      when SC_ENABLE =>
        check(unlock_in_gap, "locked drops within 3 clocks of enable = '0'");
        check_equal(n_lock_rise, 2, "relocks after enable returns");
      when SC_DROP =>
        check(unlock_in_gap, "locked drops during the dropout");
        check_equal(n_lock_rise, 2, "relocks after the dropout");
      when SC_JUMP =>
        check(n_unlock >= 1, "a timing jump unlocks");
        check(n_lock_rise >= 2, "relocks after the jump");
      when SC_SKIP =>
        check_equal(n_unlock, 1, "a buffer-index discontinuity unlocks once");
        check_equal(n_lock_rise, 2, "relocks after the index discontinuity");
      when SC_STEP =>
        null;
    end case;
    mon_done <= true;
    wait;
  end process;

end architecture;
