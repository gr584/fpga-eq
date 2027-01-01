-- Cmod A7-35T (xc7a35tcpg236-1) top level: clocks (cmoda7_clock) + eq_board_core +
-- output serializers and registers (docs/cmoda7-board.md): S/PDIF in from the optical
-- input (DIP pin 36), the coax input (DIP pin 21) or the internal test generator ->
-- receiver + ASRC + EQ -> S/PDIF out (48 kHz) on DIP pins 39 (optical; with auto idle
-- off after a minute without lock on the selected input) and 43 (coax; always on), plus two UART
-- command ports (USB and the XIAO ESP32C6 control port) that both receive the status
-- records.
--
-- Pins (cmoda7/cmoda7.xdc; docs/cmoda7-board.md, section 5; docs/cmoda7-wiring.md):
--   clk50m     N3   DIP pin 18 (pio18, MRCC): the 50 MHz oscillator X501 (wired
--                   2026-12-11), the design's clock (clock plan D)
--   clk12m     L17  12 MHz from the FT2232HQ: only counted (board sensors)
--   uart_rxd   J17  FT2232HQ -> FPGA (Digilent's uart_txd_in)
--   uart_txd   J18  FPGA -> FT2232HQ (Digilent's uart_rxd_out); register in the IOB
--   ctl_rxd    C15  DIP pin 5 (pio5) <- XIAO D9 through R401 1 kohm; pull-up
--   ctl_txd    K3   DIP pin 4 (pio4) -> XIAO D10 through R402 1 kohm; register in
--                   the IOB (both on pio27/pio26, T3/R3, until 2026-12-14)
--   pll_lock_o H1   DIP pin 6 (pio6) -> XIAO D8 through R407 1 kohm: the PLL's LOCKED,
--                   with no register (as LD2)
--   btn        A18  BTN0, high when pressed: cycles the input 1 -> 2 -> 3 -> 1
--   spdif_in1  W5   DIP pio36 (optical input, U201), no series resistor on the board;
--                   pull-up (on JA-1, G17, until 2026-12-29)
--   spdif_out1 V5   DIP pio39 (optical output, U202), the same; OSERDESE2 in the IOB
--                   (on JA-3, N18, until 2026-12-29)
--   spdif_in2  N1   DIP pio21 (coax input, from R308; not connected yet), no series
--                   resistor; pull-up
--   spdif_out2 W6   DIP pio43 (coax output, into R301), no series resistor; OSERDESE2
--                   in the IOB (on pio22, N2, until 2026-12-23)
--   led1, led2 A17, C16  LD1, LD2, on when high
--   led_r/g/b  C17, B16, B17  RGB LED LD0, on when low (common anode on 3.3 V)
--   vauxp4/n4  G3/G2  DIP pin 15 (AIN15) through the board's divider: XADC VAUX4
--   vauxp12/n12 H2/J2 DIP pin 16 (AIN16), the same: XADC VAUX12
-- Pmod JA's signal pins are not in the design: they stay undriven (weak pull-down, the
-- bitstream default).
--
-- LEDs: LD1 = tracker locked and output unmuted. LD2 = the PLL on X501 is locked,
-- straight from its LOCKED pin with no register, so it shows a missing or stopped
-- oscillator even though nothing clocked runs then (the DONE LED, LD3, still shows that
-- the FPGA is configured). The RGB LED shows the selected input (green = input 1, blue
-- = input 2, red = the generator), blinking while the receiver is not locked (the
-- core's led(7..6)). It is driven at 1/8 duty: Digilent advises no more than 50 %
-- (steady on is glaring). (Until clock plan D, 2026-12-12: LD1 = receiver locked,
-- LD2 = tracker locked and unmuted.)
--
-- Clock (clock plan D, docs/cmoda7-board.md "Clock"; cmoda7_clock): a PLL on X501
-- makes the 90.625 MHz core clock and the 362.5 MHz serializer clock; the output rate is
-- 90.625 MHz / 1888 = 48.0005 kHz (+11 ppm and X501's own error). The core gives 4 bits
-- per clock (a UI is 59 of them); an OSERDESE2 (4:1 SDR) per output pin sends them.
-- Reset: held until the PLL reports lock (synchronised) plus 256 clocks.
--
-- Board sensors (in every status record, cmoda7_sensors): the XADC's temperature and supplies, DIP
-- pins 15 and 16 (pin 15 carries the 3.3 V rail on the breadboard), the supplies' lowest,
-- average and highest value since the last record, the board's 12 MHz and the watchdog's
-- clock counted against the core clock (so against X501), the PLL's lock losses (how
-- many, the longest, and the last 32 one by one) and the watchdog resets, the git commit
-- the bitstream was built from (set by cmoda7/build.sh), and the seconds since configuration and since the last lock loss.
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
    G_INPUT   : natural := 1            -- input after configuration: 1 = optical
  );
  port (
    clk50m     : in  std_logic;         -- DIP pio18: oscillator X501
    clk12m     : in  std_logic;
    uart_rxd   : in  std_logic;
    uart_txd   : out std_logic;
    ctl_rxd    : in  std_logic;         -- DIP pio5
    ctl_txd    : out std_logic;         -- DIP pio4
    pll_lock_o : out std_logic;         -- DIP pio6
    btn        : in  std_logic;         -- BTN0, high = pressed
    spdif_in1  : in  std_logic;         -- DIP pio36
    spdif_in2  : in  std_logic;         -- DIP pio21
    spdif_out1 : out std_logic;         -- DIP pio39
    spdif_out2 : out std_logic;         -- DIP pio43
    led1       : out std_logic;
    led2       : out std_logic;
    led_r      : out std_logic;         -- low = on
    led_g      : out std_logic;
    led_b      : out std_logic;
    vauxp4     : in  std_logic;         -- DIP pin 15 (analog)
    vauxn4     : in  std_logic;
    vauxp12    : in  std_logic;         -- DIP pin 16 (analog)
    vauxn12    : in  std_logic
  );
end entity;

architecture rtl of cmoda7_top is
  constant CLK_HZ  : natural := 90_625_000;  -- 50 MHz * 29 / 16
  constant OUT_DV  : natural := 1888;        -- 4 x 1888 = 128 UI of 59 serializer bits

  signal clk, clk_ser, rst, pll_locked : std_logic;
  signal clk_mon, snap, tst_go : std_logic;
  signal tst_len : unsigned(23 downto 0);
  signal n_loss, n_wd, max_out, ticks, up_s : unsigned(31 downto 0);
  signal ev : std_logic_vector(159 downto 0);
  signal n_test : unsigned(15 downto 0);
  signal clk12 : std_logic;
  signal sens  : std_logic_vector(8 * LEN_SENS - 1 downto 0);

  signal led       : std_logic_vector(7 downto 0);
  signal pwm       : unsigned(7 downto 0) := (others => '0');
  signal rgb       : std_logic_vector(2 downto 0) := (others => '0');   -- r, g, b; 1 = on

  -- S/PDIF: 4 bits per clock to each serializer. UART: one register per pin so each
  -- can sit in its pin's IOB; KEEP stops synthesis from merging the equal pairs.
  signal spdif_o4, spdif_p4 : std_logic_vector(3 downto 0);   -- coax, optical
  signal txd                : std_logic;
  signal utx_reg, ctx_reg   : std_logic := '1';
  -- LD1 off, the RGB LED off (low = on) until the clock runs
  signal led_reg            : std_logic_vector(3 downto 0) := "1110";
  attribute keep : string;
  attribute iob  : string;
  attribute keep of utx_reg, ctx_reg : signal is "true";
  attribute iob  of utx_reg, ctx_reg : signal is "TRUE";
begin

  u_clk : entity work.cmoda7_clock
    port map (
      osc_pin => clk50m, clk => clk, clk_ser => clk_ser, rst => rst,
      locked => pll_locked, clk_mon => clk_mon, ticks => ticks,
      tst_go => tst_go, tst_len => tst_len, up_s => up_s, snap => snap,
      n_loss => n_loss, n_wd => n_wd, n_test => n_test, max_out => max_out, ev => ev);

  u_core : entity work.eq_board_core
    generic map (
      G_CLK_HZ => CLK_HZ, G_FS_CODE => G_FS_CODE, G_PPM => G_PPM, G_BAUD => G_BAUD,
      G_INPUT => G_INPUT, G_OUT_DIV => OUT_DV, G_LANES => 4)
    port map (
      clk => clk, rst => rst, uart_rxd => uart_rxd, ctl_rxd => ctl_rxd, txd => txd,
      btn_n => not btn,
      spdif_in1 => spdif_in1, spdif_in2 => spdif_in2, spdif_out => open,
      spdif_out4 => spdif_o4, spdif_opt4 => spdif_p4, led => led, sens => sens,
      snap => snap, tst_go => tst_go, tst_len => tst_len);

  u_bufg12 : BUFG port map (I => clk12m, O => clk12);

  u_sens : entity work.cmoda7_sensors
    generic map (G_CLK_HZ => CLK_HZ)
    port map (
      clk => clk, rst => rst, clk_ref => clk12, clk_mon => clk_mon, ticks => ticks,
      snap => snap, n_loss => n_loss, n_wd => n_wd, n_test => n_test,
      max_out => max_out, ev => ev, up_s => up_s,
      vauxp4 => vauxp4, vauxn4 => vauxn4, vauxp12 => vauxp12, vauxn12 => vauxn12,
      sens => sens);

  -- S/PDIF outputs: one OSERDESE2 per pin, 4:1 SDR, D1 sent first. With auto idle the optical
  -- one goes dark (low) a minute after the selected input lost its lock (eq_board_core).
  g_ser : for i in 1 to 2 generate
    signal oq : std_logic;
    signal d  : std_logic_vector(3 downto 0);
  begin
    d <= spdif_p4 when i = 1 else spdif_o4;
    u_oser : OSERDESE2
      generic map (
        DATA_RATE_OQ => "SDR", DATA_RATE_TQ => "SDR", DATA_WIDTH => 4,
        INIT_OQ => '0', SERDES_MODE => "MASTER", TRISTATE_WIDTH => 1)
      port map (
        OQ => oq, OFB => open, TQ => open, TFB => open,
        SHIFTOUT1 => open, SHIFTOUT2 => open, TBYTEOUT => open,
        CLK => clk_ser, CLKDIV => clk, RST => rst, OCE => '1',
        D1 => d(0), D2 => d(1), D3 => d(2), D4 => d(3),
        D5 => '0', D6 => '0', D7 => '0', D8 => '0',
        SHIFTIN1 => '0', SHIFTIN2 => '0',
        T1 => '0', T2 => '0', T3 => '0', T4 => '0', TBYTEIN => '0', TCE => '0');
    out1 : if i = 1 generate spdif_out1 <= oq; end generate;
    out2 : if i = 2 generate spdif_out2 <= oq; end generate;
  end generate;

  -- Core LEDs: 0 rx locked, 1 tracker locked, 2 unmuted, 3..5 rate, 6/7 the selected
  -- input (bit 0 / bit 1), already blinking while the receiver is not locked.
  rgb <= (led(6) and led(7)) & (led(6) and not led(7)) & (led(7) and not led(6));

  p_out : process (clk)
  begin
    if rising_edge(clk) then
      utx_reg  <= txd;
      ctx_reg  <= txd;
      pwm      <= pwm + 1;
      led_reg(0) <= led(1) and led(2);
      for i in 0 to 2 loop       -- RGB: low = on, for 32 of every 256 clocks
        if rgb(2 - i) = '1' and pwm(7 downto 5) = "000" then
          led_reg(1 + i) <= '0';
        else
          led_reg(1 + i) <= '1';
        end if;
      end loop;
    end if;
  end process;

  uart_txd   <= utx_reg;
  ctl_txd    <= ctx_reg;
  led1       <= led_reg(0);
  led2       <= pll_locked;
  pll_lock_o <= pll_locked;
  led_r      <= led_reg(1);
  led_g      <= led_reg(2);
  led_b      <= led_reg(3);

end architecture;
