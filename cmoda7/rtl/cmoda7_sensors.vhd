-- Cmod A7 board sensors for eq_board_core's 'V' packet (G_SENSORS): the FPGA's XADC
-- (die temperature, VCCINT, VCCAUX, VCCBRAM, and the two DIP analog inputs) and a
-- frequency count of the external oscillator X501 on DIP pin 18.
--
-- XADC: continuous sequencer over the calibration, temperature, VCCINT, VCCAUX,
-- VCCBRAM, VAUX4 (DIP pin 15) and VAUX12 (DIP pin 16), each the average of 16 samples;
-- ADC clock = clk / 4 (24.6 MHz at 98.3 MHz). The INIT values are the ones Vivado
-- 2026.2's XADC Wizard generated for these settings (DCLK 98.3077 MHz, 1 MSPS,
-- continuous sequence, 16-sample averaging, calibration on; user temperature and supply
-- alarms off, over-temperature alarm on; 2026-12-11). After each end of sequence the
-- DRP reader copies the six result registers. On the board DIP pins 15 and 16 pass a
-- 2.32 kohm / 1 kohm divider (and 140 ohm, 1 nF) before the XADC, so 3.3 V on pin 15
-- reads as 0.994 V of the 1 V unipolar range (docs/cmoda7-wiring.md).
--
-- Oscillator: a 32-bit counter clocked by clk50 (the pin through a BUFG), Gray coded,
-- synchronised into clk (two flip-flops; cmoda7.xdc bounds the crossing's delay) and
-- sampled every 2^G_GATE_LOG2 clocks: the difference is the oscillator's cycles in that
-- gate (f = count * clk_hz / 2^G_GATE_LOG2; 50 MHz: about 34.1 M counts in 0.68 s).
-- With no oscillator the count is 0.
--
-- PLL: a PLLE2_BASE fed by the oscillator pin with clock plan D's settings (D = 1, M = 29,
-- VCO 1450 MHz; CLKOUT0 / 4 = 362.5 MHz, CLKOUT1 / 16 = 90.625 MHz;
-- docs/cmod-a7-transition.md "Clock"). Its outputs are not used yet: it only proves that
-- the oscillator can drive the PLL that clock step 3 will use (it then becomes the
-- clock tile in the top). Its LOCKED is synchronised into clk; while it stays low for
-- 2^20 clocks (10.7 ms) the PLL gets a 16-clock reset, so it locks again after the
-- oscillator starts or comes back (the PLL locks in well under 1 ms). Lock losses after
-- the first lock are counted.
--
-- sens (byte i = sens(8i+7 downto 8i), little-endian fields):
--   0      b0 XADC results read (at least one sequence), b1 an oscillator gate done,
--          b2 the PLL on the oscillator is locked
--   1      sensor format version (1)
--   2..3   temperature   4..5 VCCINT   6..7 VCCAUX   8..9 VCCBRAM
--   10..11 VAUX4 (DIP pin 15)   12..13 VAUX12 (DIP pin 16)
--          (XADC result registers: the 12-bit result in bits 15..4)
--   14..17 oscillator cycles in the last gate
--   18..21 the gate, in clk cycles
--   22     PLL lock losses since reset (mod 256)
--   23     0 (reserved)
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library unisim;
use unisim.vcomponents.all;

use work.selftest_pkg.all;

entity cmoda7_sensors is
  generic (
    G_GATE_LOG2 : natural := 26          -- oscillator gate: 2^n clk cycles
  );
  port (
    clk, rst : in  std_logic;
    clk50    : in  std_logic;            -- the oscillator, after its BUFG
    osc_pin  : in  std_logic;            -- the oscillator pin itself, for the PLL
    vauxp4, vauxn4   : in std_logic;     -- DIP pin 15 (G3 / G2)
    vauxp12, vauxn12 : in std_logic;     -- DIP pin 16 (H2 / J2)
    sens     : out std_logic_vector(8 * LEN_SENS - 1 downto 0)
  );
end entity;

architecture rtl of cmoda7_sensors is
  -- XADC result registers read after each sequence: temperature, VCCINT, VCCAUX,
  -- VCCBRAM, VAUX4, VAUX12
  type addr_arr_t is array (0 to 5) of std_logic_vector(6 downto 0);
  constant ADDRS : addr_arr_t := ("0000000", "0000001", "0000010", "0000110",
                                  "0010100", "0011100");
  type res_arr_t is array (0 to 5) of std_logic_vector(15 downto 0);
  signal res      : res_arr_t := (others => (others => '0'));

  signal vauxp, vauxn : std_logic_vector(15 downto 0);
  signal daddr    : std_logic_vector(6 downto 0) := (others => '0');
  signal den      : std_logic := '0';
  signal dout     : std_logic_vector(15 downto 0);
  signal drdy     : std_logic;
  signal eos      : std_logic;

  type x_st_t is (X_WAIT, X_READ, X_DATA);
  signal x_st     : x_st_t := X_WAIT;
  signal x_idx    : natural range 0 to 5 := 0;
  signal x_tmo    : unsigned(7 downto 0) := (others => '0');
  signal x_ok     : std_logic := '0';

  -- oscillator count (clk50 domain)
  signal c50      : unsigned(31 downto 0) := (others => '0');
  signal g50      : std_logic_vector(31 downto 0) := (others => '0');
  -- synchroniser (clk domain)
  signal g_s1, g_s2 : std_logic_vector(31 downto 0) := (others => '0');
  attribute ASYNC_REG : string;
  attribute ASYNC_REG of g_s1, g_s2 : signal is "TRUE";
  signal b_now    : unsigned(31 downto 0) := (others => '0');
  signal b_last   : unsigned(31 downto 0) := (others => '0');
  signal gate     : unsigned(G_GATE_LOG2 - 1 downto 0) := (others => '0');
  signal n_gates  : unsigned(1 downto 0) := (others => '0');
  signal osc_cnt  : unsigned(31 downto 0) := (others => '0');
  signal osc_ok   : std_logic := '0';

  -- PLL on the oscillator
  signal pll_fb, pll_lock, pll_rst : std_logic;
  signal lk_s     : std_logic_vector(1 downto 0) := (others => '0');
  attribute ASYNC_REG of lk_s : signal is "TRUE";
  signal lk_q     : std_logic := '0';
  signal lk_ever  : std_logic := '0';
  signal lk_wait  : unsigned(19 downto 0) := (others => '0');
  signal rst_cnt  : unsigned(4 downto 0) := (others => '0');
  signal n_loss   : unsigned(7 downto 0) := (others => '0');
begin

  vauxp <= (4 => vauxp4, 12 => vauxp12, others => '0');
  vauxn <= (4 => vauxn4, 12 => vauxn12, others => '0');

  u_xadc : XADC
    generic map (
      INIT_40 => x"1000",                -- 16-sample averaging
      INIT_41 => x"21AE",                -- continuous sequence; calibration on
      INIT_42 => x"0400",                -- ADC clock = DCLK / 4
      INIT_48 => x"4F01",                -- calibration, temperature, VCCINT, VCCAUX, VCCBRAM
      INIT_49 => x"1010",                -- VAUX4, VAUX12
      INIT_4A => x"4700",                -- averaging on: temperature and supplies
      INIT_4B => x"1010",                -- averaging on: VAUX4, VAUX12
      INIT_4C => x"0000", INIT_4D => x"0000",   -- unipolar
      INIT_4E => x"0000", INIT_4F => x"0000",   -- default acquisition time
      INIT_50 => x"B5ED", INIT_51 => x"57E4", INIT_52 => x"A147", INIT_53 => x"CA33",
      INIT_54 => x"A93A", INIT_55 => x"52C6", INIT_56 => x"9555", INIT_57 => x"AE4E",
      INIT_58 => x"5999", INIT_5C => x"5111",   -- alarm limits (the wizard's defaults)
      SIM_DEVICE => "7SERIES")
    port map (
      CONVST => '0', CONVSTCLK => '0', RESET => '0',
      DCLK => clk, DADDR => daddr, DEN => den, DI => (others => '0'), DWE => '0',
      DO => dout, DRDY => drdy,
      VAUXP => vauxp, VAUXN => vauxn, VP => '0', VN => '0',
      ALM => open, BUSY => open, CHANNEL => open, EOC => open, EOS => eos,
      JTAGBUSY => open, JTAGLOCKED => open, JTAGMODIFIED => open, MUXADDR => open,
      OT => open);

  -- DRP reader: after each end of sequence, read the six result registers in turn.
  p_drp : process (clk)
  begin
    if rising_edge(clk) then
      den <= '0';
      case x_st is
        when X_WAIT =>
          if eos = '1' then
            x_idx <= 0;
            x_st  <= X_READ;
          end if;
        when X_READ =>
          daddr <= ADDRS(x_idx);
          den   <= '1';
          x_tmo <= (others => '0');
          x_st  <= X_DATA;
        when X_DATA =>
          x_tmo <= x_tmo + 1;
          if drdy = '1' then
            res(x_idx) <= dout;
            if x_idx = 5 then
              x_ok <= '1';
              x_st <= X_WAIT;
            else
              x_idx <= x_idx + 1;
              x_st  <= X_READ;
            end if;
          elsif x_tmo = 255 then           -- no answer: give up, wait for the next sequence
            x_st <= X_WAIT;
          end if;
      end case;
      if rst = '1' then
        x_st <= X_WAIT;
        den  <= '0';
        x_ok <= '0';
      end if;
    end if;
  end process;

  -- Oscillator: binary counter and its Gray code, in the oscillator's own domain.
  p_c50 : process (clk50)
  begin
    if rising_edge(clk50) then
      c50 <= c50 + 1;
      g50 <= std_logic_vector(c50 xor shift_right(c50, 1));
    end if;
  end process;

  p_osc : process (clk)
    variable b : std_logic_vector(31 downto 0);
  begin
    if rising_edge(clk) then
      g_s1 <= g50;
      g_s2 <= g_s1;
      b(31) := g_s2(31);
      for i in 30 downto 0 loop
        b(i) := b(i + 1) xor g_s2(i);
      end loop;
      b_now <= unsigned(b);
      gate  <= gate + 1;
      if gate = 0 then
        osc_cnt <= b_now - b_last;
        b_last  <= b_now;
        if n_gates /= 3 then
          n_gates <= n_gates + 1;
        end if;
        if n_gates /= 0 then             -- the first gate has no start value
          osc_ok <= '1';
        end if;
      end if;
      if rst = '1' then
        gate    <= (others => '0');
        n_gates <= (others => '0');
        osc_ok  <= '0';
        osc_cnt <= (others => '0');
      end if;
    end if;
  end process;

  u_pll : PLLE2_BASE
    generic map (
      CLKIN1_PERIOD => 20.0, DIVCLK_DIVIDE => 1, CLKFBOUT_MULT => 29,
      CLKOUT0_DIVIDE => 4, CLKOUT1_DIVIDE => 16, BANDWIDTH => "OPTIMIZED")
    port map (
      CLKIN1 => osc_pin, CLKFBIN => pll_fb, CLKFBOUT => pll_fb,
      CLKOUT0 => open, CLKOUT1 => open, CLKOUT2 => open, CLKOUT3 => open,
      CLKOUT4 => open, CLKOUT5 => open,
      LOCKED => pll_lock, RST => pll_rst, PWRDWN => '0');

  -- PLL lock: synchronised, losses counted, a reset while it stays unlocked
  pll_rst <= '1' when rst_cnt /= 0 else '0';
  p_pll : process (clk)
  begin
    if rising_edge(clk) then
      lk_s <= lk_s(0) & pll_lock;
      lk_q <= lk_s(1);
      if lk_s(1) = '1' then
        lk_ever <= '1';
        lk_wait <= (others => '0');
      else
        lk_wait <= lk_wait + 1;
        if lk_wait = 2 ** 20 - 1 then
          rst_cnt <= (others => '1');
        end if;
      end if;
      if rst_cnt /= 0 then
        rst_cnt <= rst_cnt - 1;
      end if;
      if lk_q = '1' and lk_s(1) = '0' and lk_ever = '1' then
        n_loss <= n_loss + 1;
      end if;
      if rst = '1' then
        lk_ever <= '0';
        lk_wait <= (others => '0');
        rst_cnt <= (others => '1');      -- reset the PLL with the design
        n_loss  <= (others => '0');
      end if;
    end if;
  end process;

  p_out : process (all)
    constant GATE_U : unsigned(31 downto 0) := shift_left(to_unsigned(1, 32), G_GATE_LOG2);
  begin
    sens <= (others => '0');
    sens(2 downto 0)  <= lk_q & osc_ok & x_ok;
    sens(15 downto 8) <= x"01";
    for i in 0 to 5 loop
      sens(16 * i + 31 downto 16 * i + 16) <= res(i);
    end loop;
    sens(143 downto 112) <= std_logic_vector(osc_cnt);
    sens(175 downto 144) <= std_logic_vector(GATE_U);
    sens(183 downto 176) <= std_logic_vector(n_loss);
  end process;

end architecture;
