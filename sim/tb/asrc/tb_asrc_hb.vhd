-- Half-band decimator, bit exact against the model (asrc_hb_in.txt / asrc_hb_out.txt
-- from model.asrc_model.write_hb_vectors), observed on asrc_dp_core's test ports s_a/s_b
-- (the values written to the buffer with each s_valid).
--
-- Phase 1 (in_rate = 96 kHz): every input of the file; every output m is checked,
--   including m < 63: the core treats inputs before the first one as zeros, like the
--   model. Also checked: s_valid only after odd inputs, s_idx = m mod 256, s_time =
--   in_time of input 2m+1.
-- Phase 2: two more inputs start a decimation; in_rate changes (-> 88.2 kHz) while it
--   runs: it must be discarded (no s_valid).
-- Phase 3 (88.2 kHz): the first G_N3 inputs of the file again; outputs must again match
--   the model from m = 0 (decimator restarted with an empty history), s_idx continues.
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use std.textio.all;

library vunit_lib;
context vunit_lib.vunit_context;

use work.eq_pkg.all;

entity tb_asrc_hb is
  generic (
    runner_cfg  : string;
    output_path : string;
    G_N3        : natural := 400     -- inputs replayed after the restart
  );
end entity;

architecture tb of tb_asrc_hb is
  signal clk       : std_logic := '0';
  signal rst       : std_logic := '1';
  signal in_valid  : std_logic := '0';
  signal in_time   : time_t := (others => '0');
  signal in_a      : sample_t := (others => '0');
  signal in_b      : sample_t := (others => '0');
  signal in_rate   : rate_t := RATE_96K;
  signal s_valid   : std_logic;
  signal s_time    : time_t;
  signal s_idx     : idx_t;
  signal s_a       : sample_t;
  signal s_b       : sample_t;
  signal out_valid : std_logic;
  signal out_a     : sample_t;
  signal out_b     : sample_t;
  signal n_sv      : natural := 0;   -- s_valid pulses seen
  signal done      : boolean := false;
begin
  clk <= not clk after 5 ns when not done;

  dut : entity work.asrc_dp_core
    port map (clk => clk, rst => rst, in_valid => in_valid, in_time => in_time,
              in_a => in_a, in_b => in_b, in_rate => in_rate,
              s_valid => s_valid, s_time => s_time, s_idx => s_idx, s_a => s_a, s_b => s_b,
              rd_valid => '0', rd_idx => (others => '0'), rd_frac => (others => '0'),
              mute => '0', out_valid => out_valid, out_a => out_a, out_b => out_b);

  count : process (clk)
  begin
    if rising_edge(clk) and s_valid = '1' then
      n_sv <= n_sv + 1;
    end if;
  end process;

  main : process
    file fi, fo   : text;
    variable li, lo : line;
    variable a, b, m, ya, yb : integer;
    variable n     : natural := 0;   -- input number in this phase
    variable nin   : natural := 0;   -- inputs sent overall (for in_time)
    variable nsamp : natural := 0;   -- buffer samples expected so far
    variable nerr  : natural := 0;
    variable nchk  : natural := 0;
    variable lat, lmax : natural := 0;
    variable t     : time_t;

    procedure send(va, vb : integer) is
    begin
      t := to_unsigned(5000 + 7 * nin, 32);
      in_a     <= to_signed(va, 24);
      in_b     <= to_signed(vb, 24);
      in_time  <= t;
      in_valid <= '1';
      wait until rising_edge(clk);
      in_valid <= '0';
      nin := nin + 1;
    end procedure;

    -- after an odd input: wait for s_valid and check it against the next output line
    procedure check_out(phase : string) is
    begin
      lat := 0;
      loop
        wait until rising_edge(clk);
        lat := lat + 1;
        exit when s_valid = '1' or lat > 300;
      end loop;
      if lmax < lat then
        lmax := lat;
      end if;
      readline(fo, lo);
      read(lo, m);
      read(lo, ya);
      read(lo, yb);
      nchk := nchk + 1;
      if s_valid /= '1' then
        nerr := nerr + 1;
        report phase & ": no s_valid for output " & integer'image(m) severity warning;
      elsif to_integer(s_a) /= ya or to_integer(s_b) /= yb or s_time /= t
            or s_idx /= to_unsigned(nsamp mod 256, 8) then
        nerr := nerr + 1;
        if nerr <= 20 then
          report phase & ": output " & integer'image(m) & ": got " & integer'image(to_integer(s_a))
            & " " & integer'image(to_integer(s_b)) & " idx " & integer'image(to_integer(s_idx))
            & ", expected " & integer'image(ya) & " " & integer'image(yb) & " idx "
            & integer'image(nsamp mod 256) severity warning;
        end if;
      end if;
      nsamp := nsamp + 1;
    end procedure;

    procedure idle(k : natural) is
    begin
      for i in 1 to k loop
        wait until rising_edge(clk);
      end loop;
    end procedure;
  begin
    test_runner_setup(runner, runner_cfg);
    idle(3);
    rst <= '0';
    idle(1);

    -- phase 1: the whole file at 96 kHz
    file_open(fi, output_path & "asrc_hb_in.txt", read_mode);
    file_open(fo, output_path & "asrc_hb_out.txt", read_mode);
    n := 0;
    while not endfile(fi) loop
      readline(fi, li);
      read(li, a);
      read(li, b);
      send(a, b);
      if n mod 2 = 1 then
        check_out("phase 1");
      else
        idle(3);
      end if;
      n := n + 1;
    end loop;
    file_close(fi);
    file_close(fo);
    idle(2);
    check_equal(n_sv, nsamp, "s_valid count after phase 1 (one per odd input)");

    -- phase 2: start a decimation, change in_rate while it runs -> discarded
    send(123, -456);
    idle(3);
    send(789, -1011);
    idle(40);                                 -- decimation job is running now
    in_rate <= RATE_88K2;
    idle(400);
    check_equal(n_sv, nsamp, "s_valid of a decimation interrupted by an in_rate change");

    -- phase 3: restarted decimator, first G_N3 inputs of the file again
    file_open(fi, output_path & "asrc_hb_in.txt", read_mode);
    file_open(fo, output_path & "asrc_hb_out.txt", read_mode);
    for i in 0 to G_N3 - 1 loop
      readline(fi, li);
      read(li, a);
      read(li, b);
      send(a, b);
      if i mod 2 = 1 then
        check_out("phase 3");
      else
        idle(3);
      end if;
    end loop;
    file_close(fi);
    file_close(fo);
    idle(5);
    check_equal(n_sv, nsamp, "s_valid count after phase 3");

    info("decimator outputs checked " & integer'image(nchk) & ", mismatches " & integer'image(nerr)
         & ", max odd-input -> s_valid latency " & integer'image(lmax) & " clocks");
    check(nchk > 1500, "too few outputs checked");
    check_equal(nerr, 0, "decimator mismatches");
    done <= true;
    test_runner_cleanup(runner);
  end process;

  test_runner_watchdog(runner, 100 ms);
end architecture;
