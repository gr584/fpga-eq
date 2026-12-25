-- Lowest and highest value, sum and number of the readings in a window.
--
-- en: x is a reading. snap: the window ends; the outputs before this clock edge are its
-- result (the reader copies them on the same edge), and a reading that comes with snap is the
-- first of the next window, so none is lost or counted twice. An empty window has n = 0,
-- lo = all ones, hi = 0, sum = 0. After 65535 readings n and sum stop (they still give a
-- right average), lo and hi go on.
--
-- No reset: a window simply goes on. Portable VHDL-2008 subset (tools/vivado_check.sh).
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

entity stat_window is
  port (
    clk  : in  std_logic;
    snap : in  std_logic;
    en   : in  std_logic;
    x    : in  unsigned(15 downto 0);
    n    : out unsigned(15 downto 0);
    lo   : out unsigned(15 downto 0);
    hi   : out unsigned(15 downto 0);
    sum  : out unsigned(31 downto 0)
  );
end entity;

architecture rtl of stat_window is
  constant ALL1 : unsigned(15 downto 0) := (others => '1');
  signal n_r    : unsigned(15 downto 0) := (others => '0');
  signal lo_r   : unsigned(15 downto 0) := (others => '1');
  signal hi_r   : unsigned(15 downto 0) := (others => '0');
  signal sum_r  : unsigned(31 downto 0) := (others => '0');
begin

  p : process (clk)
  begin
    if rising_edge(clk) then
      if snap = '1' then
        if en = '1' then
          n_r   <= to_unsigned(1, 16);
          lo_r  <= x;
          hi_r  <= x;
          sum_r <= resize(x, 32);
        else
          n_r   <= (others => '0');
          lo_r  <= (others => '1');
          hi_r  <= (others => '0');
          sum_r <= (others => '0');
        end if;
      elsif en = '1' then
        if x < lo_r then lo_r <= x; end if;
        if x > hi_r then hi_r <= x; end if;
        if n_r /= ALL1 then
          n_r   <= n_r + 1;
          sum_r <= sum_r + x;
        end if;
      end if;
    end if;
  end process;

  n   <= n_r;
  lo  <= lo_r;
  hi  <= hi_r;
  sum <= sum_r;

end architecture;
