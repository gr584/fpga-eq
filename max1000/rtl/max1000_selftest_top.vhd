-- MAX1000 (10M08SAU169C8G) self-test top level: PLL + reset + selftest_core.
-- Needs nothing but the USB cable: an internal S/PDIF source feeds eq_rx_asrc, and the
-- 48 kHz output plus status stream to the PC over the FT2232H's UART channel (COM port
-- with serial number AR1PA6Y0B). Usage: max1000/README.md, "Self-test".
--
-- Pins (MAX1000 user guide, July 2017):
--   clk12m    PIN_H6  12 MHz oscillator
--   uart_rxd  PIN_A4  FT2232H BDBUS0 (TXD of the PC side) -> FPGA
--   uart_txd  PIN_B4  FPGA -> FT2232H BDBUS1 (RXD)
--   btn_n     PIN_E6  USER_BTN, low when pressed: cycles the source rate
--   spdif_out         eq_rx_asrc S/PDIF output
--   test_out          copy of the internal source line, for a scope
--             These two come from max1000/quartus_selftest/pins_mkr.tcl (MKR header J2,
--             default) or pins_pmod.tcl (Pmod J6): max1000/build_selftest.sh [mkr|pmod].
--   led[7:0]  LED8..LED1 = PIN_D8 C10 C9 B10 A10 A11 A9 A8, active high
-- PLL and reset as in max1000_top (12 MHz * 213 / 26 = 98.3077 MHz).
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

use work.eq_pkg.all;

entity max1000_selftest_top is
  generic (
    G_FS_CODE : natural := 2;           -- source rate after configuration: 44.1 kHz
    G_PPM     : integer := 150;         -- source clock offset
    G_BAUD    : natural := 6_000_000
  );
  port (
    clk12m    : in  std_logic;
    uart_rxd  : in  std_logic;
    uart_txd  : out std_logic;
    btn_n     : in  std_logic;
    spdif_out : out std_logic;
    test_out  : out std_logic;
    led       : out std_logic_vector(7 downto 0)
  );
end entity;

architecture rtl of max1000_selftest_top is
  constant CLK_HZ : natural := 98_307_692;   -- 12 MHz * 213 / 26

  -- altpll with a minimal declaration (see max1000_top for why).
  component altpll
    generic (
      bandwidth_type         : string;
      clk0_divide_by         : natural;
      clk0_duty_cycle        : natural;
      clk0_multiply_by       : natural;
      clk0_phase_shift       : string;
      compensate_clock       : string;
      inclk0_input_frequency : natural;
      intended_device_family : string;
      lpm_hint               : string;
      lpm_type               : string;
      operation_mode         : string;
      pll_type               : string;
      port_areset            : string;
      port_inclk0            : string;
      port_inclk1            : string;
      port_locked            : string;
      port_clk0              : string;
      port_clk1              : string;
      port_clk2              : string;
      port_clk3              : string;
      port_clk4              : string;
      self_reset_on_loss_lock : string;
      width_clock            : natural
    );
    port (
      inclk  : in  std_logic_vector(1 downto 0);
      clk    : out std_logic_vector(width_clock - 1 downto 0);
      locked : out std_logic
    );
  end component;

  signal pll_in    : std_logic_vector(1 downto 0);
  signal pll_clk   : std_logic_vector(4 downto 0);
  signal pll_lock  : std_logic;
  signal clk       : std_logic;

  signal lock_sync : std_logic_vector(1 downto 0) := (others => '0');
  signal rst_cnt   : unsigned(7 downto 0) := (others => '0');
  signal rst       : std_logic := '1';
begin

  pll_in <= '0' & clk12m;

  u_pll : altpll
    generic map (
      bandwidth_type         => "AUTO",
      clk0_divide_by         => 26,
      clk0_duty_cycle        => 50,
      clk0_multiply_by       => 213,
      clk0_phase_shift       => "0",
      compensate_clock       => "CLK0",
      inclk0_input_frequency => 83333,          -- ps
      intended_device_family => "MAX 10",
      lpm_hint               => "CBX_MODULE_PREFIX=eq_pll",
      lpm_type               => "altpll",
      operation_mode         => "NORMAL",
      pll_type               => "AUTO",
      port_areset            => "PORT_UNUSED",
      port_inclk0            => "PORT_USED",
      port_inclk1            => "PORT_UNUSED",
      port_locked            => "PORT_USED",
      port_clk0              => "PORT_USED",
      port_clk1              => "PORT_UNUSED",
      port_clk2              => "PORT_UNUSED",
      port_clk3              => "PORT_UNUSED",
      port_clk4              => "PORT_UNUSED",
      self_reset_on_loss_lock => "OFF",
      width_clock            => 5)
    port map (
      inclk  => pll_in,
      clk    => pll_clk,
      locked => pll_lock);

  clk <= pll_clk(0);

  p_rst : process (clk)
  begin
    if rising_edge(clk) then
      lock_sync <= lock_sync(0) & pll_lock;
      if lock_sync(1) = '0' then
        rst_cnt <= (others => '0');
        rst     <= '1';
      elsif rst_cnt /= 255 then
        rst_cnt <= rst_cnt + 1;
        rst     <= '1';
      else
        rst     <= '0';
      end if;
    end if;
  end process;

  u_core : entity work.selftest_core
    generic map (G_CLK_HZ => CLK_HZ, G_FS_CODE => G_FS_CODE, G_PPM => G_PPM, G_BAUD => G_BAUD)
    port map (
      clk => clk, rst => rst, uart_rxd => uart_rxd, uart_txd => uart_txd, btn_n => btn_n,
      spdif_out => spdif_out, test_out => test_out, led => led);

end architecture;
