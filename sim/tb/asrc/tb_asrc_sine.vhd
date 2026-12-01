-- Datapath-level quality test: a sine at the input rate with ideal timestamps, read at
-- an output tick by an ideal (tb-side) position calculator. The VUnit post_check
-- (vunit_cfg.py) compares every output bit-exactly with the model and asserts THD+N.
--
-- Input samples come from sine_in.txt ("<a> <b>" per frame, written by the pre_config).
-- G_IN_NUM / G_IN_DEN = input frames per output tick (e.g. 147/160 = 44.1k -> 48k).
-- Input frame n is sent at clock floor(n * G_IN_DEN * G_TICK / G_IN_NUM) with in_time =
-- that clock; output tick j is at clock j * G_TICK + G_TICK/2. In decimating mode the
-- buffer gets G_IN_NUM / (2 G_IN_DEN) samples per tick.
-- Read position of tick j (buffer samples, unwrapped):
--   P(j) = j * NUMB / DENB - G_DELAY,  rd_idx = floor(P) mod 256,
--   rd_frac = floor(frac(P) * 2^24) (exact rational arithmetic).
-- Reads start at the first tick with floor(P) >= 25 (the window then lies in written
-- data). Every output is logged to sine_out.txt as "<floor(P)> <rd_frac> <a> <b>".
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use std.textio.all;

library vunit_lib;
context vunit_lib.vunit_context;

use work.eq_pkg.all;
use work.asrc_coef_pkg.all;

entity tb_asrc_sine is
  generic (
    runner_cfg  : string;
    output_path : string;
    G_RATE      : natural  := 2;     -- rate_t code (2 = 44.1k, 5 = 96k)
    G_IN_NUM    : positive := 147;   -- input frames per output tick = NUM / DEN
    G_IN_DEN    : positive := 160;
    G_TICK      : positive := OUT_DIV;
    G_NOUT      : positive := 2176;  -- outputs to log
    G_DELAY     : natural  := ASRC_DELAY
  );
end entity;

architecture tb of tb_asrc_sine is
  constant CLK_PER : time := 10 ns;
  constant DEC     : boolean := G_RATE = 4 or G_RATE = 5;
  constant NUMB    : natural := G_IN_NUM;
  constant DENB    : natural := G_IN_DEN * 2 ** boolean'pos(DEC);

  subtype u64 is unsigned(63 downto 0);

  -- read position of tick j, scaled by 2^24 (may be negative early on: returned as
  -- -1 when P < 0)
  function pos_fixed(j : natural) return integer is
    variable p : u64;
  begin
    p := resize(to_unsigned(j, 32) * to_unsigned(NUMB, 32), 64);
    p := shift_left(p, FRAC_W) / to_unsigned(DENB, 64);
    if p < shift_left(to_unsigned(G_DELAY, 64), FRAC_W) then
      return -1;
    end if;
    p := p - shift_left(to_unsigned(G_DELAY, 64), FRAC_W);
    return to_integer(p(54 downto 24));
  end function;

  function frac_fixed(j : natural) return natural is
    variable p : u64;
  begin
    p := resize(to_unsigned(j, 32) * to_unsigned(NUMB, 32), 64);
    p := shift_left(p, FRAC_W) / to_unsigned(DENB, 64);
    return to_integer(p(23 downto 0));
  end function;

  -- clock of input frame n
  function t_in(n : natural) return natural is
    variable p : u64;
  begin
    p := resize(to_unsigned(n, 32) * to_unsigned(G_IN_DEN * G_TICK, 32), 64)
         / to_unsigned(G_IN_NUM, 64);
    return to_integer(p(30 downto 0));
  end function;

  -- first tick with floor(P) >= 25
  function first_tick return natural is
    variable j : natural := 0;
  begin
    while pos_fixed(j) < ASRC_N / 2 - 1 loop
      j := j + 1;
    end loop;
    return j;
  end function;

  constant J0 : natural := first_tick;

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
  signal n_out     : natural := 0;
  signal done      : boolean := false;
begin
  clk <= not clk after CLK_PER / 2 when not done;

  dut : entity work.asrc_datapath
    port map (clk => clk, rst => rst, in_valid => in_valid, in_time => in_time,
              in_a => in_a, in_b => in_b, in_rate => in_rate,
              s_valid => s_valid, s_time => s_time, s_idx => s_idx,
              rd_valid => rd_valid, rd_idx => rd_idx, rd_frac => rd_frac, mute => mute,
              out_valid => out_valid, out_a => out_a, out_b => out_b);

  -- stimulus: input frames and read requests in clock order. cyc = clock number of the
  -- most recent rising edge (stimulus applied after edge cyc is sampled at edge cyc+1).
  stim : process
    file f        : text;
    variable l    : line;
    variable a, b : integer;
    variable n, j : natural := 0;
    variable cyc  : natural := 0;
    variable tn, tj, t : natural;
    variable p    : integer;
  begin
    test_runner_setup(runner, runner_cfg);
    file_open(f, output_path & "sine_in.txt", read_mode);
    wait until rising_edge(clk);
    wait until rising_edge(clk);
    rst <= '0';
    wait until rising_edge(clk);
    cyc := 0;
    j   := J0;
    while n_out < G_NOUT loop
      tn := t_in(n);
      tj := j * G_TICK + G_TICK / 2;
      if tn < tj then t := tn; else t := tj; end if;
      if t > cyc then
        wait for (t - cyc) * CLK_PER - 1 ns;
        wait until rising_edge(clk);
        cyc := t;
      end if;
      if tn = t then
        assert not endfile(f) report "sine_in.txt too short" severity failure;
        readline(f, l);
        read(l, a);
        read(l, b);
        in_a     <= to_signed(a, 24);
        in_b     <= to_signed(b, 24);
        in_time  <= to_unsigned(t, 32);
        in_valid <= '1';
        n := n + 1;
      end if;
      if tj = t then
        p := pos_fixed(j);
        rd_idx   <= to_unsigned(p mod 256, 8);
        rd_frac  <= to_unsigned(frac_fixed(j), 24);
        rd_valid <= '1';
        j := j + 1;
      end if;
      wait until rising_edge(clk);
      cyc := cyc + 1;
      in_valid <= '0';
      rd_valid <= '0';
    end loop;
    file_close(f);
    info("input frames " & integer'image(n) & ", outputs " & integer'image(n_out)
         & ", first read tick " & integer'image(J0));
    done <= true;
    test_runner_cleanup(runner);
  end process;

  -- log every output with its (recomputed) read position
  logger : process
    file fo     : text;
    variable l  : line;
    variable r  : natural := 0;
  begin
    file_open(fo, output_path & "sine_out.txt", write_mode);
    loop
      wait until rising_edge(clk) and out_valid = '1';
      write(l, pos_fixed(J0 + r));
      write(l, ' ');
      write(l, frac_fixed(J0 + r));
      write(l, ' ');
      write(l, to_integer(out_a));
      write(l, ' ');
      write(l, to_integer(out_b));
      writeline(fo, l);
      flush(fo);
      r := r + 1;
      n_out <= r;
    end loop;
  end process;

  test_runner_watchdog(runner, 1000 ms);
end architecture;
