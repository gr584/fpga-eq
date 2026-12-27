-- Bit-exact replay of a model vector file through the test-signal generator (testgen).
--
-- File (written by model.testgen_model.write_vectors in the VUnit pre_config, see
-- vunit_cfg.py), one operation per line, decimal integers:
--   0 <code> <data_hi16> <data_lo16> <ok>  command: raise cmd_valid, hold it until the
--                                          transfer, expect cmd_ok (ok = 1) or cmd_bad
--                                          (ok = 0) on the next clock
--   1 <a> <b> <sync>                       frame: pulse req, wait G_FRAME clocks; once the
--                                          computation has ended check smp_a/smp_b = a/b
--                                          and that sync pulsed <sync> times
--   2                                      reset: rst for 3 clocks
--   3 <wave> <route> <atten> <k_a> <k_b> <finc_hi16> <finc_lo16> <step> <lo> <hi> <count>
--     <gap> <opt> <seg> <sequences>        check the st_* ports
--   4 <v> <c>                              tg_pink_clamp(v) = c (the function alone)
--   5                                      a one-clock strobe on `sil`: silence from the next
--                                          frame on (G_JITTER: also while one is computed)
-- A monitor (sampling at the falling edge) also checks every frame: cmd_ready = '0' on
-- the req clock and until the computation ends (at most TG_LAT_MAX clocks); smp_a,
-- smp_b and sync change only on the clock that ends it (the first cmd_ready = '1' clock
-- after req); sync is a one-clock strobe; cmd_ok / cmd_bad pulse exactly one clock after
-- each transfer and never otherwise, with the expected answer.
--
-- G_JITTER = true replays the same file with the timing eq_board_core can produce: a frame
-- op returns 0..300 clocks (random) after raising req, so the next command's cmd_valid
-- rises at a random point of the computation, also on the req clock itself (it then
-- waits for cmd_ready); a command op returns on its transfer clock, so a following frame
-- puts req on the very next clock and a following command transfers back to back. Frame
-- results are checked when the computation has ended (before the next req, status
-- check or reset).
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use ieee.math_real.all;
use std.textio.all;

library vunit_lib;
context vunit_lib.vunit_context;

use work.eq_pkg.all;
use work.testgen_pkg.all;

entity tb_testgen is
  generic (
    runner_cfg  : string;
    output_path : string;
    G_FS_CODE   : natural := 2;
    G_PINK      : boolean := true;
    G_LIMIT_LOG2 : positive := 24;
    G_FRAME     : natural := 512;        -- clocks between reqs (G_JITTER = false)
    G_JITTER    : boolean := false;      -- random command / req timing (see above)
    G_FILE      : string  := "testgen_vectors.txt"
  );
end entity;

architecture tb of tb_testgen is
  signal clk       : std_logic := '0';
  signal rst       : std_logic := '1';
  signal req       : std_logic := '0';
  signal smp_a     : sample_t;
  signal smp_b     : sample_t;
  signal sync      : std_logic;
  signal cmd_valid : std_logic := '0';
  signal cmd_ready : std_logic;
  signal cmd_code  : std_logic_vector(7 downto 0) := (others => '0');
  signal cmd_data  : std_logic_vector(31 downto 0) := (others => '0');
  signal cmd_ok    : std_logic;
  signal cmd_bad   : std_logic;
  signal st_wave     : unsigned(2 downto 0);
  signal st_route    : std_logic_vector(1 downto 0);
  signal st_atten    : unsigned(6 downto 0);
  signal st_k_a      : unsigned(11 downto 0);
  signal st_k_b      : unsigned(11 downto 0);
  signal st_f_inc    : unsigned(31 downto 0);
  signal st_sw_step  : unsigned(23 downto 0);
  signal st_sw_lo    : unsigned(15 downto 0);
  signal st_sw_hi    : unsigned(15 downto 0);
  signal st_sw_count : unsigned(7 downto 0);
  signal st_gap      : unsigned(15 downto 0);
  signal st_opt      : std_logic_vector(16 downto 0);
  signal st_seg      : unsigned(2 downto 0);
  signal st_seq_count : unsigned(7 downto 0);
  signal sil         : std_logic := '0';

  signal done      : boolean := false;
  signal n_sync    : natural := 0;       -- sync pulses seen (monitor)
  signal mon_err   : natural := 0;       -- monitor errors
  signal lat_max   : natural := 0;       -- longest computation (clocks from req)
  signal exp_ok    : std_logic := '0';   -- expected answer to the command on cmd_valid
  -- timing cases seen (monitor): cmd_valid on a req clock, cmd_valid while computing, req
  -- on the clock right after a transfer
  signal n_cv_req, n_cv_busy, n_req_xfer : natural := 0;
  signal n_sil_busy, n_sil_req : natural := 0;    -- sil while computing, on a req clock
begin
  clk <= not clk after 5 ns when not done;

  dut : entity work.testgen
    generic map (G_FS_CODE => G_FS_CODE, G_PINK => G_PINK, G_LIMIT_LOG2 => G_LIMIT_LOG2)
    port map (clk => clk, rst => rst, req => req, smp_a => smp_a, smp_b => smp_b,
              sync => sync, cmd_valid => cmd_valid, cmd_ready => cmd_ready,
              cmd_code => cmd_code, cmd_data => cmd_data, cmd_ok => cmd_ok,
              cmd_bad => cmd_bad, sil => sil, st_wave => st_wave, st_route => st_route,
              st_atten => st_atten, st_k_a => st_k_a, st_k_b => st_k_b,
              st_f_inc => st_f_inc, st_sw_step => st_sw_step, st_sw_lo => st_sw_lo,
              st_sw_hi => st_sw_hi, st_sw_count => st_sw_count, st_gap => st_gap,
              st_opt => st_opt, st_seg => st_seg, st_seq_count => st_seq_count);

  -- Protocol monitor: samples each clock cycle in its middle (falling edge).
  monitor : process
    variable pa, pb     : sample_t := (others => '0');
    variable busy       : boolean := false;   -- between req and the end of the computation
    variable t          : natural := 0;       -- clocks since req
    variable xfer_prev  : boolean := false;
    variable xfer_ok    : std_logic := '0';   -- expected answer to that transfer
    variable xfer_code  : natural := 0;
    variable changed    : boolean;
    variable nerr       : natural := 0;
    variable sync_prev  : std_logic := '0';

    procedure fail(msg : string) is
    begin
      nerr := nerr + 1;
      if nerr <= 5 then
        report "monitor: " & msg & " at " & time'image(now) severity warning;
      end if;
      mon_err <= nerr;
    end procedure;
  begin
    wait until falling_edge(clk);
    if rst = '1' then                  -- the outputs reset on the first rst clock
      busy := false;
      xfer_prev := false;
      pa := smp_a;
      pb := smp_b;
    else
      changed := smp_a /= pa or smp_b /= pb or sync = '1';
      if sync = '1' then
        n_sync <= n_sync + 1;
        if sync_prev = '1' then
          fail("sync longer than one clock");
        end if;
      end if;
      if req = '1' and cmd_valid = '1' then
        n_cv_req <= n_cv_req + 1;
      elsif busy and cmd_valid = '1' and cmd_ready = '0' then
        n_cv_busy <= n_cv_busy + 1;
      end if;
      if sil = '1' and req = '1' then
        n_sil_req <= n_sil_req + 1;
      elsif sil = '1' and busy and cmd_ready = '0' then
        n_sil_busy <= n_sil_busy + 1;
      end if;
      if req = '1' and xfer_prev then
        n_req_xfer <= n_req_xfer + 1;
      end if;
      if req = '1' then
        if cmd_ready /= '0' then
          fail("cmd_ready = 1 on the req clock");
        end if;
        if busy then
          fail("req while computing");
        end if;
        if changed then
          fail("outputs changed on the req clock");
        end if;
        busy := true;
        t := 0;
      elsif busy then
        t := t + 1;
        if cmd_ready = '1' then          -- computation ended on the last edge
          busy := false;
          if t > lat_max then
            lat_max <= t;
          end if;
          if t > TG_LAT_MAX then
            fail("computation took " & integer'image(t) & " clocks");
          end if;
        elsif changed then
          fail("outputs changed while computing");
        end if;
      elsif changed then
        fail("outputs changed outside a computation");
      end if;
      -- command strobes
      if (cmd_ok = '1' or cmd_bad = '1') /= xfer_prev then
        fail("cmd_ok/cmd_bad not exactly one clock after a transfer");
      end if;
      if cmd_ok = '1' and cmd_bad = '1' then
        fail("cmd_ok and cmd_bad together");
      end if;
      if xfer_prev and (cmd_ok /= xfer_ok or cmd_bad /= not xfer_ok) then
        fail("command " & integer'image(xfer_code) & ": expected ok="
             & std_logic'image(xfer_ok) & ", got cmd_ok=" & std_logic'image(cmd_ok)
             & " cmd_bad=" & std_logic'image(cmd_bad));
      end if;
      xfer_prev := cmd_valid = '1' and cmd_ready = '1';
      xfer_ok   := exp_ok;
      xfer_code := to_integer(unsigned(cmd_code));
      pa := smp_a;
      pb := smp_b;
    end if;
    sync_prev := sync;
  end process;

  main : process
    file f         : text;
    variable l     : line;
    variable op    : integer;
    variable vals  : integer_vector(0 to 14);
    variable nsil  : natural := 0;
    variable nline : natural := 0;
    variable nfr   : natural := 0;
    variable ncmd  : natural := 0;
    variable nst   : natural := 0;
    variable ncl   : natural := 0;
    variable nerr  : natural := 0;
    variable s0    : natural := 0;
    variable req_pend  : boolean := false;   -- req set, its clock edge not yet reached
    variable pend      : boolean := false;   -- a frame result still to be checked
    variable pend_line : natural := 0;
    variable pend_fr   : natural := 0;
    variable exp_a, exp_b, exp_s : integer := 0;
    variable seed1 : positive := 2026;
    variable seed2 : positive := 1203;
    variable rnd   : real;
    variable nw    : natural;

    procedure mismatch(ln : natural; msg : string) is
    begin
      nerr := nerr + 1;
      if nerr <= 5 then
        report "line " & integer'image(ln) & ": " & msg severity warning;
      end if;
    end procedure;

    function img(x : integer) return string is
    begin
      return integer'image(x);
    end function;

    function u32(hi, lo : integer) return std_logic_vector is
    begin
      return std_logic_vector(to_unsigned(hi, 16)) & std_logic_vector(to_unsigned(lo, 16));
    end function;

    -- One clock; req is a one-clock strobe. On return the DUT's outputs still show their
    -- values from before this edge (its updates come in a later delta cycle).
    procedure tick is
    begin
      wait until rising_edge(clk);
      req <= '0';
      sil <= '0';
      req_pend := false;
    end procedure;

    -- Wait until the generator is idle (cmd_ready = '1' before the last edge: the
    -- computation ended on an earlier edge and the monitor has counted its sync strobe),
    -- then check the pending frame result.
    procedure finish_frame is
    begin
      if req_pend then
        tick;
      end if;
      while cmd_ready /= '1' loop
        tick;
      end loop;
      if pend then
        pend := false;
        if to_integer(smp_a) /= exp_a or to_integer(smp_b) /= exp_b
           or n_sync - s0 /= exp_s then
          mismatch(pend_line, "frame " & img(pend_fr) & ": expected " & img(exp_a) & " "
                   & img(exp_b) & " sync " & img(exp_s) & ", got " & img(to_integer(smp_a))
                   & " " & img(to_integer(smp_b)) & " sync " & img(n_sync - s0));
        end if;
      end if;
    end procedure;
  begin
    test_runner_setup(runner, runner_cfg);
    file_open(f, output_path & G_FILE, read_mode);
    rst <= '1';
    for i in 1 to 3 loop
      tick;
    end loop;
    rst <= '0';
    tick;

    while not endfile(f) loop
      readline(f, l);
      nline := nline + 1;
      read(l, op);
      case op is
        when 0 =>                                   -- command
          for i in 0 to 3 loop
            read(l, vals(i));
          end loop;
          cmd_code  <= std_logic_vector(to_unsigned(vals(0), 8));
          cmd_data  <= u32(vals(1), vals(2));
          exp_ok    <= '1' when vals(3) = 1 else '0';   -- checked by the monitor
          cmd_valid <= '1';
          loop
            tick;
            exit when cmd_ready = '1';              -- (its value before the edge: transfer)
          end loop;
          cmd_valid <= '0';
          if not G_JITTER then
            tick;
          end if;
          ncmd := ncmd + 1;

        when 1 =>                                   -- frame
          for i in 0 to 2 loop
            read(l, vals(i));
          end loop;
          finish_frame;
          s0        := n_sync;
          exp_a     := vals(0);
          exp_b     := vals(1);
          exp_s     := vals(2);
          pend      := true;
          pend_line := nline;
          pend_fr   := nfr;
          req       <= '1';
          req_pend  := true;
          if G_JITTER then
            uniform(seed1, seed2, rnd);
            if rnd < 0.15 then
              nw := 0;                              -- return before the req edge
            elsif rnd < 0.25 then
              nw := 1;
            else
              nw := integer(rnd * 300.0);
            end if;
          else
            nw := G_FRAME;
          end if;
          for i in 1 to nw loop
            tick;
          end loop;
          if not G_JITTER then
            finish_frame;
          end if;
          nfr := nfr + 1;

        when 2 =>                                   -- reset
          finish_frame;
          rst <= '1';
          for i in 1 to 3 loop
            tick;
          end loop;
          rst <= '0';
          tick;

        when 3 =>                                   -- status
          for i in 0 to 14 loop
            read(l, vals(i));
          end loop;
          finish_frame;
          wait until falling_edge(clk);             -- (a command may have transferred on
                                                    -- the last edge)
          if to_integer(st_wave) /= vals(0) or to_integer(unsigned(st_route)) /= vals(1)
             or to_integer(st_atten) /= vals(2) or to_integer(st_k_a) /= vals(3)
             or to_integer(st_k_b) /= vals(4)
             or to_integer(st_f_inc(31 downto 16)) /= vals(5)
             or to_integer(st_f_inc(15 downto 0)) /= vals(6)
             or to_integer(st_sw_step) /= vals(7) or to_integer(st_sw_lo) /= vals(8)
             or to_integer(st_sw_hi) /= vals(9) or to_integer(st_sw_count) /= vals(10) then
            mismatch(nline, "status: expected wave " & img(vals(0)) & " route "
                     & img(vals(1)) & " atten " & img(vals(2)) & " k " & img(vals(3)) & "/"
                     & img(vals(4)) & " F " & img(vals(5)) & "*2^16+" & img(vals(6))
                     & " S " & img(vals(7)) & " E " & img(vals(8)) & ".." & img(vals(9))
                     & " count " & img(vals(10)) & "; got wave " & img(to_integer(st_wave))
                     & " route " & img(to_integer(unsigned(st_route))) & " atten "
                     & img(to_integer(st_atten)) & " k " & img(to_integer(st_k_a)) & "/"
                     & img(to_integer(st_k_b)) & " F "
                     & img(to_integer(st_f_inc(31 downto 16))) & "*2^16+"
                     & img(to_integer(st_f_inc(15 downto 0))) & " S "
                     & img(to_integer(st_sw_step)) & " E " & img(to_integer(st_sw_lo)) & ".."
                     & img(to_integer(st_sw_hi)) & " count " & img(to_integer(st_sw_count)));
          end if;
          if to_integer(st_gap) /= vals(11) or to_integer(unsigned(st_opt)) /= vals(12)
             or to_integer(st_seg) /= vals(13) or to_integer(st_seq_count) /= vals(14) then
            mismatch(nline, "status: expected P " & img(vals(11)) & " O " & img(vals(12))
                     & " segment " & img(vals(13)) & " sequences " & img(vals(14)) & "; got "
                     & img(to_integer(st_gap)) & " " & img(to_integer(unsigned(st_opt))) & " "
                     & img(to_integer(st_seg)) & " " & img(to_integer(st_seq_count)));
          end if;
          nst := nst + 1;
          tick;

        when 4 =>                                   -- pink clamp function
          for i in 0 to 1 loop
            read(l, vals(i));
          end loop;
          if to_integer(tg_pink_clamp(to_signed(vals(0), 28))) /= vals(1) then
            mismatch(nline, "tg_pink_clamp(" & img(vals(0)) & "): expected " & img(vals(1))
                     & ", got " & img(to_integer(tg_pink_clamp(to_signed(vals(0), 28)))));
          end if;
          ncl := ncl + 1;

        when 5 =>                                   -- silence
          sil <= '1';
          tick;
          nsil := nsil + 1;

        when others =>
          mismatch(nline, "unknown operation " & img(op));
      end case;
    end loop;
    file_close(f);
    finish_frame;
    tick;
    tick;

    info(G_FILE & ": " & img(nfr) & " frames, " & img(ncmd) & " commands, " & img(nst)
         & " status checks, " & img(ncl) & " clamp checks, " & img(nerr) & " mismatches, "
         & img(mon_err) & " monitor errors; longest computation " & img(lat_max)
         & " clocks; cmd_valid on a req clock " & img(n_cv_req) & ", while computing "
         & img(n_cv_busy) & " clocks, req right after a transfer " & img(n_req_xfer)
         & "; sil " & img(nsil) & ", while computing " & img(n_sil_busy) & ", on a req clock "
         & img(n_sil_req));
    check(nfr > 0, "no frames in " & G_FILE);
    check_equal(nerr, 0, "mismatches");
    check_equal(mon_err, 0, "monitor errors");
    if G_JITTER then
      check(n_sil_busy > 0 and n_sil_req > 0 and n_req_xfer > 0 and n_cv_busy > 0,
            "a kind of timing that this test is for did not occur");
    end if;
    done <= true;
    test_runner_cleanup(runner);
  end process;

  test_runner_watchdog(runner, 1 sec);
end architecture;
