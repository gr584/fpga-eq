-- Testbench of the Cmod A7's EQ block rtl/eq/eq_block.vhd (eq_ctl + eq_iir): commands,
-- status and audio against the model (model/eq_iir.py EqCtl on EqIir; the script comes
-- from sim/tb/eq/vunit_cfg.py), one operation per line, 32-bit values as signed integers:
--
--   1 data ok                start ('A'); ok = the expected verdict
--   2 word ok                one upload word ('D')
--   3 crc ok                 commit ('X')
--   4 data ok                bypass ('Y')
--   5 bank byp open chg crc commits   check the status outputs
--   6 a b ya yb              one sample: in_valid with in_a = a, in_b = b; expect out_a =
--                            ya, out_b = yb at out_valid (20N + 27 clocks later)
--   7                        reset: rst for 2 clocks
--
-- Commands and samples take turns, so the order is the model's: each command waits
-- until the block is not busy plus a random 0..3 clocks and holds `data` until the
-- next one; a sample waits for its out_valid, then 0..3 clocks.
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use ieee.math_real.all;
use std.textio.all;

library vunit_lib;
context vunit_lib.vunit_context;

use work.eq_pkg.all;

entity tb_eq_block is
  generic (
    runner_cfg   : string;
    output_path  : string;
    G_FILE       : string   := "block_vectors.txt";
    G_STAGE_LOG2 : positive := 1;
    G_SEED       : positive := 1
  );
end entity;

architecture tb of tb_eq_block is
  constant LAT : natural := 20 * 2**G_STAGE_LOG2 + 27;

  signal clk       : std_logic := '0';
  signal rst       : std_logic := '1';
  signal start, word, commit, set_byp : std_logic := '0';
  signal data      : std_logic_vector(31 downto 0) := (others => '0');
  signal busy, ok, bad : std_logic;
  signal in_valid  : std_logic := '0';
  signal in_a      : sample_t := (others => '0');
  signal in_b      : sample_t := (others => '0');
  signal out_valid : std_logic;
  signal out_a     : sample_t;
  signal out_b     : sample_t;
  signal st_bypass, st_bank, st_open, st_change : std_logic;
  signal st_crc    : std_logic_vector(31 downto 0);
  signal st_commits : unsigned(31 downto 0);
  signal done      : boolean := false;
begin
  clk <= not clk after 5 ns when not done;

  dut : entity work.eq_block
    generic map (G_STAGE_LOG2 => G_STAGE_LOG2)
    port map (
      clk => clk, rst => rst, start => start, word => word, commit => commit,
      set_byp => set_byp, data => data, busy => busy, ok => ok, bad => bad,
      in_valid => in_valid, in_a => in_a, in_b => in_b, out_valid => out_valid,
      out_a => out_a, out_b => out_b, st_bypass => st_bypass, st_bank => st_bank,
      st_open => st_open, st_change => st_change, st_crc => st_crc,
      st_commits => st_commits);

  p_main : process
    file f        : text;
    variable l    : line;
    variable op, a, b, c, d, e, g : integer;
    variable s1   : positive := G_SEED;
    variable s2   : positive := 3;
    variable n_cmd, n_smp, n_err, n_bad : natural := 0;

    impure function urand(n : positive) return natural is   -- 0 .. n-1
      variable r : real;
    begin
      uniform(s1, s2, r);
      return integer(floor(r * real(n))) mod n;
    end function;

    procedure tick is
    begin
      wait until rising_edge(clk);
    end procedure;

    procedure cmd(signal s : out std_logic; v : integer; exp_ok : boolean; msg : string) is
    begin
      while busy = '1' loop
        tick;
      end loop;
      for i in 1 to urand(4) loop
        tick;
      end loop;
      data <= std_logic_vector(to_signed(v, 32));
      s    <= '1';
      tick;
      s    <= '0';
      tick;
      check_equal(ok, exp_ok, msg & ": ok (command " & integer'image(n_cmd) & ")");
      check_equal(bad, not exp_ok, msg & ": bad (command " & integer'image(n_cmd) & ")");
      if not exp_ok then
        n_bad := n_bad + 1;
      end if;
      n_cmd := n_cmd + 1;
    end procedure;
  begin
    test_runner_setup(runner, runner_cfg);
    file_open(f, output_path & G_FILE, read_mode);
    tick; tick;
    rst <= '0';
    tick;

    while not endfile(f) loop
      readline(f, l);
      read(l, op);
      case op is
        when 1 =>
          read(l, a); read(l, b);
          cmd(start, a, b = 1, "start");
        when 2 =>
          read(l, a); read(l, b);
          cmd(word, a, b = 1, "word");
        when 3 =>
          read(l, a); read(l, b);
          cmd(commit, a, b = 1, "commit");
        when 4 =>
          read(l, a); read(l, b);
          cmd(set_byp, a, b = 1, "bypass");
        when 5 =>
          read(l, a); read(l, b); read(l, c); read(l, d); read(l, e); read(l, g);
          while busy = '1' loop
            tick;
          end loop;
          check_equal(st_bank, a = 1, "status: bank");
          check_equal(st_bypass, b = 1, "status: bypass");
          check_equal(st_open, c = 1, "status: upload open");
          check_equal(st_change, d = 1, "status: change");
          check_equal(st_crc, std_logic_vector(to_signed(e, 32)), "status: crc");
          check_equal(st_commits, to_unsigned(g, 32), "status: commits");
        when 6 =>
          read(l, a); read(l, b); read(l, c); read(l, d);
          while busy = '1' loop
            tick;
          end loop;
          in_a     <= to_signed(a, SAMPLE_W);
          in_b     <= to_signed(b, SAMPLE_W);
          in_valid <= '1';
          tick;
          in_valid <= '0';
          for i in 1 to LAT loop
            tick;
          end loop;
          check_equal(out_valid, '1', "out_valid");
          if out_a /= to_signed(c, SAMPLE_W) or out_b /= to_signed(d, SAMPLE_W) then
            n_err := n_err + 1;
            if n_err <= 10 then
              error("sample " & integer'image(n_smp) & ": got " &
                    integer'image(to_integer(out_a)) & " " & integer'image(to_integer(out_b)) &
                    ", expected " & integer'image(c) & " " & integer'image(d));
            end if;
          end if;
          n_smp := n_smp + 1;
          for i in 1 to urand(4) loop
            tick;
          end loop;
        when 7 =>
          rst <= '1';
          tick; tick;
          rst <= '0';
          tick;
        when others =>
          failure("bad vector file line, op " & integer'image(op));
      end case;
    end loop;
    file_close(f);
    check_equal(n_err, 0, "samples that differ from the model");
    info(integer'image(n_cmd) & " commands (" & integer'image(n_bad) & " rejected), " &
         integer'image(n_smp) & " samples");
    done <= true;
    test_runner_cleanup(runner);
  end process;

  test_runner_watchdog(runner, 500 ms);
end architecture;
