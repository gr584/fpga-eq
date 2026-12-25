-- stat_window: against a model over random readings and window ends, and its limits.
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use ieee.math_real.all;

library vunit_lib;
context vunit_lib.vunit_context;

entity tb_stat_window is
  generic (runner_cfg : string);
end entity;

architecture sim of tb_stat_window is
  constant T   : time := 10 ns;
  signal clk   : std_logic := '0';
  signal snap, en : std_logic := '0';
  signal x     : unsigned(15 downto 0) := (others => '0');
  signal n, lo, hi : unsigned(15 downto 0);
  signal sum   : unsigned(31 downto 0);
begin
  clk <= not clk after T / 2;

  dut : entity work.stat_window
    port map (clk => clk, snap => snap, en => en, x => x, n => n, lo => lo, hi => hi,
              sum => sum);

  p_main : process
    variable s1, s2 : positive := 42;
    variable r      : real;
    variable m_n, m_lo, m_hi : natural;
    variable m_sum  : natural;
    variable total, seen : natural := 0;
    impure function rnd(k : natural) return natural is     -- 0 .. k - 1
    begin
      uniform(s1, s2, r);
      return integer(floor(r * real(k)));
    end function;
    procedure clear is
    begin
      m_n := 0; m_lo := 65535; m_hi := 0; m_sum := 0;
    end procedure;
  begin
    test_runner_setup(runner, runner_cfg);
    while test_suite loop
      if run("random") then
        clear;
        for i in 1 to 20000 loop
          wait until falling_edge(clk);
          check_equal(n, m_n, "n");
          check_equal(lo, m_lo, "lo");
          check_equal(hi, m_hi, "hi");
          check_equal(sum, m_sum, "sum");
          en <= '1' when rnd(3) = 0 else '0';
          if rnd(40) = 0 then snap <= '1'; else snap <= '0'; end if;
          x  <= to_unsigned(rnd(65536), 16);
          wait for 1 ns;
          if snap = '1' then
            seen := seen + m_n;             -- what the reader copies on this edge
            clear;
          end if;
          if en = '1' then
            total := total + 1;
            m_n   := m_n + 1;
            m_lo  := minimum(m_lo, to_integer(x));
            m_hi  := maximum(m_hi, to_integer(x));
            m_sum := m_sum + to_integer(x);
          end if;
        end loop;
        check_equal(seen + m_n, total, "every reading in exactly one window");
      elsif run("full") then
        en <= '1';
        x  <= to_unsigned(50000, 16);
        for i in 1 to 65535 loop
          wait until rising_edge(clk);
        end loop;
        wait until falling_edge(clk);
        check_equal(n, 65535, "n at its end");
        check(sum = to_unsigned(65535, 16) * to_unsigned(50000, 16), "sum at its end");
        x <= to_unsigned(7, 16);
        wait until falling_edge(clk);
        check_equal(n, 65535, "n stays");
        check(sum = to_unsigned(65535, 16) * to_unsigned(50000, 16), "sum stays");
        check_equal(lo, 7, "lo goes on");
        check_equal(hi, 50000, "hi");
      end if;
    end loop;
    test_runner_cleanup(runner);
  end process;

  test_runner_watchdog(runner, 10 ms);
end architecture;
