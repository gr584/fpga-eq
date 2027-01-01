-- Switch-off timer: off goes high when `active` has been low for G_OFF_MS milliseconds
-- without a break, and low again on the clock after `active` comes back.
--
-- eq_board_core: active = the receiver is locked or auto idle is off,
-- off = the optical output is dark.
--
-- rst: on, and the time starts again. Portable VHDL-2008 subset (tools/vivado_check.sh).
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

entity idle_off is
  generic (
    G_CLK_HZ : positive := 90_625_000;    -- clk cycles per second
    G_OFF_MS : positive := 60_000
  );
  port (
    clk, rst : in  std_logic;
    active   : in  std_logic;
    off      : out std_logic
  );
end entity;

architecture rtl of idle_off is
  constant MS_CLKS : positive := G_CLK_HZ / 1000;
  signal pre   : natural range 0 to MS_CLKS - 1 := 0;
  signal ms    : natural range 0 to G_OFF_MS - 1 := 0;
  signal off_r : std_logic := '0';
begin

  p_cnt : process (clk)
  begin
    if rising_edge(clk) then
      if rst = '1' or active = '1' then
        pre   <= 0;
        ms    <= 0;
        off_r <= '0';
      elsif pre /= MS_CLKS - 1 then
        pre <= pre + 1;
      else
        pre <= 0;
        if ms /= G_OFF_MS - 1 then
          ms <= ms + 1;
        else
          off_r <= '1';
        end if;
      end if;
    end if;
  end process;

  off <= off_r;

end architecture;
