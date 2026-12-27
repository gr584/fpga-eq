-- Bit-exact replay of a model vector file through the FIR engine (eq_fir).
--
-- File (written by vunit_cfg.py from model/eq_fir.py's EqFir), one operation per line,
-- decimal integers; a tap is addressed in upload order (0 .. 2N - 1), a 45-bit result is
-- given as hi (bits 44..32, signed) and lo (bits 31..0 as a signed 32-bit integer):
--   0 bank tap m      coefficient write while the engine is idle
--   1 bank tap m      coefficient write at a random clock of the next sample's work from the
--                     MAC run on (several lines: several writes, at most MAX_WR); the results
--                     expected of that sample are those without it
--   2 bank tap m      coefficient write at one of the clocks 1 .. 5 of the next sample, so
--                     before its MAC run (at most 5 lines)
--   3 a b d0 d1 d2 d3 (hi lo) x 4  dly x 4
--                     sample: in_valid with in_a = a, in_b = b and the delays; expect y and
--                     dly at out_valid. Not compared: the results of a bank that was written
--                     during the MAC run
--   4 n               reset for n clocks while the engine is idle; in_valid during it is
--                     ignored
--   5 a b d0 d1 d2 d3 tr n
--                     sample, with rst for n clocks from clock tr on: no out_valid
--   6 bank tap m      coefficient write during a reset (a one-clock rst)
--   7 n               idle for n clocks (after a reset exactly n: no random gap)
--
-- Per sample the testbench also checks: out_valid comes exactly LAT = 2^G_SEG_LOG2 + 66 clocks
-- after in_valid; busy is '1' from the clock after in_valid up to the clock before
-- out_valid; in_valid while busy is ignored; in_a and in_b are needed only on the clock of
-- in_valid, d only at the clocks 1 .. 7 after it, cw_* only with cw_en (all scrambled
-- otherwise); y and dly don't
-- change from out_valid to the next in_valid, y not before the next lane sums; out_valid
-- never pulses at any other time; y and dly are 0 after a reset. Between samples the engine
-- idles 0 .. G_GAP clocks (random).
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use ieee.math_real.all;
use std.textio.all;

library vunit_lib;
context vunit_lib.vunit_context;

use work.eq_pkg.all;
use work.eq_fir_pkg.all;

entity tb_eq_fir is
  generic (
    runner_cfg  : string;
    output_path : string;
    G_FILE      : string   := "fir_vectors.txt";
    G_SEG_LOG2  : positive := 5;
    G_SEGS      : positive := 2;
    G_GAP       : natural  := 10;
    G_SEED      : positive := 1
  );
end entity;

architecture tb of tb_eq_fir is
  constant SEG    : natural := 2**G_SEG_LOG2;
  constant LAT    : natural := SEG + 66;
  constant T_LAST : natural := SEG + 5;              -- the MAC run's last read
  constant T_SUM  : natural := SEG + 10;             -- the lane sums begin
  constant MAX_WR : natural := 32;

  signal clk       : std_logic := '0';
  signal rst       : std_logic := '1';
  signal in_valid  : std_logic := '0';
  signal in_a      : sample_t := (others => '0');
  signal in_b      : sample_t := (others => '0');
  signal d         : fir_d_arr_t := (others => (others => '0'));
  signal cw_en     : std_logic := '0';
  signal cw_bank   : std_logic := '0';
  signal cw_addr   : unsigned(G_SEG_LOG2 + 4 downto 0) := (others => '0');
  signal cw_data   : fir_tap_t := (others => '0');
  signal busy      : std_logic;
  signal out_valid : std_logic;
  signal y         : fir_sum_arr_t;
  signal dly       : fir_dly_arr_t;

  signal done      : boolean := false;
  signal n_ovld    : natural := 0;
begin
  clk <= not clk after 5 ns when not done;

  dut : entity work.eq_fir
    generic map (G_SEG_LOG2 => G_SEG_LOG2, G_SEGS => G_SEGS)
    port map (
      clk => clk, rst => rst, in_valid => in_valid, in_a => in_a, in_b => in_b, d => d,
      cw_en => cw_en, cw_bank => cw_bank, cw_addr => cw_addr, cw_data => cw_data,
      busy => busy, out_valid => out_valid, y => y, dly => dly);

  p_mon : process (clk)
  begin
    if rising_edge(clk) then
      if out_valid = '1' then
        n_ovld <= n_ovld + 1;
      end if;
    end if;
  end process;

  p_main : process
    file f        : text;
    variable l    : line;
    variable op   : integer;
    variable a, b, n, tr, hi, lo : integer;
    variable dv   : integer_vector(0 to 3);
    variable ey   : fir_sum_arr_t;
    variable ed   : fir_dly_arr_t;
    variable oy   : fir_sum_arr_t := (others => (others => '0'));    -- the last results
    variable od   : fir_dly_arr_t := (others => (others => '0'));
    variable s1, s2 : positive := G_SEED;
    variable rnd  : real;
    type wr_t is record
      bk, tap, m : integer;
    end record;
    type wr_arr_t is array (0 to MAX_WR - 1) of wr_t;
    variable wq   : wr_arr_t;                 -- op 1
    variable nq   : natural := 0;
    variable iq   : natural := 0;
    variable undef : boolean_vector(0 to 1);  -- bank written during the MAC run
    variable eq   : wr_arr_t;                 -- op 2
    variable ne   : natural := 0;
    variable n_smp, n_err, n_wr, n_early, n_pk, n_rst : natural := 0;

    impure function urand(k : positive) return natural is   -- 0 .. k-1
    begin
      uniform(s1, s2, rnd);
      return integer(floor(rnd * real(k))) mod k;
    end function;

    procedure bad(msg : string) is
    begin
      n_err := n_err + 1;
      if n_err <= 10 then
        error("sample " & integer'image(n_smp) & ": " & msg);
      end if;
    end procedure;

    procedure drive_wr(w : wr_t) is
    begin
      cw_en   <= '1';
      cw_bank <= '1' when w.bk = 1 else '0';
      cw_addr <= to_unsigned(w.tap, cw_addr'length);
      cw_data <= to_signed(w.m, FIR_TAP_W);
    end procedure;

    procedure tick is
    begin
      wait until rising_edge(clk);
      if cw_en = '1' then                     -- a drive_wr before the next tick wins
        cw_en   <= '0';
        cw_bank <= '1' when urand(2) = 1 else '0';
        cw_addr <= to_unsigned(urand(2 * G_SEGS * SEG), cw_addr'length);
        cw_data <= to_signed(urand(2**FIR_TAP_W) - 2**(FIR_TAP_W - 1), FIR_TAP_W);
      end if;
      in_valid <= '0';
    end procedure;

    -- one idle clock: the results hold
    procedure idle is
    begin
      tick;
      if y /= oy or dly /= od then
        bad("y or dly changed while idle");
      end if;
      if busy /= '0' then
        bad("busy while idle");
      end if;
    end procedure;

    procedure scramble_d is
    begin
      for i in 0 to 3 loop
        d(i) <= to_unsigned(urand(G_SEGS * SEG), FIR_D_W);
      end loop;
    end procedure;

    procedure read_wr(variable w : out wr_t) is
      variable v0, v1, v2 : integer;
    begin
      read(l, v0); read(l, v1); read(l, v2);
      w := (v0, v1, v2);
    end procedure;

    procedure start_sample is
    begin
      read(l, a); read(l, b);
      for i in 0 to 3 loop
        read(l, dv(i));
      end loop;
      in_a     <= to_signed(a, SAMPLE_W);
      in_b     <= to_signed(b, SAMPLE_W);
      in_valid <= '1';
      idle;                                   -- the clock of in_valid: still the old results
      in_a <= not to_signed(a, SAMPLE_W);
      in_b <= to_signed(b, SAMPLE_W) xor x"A5A5A5";
      for i in 0 to 3 loop
        d(i) <= to_unsigned(dv(i), FIR_D_W);
      end loop;
    end procedure;

    procedure check_zero is
    begin
      oy := (others => (others => '0'));
      od := (others => (others => '0'));
      if y /= oy or dly /= od or busy /= '0' or out_valid /= '0' then
        bad("y, dly, busy or out_valid not 0 after a reset");
      end if;
    end procedure;

    variable w  : wr_t;
    variable ok : boolean;
  begin
    test_runner_setup(runner, runner_cfg);
    file_open(f, output_path & G_FILE, read_mode);
    tick; tick;
    rst <= '0';

    while not endfile(f) loop
      readline(f, l);
      read(l, op);
      case op is
        when 0 =>
          read_wr(w);
          drive_wr(w);
          idle;

        when 1 =>
          check(nq < MAX_WR, "too many writes for one sample (file error)");
          read_wr(wq(nq));
          nq := nq + 1;

        when 2 =>
          check(ne < 5, "too many early writes for one sample (file error)");
          read_wr(eq(ne));
          ne := ne + 1;

        when 3 =>
          start_sample;
          undef := (others => false);
          for i in 0 to 3 loop
            read(l, hi); read(l, lo);
            ey(i) := to_signed(hi, FIR_SUM_W - 32) & to_signed(lo, 32);
          end loop;
          for i in 0 to 3 loop
            read(l, lo);
            ed(i) := to_signed(lo, SAMPLE_W);
          end loop;
          -- clock t of the sample: set the inputs of clock t, then look at its end
          for t in 1 to LAT loop
            if t = 8 then
              scramble_d;
            end if;
            if ne > 0 and t >= 6 - ne and t <= 5 then
              drive_wr(eq(t - 6 + ne));
              n_early := n_early + 1;
            elsif iq < nq and t < LAT and t > 5 and urand(LAT - t) < nq - iq then
              drive_wr(wq(iq));                 -- in the file's order
              if t <= T_LAST then
                undef(wq(iq).bk) := true;
              end if;
              iq   := iq + 1;
              n_wr := n_wr + 1;
            end if;
            if t < LAT and urand(4 * LAT) < 3 then
              in_valid <= '1';                  -- ignored
              n_pk     := n_pk + 1;
            end if;
            exit when t = LAT;
            tick;
            if busy /= '1' or out_valid /= '0' then
              bad("busy = 0 or out_valid = 1 at clock " & integer'image(t));
            end if;
            if t = T_SUM and y /= oy then
              bad("y changed before the lane sums");
            end if;
          end loop;
          check(iq = nq, "a write was left over (testbench error)");
          nq := 0;
          iq := 0;
          ne := 0;
          -- clock LAT: the next operation may start in it; look at the results before
          wait for 1 ns;
          if out_valid /= '1' or busy /= '0' then
            bad("no out_valid, or busy, " & integer'image(LAT) & " clocks after in_valid");
          end if;
          for i in 0 to 3 loop
            if not undef(i / 2) and y(i) /= ey(i) then
              bad("y(" & integer'image(i) & ") = " & to_hstring(y(i)) & ", expected "
                  & to_hstring(ey(i)));
            end if;
            if dly(i) /= ed(i) then
              bad("dly(" & integer'image(i) & ") = " & integer'image(to_integer(dly(i)))
                  & ", expected " & integer'image(to_integer(ed(i))));
            end if;
          end loop;
          oy    := y;
          od    := dly;
          n_smp := n_smp + 1;
          for i in 1 to urand(G_GAP + 1) loop
            idle;
          end loop;

        when 4 | 6 =>
          rst <= '1';
          if op = 4 then
            read(l, n);
          else
            n := 1;
            read_wr(w);
            drive_wr(w);
          end if;
          for i in 1 to n loop
            in_valid <= '1' when urand(2) = 1 else '0';
            tick;
          end loop;
          rst <= '0';
          wait for 1 ns;
          check_zero;
          n_rst := n_rst + 1;

        when 7 =>
          read(l, n);
          for i in 1 to n loop
            idle;
          end loop;

        when 5 =>
          start_sample;
          read(l, tr); read(l, n);
          for t in 1 to tr - 1 loop
            tick;
            if busy /= '1' or out_valid /= '0' then
              bad("busy = 0 or out_valid = 1 before the reset");
            end if;
          end loop;
          rst <= '1';
          for i in 1 to n loop
            tick;
          end loop;
          rst <= '0';
          wait for 1 ns;
          check_zero;
          n_rst := n_rst + 1;

        when others =>
          failure("bad op " & integer'image(op));
      end case;
    end loop;
    file_close(f);
    for i in 1 to 2 * LAT loop
      tick;
    end loop;
    check_equal(n_ovld, n_smp, "out_valid pulses = samples");
    check_equal(n_err, 0, "differences from the model");
    check(n_smp > 0, "no sample in the file");
    info(integer'image(n_smp) & " samples, " & integer'image(n_wr) & " writes during or after and "
         & integer'image(n_early) & " just before a MAC run, " & integer'image(n_rst)
         & " resets, " & integer'image(n_pk) & " ignored in_valid pulses");
    done <= true;
    test_runner_cleanup(runner);
  end process;
end architecture;
