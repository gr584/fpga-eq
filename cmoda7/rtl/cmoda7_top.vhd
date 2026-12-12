-- Cmod A7-35T (xc7a35tcpg236-1) top level: MMCM + reset + eq_board_core + output
-- registers. The same design as max1000_top (docs/cmod-a7-transition.md): S/PDIF in on
-- either Pmod JA row or from the internal test generator -> receiver + ASRC + EQ ->
-- S/PDIF out (48 kHz) on both JA rows, plus two UART command ports (USB and the XIAO
-- ESP32C6 control port) that both receive the status records.
--
-- Pins (cmoda7/cmoda7.xdc; docs/cmod-a7-transition.md, section 5):
--   clk12m     L17  12 MHz from the FT2232HQ
--   uart_rxd   J17  FT2232HQ -> FPGA (Digilent's uart_txd_in)
--   uart_txd   J18  FPGA -> FT2232HQ (Digilent's uart_rxd_out); register in the IOB
--   ctl_rxd    T3   DIP pio27 <- XIAO D4 through R401 1 kohm; pull-up
--   ctl_txd    R3   DIP pio26 -> XIAO D5 through R402 1 kohm; register in the IOB
--   btn        A18  BTN0, high when pressed: cycles the input 1 -> 2 -> 3 -> 1
--   spdif_in1  G17  JA-1 (row 1, position 1) through the board's 200 ohm; pull-up
--   spdif_out1 N18  JA-3 (row 1, position 3) through 200 ohm; register in the IOB
--   spdif_in2  H17  JA-7 (row 2, position 1), as spdif_in1
--   spdif_out2 J19  JA-9 (row 2, position 3), as spdif_out1
--   led1, led2 A17, C16  LD1, LD2, on when high
--   led_r/g/b  C17, B16, B17  RGB LED LD0, on when low (common anode on 3.3 V)
--   clk50m     N3   DIP pin 18 (pio18, MRCC): the 50 MHz oscillator X501 (wired
--                   2026-12-11); counted and driving a trial PLL with clock plan D's
--                   settings (cmoda7_sensors), not the design's clock yet
--   vauxp4/n4  G3/G2  DIP pin 15 (AIN15) through the board's divider: XADC VAUX4
--   vauxp12/n12 H2/J2 DIP pin 16 (AIN16), the same: XADC VAUX12
-- JA-2, -4, -8 and -10 are not in the design: they stay undriven (weak pull-down, the
-- bitstream default), as the misplug analysis needs.
--
-- LEDs: LD1 = receiver locked; LD2 = tracker locked and output unmuted; the RGB LED
-- shows the selected input (green = input 1, blue = input 2, red = the generator),
-- blinking while the receiver is not locked, as LED7/LED8 do on the MAX1000. It is
-- driven at 1/8 duty: Digilent advises no more than 50 % (steady on is glaring).
--
-- Clock (clock step 1, docs/cmod-a7-transition.md "Clock"): MMCME2_BASE, 12 MHz x 53.25
-- / 6.5 = 98.3077 MHz (D = 1, phase detector 12 MHz, VCO 639 MHz), the MAX1000's clock,
-- so the core runs with the same constants. Reset: held until the MMCM reports lock
-- (synchronised) plus 256 clocks; re-asserted whenever it loses lock.
--
-- Board sensors ('V' command, cmoda7_sensors): the XADC's temperature and supplies, DIP
-- pins 15 and 16 (pin 15 carries the 3.3 V rail on the breadboard), the oscillator's
-- frequency counted against this clock, and the lock of a PLL the oscillator drives
-- (clock plan D's settings; its outputs are not used until clock step 3).
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library unisim;
use unisim.vcomponents.all;

use work.eq_pkg.all;
use work.selftest_pkg.all;

entity cmoda7_top is
  generic (
    G_FS_CODE : natural := 2;           -- internal source rate after configuration: 44.1 kHz
    G_PPM     : integer := 150;         -- internal source clock offset
    G_BAUD    : natural := 1_000_000;   -- both UART ports
    G_INPUT   : natural := 1            -- input after configuration: 1 = JA-1
  );
  port (
    clk12m     : in  std_logic;
    uart_rxd   : in  std_logic;
    uart_txd   : out std_logic;
    ctl_rxd    : in  std_logic;         -- DIP pio27
    ctl_txd    : out std_logic;         -- DIP pio26
    btn        : in  std_logic;         -- BTN0, high = pressed
    spdif_in1  : in  std_logic;         -- JA-1
    spdif_in2  : in  std_logic;         -- JA-7
    spdif_out1 : out std_logic;         -- JA-3
    spdif_out2 : out std_logic;         -- JA-9
    led1       : out std_logic;
    led2       : out std_logic;
    led_r      : out std_logic;         -- low = on
    led_g      : out std_logic;
    led_b      : out std_logic;
    clk50m     : in  std_logic;         -- DIP pio18: oscillator X501
    vauxp4     : in  std_logic;         -- DIP pin 15 (analog)
    vauxn4     : in  std_logic;
    vauxp12    : in  std_logic;         -- DIP pin 16 (analog)
    vauxn12    : in  std_logic
  );
end entity;

architecture rtl of cmoda7_top is
  constant CLK_HZ : natural := 98_307_692;   -- 12 MHz * 53.25 / 6.5

  signal clkfb, clk_mmcm, clk, locked : std_logic;
  signal clk50 : std_logic;
  signal sens  : std_logic_vector(8 * LEN_SENS - 1 downto 0);

  signal lock_sync : std_logic_vector(1 downto 0) := (others => '0');
  signal rst_cnt   : unsigned(7 downto 0) := (others => '0');
  signal rst       : std_logic := '1';
  -- The reset reaches several thousand flip-flops; one register drove it with 8 ns of
  -- routing (the worst path). Let synthesis replicate it.
  attribute max_fanout : integer;
  attribute max_fanout of rst : signal is 128;

  signal led       : std_logic_vector(7 downto 0);
  signal pwm       : unsigned(7 downto 0) := (others => '0');
  signal rgb       : std_logic_vector(2 downto 0) := (others => '0');   -- r, g, b; 1 = on

  -- S/PDIF and UART outputs, one register per pin so each can sit in its pin's IOB.
  -- KEEP stops synthesis from merging the equal pairs.
  signal spdif_o            : std_logic;
  signal out1_reg, out2_reg : std_logic := '0';
  signal txd                : std_logic;
  signal utx_reg, ctx_reg   : std_logic := '1';
  signal led_reg            : std_logic_vector(4 downto 0) := (others => '0');
  attribute keep : string;
  attribute iob  : string;
  attribute keep of out1_reg, out2_reg, utx_reg, ctx_reg : signal is "true";
  attribute iob  of out1_reg, out2_reg, utx_reg, ctx_reg : signal is "TRUE";
begin

  u_mmcm : MMCME2_BASE
    generic map (
      CLKIN1_PERIOD    => 83.333,
      DIVCLK_DIVIDE    => 1,
      CLKFBOUT_MULT_F  => 53.25,
      CLKOUT0_DIVIDE_F => 6.5,
      BANDWIDTH        => "OPTIMIZED")
    port map (
      CLKIN1   => clk12m,
      CLKFBIN  => clkfb,
      CLKFBOUT => clkfb,
      CLKOUT0  => clk_mmcm,
      LOCKED   => locked,
      PWRDWN   => '0',
      RST      => '0');

  u_bufg : BUFG port map (I => clk_mmcm, O => clk);

  -- Synchronous reset from the MMCM lock: held for 256 clocks after lock.
  p_rst : process (clk)
  begin
    if rising_edge(clk) then
      lock_sync <= lock_sync(0) & locked;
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
      G_INPUT => G_INPUT, G_EQ_M10 => false,         -- the Cmod A7's EQ (rtl/eq/)
      G_SENSORS => true)
    port map (
      clk => clk, rst => rst, uart_rxd => uart_rxd, ctl_rxd => ctl_rxd, txd => txd,
      btn_n => not btn,
      spdif_in1 => spdif_in1, spdif_in2 => spdif_in2, spdif_out => spdif_o, led => led,
      sens => sens);

  u_bufg50 : BUFG port map (I => clk50m, O => clk50);

  u_sens : entity work.cmoda7_sensors
    port map (
      clk => clk, rst => rst, clk50 => clk50, osc_pin => clk50m,
      vauxp4 => vauxp4, vauxn4 => vauxn4, vauxp12 => vauxp12, vauxn12 => vauxn12,
      sens => sens);

  -- Core LEDs: 0 rx locked, 1 tracker locked, 2 unmuted, 3..5 rate, 6/7 the selected
  -- input (bit 0 / bit 1), already blinking while the receiver is not locked.
  rgb <= (led(6) and led(7)) & (led(6) and not led(7)) & (led(7) and not led(6));

  p_out : process (clk)
  begin
    if rising_edge(clk) then
      out1_reg <= spdif_o;
      out2_reg <= spdif_o;
      utx_reg  <= txd;
      ctx_reg  <= txd;
      pwm      <= pwm + 1;
      led_reg(0) <= led(0);
      led_reg(1) <= led(1) and led(2);
      for i in 0 to 2 loop       -- RGB: low = on, for 32 of every 256 clocks
        if rgb(2 - i) = '1' and pwm(7 downto 5) = "000" then
          led_reg(2 + i) <= '0';
        else
          led_reg(2 + i) <= '1';
        end if;
      end loop;
    end if;
  end process;

  spdif_out1 <= out1_reg;
  spdif_out2 <= out2_reg;
  uart_txd   <= utx_reg;
  ctl_txd    <= ctx_reg;
  led1       <= led_reg(0);
  led2       <= led_reg(1);
  led_r      <= led_reg(2);
  led_g      <= led_reg(3);
  led_b      <= led_reg(4);

end architecture;
