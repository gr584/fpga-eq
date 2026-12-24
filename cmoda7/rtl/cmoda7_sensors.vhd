-- Cmod A7 board sensors for eq_board_core's status record (bytes 62..99): the FPGA's XADC
-- (die temperature, VCCINT, VCCAUX, VCCBRAM, and the two DIP analog inputs), a
-- frequency count of the board's 12 MHz, the PLL's lock counters (cmoda7_clock), the
-- build identifier and the uptime.
--
-- XADC: continuous sequencer over the calibration, temperature, VCCINT, VCCAUX,
-- VCCBRAM, VAUX4 (DIP pin 15) and VAUX12 (DIP pin 16), each the average of 16 samples;
-- ADC clock = clk / 4 (22.7 MHz at 90.625 MHz; at most 26 MHz). The INIT values are
-- the ones Vivado 2026.2's XADC Wizard generated for these settings (DCLK 98.3077 MHz,
-- the core clock of bring-up step 1 then; 1 MSPS, continuous sequence, 16-sample
-- averaging, calibration on; user temperature and supply alarms off, over-temperature
-- alarm on; 2026-12-11); at 90.625 MHz the same divider gives 0.87 MSPS. After each end
-- of sequence the DRP reader copies the six result registers. On the board DIP pins 15
-- and 16 pass a 2.32 kohm / 1 kohm divider (and 140 ohm, 1 nF) before the XADC, so
-- 3.3 V on pin 15 reads as 0.994 V of the 1 V unipolar range (docs/cmoda7-wiring.md).
--
-- 12 MHz count: since clock plan D the system clock comes from X501 (cmoda7_clock), so
-- X501 can no longer be counted against it; the board's 12 MHz (from the FT2232HQ, L17)
-- is counted instead, the same comparison the other way round. A 32-bit counter clocked
-- by clk_ref (the 12 MHz through a BUFG), Gray coded, synchronised into clk (two
-- flip-flops; cmoda7.xdc bounds the crossing's delay) and sampled every 2^G_GATE_LOG2
-- clocks: the difference is the 12 MHz's cycles in that gate (about 8.89 M in 0.74 s).
-- The host takes the 12 MHz as the reference: X501 = 12 MHz * gate / count * 16 / 29.
-- Nothing else uses the 12 MHz: without it the count is 0 and the design runs on.
--
-- Build identifier: the git commit the bitstream was built from, read from the FPGA's
-- USR_ACCESS configuration register (USR_ACCESSE2). cmoda7/build.sh sets it as a
-- bitstream property (BITSTREAM.CONFIG.USR_ACCESS), so it is not part of the logic and a
-- new commit changes neither synthesis nor placement. Bits 27..0 = the commit hash's
-- first 7 hex digits, bits 31..28 = x"C" a clean build, x"D" built with uncommitted
-- changes; any other value of bits 31..28 (0 when the property was not set) = unknown.
--
-- Uptime (rtl/common/uptime.vhd): seconds since configuration, which a lock loss does not
-- clear, and seconds since the design's last reset. rst comes only from the PLL's lock,
-- so the second is the time since the last lock loss (or since configuration).
--
-- sens (byte i = sens(8i+7 downto 8i), little-endian fields; status record byte 62 + i):
--   0      b0 XADC results read (at least one sequence), b1 a 12 MHz gate done,
--          b2 the PLL is locked (synchronised; always 1 while the core runs),
--          b7 always 1: the board has these sensors
--   1      the gate: 2^n clk cycles
--   2..3   temperature   4..5 VCCINT   6..7 VCCAUX   8..9 VCCBRAM
--   10..11 VAUX4 (DIP pin 15)   12..13 VAUX12 (DIP pin 16)
--          (XADC result registers: the 12-bit result in bits 15..4)
--   14..17 12 MHz cycles in the last gate
--   18..21 build identifier (USR_ACCESS, above)
--   22..25 seconds since configuration
--   26..29 seconds since the last reset (lock loss)
--   30..33 PLL lock losses since configuration
--   34..37 watchdog resets of the PLL since configuration
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library unisim;
use unisim.vcomponents.all;

use work.selftest_pkg.all;

entity cmoda7_sensors is
  generic (
    G_CLK_HZ    : positive;              -- clk, Hz: the uptime's second
    G_GATE_LOG2 : natural := 26          -- 12 MHz gate: 2^n clk cycles
  );
  port (
    clk, rst : in  std_logic;
    clk_ref  : in  std_logic;            -- the board's 12 MHz, after its BUFG
    pll_lock : in  std_logic;            -- cmoda7_clock: LOCKED (asynchronous)
    n_loss   : in  unsigned(31 downto 0); -- cmoda7_clock: lock losses (clk domain)
    n_wd     : in  unsigned(31 downto 0); -- cmoda7_clock: watchdog resets (clk domain)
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

  -- 12 MHz count (clk_ref domain)
  signal cref     : unsigned(31 downto 0) := (others => '0');
  signal gref     : std_logic_vector(31 downto 0) := (others => '0');
  -- synchroniser (clk domain)
  signal g_s1, g_s2 : std_logic_vector(31 downto 0) := (others => '0');
  attribute ASYNC_REG : string;
  attribute ASYNC_REG of g_s1, g_s2 : signal is "TRUE";
  signal b_now    : unsigned(31 downto 0) := (others => '0');
  signal b_last   : unsigned(31 downto 0) := (others => '0');
  signal gate     : unsigned(G_GATE_LOG2 - 1 downto 0) := (others => '0');
  signal n_gates  : unsigned(1 downto 0) := (others => '0');
  signal ref_cnt  : unsigned(31 downto 0) := (others => '0');
  signal ref_ok   : std_logic := '0';

  signal lk_s     : std_logic_vector(1 downto 0) := (others => '0');
  attribute ASYNC_REG of lk_s : signal is "TRUE";

  signal ua_data  : std_logic_vector(31 downto 0);
  signal build_id : std_logic_vector(31 downto 0) := (others => '0');
  signal up_s, run_s : unsigned(31 downto 0);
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

  -- Build identifier: constant from the end of configuration, so one register is enough.
  u_usr : USR_ACCESSE2
    port map (CFGCLK => open, DATA => ua_data, DATAVALID => open);

  p_build : process (clk)
  begin
    if rising_edge(clk) then
      build_id <= ua_data;
    end if;
  end process;

  u_uptime : entity work.uptime
    generic map (G_CLK_HZ => G_CLK_HZ)
    port map (clk => clk, rst => rst, up_s => up_s, run_s => run_s);

  -- 12 MHz: binary counter and its Gray code, in its own domain.
  p_cref : process (clk_ref)
  begin
    if rising_edge(clk_ref) then
      cref <= cref + 1;
      gref <= std_logic_vector(cref xor shift_right(cref, 1));
    end if;
  end process;

  p_ref : process (clk)
    variable b : std_logic_vector(31 downto 0);
  begin
    if rising_edge(clk) then
      g_s1 <= gref;
      g_s2 <= g_s1;
      b(31) := g_s2(31);
      for i in 30 downto 0 loop
        b(i) := b(i + 1) xor g_s2(i);
      end loop;
      b_now <= unsigned(b);
      gate  <= gate + 1;
      if gate = 0 then
        ref_cnt <= b_now - b_last;
        b_last  <= b_now;
        if n_gates /= 3 then
          n_gates <= n_gates + 1;
        end if;
        if n_gates /= 0 then             -- the first gate has no start value
          ref_ok <= '1';
        end if;
      end if;
      lk_s <= lk_s(0) & pll_lock;
      if rst = '1' then
        gate    <= (others => '0');
        n_gates <= (others => '0');
        ref_ok  <= '0';
        ref_cnt <= (others => '0');
      end if;
    end if;
  end process;

  p_out : process (all)
  begin
    sens(7 downto 0)  <= "10000" & lk_s(1) & ref_ok & x_ok;
    sens(15 downto 8) <= std_logic_vector(to_unsigned(G_GATE_LOG2, 8));
    for i in 0 to 5 loop
      sens(16 * i + 31 downto 16 * i + 16) <= res(i);
    end loop;
    sens(143 downto 112) <= std_logic_vector(ref_cnt);
    sens(175 downto 144) <= build_id;
    sens(207 downto 176) <= std_logic_vector(up_s);
    sens(239 downto 208) <= std_logic_vector(run_s);
    sens(271 downto 240) <= std_logic_vector(n_loss);
    sens(303 downto 272) <= std_logic_vector(n_wd);
  end process;

end architecture;
