-- Cmod A7 clocks (clock plan D, docs/cmoda7-board.md "Clock"): a PLLE2 on the
-- 50 MHz oscillator X501 (DIP pin 18), D = 1, M = 29 (VCO 1450 MHz):
--   CLKOUT0 / 4  = 362.5 MHz   clk_ser, the S/PDIF output serializers (OSERDESE2 4:1)
--   CLKOUT1 / 16 = 90.625 MHz  clk, everything else
-- Both from the same VCO through BUFGs, so the core hands its 4-bit words to the
-- serializers synchronously. Nothing in the design runs without X501.
--
-- Reset: rst (synchronous to clk) is held while the PLL is not locked (lock_sync: a dip of
-- LOCKED of any length counts, also while clk stands still) and for 256 clocks after it locks;
-- again whenever it loses lock.
--
-- locked: the PLL's LOCKED pin itself, for an LED and the wire to the XIAO: it needs no
-- clock, so it shows a missing or stopped oscillator, when nothing clocked can.
--
-- Everything that watches the lock is in rtl/common/lock_monitor.vhd and runs on CFGMCLK, the
-- configuration logic's own oscillator (65 MHz nominal, +/-50 %, from STARTUPE2), which is
-- independent of X501 and of the board's 12 MHz: the loss counter, the time each loss lasted,
-- the test that holds the PLL in reset (the 'B' command), and the watchdog. The watchdog
-- resets the PLL (32 cycles) whenever it has stayed unlocked for 2^20 cycles (10.7 to 32 ms),
-- so it locks again after the oscillator starts late or comes back. By itself the PLL locks
-- again in well under 1 ms, so the watchdog does nothing while X501 runs.
--
-- clk_mon: CFGMCLK, for the board sensors, which measure its frequency (it turns the outage
-- times into seconds, and shows that the watchdog's clock runs).
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library unisim;
use unisim.vcomponents.all;

entity cmoda7_clock is
  port (
    osc_pin : in  std_logic;              -- X501 (DIP pin 18, N3, MRCC)
    clk     : out std_logic;              -- 90.625 MHz
    clk_ser : out std_logic;              -- 362.5 MHz
    rst     : out std_logic;              -- synchronous to clk
    locked  : out std_logic;              -- the PLL's LOCKED, unregistered
    clk_mon : out std_logic;              -- CFGMCLK, 65 MHz +/-50 %
    ticks   : out unsigned(31 downto 0);  -- its cycles since configuration (clk_mon domain)
    -- lock_monitor's, all in the clk domain
    tst_go  : in  std_logic;              -- test: hold the PLL in reset ...
    tst_len : in  unsigned(23 downto 0);  -- ... for this many clk_mon cycles
    up_s    : in  unsigned(31 downto 0);  -- seconds since configuration (cmoda7_sensors)
    snap    : in  std_logic;              -- ev is copied into a record on this clock edge
    n_loss  : out unsigned(31 downto 0);  -- lock losses since configuration
    n_wd    : out unsigned(31 downto 0);  -- watchdog resets
    n_test  : out unsigned(15 downto 0);  -- resets by the test
    max_out : out unsigned(31 downto 0);  -- time unlocked at the longest loss, clk_mon cycles
    ev      : out std_logic_vector(159 downto 0)  -- one of the last 32 losses
  );
end entity;

architecture rtl of cmoda7_clock is
  signal pll_fb, pll_c0, pll_c1, pll_lock, pll_rst : std_logic;
  signal clk_i : std_logic;

  -- clk domain
  signal lk        : std_logic;
  signal rst_cnt   : unsigned(7 downto 0) := (others => '0');
  signal rst_i     : std_logic := '1';
  -- The reset reaches several thousand flip-flops; let synthesis replicate it.
  attribute max_fanout : integer;
  attribute max_fanout of rst_i : signal is 128;

  signal cfgmclk_u, cfgmclk : std_logic;
begin

  u_pll : PLLE2_BASE
    generic map (
      CLKIN1_PERIOD => 20.0, DIVCLK_DIVIDE => 1, CLKFBOUT_MULT => 29,
      CLKOUT0_DIVIDE => 4, CLKOUT1_DIVIDE => 16, BANDWIDTH => "OPTIMIZED")
    port map (
      CLKIN1 => osc_pin, CLKFBIN => pll_fb, CLKFBOUT => pll_fb,
      CLKOUT0 => pll_c0, CLKOUT1 => pll_c1, CLKOUT2 => open, CLKOUT3 => open,
      CLKOUT4 => open, CLKOUT5 => open,
      LOCKED => pll_lock, RST => pll_rst, PWRDWN => '0');

  u_bufg_ser  : BUFG port map (I => pll_c0, O => clk_ser);
  u_bufg_core : BUFG port map (I => pll_c1, O => clk_i);

  clk    <= clk_i;
  rst    <= rst_i;
  locked <= pll_lock;

  -- Reset from the lock: held for 256 clocks after lock.
  u_lk : entity work.lock_sync
    port map (clk => clk_i, lock_a => pll_lock, lk => lk);

  p_rst : process (clk_i)
  begin
    if rising_edge(clk_i) then
      if lk = '0' then
        rst_cnt <= (others => '0');
        rst_i   <= '1';
      elsif rst_cnt /= 255 then
        rst_cnt <= rst_cnt + 1;
        rst_i   <= '1';
      else
        rst_i   <= '0';
      end if;
    end if;
  end process;

  u_startup : STARTUPE2
    generic map (PROG_USR => "FALSE", SIM_CCLK_FREQ => 0.0)
    port map (
      CFGCLK => open, CFGMCLK => cfgmclk_u, EOS => open, PREQ => open,
      CLK => '0', GSR => '0', GTS => '0', KEYCLEARB => '1', PACK => '0',
      USRCCLKO => '0', USRCCLKTS => '1',    -- CCLK (the flash's clock) left alone
      USRDONEO => '1', USRDONETS => '1');   -- DONE left as configuration set it

  u_bufg_cfg : BUFG port map (I => cfgmclk_u, O => cfgmclk);

  clk_mon <= cfgmclk;

  u_mon : entity work.lock_monitor
    port map (
      clk_mon => cfgmclk, lock_a => pll_lock, pll_rst => pll_rst,
      ticks => ticks,
      clk => clk_i, rst => rst_i, tst_go => tst_go, tst_len => tst_len,
      up_s => up_s, snap => snap,
      n_loss => n_loss, n_wd => n_wd, n_test => n_test,
      max_out => max_out, ev => ev);

end architecture;
