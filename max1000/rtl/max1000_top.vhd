-- MAX1000 (10M08SAU169C8G) top level: PLL + reset + eq_board_core + two output registers.
-- S/PDIF in on either Pmod J6 row or from the internal test generator -> receiver +
-- ASRC -> S/PDIF out (48 kHz) on both J6 rows, plus two UART command ports (USB and the
-- XIAO ESP32C6 control port) that both receive the status records. Both S/PDIF outputs
-- carry the same 48 kHz stream; input 1/2/3 by UART command or USER_BTN
-- (max1000/README.md, "Test generator and UART link").
--
-- Pins (max1000/README.md, docs/max1000-wiring.md). The J6 pins are in
-- max1000/quartus/pins.tcl, the on-board pins in the .qsf:
--   clk12m     PIN_H6  12 MHz board oscillator
--   uart_rxd   PIN_A4  FT2232H BDBUS0 (TXD of the PC side) -> FPGA
--   uart_txd   PIN_B4  FPGA -> FT2232H BDBUS1 (RXD); 8 mA, output register in the I/O element
--   ctl_txd    PIN_J13 MKR J2-3 (D8) -> XIAO D5 (UART1 RX) through R402 1 kohm; 4 mA, output
--                      register in the I/O element; the same bytes as uart_txd
--   ctl_rxd    PIN_K11 MKR J2-4 (D9) <- XIAO D4 (UART1 TX) through R401 1 kohm; 3.3 V
--                      Schmitt trigger, weak pull-up (idles high with no XIAO)
--   btn_n      PIN_E6  USER_BTN, low when pressed: cycles the input 1 -> 2 -> 3 -> 1
--   spdif_in1  PIN_M3  Pmod J6-1 (row 1, position 1), 3.3 V Schmitt trigger, weak pull-up.
--                      Default board on row 1: optical, R202 47 ohm <- U201 PLR135 Vout
--   spdif_out1 PIN_M2  Pmod J6-3 (row 1, position 3), 3.3-V LVTTL 8 mA, output register in
--                      the I/O element. Optical board: R201 220 ohm -> U202 PLT133 Vin
--   spdif_in2  PIN_N3  Pmod J6-7 (row 2, position 1), as spdif_in1. Default board on row 2:
--                      coax, R308 47 ohm <- U301 TLV3501 OUT (isolated coax input)
--   spdif_out2 PIN_K2  Pmod J6-9 (row 2, position 3), as spdif_out1. Coax board: R301 220
--                      ohm -> C301 -> R302 110 ohm || T301, isolated coax output
--   led[7:0]   LED8..LED1 = PIN_D8 C10 C9 B10 A10 A11 A9 A8, active high
-- Both rows have the same pinout, so either board works on either row.
--
-- Clock: altpll, 12 MHz * 213 / 26 = 98.3077 MHz (+35 ppm against the nominal
-- 98.304 MHz; the design does not depend on the exact value). Quartus realises it
-- as N = 2, M = 213, C = 13: PFD 6 MHz, VCO 1278 MHz (MAX 10 VCO range 600..1300 MHz).
-- Reset: held until the PLL reports lock (synchronised) plus 256 clocks; re-asserted
-- whenever the PLL loses lock.
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

use work.eq_pkg.all;

entity max1000_top is
  generic (
    G_FS_CODE : natural := 2;           -- internal source rate after configuration: 44.1 kHz
    G_PPM     : integer := 150;         -- internal source clock offset
    G_BAUD    : natural := 1_000_000;   -- both UART ports
    G_INPUT   : natural := 1            -- input after configuration: 1 = J6-1
  );
  port (
    clk12m     : in  std_logic;
    uart_rxd   : in  std_logic;
    uart_txd   : out std_logic;
    ctl_rxd    : in  std_logic;         -- MKR J2-4
    ctl_txd    : out std_logic;         -- MKR J2-3
    btn_n      : in  std_logic;
    spdif_in1  : in  std_logic;         -- J6-1
    spdif_in2  : in  std_logic;         -- J6-7
    spdif_out1 : out std_logic;         -- J6-3
    spdif_out2 : out std_logic;         -- J6-9
    led        : out std_logic_vector(7 downto 0)
  );
end entity;

architecture rtl of max1000_top is
  constant CLK_HZ : natural := 98_307_692;   -- 12 MHz * 213 / 26

  -- altpll (altera_mf megafunction), declared here with only the generics this design
  -- sets. With the full altera_mf_components declaration Quartus receives every default
  -- (charge pump, loop filter, counters "G0" ...) as an explicit value and fails to
  -- compute the PLL settings (m = 0, errors 14024/14125).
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

  -- S/PDIF output, retimed once more into two registers, one per pin, kept apart so each
  -- can sit in its pin's I/O element (FAST_OUTPUT_REGISTER in the .qsf).
  -- The UART output likewise, one register per TX pin.
  signal spdif_o            : std_logic;
  signal out1_reg, out2_reg : std_logic := '0';
  signal txd                : std_logic;
  signal utx_reg, ctx_reg   : std_logic := '1';
  attribute preserve   : boolean;
  attribute dont_merge : boolean;
  attribute preserve   of out1_reg, out2_reg, utx_reg, ctx_reg : signal is true;
  attribute dont_merge of out1_reg, out2_reg, utx_reg, ctx_reg : signal is true;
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

  -- Synchronous reset from the PLL lock: held for 256 clocks after lock.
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

  u_core : entity work.eq_board_core
    generic map (
      G_CLK_HZ => CLK_HZ, G_FS_CODE => G_FS_CODE, G_PPM => G_PPM, G_BAUD => G_BAUD,
      G_INPUT => G_INPUT, G_EQ_M10 => true)          -- the MAX1000's EQ (max1000/rtl/eq/)
    port map (
      clk => clk, rst => rst, uart_rxd => uart_rxd, ctl_rxd => ctl_rxd, txd => txd, btn_n => btn_n,
      spdif_in1 => spdif_in1, spdif_in2 => spdif_in2, spdif_out => spdif_o, led => led);

  p_out : process (clk)
  begin
    if rising_edge(clk) then
      out1_reg <= spdif_o;
      out2_reg <= spdif_o;
      utx_reg  <= txd;
      ctx_reg  <= txd;
    end if;
  end process;

  spdif_out1 <= out1_reg;
  spdif_out2 <= out2_reg;
  uart_txd   <= utx_reg;
  ctl_txd    <= ctx_reg;

end architecture;
