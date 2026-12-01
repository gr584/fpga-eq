-- Bit-exact replay of a model stream-vector file through asrc_datapath.
--
-- File (written by model.asrc_model.write_all_vectors in the VUnit pre_config, see
-- vunit_cfg.py), one operation per line:
--   0 <a> <b>                      write: one in_valid frame
--   1 <rd_idx> <rd_frac> <ya> <yb> read: rd_valid at this position, expect out_a/out_b
-- Each write waits for its s_valid (direct mode: every write; decimating mode: every
-- odd input), and each read waits for its out_valid, so a read sees every write before
-- it, as in the model. Also checked: s_idx counts 0, 1, 2, ... (mod 256), s_time is
-- the in_time of the frame (decimating: of the odd input), latencies stay bounded.
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use std.textio.all;

library vunit_lib;
context vunit_lib.vunit_context;

use work.eq_pkg.all;

entity tb_asrc_stream is
  generic (
    runner_cfg  : string;
    output_path : string;
    G_FILE      : string  := "asrc_interp_vectors.txt";
    G_RATE      : natural := 2   -- rate_t code: 2 = 44.1 kHz (direct), 5 = 96 kHz (decimating)
  );
end entity;

architecture tb of tb_asrc_stream is
  signal clk       : std_logic := '0';
  signal rst       : std_logic := '1';
  signal in_valid  : std_logic := '0';
  signal in_time   : time_t := (others => '0');
  signal in_a      : sample_t := (others => '0');
  signal in_b      : sample_t := (others => '0');
  signal in_rate   : rate_t := to_unsigned(G_RATE, 3);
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
begin
  clk <= not clk after 5 ns when not done;

  dut : entity work.asrc_datapath
    port map (clk => clk, rst => rst, in_valid => in_valid, in_time => in_time,
              in_a => in_a, in_b => in_b, in_rate => in_rate,
              s_valid => s_valid, s_time => s_time, s_idx => s_idx,
              rd_valid => rd_valid, rd_idx => rd_idx, rd_frac => rd_frac, mute => mute,
              out_valid => out_valid, out_a => out_a, out_b => out_b);

  main : process
    file f         : text;
    variable l     : line;
    variable op    : integer;
    variable a, b  : integer;
    variable ri, rf, ya, yb : integer;
    variable nw    : natural := 0;   -- writes (input frames)
    variable ns    : natural := 0;   -- buffer samples (s_valid)
    variable nr    : natural := 0;   -- reads
    variable nerr  : natural := 0;
    variable lat   : natural;
    variable lmax_s, lmax_r : natural := 0;
    variable t     : time_t;
    variable dec   : boolean;
  begin
    test_runner_setup(runner, runner_cfg);
    dec := G_RATE = 4 or G_RATE = 5;
    file_open(f, output_path & G_FILE, read_mode);
    for i in 1 to 4 loop
      wait until rising_edge(clk);
    end loop;
    rst <= '0';
    wait until rising_edge(clk);

    while not endfile(f) loop
      readline(f, l);
      read(l, op);
      if op = 0 then
        read(l, a);
        read(l, b);
        t := to_unsigned(1000 + 3 * nw, 32);
        in_a     <= to_signed(a, 24);
        in_b     <= to_signed(b, 24);
        in_time  <= t;
        in_valid <= '1';
        wait until rising_edge(clk);
        in_valid <= '0';
        if (not dec) or (nw mod 2 = 1) then
          lat := 0;
          loop
            wait until rising_edge(clk);
            lat := lat + 1;
            exit when s_valid = '1' or lat > 400;
          end loop;
          if lmax_s < lat then
            lmax_s := lat;
          end if;
          if s_valid /= '1' then
            nerr := nerr + 1;
            report "no s_valid after write " & integer'image(nw) severity warning;
          elsif s_idx /= to_unsigned(ns mod 256, 8) or s_time /= t then
            nerr := nerr + 1;
            report "write " & integer'image(nw) & ": s_idx " & integer'image(to_integer(s_idx))
              & " expected " & integer'image(ns mod 256) & ", s_time "
              & integer'image(to_integer(s_time(30 downto 0))) & " expected "
              & integer'image(to_integer(t(30 downto 0))) severity warning;
          end if;
          ns := ns + 1;
        else
          for i in 1 to 3 loop          -- input frames must be >= 3 clocks apart
            wait until rising_edge(clk);
          end loop;
        end if;
        nw := nw + 1;
      else
        read(l, ri);
        read(l, rf);
        read(l, ya);
        read(l, yb);
        rd_idx   <= to_unsigned(ri, 8);
        rd_frac  <= to_unsigned(rf, 24);
        rd_valid <= '1';
        wait until rising_edge(clk);
        rd_valid <= '0';
        lat := 1;
        loop
          exit when out_valid = '1' or lat > 400;
          wait until rising_edge(clk);
          lat := lat + 1;
        end loop;
        if lmax_r < lat then
          lmax_r := lat;
        end if;
        if out_valid /= '1' then
          nerr := nerr + 1;
          report "no out_valid for read " & integer'image(nr) severity warning;
        elsif to_integer(out_a) /= ya or to_integer(out_b) /= yb then
          nerr := nerr + 1;
          if nerr <= 20 then
            report "read " & integer'image(nr) & " (idx " & integer'image(ri) & ", frac "
              & integer'image(rf) & "): got " & integer'image(to_integer(out_a)) & " "
              & integer'image(to_integer(out_b)) & ", expected " & integer'image(ya) & " "
              & integer'image(yb) severity warning;
          end if;
        end if;
        nr := nr + 1;
        wait until rising_edge(clk);
      end if;
    end loop;
    file_close(f);

    info("writes " & integer'image(nw) & ", buffer samples " & integer'image(ns) & ", reads "
         & integer'image(nr) & ", mismatches " & integer'image(nerr) & "; max latency in_valid->s_valid "
         & integer'image(lmax_s) & ", rd_valid->out_valid " & integer'image(lmax_r) & " clocks");
    check(nr > 1000, "too few reads in " & G_FILE);
    check_equal(nerr, 0, "mismatches");
    done <= true;
    test_runner_cleanup(runner);
  end process;

  test_runner_watchdog(runner, 100 ms);
end architecture;
