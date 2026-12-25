-- A PLL's lock signal in a clock domain, which misses no loss, however short.
--
-- `held` is cleared asynchronously while lock_a is low, so a dip shorter than a clock
-- cycle, or one while clk stands still, is caught too. It is released on clk: its last bit
-- goes high at the second rising edge after lock_a, so at least one edge sees it low. The two
-- plain flip-flops after it make the falling side safe to use (it comes at any time).
--
-- lk is low for at least two clk cycles for every dip of lock_a; it falls at the 2nd clock
-- edge after lock_a falls and rises at the 4th after it rises. The board's constraints exclude the clear pins of
-- `held` from timing and mark the flip-flops as a synchroniser. Portable VHDL-2008 subset
-- (tools/vivado_check.sh).
library ieee;
use ieee.std_logic_1164.all;

entity lock_sync is
  port (
    clk    : in  std_logic;
    lock_a : in  std_logic;     -- asynchronous, high = locked
    lk     : out std_logic      -- clk domain
  );
end entity;

architecture rtl of lock_sync is
  signal held : std_logic_vector(1 downto 0) := (others => '0');
  signal sy   : std_logic_vector(1 downto 0) := (others => '0');
begin

  p_held : process (clk, lock_a)
  begin
    if lock_a = '0' then
      held <= (others => '0');
    elsif rising_edge(clk) then
      held <= held(0) & '1';
    end if;
  end process;

  p_sy : process (clk)
  begin
    if rising_edge(clk) then
      sy <= sy(0) & held(1);
    end if;
  end process;

  lk <= sy(1);

end architecture;
