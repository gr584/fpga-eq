-- A counter's value carried from one clock domain into another.
--
-- cnt (clk_src) may change by at most +1 per clk_src cycle (wrapping round is fine). Its
-- Gray code then changes one bit at a time, so the value sampled in clk_dst is always the
-- count of a moment ago, never a mixture. q follows cnt by one clk_src cycle and three
-- clk_dst cycles; while clk_dst stops, q stands still and then catches up.
--
-- The delays from `gray` to `s1` must differ by less than one clk_src cycle: the board's
-- constraints bound them and mark s1 and s2 as a synchroniser. No reset: everything starts
-- from configuration. Portable VHDL-2008 subset (tools/vivado_check.sh).
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

entity gray_cross is
  generic (
    G_W : positive := 32
  );
  port (
    clk_src : in  std_logic;
    cnt     : in  unsigned(G_W - 1 downto 0);   -- a register in clk_src
    clk_dst : in  std_logic;
    q       : out unsigned(G_W - 1 downto 0)
  );
end entity;

architecture rtl of gray_cross is
  signal gray   : std_logic_vector(G_W - 1 downto 0) := (others => '0');
  signal s1, s2 : std_logic_vector(G_W - 1 downto 0) := (others => '0');
  signal bin    : unsigned(G_W - 1 downto 0) := (others => '0');
begin

  p_src : process (clk_src)
  begin
    if rising_edge(clk_src) then
      gray <= std_logic_vector(cnt xor shift_right(cnt, 1));
    end if;
  end process;

  p_dst : process (clk_dst)
    variable b : std_logic_vector(G_W - 1 downto 0);
  begin
    if rising_edge(clk_dst) then
      s1 <= gray;
      s2 <= s1;
      b(G_W - 1) := s2(G_W - 1);
      for i in G_W - 2 downto 0 loop
        b(i) := b(i + 1) xor s2(i);
      end loop;
      bin <= unsigned(b);
    end if;
  end process;

  q <= bin;

end architecture;
