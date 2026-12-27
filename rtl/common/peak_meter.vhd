-- Largest |sample| in a window: 0 .. 2^23.
--
-- en: x is a sample. snap: the window ends; the output before this clock edge is its result
-- (the reader copies it on the same edge), and a sample that comes with snap is the first of
-- the next window, so none is lost or counted twice (as in stat_window.vhd).
--
-- No reset: a window simply goes on. Portable VHDL-2008 subset (tools/vivado_check.sh).
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

use work.eq_pkg.all;

entity peak_meter is
  port (
    clk  : in  std_logic;
    snap : in  std_logic;
    en   : in  std_logic;
    x    : in  sample_t;
    peak : out unsigned(SAMPLE_W - 1 downto 0)
  );
end entity;

architecture rtl of peak_meter is
  signal p : unsigned(SAMPLE_W - 1 downto 0) := (others => '0');
begin

  process (clk)
    variable m : unsigned(SAMPLE_W - 1 downto 0);
  begin
    if rising_edge(clk) then
      m := unsigned(abs(x));                        -- abs(-2^23) = 2^23 as an unsigned number
      if snap = '1' then
        p <= (others => '0');
      end if;
      if en = '1' and (snap = '1' or m > p) then
        p <= m;
      end if;
    end if;
  end process;

  peak <= p;

end architecture;
