-- Cmod A7 clocks (clock plan D, docs/cmod-a7-transition.md "Clock"): a PLLE2 on the
-- 50 MHz oscillator X501 (DIP pin 18), D = 1, M = 29 (VCO 1450 MHz):
--   CLKOUT0 / 4  = 362.5 MHz   clk_ser, the S/PDIF output serializers (OSERDESE2 4:1)
--   CLKOUT1 / 16 = 90.625 MHz  clk, everything else
-- Both from the same VCO through BUFGs, so the core hands its 4-bit words to the
-- serializers synchronously. Nothing in the design runs without X501.
--
-- Reset: rst (synchronous to clk) is held while the PLL is not locked (LOCKED
-- synchronised into clk) and for 256 clocks after it locks; again whenever it loses lock.
--
-- locked: the PLL's LOCKED pin itself, for an LED: it needs no clock, so it shows a
-- missing or stopped oscillator, when nothing clocked can.
--
-- Watchdog: the PLL is reset (32 cycles) whenever it has stayed unlocked for 2^20 cycles
-- of CFGMCLK (the configuration logic's own oscillator, 65 MHz nominal, +/-50 %, from
-- STARTUPE2: 10.7 to 32 ms), so it locks again after the oscillator starts late or comes
-- back. That clock is independent of X501 and of the board's 12 MHz. The PLL locks in
-- well under 1 ms (it did in the trial build on the board, 2026-12-12), so the watchdog
-- does nothing while X501 runs.
--
-- Counters (8 bits, mod 256, in the clk domain; neither is cleared by rst, only by
-- configuration, so a lock loss does not erase its own count):
--   n_loss: relocks after the first lock = lock losses survived
--   n_wd:   watchdog resets of the PLL (Gray-coded across from CFGMCLK)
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
    n_loss  : out unsigned(7 downto 0);   -- clk domain
    n_wd    : out unsigned(7 downto 0)    -- clk domain
  );
end entity;

architecture rtl of cmoda7_clock is
  signal pll_fb, pll_c0, pll_c1, pll_lock, pll_rst : std_logic;
  signal clk_i : std_logic;

  -- clk domain
  signal lock_sync : std_logic_vector(1 downto 0) := (others => '0');
  signal rst_cnt   : unsigned(7 downto 0) := (others => '0');
  signal rst_i     : std_logic := '1';
  -- The reset reaches several thousand flip-flops; let synthesis replicate it.
  attribute max_fanout : integer;
  attribute max_fanout of rst_i : signal is 128;
  signal lk_prev   : std_logic := '0';
  signal lk_ever   : std_logic := '0';
  signal loss_cnt  : unsigned(7 downto 0) := (others => '0');
  signal wd_s1, wd_s2 : std_logic_vector(7 downto 0) := (others => '0');
  signal wd_bin    : unsigned(7 downto 0) := (others => '0');

  -- CFGMCLK domain
  signal cfgmclk_u, cfgmclk : std_logic;
  signal wl_s      : std_logic_vector(1 downto 0) := (others => '0');
  signal wl_wait   : unsigned(19 downto 0) := (others => '0');
  signal wl_pulse  : unsigned(4 downto 0) := (others => '0');
  signal wd_cnt    : unsigned(7 downto 0) := (others => '0');
  signal wd_gray   : std_logic_vector(7 downto 0) := (others => '0');

  attribute ASYNC_REG : string;
  attribute ASYNC_REG of lock_sync, wd_s1, wd_s2, wl_s : signal is "TRUE";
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
  p_rst : process (clk_i)
  begin
    if rising_edge(clk_i) then
      lock_sync <= lock_sync(0) & pll_lock;
      if lock_sync(1) = '0' then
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

  -- Lock losses, counted at the relock (while unlocked the clock may not run), and the
  -- watchdog's count from CFGMCLK. No reset: both start from configuration.
  p_cnt : process (clk_i)
    variable b : std_logic_vector(7 downto 0);
  begin
    if rising_edge(clk_i) then
      lk_prev <= lock_sync(1);
      if lock_sync(1) = '1' and lk_prev = '0' then
        if lk_ever = '1' then
          loss_cnt <= loss_cnt + 1;
        end if;
        lk_ever <= '1';
      end if;
      wd_s1 <= wd_gray;
      wd_s2 <= wd_s1;
      b(7) := wd_s2(7);
      for i in 6 downto 0 loop
        b(i) := b(i + 1) xor wd_s2(i);
      end loop;
      wd_bin <= unsigned(b);
    end if;
  end process;

  n_loss <= loss_cnt;
  n_wd   <= wd_bin;

  ---------------------------------------------------------------------------
  -- Watchdog on CFGMCLK
  ---------------------------------------------------------------------------
  u_startup : STARTUPE2
    generic map (PROG_USR => "FALSE", SIM_CCLK_FREQ => 0.0)
    port map (
      CFGCLK => open, CFGMCLK => cfgmclk_u, EOS => open, PREQ => open,
      CLK => '0', GSR => '0', GTS => '0', KEYCLEARB => '1', PACK => '0',
      USRCCLKO => '0', USRCCLKTS => '1',    -- CCLK (the flash's clock) left alone
      USRDONEO => '1', USRDONETS => '1');   -- DONE left as configuration set it

  u_bufg_cfg : BUFG port map (I => cfgmclk_u, O => cfgmclk);

  pll_rst <= '1' when wl_pulse /= 0 else '0';

  p_wd : process (cfgmclk)
    variable n : unsigned(7 downto 0);
  begin
    if rising_edge(cfgmclk) then
      wl_s <= wl_s(0) & pll_lock;
      if wl_pulse /= 0 then
        wl_pulse <= wl_pulse - 1;
      end if;
      if wl_s(1) = '1' or wl_pulse /= 0 then
        wl_wait <= (others => '0');
      elsif wl_wait = 2 ** 20 - 1 then
        wl_wait  <= (others => '0');
        wl_pulse <= (others => '1');
        n        := wd_cnt + 1;
        wd_cnt   <= n;
        wd_gray  <= std_logic_vector(n xor shift_right(n, 1));
      else
        wl_wait <= wl_wait + 1;
      end if;
    end if;
  end process;

end architecture;
