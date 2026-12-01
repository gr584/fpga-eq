-- asrc_datapath control behaviour (VUnit test cases):
--   s_valid_direct  s_valid / s_idx / s_time for 32-48 kHz, wrap of s_idx, ignored rates
--   s_valid_decim   one s_valid per odd input, s_time of the odd input, in_rate changes
--                   (decimator restart, discarded decimation when switching to direct)
--   mute            mute at rd_valid and during the computation -> zeros
--   rd_overlap      rd_valid while busy is queued; a second one while pending replaces it
--   reset_midjob    reset during a computation: no out_valid, indices restart
--   latency         rd_valid -> out_valid latency is constant when idle
-- Expected read values come from reads of the same positions while idle (the numerics
-- are checked bit-exactly by tb_asrc_stream / tb_asrc_sine).
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use ieee.math_real.all;

library vunit_lib;
context vunit_lib.vunit_context;

use work.eq_pkg.all;

entity tb_asrc_ctrl is
  generic (runner_cfg : string);
end entity;

architecture tb of tb_asrc_ctrl is
  signal clk       : std_logic := '0';
  signal rst       : std_logic := '1';
  signal in_valid  : std_logic := '0';
  signal in_time   : time_t := (others => '0');
  signal in_a      : sample_t := (others => '0');
  signal in_b      : sample_t := (others => '0');
  signal in_rate   : rate_t := RATE_44K1;
  signal s_valid   : std_logic;
  signal s_time    : time_t;
  signal s_idx     : idx_t;
  signal rd_valid  : std_logic := '0';
  signal rd_idx    : idx_t := (others => '0');
  signal rd_frac   : frac_t := (others => '0');
  signal mute      : std_logic := '0';
  signal out_valid : std_logic;
  signal out_a     : sample_t;
  signal out_b     : sample_t;
  signal done      : boolean := false;

  -- monitors
  type int_arr is array (natural range <>) of integer;
  signal n_s       : natural := 0;                 -- s_valid count
  signal n_o       : natural := 0;                 -- out_valid count
  signal so_idx    : int_arr(0 to 1023);           -- s_idx of s_valid #i
  signal so_time   : int_arr(0 to 1023);           -- s_time (low 31 bits)
  signal oa, ob    : int_arr(0 to 15);             -- outputs #i
begin
  clk <= not clk after 5 ns when not done;

  dut : entity work.asrc_datapath
    port map (clk => clk, rst => rst, in_valid => in_valid, in_time => in_time,
              in_a => in_a, in_b => in_b, in_rate => in_rate,
              s_valid => s_valid, s_time => s_time, s_idx => s_idx,
              rd_valid => rd_valid, rd_idx => rd_idx, rd_frac => rd_frac, mute => mute,
              out_valid => out_valid, out_a => out_a, out_b => out_b);

  mon : process (clk)
  begin
    if rising_edge(clk) then
      if s_valid = '1' then
        so_idx(n_s mod 1024)  <= to_integer(s_idx);
        so_time(n_s mod 1024) <= to_integer(s_time(30 downto 0));
        n_s <= n_s + 1;
      end if;
      if out_valid = '1' then
        oa(n_o mod 16) <= to_integer(out_a);
        ob(n_o mod 16) <= to_integer(out_b);
        n_o <= n_o + 1;
      end if;
    end if;
  end process;

  main : process
    variable s1   : positive := 12345;
    variable s2   : positive := 6789;
    variable rr   : real;
    variable tnow : natural := 1000;
    variable ns0, no0, lat, lat0 : natural;
    variable ra, rb : int_arr(0 to 2);

    impure function rnd24 return integer is
    begin
      uniform(s1, s2, rr);
      return integer(floor(rr * 16777216.0)) - 8388608;
    end function;

    procedure idle(k : natural) is
    begin
      for i in 1 to k loop
        wait until rising_edge(clk);
      end loop;
    end procedure;

    procedure do_reset is
    begin
      rst <= '1';
      idle(2);
      rst <= '0';
      idle(2);
    end procedure;

    procedure send(va, vb : integer) is
    begin
      tnow     := tnow + 17;
      in_a     <= to_signed(va, 24);
      in_b     <= to_signed(vb, 24);
      in_time  <= to_unsigned(tnow, 32);
      in_valid <= '1';
      wait until rising_edge(clk);
      in_valid <= '0';
      idle(9);
    end procedure;

    procedure read_pos(i, f : natural) is
    begin
      rd_idx   <= to_unsigned(i, 8);
      rd_frac  <= to_unsigned(f, 24);
      rd_valid <= '1';
      wait until rising_edge(clk);
      rd_valid <= '0';
    end procedure;

    -- read and wait for the result (idle datapath)
    procedure read_wait(i, f : natural; va, vb : out integer) is
      variable c0 : natural;
    begin
      c0 := n_o;
      read_pos(i, f);
      idle(300);
      check_equal(n_o, c0 + 1, "one out_valid per read");
      va := oa(c0 mod 16);
      vb := ob(c0 mod 16);
    end procedure;

    procedure fill_random(n : natural) is
    begin
      for i in 1 to n loop
        send(rnd24, rnd24);
      end loop;
    end procedure;

  begin
    test_runner_setup(runner, runner_cfg);
    do_reset;

    while test_suite loop
      do_reset;
      ns0 := n_s;
      no0 := n_o;

      if run("s_valid_direct") then
        for r in 0 to 2 loop                    -- 32 / 44.1 / 48 kHz
          in_rate <= to_unsigned(1 + r, 3);
          for i in 0 to 99 loop
            send(i, -i);
          end loop;
        end loop;
        idle(5);
        check_equal(n_s - ns0, 300, "s_valid count");
        for i in 0 to 299 loop
          check_equal(so_idx(ns0 + i), i mod 256, "s_idx");
          check_equal(so_time(ns0 + i), 1000 + 17 * (i + 1), "s_time");
        end loop;
        -- unknown / unsupported rates are ignored
        for code in 0 to 7 loop
          if code = 0 or code >= 6 then
            in_rate <= to_unsigned(code, 3);
            send(1, 1);
            send(2, 2);
          end if;
        end loop;
        idle(300);
        check_equal(n_s - ns0, 300, "no s_valid for unknown / unsupported in_rate");
        in_rate <= RATE_48K;
        send(5, 5);
        idle(5);
        check_equal(n_s - ns0, 301, "s_valid resumes");
        check_equal(so_idx(ns0 + 300), 300 mod 256, "s_idx continues");

      elsif run("s_valid_decim") then
        in_rate <= RATE_96K;
        idle(2);
        for i in 0 to 19 loop
          send(1000 * i, -1000 * i);
          idle(200);
          check_equal(n_s - ns0, (i + 1) / 2, "one s_valid per odd input");
        end loop;
        for m in 0 to 9 loop
          check_equal(so_idx(ns0 + m), m, "s_idx (decimated)");
          check_equal(so_time(ns0 + m), 1000 + 17 * (2 * m + 2), "s_time = in_time of input 2m+1");
        end loop;
        -- change 96 -> 88.2 after an odd number of inputs: decimator restarts, so the
        -- next input is input 0 (no output) and the one after it is input 1
        send(1, 1);                             -- input 20 (even): no output
        idle(200);
        in_rate <= RATE_88K2;
        idle(2);
        send(2, 2);                             -- input 0 after restart
        idle(200);
        check_equal(n_s - ns0, 10, "no s_valid after the first input after a restart");
        send(3, 3);                             -- input 1
        idle(200);
        check_equal(n_s - ns0, 11, "s_valid after the second input after a restart");
        check_equal(so_idx(ns0 + 10), 10, "s_idx continues over the restart");
        -- decimating -> direct while a decimation is running: it is discarded
        send(4, 4);                             -- input 2
        send(5, 5);                             -- input 3: decimation starts
        in_rate <= RATE_44K1;
        idle(300);
        check_equal(n_s - ns0, 11, "decimation discarded on switch to direct");
        send(6, 6);
        idle(5);
        check_equal(n_s - ns0, 12, "direct write after the switch");
        check_equal(so_idx(ns0 + 11), 11, "s_idx");
        check_equal(so_time(ns0 + 11), tnow, "s_time of the direct write");

      elsif run("mute") then
        for i in 0 to 255 loop
          send(1000000, -2000000);
        end loop;
        read_wait(100, 1 * 2**23, ra(0), rb(0));
        check(abs (ra(0) - 1000000) < 1000 and abs (rb(0) + 2000000) < 2000,  -- DC gain within 0.1 %
              "unmuted read of a constant buffer: " & integer'image(ra(0)) & " " & integer'image(rb(0)));
        mute <= '1';                            -- muted at rd_valid
        read_pos(100, 2**23);
        mute <= '0';
        idle(300);
        check_equal(n_o - no0, 2, "out_valid while muted");
        check_equal(oa(no0 + 1), 0, "muted A");
        check_equal(ob(no0 + 1), 0, "muted B");
        read_pos(100, 2**23);                   -- mute raised during the computation
        idle(60);
        mute <= '1';
        idle(240);
        mute <= '0';
        check_equal(n_o - no0, 3, "out_valid while muted (late)");
        check_equal(oa(no0 + 2), 0, "muted A (late)");
        check_equal(ob(no0 + 2), 0, "muted B (late)");
        read_wait(100, 1 * 2**23, ra(1), rb(1));
        check_equal(ra(1), ra(0), "unmuted again");

      elsif run("rd_overlap") then
        fill_random(256);
        read_wait(60, 123456, ra(0), rb(0));
        read_wait(61, 9876543, ra(1), rb(1));
        read_wait(170, 16777215, ra(2), rb(2));
        -- second request while the first one runs: queued
        no0 := n_o;
        read_pos(60, 123456);
        idle(30);
        read_pos(61, 9876543);
        idle(400);
        check_equal(n_o - no0, 2, "queued request produces its own out_valid");
        check_equal(oa(no0 mod 16), ra(0), "first result A");
        check_equal(ob(no0 mod 16), rb(0), "first result B");
        check_equal(oa((no0 + 1) mod 16), ra(1), "queued result A");
        check_equal(ob((no0 + 1) mod 16), rb(1), "queued result B");
        -- third request while the second is still pending: replaces it
        no0 := n_o;
        read_pos(60, 123456);
        idle(10);
        read_pos(61, 9876543);
        idle(10);
        read_pos(170, 16777215);
        idle(400);
        check_equal(n_o - no0, 2, "pending request replaced");
        check_equal(oa(no0 mod 16), ra(0), "first result A");
        check_equal(oa((no0 + 1) mod 16), ra(2), "replacing result A");
        check_equal(ob((no0 + 1) mod 16), rb(2), "replacing result B");
        -- reads while writes keep arriving (writes outside the read window)
        no0 := n_o;
        read_pos(170, 16777215);
        send(7, 7);
        send(8, 8);
        idle(300);
        check_equal(n_o - no0, 1, "read during writes");
        check_equal(oa(no0 mod 16), ra(2), "read during writes A");

      elsif run("reset_midjob") then
        fill_random(256);
        read_wait(80, 5555555, ra(0), rb(0));
        no0 := n_o;
        read_pos(80, 5555555);
        idle(50);
        rst <= '1';
        idle(1);
        rst <= '0';
        idle(300);
        check_equal(n_o, no0, "no out_valid after a reset during the computation");
        ns0 := n_s;
        send(11, 22);
        idle(5);
        check_equal(n_s - ns0, 1, "write after reset");
        check_equal(so_idx(ns0), 0, "s_idx restarts at 0 after reset");
        read_wait(80, 5555555, ra(1), rb(1));   -- data at 80 is still in the RAM
        check_equal(ra(1), ra(0), "read after reset");

      elsif run("latency") then
        fill_random(256);
        for k in 0 to 4 loop
          no0 := n_o;
          read_pos(17 * k + 30, 3355443 * k);
          lat := 1;
          while n_o = no0 loop
            wait until rising_edge(clk);
            lat := lat + 1;
            exit when lat > 400;
          end loop;
          if k = 0 then
            lat0 := lat;
          end if;
          check_equal(lat, lat0, "rd_valid -> out_valid latency");
          idle(10);
        end loop;
        info("rd_valid -> out_valid latency (idle): " & integer'image(lat0) & " clocks");
        check(lat0 <= 130, "latency");
      end if;
    end loop;

    done <= true;
    test_runner_cleanup(runner);
  end process;

  test_runner_watchdog(runner, 50 ms);
end architecture;
