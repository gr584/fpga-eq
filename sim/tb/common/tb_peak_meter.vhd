-- peak_meter against a one-line model: samples and the end of the window (snap) at random
-- clocks, often on the same one; full scale of both signs.
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use ieee.math_real.all;

library vunit_lib;
context vunit_lib.vunit_context;

use work.eq_pkg.all;

entity tb_peak_meter is
  generic (runner_cfg : string);
end entity;

architecture tb of tb_peak_meter is
  signal clk  : std_logic := '0';
  signal snap : std_logic := '0';
  signal en   : std_logic := '0';
  signal x    : sample_t := (others => '0');
  signal peak : unsigned(SAMPLE_W - 1 downto 0);
  signal done : boolean := false;
begin
  clk <= not clk after 5 ns when not done;

  dut : entity work.peak_meter port map (clk => clk, snap => snap, en => en, x => x, peak => peak);

  p_main : process
    variable s1, s2 : positive := 5;
    variable r      : real;
    variable top    : natural := 0;
    variable v      : integer;
    variable n_both, n_full, n_empty : natural := 0;

    impure function urand(n : positive) return natural is   -- 0 .. n-1
    begin
      uniform(s1, s2, r);
      return integer(floor(r * real(n))) mod n;
    end function;
  begin
    test_runner_setup(runner, runner_cfg);
    for i in 1 to 20000 loop
      case urand(20) is
        when 0      => v := -2 ** 23;
        when 1      => v := 2 ** 23 - 1;
        when 2      => v := 0;
        when others => v := (urand(2 ** 24) - 2 ** 23) / 2 ** urand(20);
      end case;
      x    <= to_signed(v, SAMPLE_W);
      en   <= '1' when urand(3) = 0 else '0';
      snap <= '1' when urand(6) = 0 else '0';
      wait until rising_edge(clk);
      check_equal(peak, to_unsigned(top, SAMPLE_W), "peak, clock " & integer'image(i));
      if snap = '1' and top = 0 then n_empty := n_empty + 1; end if;
      if snap = '1' then top := 0; end if;
      if en = '1' then top := maximum(top, abs to_integer(x)); end if;
      if en = '1' and snap = '1' then n_both := n_both + 1; end if;
      if top = 2 ** 23 then n_full := n_full + 1; end if;
    end loop;
    check(n_both > 100 and n_full > 100 and n_empty > 100, "cases not met");
    done <= true;
    test_runner_cleanup(runner);
  end process;
end architecture;
