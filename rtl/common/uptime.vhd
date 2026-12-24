-- Seconds since configuration, and since the last reset.
--
-- up_s starts at 0 when the FPGA is configured and is never cleared by rst, so a reset
-- (on the Cmod A7: every loss of the PLL's lock) does not restart it. run_s is the time
-- since rst was last active, from the same second ticks, so it can be up to 1 s off.
-- Before the first reset after configuration ends, run_s = up_s.
--
-- Both count clk: while clk stops (the PLL unlocked) they stand still. 32 bits last 136
-- years. Portable VHDL-2008 subset (tools/vivado_check.sh).
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

entity uptime is
  generic (
    G_CLK_HZ : positive := 90_625_000     -- clk cycles per second
  );
  port (
    clk, rst : in  std_logic;
    up_s     : out unsigned(31 downto 0); -- seconds since configuration
    run_s    : out unsigned(31 downto 0)  -- seconds since rst was last active
  );
end entity;

architecture rtl of uptime is
  signal pre   : natural range 0 to G_CLK_HZ - 1 := 0;
  signal up    : unsigned(31 downto 0) := (others => '0');
  signal start : unsigned(31 downto 0) := (others => '0');  -- `up` at the last reset
  signal run_r : unsigned(31 downto 0) := (others => '0');
begin

  p_up : process (clk)
  begin
    if rising_edge(clk) then
      if pre = G_CLK_HZ - 1 then
        pre <= 0;
        up  <= up + 1;
      else
        pre <= pre + 1;
      end if;
      run_r <= up - start;
      if rst = '1' then                   -- `pre` and `up` go on
        start <= up;
        run_r <= (others => '0');
      end if;
    end if;
  end process;

  up_s  <= up;
  run_s <= run_r;

end architecture;
