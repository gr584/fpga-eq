-- MAX1000 (10M08SAU169C8G) top level: S/PDIF in -> receiver + ASRC -> S/PDIF out (48 kHz).
--
-- Pins (max1000/README.md, docs/max1000-wiring.md). The external pins are in
-- max1000/quartus/pins.tcl:
--   clk12m    PIN_H6  12 MHz board oscillator
--   spdif_in  PIN_M3  Pmod J6-1: U201 PLR135 optical receiver output through R202
--                     47 ohm (daughter board, via the ribbon), 3.3 V Schmitt trigger
--   spdif_out PIN_G12 MKR J2-9 (D14): coax output network on the carrier (T101),
--                     3.3-V LVTTL 8 mA
--   spdif_opt PIN_M1  Pmod J6-4: R201 220 ohm -> U202 PLT133 optical transmitter
--                     (daughter board, via the ribbon), 3.3-V LVTTL 8 mA
--             Same S/PDIF stream as spdif_out. Each pin has its own copy of the output
--             register (packed into the I/O element), so the two pins switch together
--             and neither load affects the other.
--   led_lock  PIN_A8  LED1: on while the receiver and the ASRC tracker are locked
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
  port (
    clk12m    : in  std_logic;
    spdif_in  : in  std_logic;
    spdif_out : out std_logic;
    spdif_opt : out std_logic;
    led_lock  : out std_logic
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

  signal rx_locked    : std_logic;
  signal track_locked : std_logic;
  signal led          : std_logic := '0';

  -- S/PDIF output, retimed once per pin. preserve/dont_merge stop Quartus merging the
  -- two identical registers, so each can sit in its pin's I/O element.
  signal spdif_o      : std_logic;
  signal out_coax     : std_logic := '0';
  signal out_opt      : std_logic := '0';
  attribute preserve   : boolean;
  attribute dont_merge : boolean;
  attribute preserve   of out_coax, out_opt : signal is true;
  attribute dont_merge of out_coax, out_opt : signal is true;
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

  u_sys : entity work.eq_rx_asrc
    generic map (G_CLK_HZ => CLK_HZ)
    port map (
      clk => clk, rst => rst,
      spdif_i => spdif_in, spdif_o => spdif_o,
      out_valid => open, out_a => open, out_b => open,
      out_tick => open, ui_tick => open,
      rx_locked => rx_locked, rate => open, track_locked => track_locked, muted => open);

  p_led : process (clk)
  begin
    if rising_edge(clk) then
      led <= rx_locked and track_locked;
    end if;
  end process;

  led_lock <= led;

  p_out : process (clk)
  begin
    if rising_edge(clk) then
      out_coax <= spdif_o;
      out_opt  <= spdif_o;
    end if;
  end process;

  spdif_out <= out_coax;
  spdif_opt <= out_opt;

end architecture;
